"""Shared helpers for the yt-video-pipeline scripts: manifest I/O, ffprobe, logging."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

MANIFEST_VERSION = 1
WIDTH, HEIGHT, FPS = 1920, 1080, 30

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def die(msg: str, code: int = 1) -> None:
    log(f"error: {msg}")
    sys.exit(code)


def require_ffmpeg() -> None:
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            die(f"{tool} not found on PATH. Install FFmpeg (see README.md).")


# ---------------------------------------------------------------- manifest

def default_manifest(audio: Path, base: Path) -> dict:
    return {
        "version": MANIFEST_VERSION,
        "title": audio.stem,
        "audio": rel(audio, base),
        "duration": None,
        "transcript": "transcript.json",
        "captions": "captions.srt",
        "assets_dir": "assets",
        "output": "output.mp4",
        "video": {"width": WIDTH, "height": HEIGHT, "fps": FPS},
        "render": {
            "burn_subtitles": False,
            # libass force_style; sizes are relative to a 288px-tall canvas
            "subtitle_style": "FontName=DejaVu Sans,FontSize=16,Bold=1,"
                              "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
                              "BackColour=&H80000000,BorderStyle=1,Outline=1.6,"
                              "Shadow=0.8,MarginV=22,Alignment=2",
            "ken_burns_zoom": 1.08,
            "transition": "crossfade",        # "cut" or "crossfade"
            "transition_duration": 0.4,       # seconds, centred on each cut
            "title_duration": 3.0,            # seconds a beat's "title" stays up
            "normalize_audio": True,
            "crf": 20,
            "preset": "medium",
        },
        # wikimedia: true = always search, "fallback" = only when Pixabay comes up short
        "sources": {"pixabay": True, "wikimedia": "fallback"},
        # filled by the publish-kit skill; thumbnail.py / suggest_tags.py read it
        "publish": {
            "thumbnail_text": None, "thumbnail_beat": None, "accent": "#FACC15",
            "hashtags": [], "title_ideas": [], "description": "",
        },
        "beats": [],
    }


def load_manifest(path: Path) -> dict:
    if not path.exists():
        die(f"{path} not found. Run transcribe.py first to create it.")
    try:
        m = json.loads(path.read_text())
    except json.JSONDecodeError as e:
        die(f"{path} is not valid JSON (line {e.lineno}, col {e.colno}): {e.msg}")
    if m.get("version") != MANIFEST_VERSION:
        die(f"{path}: unsupported manifest version {m.get('version')!r}")
    return m


def save_manifest(path: Path, manifest: dict) -> None:
    """Atomic write so an interrupted run never leaves a half-written manifest."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".manifest.", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def rel(p: Path, base: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(base.resolve()))
    except ValueError:
        return str(Path(p).resolve())


def resolve(base: Path, p: str | None) -> Path | None:
    if not p:
        return None
    q = Path(p).expanduser()
    return q if q.is_absolute() else (base / q)


def chosen_asset(beat: dict) -> dict | None:
    """The asset a beat will use: an override wins, else the selected candidate."""
    if beat.get("override"):
        ov = beat["override"]
        return ov if isinstance(ov, dict) else {"path": ov, "source": "local"}
    sel = beat.get("selected")
    cands = beat.get("candidates") or []
    if isinstance(sel, int) and 0 <= sel < len(cands):
        return cands[sel]
    return None


# ---------------------------------------------------------------- ffprobe

def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=codec_type,codec_name,width,height,nb_frames",
         "-of", "json", str(path)],
        capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed on {path}: {out.stderr.strip()}")
    data = json.loads(out.stdout or "{}")
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    dur = data.get("format", {}).get("duration")
    is_image = (Path(path).suffix.lower() in IMAGE_EXTS
                or v.get("codec_name") in {"mjpeg", "png", "webp", "bmp", "tiff"}
                and (dur is None or float(dur or 0) < 0.1))
    return {
        "width": v.get("width"), "height": v.get("height"),
        "duration": float(dur) if dur not in (None, "N/A") else None,
        "has_video": bool(v), "is_image": bool(is_image),
    }


def audio_duration(path: Path) -> float:
    d = probe(path).get("duration")
    if not d:
        die(f"could not read duration of {path}")
    return d


def read_script(path: Path) -> str:
    """Text of a script file: .txt/.md as-is, .docx paragraphs via its XML."""
    path = Path(path)
    if path.suffix.lower() == ".docx":
        import zipfile
        from xml.etree import ElementTree as ET
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("word/document.xml"))
        paras = ["".join(t.text or "" for t in p.iter(f"{{{ns['w']}}}t"))
                 for p in root.iter(f"{{{ns['w']}}}p")]
        return "\n\n".join(p for p in paras if p.strip())
    return path.read_text(encoding="utf-8", errors="replace")
