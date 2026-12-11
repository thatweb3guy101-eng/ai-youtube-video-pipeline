#!/usr/bin/env python3
"""Render manifest.json into a 1920x1080 / 30 fps YouTube video.

Per beat it:
  * videos: scales/crops to fill 1920x1080, starts at `clip_start`, loops if short
  * images: scales/crops and applies a subtle Ken Burns zoom/pan (`motion`)
  * missing media: renders a plain text card with the beat's words
  * `title` (optional): overlays a chapter title for the first few seconds
Every beat gets an exact frame count derived from the timestamps, so cuts stay
locked to the voiceover. With render.transition = "crossfade" each cut becomes a
short dissolve centred on the beat boundary (total length is unchanged).

Rendered pieces are cached in .render_cache/ keyed by everything that affects
them, so after swapping one beat's media only that beat (and its two
transitions) is re-rendered, and an interrupted render resumes where it stopped.

Examples:
  python3 render_video.py --manifest my-video/manifest.json
  python3 render_video.py --manifest my-video/manifest.json --preview --until 60
  python3 render_video.py --manifest my-video/manifest.json --subtitles --prune
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import textwrap
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (FPS, HEIGHT, WIDTH, audio_duration, chosen_asset, die,  # noqa: E402
                    load_manifest, log, probe, require_ffmpeg, resolve)

RENDER_VERSION = 2  # bump to invalidate every cached piece
MOTIONS = ["in", "right", "out", "left"]  # cycle used by motion="auto"
BASE = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]


def run(cmd: list[str], cwd: Path | None = None) -> None:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({p.returncode}):\n  {' '.join(map(str, cmd))}\n"
                           + "\n".join(p.stderr.strip().splitlines()[-12:]))


def find_font() -> str | None:
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
              "/Library/Fonts/Arial Bold.ttf", "/Library/Fonts/Arial.ttf",
              "/System/Library/Fonts/Helvetica.ttc", "C:/Windows/Fonts/arialbd.ttf",
              "C:/Windows/Fonts/arial.ttf"):
        if Path(f).exists():
            return f
    return None


FONT = find_font()


def drawtext(textfile: str, size: int, extra: str = "") -> str:
    """textfile is a bare file name: ffmpeg runs inside the work dir, so no path quoting issues."""
    font = f"fontfile='{FONT.replace(chr(92), '/')}':" if FONT and "'" not in FONT else ""
    # expansion=none: '%' in narration must not be parsed as a drawtext expansion
    return (f"drawtext={font}textfile='{textfile}':expansion=none:fontcolor=white:"
            f"fontsize={size}:line_spacing={size // 4}{extra}")


def ken_burns(w: int, h: int, fps: int, span: int, motion: str, zoom: float) -> str:
    """Pre-scale 2x so zoompan's integer x/y steps are half-pixels at output size.

    `span` is the frame count the move is spread over (the beat's own length);
    crossfade overlap frames continue the same motion slightly past it.
    """
    W, H = w * 2, h * 2
    n = max(span - 1, 1)
    Z = max(zoom, 1.0)
    cx, cy = "(iw-iw/zoom)/2", "(ih-ih/zoom)/2"
    p = f"min(on/{n},1.05)"
    z, x, y = {
        "in":    (f"1+{Z - 1:.4f}*{p}", cx, cy),
        "out":   (f"max({Z:.4f}-{Z - 1:.4f}*{p},1)", cx, cy),
        "right": (f"{Z:.4f}", f"(iw-iw/zoom)*min({p},1)", cy),
        "left":  (f"{Z:.4f}", f"(iw-iw/zoom)*max(1-{p},0)", cy),
    }.get(motion, ("1", "0", "0"))
    return (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={W}:{H},zoompan=z='{z}':x='{x}':y='{y}':d=1:s={w}x{h}:fps={fps},setsar=1")


def enc(crf: int, preset: str, fps: int) -> list[str]:
    return ["-an", "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p", "-r", str(fps), "-video_track_timescale", str(fps * 1000)]


# ---------------------------------------------------------------- planning

def fingerprint(path: Path | None) -> list:
    if not path:
        return [None]
    st = path.stat()
    return [str(path.resolve()), st.st_size, int(st.st_mtime)]


def key_of(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:20]


def plan(m: dict, base: Path, cfg: dict) -> tuple[list[dict], list[dict]]:
    fps = cfg["fps"]
    beats = sorted(m["beats"], key=lambda b: b["start"])
    if not beats:
        die("manifest has no beats")
    total = m.get("duration") or beats[-1]["end"]
    if cfg["until"]:
        total = min(total, cfg["until"])
    total_frames = round(total * fps)

    # 1. exact frame span per beat on a shared fps grid
    spans, cursor = [], 0
    for i, b in enumerate(beats):
        start_f = 0 if i == 0 else max(round(b["start"] * fps), cursor)
        end_f = total_frames if i == len(beats) - 1 else round(beats[i + 1]["start"] * fps)
        end_f = min(end_f, total_frames)
        if end_f - start_f > 0:
            spans.append((b, i, start_f, end_f - start_f))
            cursor = end_f
        if end_f >= total_frames:
            break

    # 2. crossfade length per boundary (never more than a third of either neighbour)
    D = round(cfg["transition_duration"] * fps) if cfg["transition"] == "crossfade" else 0
    bounds = [min(D, spans[k][3] // 3, spans[k + 1][3] // 3) if D >= 2 else 0
              for k in range(len(spans) - 1)]
    bounds = [d if d >= 2 else 0 for d in bounds]

    segs = []
    for k, (b, i, start_f, n) in enumerate(spans):
        d_prev = bounds[k - 1] if k > 0 else 0
        d_next = bounds[k] if k < len(bounds) else 0
        a_prev = d_prev // 2          # frames of the previous dissolve before our start
        c_next = d_next - d_next // 2  # frames of the next dissolve after our end
        length = a_prev + n + c_next   # frames this beat must supply in total

        a = chosen_asset(b)
        path = resolve(base, a.get("path")) if a else None
        if path and not path.exists():
            log(f"{b['id']}: media file missing ({a.get('path')}), using a text card")
            path = None
        elif not a:
            log(f"{b['id']}: no media selected, using a text card")
        info = probe(path) if path else {"is_image": False, "duration": None}
        motion = b.get("motion") or "auto"
        if motion == "auto":
            motion = MOTIONS[i % len(MOTIONS)]
        title = (b.get("title") or "").strip()
        seg = {
            "id": b["id"], "n": n, "length": length, "offset": a_prev,
            "head": d_prev, "tail": d_next, "path": path,
            "is_image": info["is_image"], "clip_duration": info["duration"],
            "clip_start": float(b.get("clip_start") or 0), "motion": motion,
            "text": b.get("text", ""), "title": title,
        }
        seg["key"] = key_of([RENDER_VERSION, "seg", fingerprint(path), seg["n"], length,
                             a_prev, d_prev, d_next, seg["clip_start"],
                             motion if seg["is_image"] else None,
                             seg["text"] if not path else None, title,
                             cfg["title_duration"] if title else None,
                             cfg["w"], cfg["h"], fps, cfg["zoom"], cfg["crf"], cfg["preset"]])
        segs.append(seg)

    trans = []
    for k, d in enumerate(bounds):
        if d:
            trans.append({"after": k, "frames": d,
                          "key": key_of([RENDER_VERSION, "xf", segs[k]["key"],
                                         segs[k + 1]["key"], d])})
    return segs, trans


# ---------------------------------------------------------------- rendering

def piece(cache: Path, key: str, part: str) -> Path:
    return cache / f"{key}_{part}.mp4"


def render_seg(seg: dict, cfg: dict, cache: Path) -> bool:
    """Render one beat into head/body/tail pieces. Returns False if fully cached."""
    parts = ["body"] + (["head"] if seg["head"] else []) + (["tail"] if seg["tail"] else [])
    outs = {p: piece(cache, seg["key"], p) for p in parts}
    if all(o.exists() for o in outs.values()):
        return False
    w, h, fps = cfg["w"], cfg["h"], cfg["fps"]
    L = seg["length"]
    seconds = L / fps
    work = cache / f"{seg['key']}.work"
    work.mkdir(exist_ok=True)

    path = seg["path"]
    if path is None:
        card = work / "card.txt"
        card.write_text(textwrap.fill(seg["text"] or " ", 40)[:600])
        inputs = ["-f", "lavfi", "-i", f"color=c=0x111827:s={w}x{h}:r={fps}:d={seconds + 1}"]
        chain = drawtext(card.name, h // 20, ":x=(w-text_w)/2:y=(h-text_h)/2")
    elif seg["is_image"]:
        inputs = ["-loop", "1", "-framerate", str(fps), "-i", str(path)]
        chain = ken_burns(w, h, fps, seg["n"], seg["motion"], cfg["zoom"])
    else:
        clip_len = seg["clip_duration"] or 0
        start = seg["clip_start"]
        if clip_len and start >= clip_len - 0.5:
            start = 0.0
        loop = ["-stream_loop", "-1"] if clip_len and clip_len - start < seconds + 0.1 else []
        inputs = [*loop, "-ss", f"{start:.3f}", "-i", str(path)]
        chain = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
                 f"crop={w}:{h},setsar=1,fps={fps}")
    chain += ",setpts=PTS-STARTPTS"

    if seg["title"]:
        tf = work / "title.txt"
        tf.write_text(textwrap.fill(seg["title"], 34))
        t0 = seg["offset"] / fps + 0.3
        t1 = t0 + cfg["title_duration"]
        fade = 0.4
        alpha = (f"if(lt(t,{t0:.3f}),0,if(lt(t,{t0 + fade:.3f}),(t-{t0:.3f})/{fade},"
                 f"if(lt(t,{t1 - fade:.3f}),1,if(lt(t,{t1:.3f}),({t1:.3f}-t)/{fade},0))))")
        chain += "," + drawtext(tf.name, h // 14, f":x=(w-text_w)/2:y=h*0.42-text_h/2:"
                                f"box=1:boxcolor=black@0.55:boxborderw={h // 40}:"
                                f"alpha='{alpha}'")
    chain += ",format=yuv420p"

    # split one decode into head / body / tail so neighbours can be crossfaded
    hd, tl = seg["head"], seg["tail"]
    graph, maps = [f"[0:v]{chain},split={len(parts)}" + "".join(f"[s{p}]" for p in parts)], []
    ranges = {"head": (0, hd), "body": (hd, L - tl), "tail": (L - tl, L)}
    for p in parts:
        a, b = ranges[p]
        graph.append(f"[s{p}]trim=start_frame={a}:end_frame={b},setpts=PTS-STARTPTS[o{p}]")
        maps += ["-map", f"[o{p}]", *enc(cfg["crf"], cfg["preset"], fps),
                 "-frames:v", str(b - a), f"{p}.mp4"]
    run(BASE + inputs + ["-filter_complex", ";".join(graph)] + maps, cwd=work)
    for p in parts:
        (work / f"{p}.mp4").replace(outs[p])  # publish atomically: cache never holds partial files
    shutil.rmtree(work, ignore_errors=True)
    return True


def render_transition(t: dict, segs: list[dict], cfg: dict, cache: Path) -> bool:
    out = piece(cache, t["key"], "xf")
    if out.exists():
        return False
    a, b = segs[t["after"]], segs[t["after"] + 1]
    tmp = out.with_suffix(".part.mp4")
    dur = (t["frames"] - 1) / cfg["fps"]
    run(BASE + ["-i", str(piece(cache, a["key"], "tail")),
                "-i", str(piece(cache, b["key"], "head")),
                "-filter_complex",
                f"[0:v][1:v]xfade=transition=fade:duration={dur:.4f}:offset=0,format=yuv420p[v]",
                "-map", "[v]", *enc(cfg["crf"], cfg["preset"], cfg["fps"]),
                "-frames:v", str(t["frames"]), str(tmp)])
    tmp.replace(out)
    return True


def parallel(fn, items, jobs, label, total_s=None):
    done = rendered = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=jobs) as ex:
        futs = {ex.submit(fn, it): it for it in items}
        for f in as_completed(futs):
            it = futs[f]
            try:
                if f.result():
                    rendered += 1
            except Exception as e:  # noqa: BLE001
                ex.shutdown(cancel_futures=True)
                die(f"{label} {it.get('id', it.get('after'))} failed: {e}")
            done += 1
            if done % 10 == 0 or done == len(items):
                el = time.time() - t0
                eta = el / done * (len(items) - done)
                log(f"  {label}s {done}/{len(items)} ({rendered} rendered, "
                    f"{done - rendered} cached) {el:.0f}s elapsed, ~{eta:.0f}s left")
    return rendered


def publish_kit(mpath: Path) -> dict | None:
    """Thumbnail + SEO research + hashtags/upload sheet. Failures only warn: the video is already done."""
    here = Path(__file__).resolve().parent
    made = {}
    for script, key in (("thumbnail.py", "thumbnail"), ("seo.py", "seo"),
                        ("suggest_tags.py", "upload_kit")):
        log(f"publish kit: {script} ...")
        p = subprocess.run([sys.executable, str(here / script), "--manifest", str(mpath)],
                           capture_output=True, text=True)
        if p.returncode != 0:
            log(f"  warning: {script} failed: {p.stderr.strip().splitlines()[-1:]}")
            continue
        made[key] = {"thumbnail": "thumbnail.jpg", "seo": "seo.json",
                     "upload_kit": "youtube_upload.md"}[key]
    return made or None


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    ap.add_argument("--output", type=Path, help="default: manifest 'output' (output.mp4)")
    sub = ap.add_mutually_exclusive_group()
    sub.add_argument("--subtitles", dest="subs", action="store_true", default=None,
                     help="burn captions.srt into the video")
    sub.add_argument("--no-subtitles", dest="subs", action="store_false")
    ap.add_argument("--transition", choices=["cut", "crossfade"],
                    help="override render.transition")
    ap.add_argument("--preview", action="store_true",
                    help="fast 960x540 draft (writes output_preview.mp4)")
    ap.add_argument("--until", type=float, help="only render the first N seconds")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2),
                    help="pieces rendered in parallel")
    ap.add_argument("--no-cache", action="store_true", help="ignore and rebuild cached pieces")
    ap.add_argument("--prune", action="store_true",
                    help="afterwards, delete cached pieces this render didn't use")
    ap.add_argument("--no-publish-kit", action="store_true",
                    help="skip the automatic thumbnail + hashtags/upload kit after a full render")
    return ap.parse_args()


def main():
    args = parse_args()
    require_ffmpeg()
    t_start = time.time()
    mpath = args.manifest.resolve()
    base = mpath.parent
    m = load_manifest(mpath)
    r = m.get("render", {})
    vid = m.get("video", {})
    cfg = {
        "w": int(vid.get("width", WIDTH)), "h": int(vid.get("height", HEIGHT)),
        "fps": int(vid.get("fps", FPS)), "crf": int(r.get("crf", 20)),
        "preset": r.get("preset", "medium"), "zoom": float(r.get("ken_burns_zoom", 1.08)),
        "transition": args.transition or r.get("transition", "cut"),
        "transition_duration": float(r.get("transition_duration", 0.4)),
        "title_duration": float(r.get("title_duration", 3.0)), "until": args.until,
    }
    if args.preview:
        cfg.update(w=cfg["w"] // 2, h=cfg["h"] // 2, crf=28, preset="veryfast")

    audio = resolve(base, m.get("audio"))
    if not audio or not audio.exists():
        die(f"voiceover not found: {m.get('audio')}")
    if not m.get("duration"):
        m["duration"] = audio_duration(audio)

    out = args.output or resolve(base, m.get("output", "output.mp4"))
    if args.preview and not args.output:
        out = out.with_name(out.stem + "_preview" + out.suffix)
    out = out.resolve()
    burn = r.get("burn_subtitles", False) if args.subs is None else args.subs
    captions = resolve(base, m.get("captions", "captions.srt"))
    if burn and not (captions and captions.exists()):
        die(f"subtitles requested but {captions} is missing")

    cache = base / ".render_cache"
    if args.no_cache:
        shutil.rmtree(cache, ignore_errors=True)
    cache.mkdir(parents=True, exist_ok=True)
    for stale in cache.glob("*.work"):
        shutil.rmtree(stale, ignore_errors=True)  # leftovers of an interrupted run
    for stale in cache.glob("*.part.mp4"):
        stale.unlink()

    segs, trans = plan(m, base, cfg)
    total_frames = sum(s["n"] for s in segs)
    log(f"{len(segs)} beats, {len(trans)} crossfades, {total_frames / cfg['fps']:.1f}s at "
        f"{cfg['w']}x{cfg['h']} {cfg['fps']}fps ({args.jobs} parallel)")
    n_seg = parallel(lambda s: render_seg(s, cfg, cache), segs, args.jobs, "beat")
    n_xf = parallel(lambda t: render_transition(t, segs, cfg, cache), trans, args.jobs,
                    "crossfade") if trans else 0
    t_pieces = time.time() - t_start

    # assemble: body0, xf0, body1, xf1, ...
    after = {t["after"]: t for t in trans}
    order = []
    for k, s in enumerate(segs):
        order.append(piece(cache, s["key"], "body"))
        if k in after:
            order.append(piece(cache, after[k]["key"], "xf"))
    work = cache / "_final"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    (work / "concat.txt").write_text("".join(f"file '{p}'\n" for p in order))
    run(BASE + ["-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy",
                "video.mp4"], cwd=work)

    seconds = total_frames / cfg["fps"]
    cmd = BASE + ["-i", "video.mp4", "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0",
                  "-t", f"{seconds:.3f}"]
    if r.get("normalize_audio", True):
        cmd += ["-af", "loudnorm=I=-14:TP=-1.5:LRA=11"]  # YouTube's playback target
    if burn:
        shutil.copy(captions, work / "captions.srt")  # avoids filter-path escaping issues
        style = r.get("subtitle_style", "").replace("'", "")
        sub = "subtitles=captions.srt" + (f":force_style='{style}'" if style else "")
        cmd += ["-vf", sub, "-c:v", "libx264", "-preset", cfg["preset"],
                "-crf", str(cfg["crf"]), "-pix_fmt", "yuv420p"]
    else:
        cmd += ["-c:v", "copy"]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = work / ("final" + out.suffix)
    cmd += ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart",
            tmp_out.name]
    log("muxing audio" + (" and burning subtitles" if burn else "") + " ...")
    run(cmd, cwd=work)
    shutil.move(str(tmp_out), out)
    shutil.rmtree(work, ignore_errors=True)

    if args.prune:
        keep = {p.name for p in order}
        keep |= {piece(cache, s["key"], p).name for s in segs for p in ("head", "tail")}
        removed = 0
        for f in cache.glob("*.mp4"):
            if f.name not in keep:
                f.unlink()
                removed += 1
        log(f"pruned {removed} unused cached pieces")
    size = sum(f.stat().st_size for f in cache.glob("*.mp4")) / 1e6

    kit = None
    if not (args.preview or args.until or args.no_publish_kit):
        kit = publish_kit(mpath)
    info = probe(out)
    log(f"done in {time.time() - t_start:.0f}s (pieces {t_pieces:.0f}s: {n_seg} beats and "
        f"{n_xf} crossfades rendered, the rest cached; cache {size:.0f} MB) → {out}")
    print(json.dumps({"output": str(out), "width": info["width"], "height": info["height"],
                      "duration": round(info["duration"] or 0, 2), "beats": len(segs),
                      "crossfades": len(trans), "beats_rendered": n_seg,
                      "crossfades_rendered": n_xf, "subtitles": bool(burn),
                      "publish_kit": kit, "seconds": round(time.time() - t_start)}))


if __name__ == "__main__":
    main()
