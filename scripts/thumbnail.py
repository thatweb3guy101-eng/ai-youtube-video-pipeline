#!/usr/bin/env python3
"""Make a 1280x720 YouTube thumbnail (plus alternates) for a manifest's video.

Background: a frame from the chosen media of one beat, taken from the clean
source files (never the rendered video, so burned-in subtitles can't leak in).
Without `publish.thumbnail_beat`, every beat is sampled and scored for
sharpness, colour and contrast, and the best few become thumbnail.jpg and
thumbnail_2.jpg / thumbnail_3.jpg.

Headline: `publish.thumbnail_text` (keep it to 2–5 punchy words), else the
manifest title. Drawn large on a dark gradient with an accent bar.

Examples:
  python3 thumbnail.py --manifest my-video/manifest.json
  python3 thumbnail.py --manifest my-video/manifest.json --text "THE CASH GAP" --beat b014
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import chosen_asset, die, load_manifest, log, probe, require_ffmpeg, resolve  # noqa: E402

TW, TH = 1280, 720
BOLD_FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/Library/Fonts/Arial Bold.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "C:/Windows/Fonts/arialbd.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"]
FF = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]


def grab(path: Path, at: float | None, out: Path) -> bool:
    cmd = FF + (["-ss", f"{at:.2f}"] if at is not None else []) + [
        "-i", str(path), "-frames:v", "1",
        "-vf", f"scale={TW}:{TH}:force_original_aspect_ratio=increase:flags=lanczos,"
               f"crop={TW}:{TH}", "-q:v", "2", str(out)]
    return subprocess.run(cmd, capture_output=True).returncode == 0 and out.exists()


def frame_time(beat: dict, path: Path) -> float | None:
    info = probe(path)
    if info["is_image"]:
        return None
    dur = info["duration"] or 2
    start = float(beat.get("clip_start") or 0)
    span = beat["end"] - beat["start"]
    return min(start + span / 2, max(dur - 0.2, 0))  # mid-beat moment the viewer sees


def score(img: Path) -> dict:
    """Saturation, contrast, brightness and blur of one frame via ffmpeg filters."""
    p = subprocess.run(FF[:-2] + ["-loglevel", "info", "-i", str(img), "-vf",
                                  "signalstats,blurdetect,metadata=print:file=-", "-f", "null", "-"],
                       capture_output=True, text=True)
    vals = dict(re.findall(r"lavfi\.(?:signalstats\.)?(\w+)=([\d.]+)", p.stdout + p.stderr))
    f = lambda k, d=0.0: float(vals.get(k, d))  # noqa: E731
    sat, yavg = f("SATAVG"), f("YAVG", 128)
    contrast = f("YHIGH", 200) - f("YLOW", 30)
    blur = f("blur", 5)
    s = sat * 1.2 + contrast * 0.6 - abs(yavg - 115) * 0.5 - blur * 8
    return {"score": round(s, 1), "sat": sat, "contrast": contrast, "luma": yavg, "blur": blur}


def compose(bg: Path, text: str, out: Path, accent: str, font: str | None, work: Path) -> None:
    words = text.strip()
    # 2–3 big lines; shrink the font for longer headlines
    lines = textwrap.wrap(words.upper(), width=13 if len(words) <= 26 else 16)[:3] or [" "]
    # fit the longest line into the space right of the accent bar
    # (bold caps average ~0.70 em wide)
    avail = TW - 96 - 64
    size = min(140 if len(lines) <= 2 else 110, int(avail / (0.70 * max(map(len, lines)))))
    lh = int(size * 1.14)
    fontopt = f"fontfile='{font}':" if font else ""
    block_h = len(lines) * lh
    y0 = int(TH / 2 - block_h / 2)
    color = accent.lstrip("#")
    texts = []
    for i, line in enumerate(lines):  # last line in the accent colour, the rest white
        tf = work / f"line{i}.txt"
        tf.write_text(line)
        fc = f"0x{color}" if i == len(lines) - 1 and len(lines) > 1 else "white"
        texts.append(
            f"drawtext={fontopt}textfile='{tf.name}':expansion=none:fontsize={size}:"
            f"fontcolor={fc}:borderw={max(4, size // 16)}:bordercolor=black@0.9:"
            f"shadowx=6:shadowy=6:shadowcolor=black@0.6:x=96:y={y0 + i * lh}")
    vf = (
        # darken the left side so white text always reads, keep the right side vivid
        "format=rgba,"
        "geq=r='r(X,Y)*(0.35+0.65*min(1,X/(W*0.75)))':"
        "g='g(X,Y)*(0.35+0.65*min(1,X/(W*0.75)))':"
        "b='b(X,Y)*(0.35+0.65*min(1,X/(W*0.75)))':a=255,"
        "eq=saturation=1.25:contrast=1.08,"
        f"drawbox=x=56:y={y0 - 6}:w=14:h={block_h}:color=0x{color}@1:t=fill,"
        + ",".join(texts) + ",format=yuv420p")
    r = subprocess.run(FF + ["-i", str(bg), "-vf", vf, "-frames:v", "1", "-q:v", "2",
                             str(out)], capture_output=True, text=True, cwd=work)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip()[-400:])
    if out.stat().st_size > 2_000_000:  # YouTube's thumbnail limit
        subprocess.run(FF + ["-i", str(out), "-q:v", "5", str(out.with_suffix(".tmp.jpg"))],
                       check=True, capture_output=True)
        out.with_suffix(".tmp.jpg").replace(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    ap.add_argument("--text", help="headline (default: publish.thumbnail_text or title)")
    ap.add_argument("--beat", help="use this beat's media as background")
    ap.add_argument("--time", type=float, help="seconds into that beat's clip")
    ap.add_argument("--alternates", type=int, default=2, help="extra variants (default 2)")
    ap.add_argument("--accent", help="accent colour, e.g. #FACC15")
    ap.add_argument("--font", help="path to a bold .ttf/.otf font")
    args = ap.parse_args()
    require_ffmpeg()

    mpath = args.manifest.resolve()
    base = mpath.parent
    m = load_manifest(mpath)
    pub = m.get("publish") or {}
    text = args.text or pub.get("thumbnail_text") or m.get("title") or ""
    accent = args.accent or pub.get("accent") or "#FACC15"
    if not re.fullmatch(r"#?[0-9A-Fa-f]{6}", accent):
        die(f"accent must be a hex colour like #FACC15, got {accent!r}")
    font = args.font or pub.get("font") or next((f for f in BOLD_FONTS if Path(f).exists()), None)
    if font and "'" in font:
        die("font path must not contain an apostrophe")
    beat_id = args.beat or pub.get("thumbnail_beat")

    beats = [b for b in m["beats"] if chosen_asset(b)]
    if beat_id:
        beats = [b for b in beats if b["id"] == beat_id]
        if not beats:
            die(f"beat {beat_id} not found or has no media")

    with tempfile.TemporaryDirectory() as td:
        work = Path(td)

        def sample(b):
            a = chosen_asset(b)
            path = resolve(base, a.get("path"))
            if not path or not path.exists():
                return None
            t = args.time if (beat_id and args.time is not None) else frame_time(b, path)
            img = work / f"{b['id']}.jpg"
            if not grab(path, t, img):
                return None
            sc = score(img)
            if a.get("share_alike"):
                sc["score"] -= 25  # a BY-SA background puts the thumbnail under BY-SA too
            return {"beat": b["id"], "img": img, "time": t, "source": a.get("source"),
                    "title": a.get("title") or Path(a.get("path", "")).name,
                    "share_alike": bool(a.get("share_alike")), **sc}

        with ThreadPoolExecutor(max_workers=4) as ex:
            ranked = sorted(filter(None, ex.map(sample, beats)), key=lambda r: -r["score"])
        if not ranked:
            die("no beat has usable media for a thumbnail")

        picks, results = ranked[: 1 + (0 if beat_id else args.alternates)], []
        for i, r in enumerate(picks):
            out = base / ("thumbnail.jpg" if i == 0 else f"thumbnail_{i + 1}.jpg")
            compose(r["img"], text, out, accent, font, work)
            results.append({"file": out.name, "beat": r["beat"],
                            "time": None if r["time"] is None else round(r["time"], 2),
                            "score": r["score"], "background": r["title"],
                            "share_alike": r["share_alike"]})
            log(f"wrote {out}  (background {r['beat']}: {r['title']}, score {r['score']})")
    print(json.dumps({"headline": text, "thumbnails": results}, indent=2))


if __name__ == "__main__":
    main()
