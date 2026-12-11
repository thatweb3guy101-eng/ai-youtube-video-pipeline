#!/usr/bin/env python3
"""Check that everything the pipeline needs is installed. Exits 1 if not."""
import importlib
import os
import shutil
import subprocess
import sys

ok = True


def report(name, good, detail="", required=True):
    global ok
    mark = "ok  " if good else ("FAIL" if required else "warn")
    print(f"[{mark}] {name}" + (f": {detail}" if detail else ""))
    if required and not good:
        ok = False


report("python >= 3.9", sys.version_info >= (3, 9), sys.version.split()[0])
for tool in ("ffmpeg", "ffprobe"):
    path = shutil.which(tool)
    report(tool, bool(path), path or "not on PATH (see README: Setup)")
if shutil.which("ffmpeg"):
    filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"],
                             capture_output=True, text=True).stdout
    for f, why in (("zoompan", "Ken Burns"), ("subtitles", "burned-in captions, needs libass"),
                   ("drawtext", "text cards, needs libfreetype"), ("loudnorm", "audio levels")):
        report(f"ffmpeg filter '{f}'", f" {f} " in filters, why, required=f == "zoompan")
for mod, pkg in (("faster_whisper", "faster-whisper"), ("requests", "requests"),
                 ("numpy", "numpy")):
    try:
        m = importlib.import_module(mod)
        report(pkg, True, getattr(m, "__version__", ""))
    except ImportError:
        report(pkg, False, "pip install -r requirements.txt")
for kind in ("IMAGE", "VIDEO"):
    var = f"PIXABAY_{kind}_API_KEY"
    have = bool(os.environ.get(var) or os.environ.get("PIXABAY_API_KEY"))
    via = var if os.environ.get(var) else "PIXABAY_API_KEY"
    report(f"Pixabay {kind.lower()} key", have,
           f"set (via {via})" if have else f"not set ({var} or PIXABAY_API_KEY): "
           f"Pixabay {kind.lower()}s will be skipped", required=False)
report("COMMONS_CONTACT", bool(os.environ.get("COMMONS_CONTACT")),
       "set" if os.environ.get("COMMONS_CONTACT")
       else "not set: Wikimedia may throttle or block anonymous clients", required=False)
import importlib.util  # noqa: E402
tts = [n for n, v in (("ElevenLabs", "ELEVENLABS_API_KEY"), ("OpenAI", "OPENAI_API_KEY"))
       if os.environ.get(v)]
if importlib.util.find_spec("piper"):
    tts.append("Piper (local)")
report("Voiceover engine (script-only videos)", bool(tts),
       ", ".join(tts) if tts else "none: pip install piper-tts, or set ELEVENLABS_API_KEY "
       "or OPENAI_API_KEY", required=False)
sys.exit(0 if ok else 1)
