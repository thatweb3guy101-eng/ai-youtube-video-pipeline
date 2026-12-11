#!/usr/bin/env python3
"""Turn a written script into a voiceover audio file.

Engines, best first when chosen automatically (--engine auto):
  elevenlabs  natural voice; needs ELEVENLABS_API_KEY
  openai      natural voice; needs OPENAI_API_KEY
  piper       free, runs locally, clear but slightly synthetic (pip install piper-tts)
  gtts        free Google Translate voice, draft quality only (pip install gTTS)

API keys are read from the environment by name and never printed or written to files.

Writes <project>/voiceover.wav (or .mp3) plus <project>/script.txt (the cleaned script
that transcribe.py --script aligns captions to).

  python3 voiceover.py my-video/script.md --project my-video
  python3 voiceover.py script.txt --project my-video --engine piper --voice en_US-ryan-high
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import die, log, read_script, require_ffmpeg  # noqa: E402

PIPER_DEFAULT = "en_US-ryan-high"
PIPER_DIR = Path(os.environ.get("PIPER_VOICES_DIR", Path.home() / ".cache" / "piper"))
ELEVEN_DEFAULT_VOICE = "JBFqnCBsd6RMkjVDRZzb"     # "George", a stock ElevenLabs narrator
OPENAI_DEFAULT_VOICE = "onyx"


def clean_script(text: str) -> str:
    """Keep only what should be spoken: no headings, stage directions or markdown."""
    keep = []
    for line in text.splitlines():
        t = line.strip()
        if t.startswith(("#", ">", "---", "```")):
            keep.append("")
            continue
        keep.append(t)
    text = "\n".join(keep)
    text = re.sub(r"\[[^\]]*\]", " ", text)                       # [B-ROLL: ...]
    text = re.sub(r"\([^)]*(?:music|sfx|pause|beat|b-roll|cut to)[^)]*\)", " ", text, flags=re.I)
    text = re.sub(r"[*_`]+", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    paras = [re.sub(r"\s*\n\s*", " ", p).strip() for p in re.split(r"\n\s*\n", text)]
    return "\n\n".join(p for p in paras if p)


def chunks(text: str, limit: int) -> list[str]:
    """Split on paragraph, then sentence boundaries, into pieces of <= limit chars."""
    out: list[str] = []
    for para in text.split("\n\n"):
        cur = ""
        for sent in re.split(r"(?<=[.!?])\s+", para):
            if len(cur) + len(sent) + 1 > limit and cur:
                out.append(cur)
                cur = ""
            while len(sent) > limit:          # pathological run-on sentence
                cut = sent.rfind(" ", 0, limit)
                cut = cut if cut > 0 else limit
                out.append(sent[:cut])
                sent = sent[cut:].strip()
            cur = f"{cur} {sent}".strip()
        if cur:
            out.append(cur)
    return out


def concat_audio(parts: list[Path], out: Path, gap: float) -> None:
    """Join parts with `gap` seconds of silence, as 48 kHz mono WAV."""
    with tempfile.TemporaryDirectory() as td:
        sil = Path(td) / "sil.wav"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
                        "-i", "anullsrc=r=48000:cl=mono", "-t", str(gap), sil], check=True)
        lst = Path(td) / "list.txt"
        lines = []
        for i, p in enumerate(parts):
            norm = Path(td) / f"p{i:04d}.wav"
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", p,
                            "-ar", "48000", "-ac", "1", norm], check=True)
            lines.append(f"file '{norm}'")
            if i < len(parts) - 1:
                lines.append(f"file '{sil}'")
        lst.write_text("\n".join(lines))
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                        "-safe", "0", "-i", lst, "-c:a", "pcm_s16le", out], check=True)


# ---------------------------------------------------------------- engines

def tts_piper(pieces: list[str], tmp: Path, voice: str | None, speed: float) -> list[Path]:
    try:
        import importlib
        importlib.import_module("piper")
    except ImportError:
        die("Piper is not installed: pip install piper-tts")
    voice = voice or PIPER_DEFAULT
    model = PIPER_DIR / f"{voice}.onnx"
    if not model.exists():
        log(f"downloading Piper voice {voice} to {PIPER_DIR} ...")
        PIPER_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.run([sys.executable, "-m", "piper.download_voices", voice,
                        "--data-dir", str(PIPER_DIR)], check=True)
    out = []
    for i, text in enumerate(pieces):
        f = tmp / f"t{i:04d}.wav"
        subprocess.run([sys.executable, "-m", "piper", "-m", str(model), "-f", str(f),
                        "--length-scale", f"{1 / speed:.3f}", "--sentence-silence", "0.25"],
                       input=text.encode(), check=True, capture_output=True)
        out.append(f)
        log(f"  piece {i + 1}/{len(pieces)}")
    return out


def _post(url: str, headers: dict, payload: dict, dest: Path) -> None:
    import requests
    for attempt in range(4):
        r = requests.post(url, headers=headers, json=payload, timeout=180)
        if r.status_code == 200:
            dest.write_bytes(r.content)
            return
        if r.status_code in (429, 500, 502, 503) and attempt < 3:
            import time
            time.sleep(2 ** attempt * 3)
            continue
        # never echo request headers (they hold the key)
        die(f"TTS request failed: HTTP {r.status_code}: {r.text[:300]}")


def tts_elevenlabs(pieces, tmp, voice, speed):
    key = os.environ["ELEVENLABS_API_KEY"]
    voice = voice or ELEVEN_DEFAULT_VOICE
    out = []
    for i, text in enumerate(pieces):
        f = tmp / f"t{i:04d}.mp3"
        prev = pieces[i - 1][-300:] if i else None
        nxt = pieces[i + 1][:300] if i + 1 < len(pieces) else None
        payload = {"text": text, "model_id": "eleven_multilingual_v2",
                   "voice_settings": {"stability": 0.5, "similarity_boost": 0.75,
                                      "speed": max(0.7, min(1.2, speed))}}
        if prev:
            payload["previous_text"] = prev
        if nxt:
            payload["next_text"] = nxt
        _post(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_192",
              {"xi-api-key": key, "Content-Type": "application/json"}, payload, f)
        out.append(f)
        log(f"  piece {i + 1}/{len(pieces)}")
    return out


def tts_openai(pieces, tmp, voice, speed):
    key = os.environ["OPENAI_API_KEY"]
    out = []
    for i, text in enumerate(pieces):
        f = tmp / f"t{i:04d}.mp3"
        _post("https://api.openai.com/v1/audio/speech",
              {"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
              {"model": "gpt-4o-mini-tts", "voice": voice or OPENAI_DEFAULT_VOICE,
               "input": text, "speed": speed, "response_format": "mp3",
               "instructions": "Narrate like a calm, confident documentary voiceover."}, f)
        out.append(f)
        log(f"  piece {i + 1}/{len(pieces)}")
    return out


def tts_gtts(pieces, tmp, voice, speed):
    try:
        from gtts import gTTS
    except ImportError:
        die("gTTS is not installed: pip install gTTS")
    out = []
    for i, text in enumerate(pieces):
        f = tmp / f"t{i:04d}.mp3"
        gTTS(text, lang=(voice or "en")).save(str(f))
        out.append(f)
    return out


ENGINES = {"elevenlabs": (tts_elevenlabs, 2500, "ELEVENLABS_API_KEY"),
           "openai": (tts_openai, 3500, "OPENAI_API_KEY"),
           "piper": (tts_piper, 1200, None),
           "gtts": (tts_gtts, 900, None)}


def pick_engine(name: str) -> str:
    if name != "auto":
        env = ENGINES[name][2]
        if env and not os.environ.get(env):
            die(f"{name} needs {env}; add it to your environment settings "
                f"(it is read by name and never printed)")
        return name
    for n in ("elevenlabs", "openai"):
        if os.environ.get(ENGINES[n][2]):
            return n
    try:
        import importlib
        importlib.import_module("piper")
        return "piper"
    except ImportError:
        pass
    try:
        import importlib
        importlib.import_module("gtts")
        return "gtts"
    except ImportError:
        die("no TTS engine available: pip install piper-tts, or set ELEVENLABS_API_KEY "
            "or OPENAI_API_KEY")


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script", type=Path, help="script text (.txt or .md)")
    ap.add_argument("--project", type=Path, help="project dir (default: script's folder)")
    ap.add_argument("--engine", default="auto", choices=["auto", *ENGINES])
    ap.add_argument("--voice", help="voice: Piper voice name, ElevenLabs voice id, "
                                    "OpenAI voice name, or gTTS language")
    ap.add_argument("--speed", type=float, default=1.0, help="speaking rate (1.0 = normal)")
    ap.add_argument("--gap", type=float, default=0.45, help="silence between paragraphs (s)")
    args = ap.parse_args()
    require_ffmpeg()

    src = args.script.expanduser().resolve()
    if not src.exists():
        die(f"script not found: {src}")
    project = (args.project or src.parent).expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True)
    text = clean_script(read_script(src))
    if not text:
        die("the script has no spoken text")
    clean = project / "script.txt"
    if clean.resolve() != src:
        clean.write_text(text + "\n", encoding="utf-8")

    engine = pick_engine(args.engine)
    fn, limit, _ = ENGINES[engine]
    pieces = chunks(text, limit)
    words = len(text.split())
    log(f"voiceover: {engine}, {words} words (~{words / 150:.1f} min), {len(pieces)} pieces")
    if engine == "gtts":
        log("note: gTTS is draft quality; use Piper, ElevenLabs or OpenAI for a published video")

    out = project / "voiceover.wav"
    with tempfile.TemporaryDirectory() as td:
        parts = fn(pieces, Path(td), args.voice, args.speed)
        concat_audio(parts, out, args.gap)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                "-of", "csv=p=0", out], capture_output=True, text=True,
                               check=True).stdout.strip())
    log(f"wrote {out} ({dur:.1f}s)")
    print(json.dumps({"audio": str(out), "script": str(clean), "engine": engine,
                      "words": words, "duration": round(dur, 2)}))


if __name__ == "__main__":
    if not shutil.which("ffmpeg"):
        die("ffmpeg not found")
    main()
