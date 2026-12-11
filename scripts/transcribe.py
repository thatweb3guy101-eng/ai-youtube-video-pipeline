#!/usr/bin/env python3
"""Transcribe a voiceover with faster-whisper into word-level timestamps.

Writes, into the project directory (default: the audio file's folder):
  transcript.json  segments + every word with start/end/probability
  captions.srt     short, readable captions built from word timings
  manifest.json    draft visual beats (only if it doesn't exist yet,
                   or with --force-manifest)

Example:
  python3 transcribe.py voiceover.mp3 --project ./my-video --model small
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (audio_duration, default_manifest, die, load_manifest, log,  # noqa: E402
                    read_script, require_ffmpeg, save_manifest)

SENTENCE_END = re.compile(r"[.!?…][\"')\]]*$")
CLAUSE_END = re.compile(r"[,;:—–-][\"')\]]*$")

STOPWORDS = set("""
a about above after again against all also am an and any are aren't as at be because been
before being below between both but by can can't could couldn't did didn't do does doesn't
doing don't down during each even ever every few for from further get gets getting go goes
going gonna got had hadn't has hasn't have haven't having he he'd he'll he's her here here's
hers herself him himself his how how's i i'd i'll i'm i've if in into is isn't it it's its
itself just let's like literally made make makes many may me might more most much must
mustn't my myself need never no nor not now of off on once one only or other ought our ours
ourselves out over own really right said same say says see shan't she she'd she'll she's
should shouldn't so some something such than that that's the their theirs them themselves
then there there's these they they'd they'll they're they've thing things think this those
though through to too under until up upon us very want was wasn't way we we'd we'll we're
we've well were weren't what what's when when's where where's which while who who's whom
why why's will with won't would wouldn't yeah yes yet you you'd you'll you're you've your
yours yourself yourselves actually basically going okay ok know kind sort lot lots let
""".split())


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("audio", type=Path, help="voiceover audio (mp3/wav/m4a/...)")
    ap.add_argument("--project", type=Path, help="project dir (default: audio's folder)")
    ap.add_argument("--model", default="small",
                    help="faster-whisper model: tiny, base, small, medium, large-v3, "
                         "distil-large-v3 ... (default: small)")
    ap.add_argument("--language", default=None, help="language code, e.g. en (default: detect)")
    ap.add_argument("--device", default="auto", help="auto, cpu or cuda")
    ap.add_argument("--compute-type", default=None,
                    help="e.g. int8, float16 (default: int8 on CPU, float16 on CUDA)")
    ap.add_argument("--beam-size", type=int, default=5)
    ap.add_argument("--no-vad", action="store_true", help="disable voice-activity filtering")
    ap.add_argument("--beat-min", type=float, default=3.0, help="min seconds per visual beat")
    ap.add_argument("--beat-max", type=float, default=8.0, help="max seconds per visual beat")
    ap.add_argument("--caption-chars", type=int, default=42, help="max characters per caption")
    ap.add_argument("--caption-words", type=int, default=8, help="max words per caption")
    ap.add_argument("--caption-gap", type=float, default=0.6,
                    help="start a new caption after a pause this long (s)")
    ap.add_argument("--script", type=Path,
                    help="the script text (.txt/.md). Its exact wording replaces Whisper's "
                         "words, keeping Whisper's timings")
    ap.add_argument("--force-manifest", action="store_true",
                    help="rebuild manifest beats even if manifest.json exists (loses edits!)")
    return ap.parse_args()


def load_audio(audio: Path, sr: int = 16000):
    """Decode with the ffmpeg CLI to 16 kHz mono float32.

    faster-whisper's own decoder relies on PyAV, whose API changes between
    releases; ffmpeg is already a requirement and reads every common format.
    """
    import numpy as np
    p = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(audio),
         "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
        capture_output=True)
    if p.returncode != 0:
        die(f"ffmpeg could not decode {audio}: {p.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(p.stdout, dtype=np.float32).copy()


def transcribe(args, audio: Path) -> dict:
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        die("faster-whisper is not installed: pip install -r requirements.txt")

    device = args.device
    if device == "auto":
        try:
            import ctranslate2
            device = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:  # noqa: BLE001
            device = "cpu"
    compute = args.compute_type or ("float16" if device == "cuda" else "int8")
    log(f"loading faster-whisper '{args.model}' on {device} ({compute}) ...")
    model = WhisperModel(args.model, device=device, compute_type=compute)

    segments, info = model.transcribe(
        load_audio(audio), language=args.language, beam_size=args.beam_size,
        word_timestamps=True, vad_filter=not args.no_vad,
        condition_on_previous_text=False)
    log(f"language: {info.language} (p={info.language_probability:.2f}), "
        f"audio {info.duration:.1f}s")

    out_segments = []
    for seg in segments:
        words = [{"start": round(w.start, 3), "end": round(w.end, 3),
                  "word": w.word.strip(), "probability": round(w.probability, 3)}
                 for w in (seg.words or []) if w.word.strip()]
        out_segments.append({"id": seg.id, "start": round(seg.start, 3),
                             "end": round(seg.end, 3), "text": seg.text.strip(),
                             "words": words})
        log(f"  [{seg.start:7.2f} → {seg.end:7.2f}] {seg.text.strip()}")
    return {"audio": audio.name, "model": args.model, "language": info.language,
            "duration": round(info.duration, 3), "segments": out_segments}


# ---------------------------------------------------------------- script alignment

def script_tokens(text: str) -> list[str]:
    """Spoken words of a script: markdown, stage directions and headings removed."""
    lines = []
    for line in text.splitlines():
        t = line.strip()
        if not t or t.startswith(("#", ">", "---", "```")):
            continue
        lines.append(t)
    text = " ".join(lines)
    text = re.sub(r"\[[^\]]*\]|\([^)]*(?:music|sfx|pause|beat|b-roll|cut to)[^)]*\)", " ",
                  text, flags=re.I)       # [B-ROLL: ...] (pause) etc.
    text = re.sub(r"[*_`]+", "", text)    # markdown emphasis
    return text.split()


def _norm(w: str) -> str:
    return re.sub(r"[^a-z0-9]", "", w.lower())


def align_script(words: list[dict], script: list[str]) -> tuple[list[dict], float]:
    """Give each script word a time from the matching Whisper word.

    Sequence-aligns normalised tokens (difflib); unmatched script words take times
    interpolated inside their gap. Returns (aligned words, match ratio)."""
    from difflib import SequenceMatcher
    a = [_norm(w["word"]) for w in words]
    b = [_norm(w) for w in script]
    sm = SequenceMatcher(None, a, b, autojunk=False)
    out: list[dict | None] = [None] * len(script)
    matched = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                w = words[i1 + k]
                out[j1 + k] = {**w, "word": script[j1 + k]}
                matched += 1
        elif tag == "replace" and j2 > j1:
            # spread the script words over the time Whisper's words used
            t0, t1 = words[i1]["start"], words[i2 - 1]["end"]
            step = (t1 - t0) / (j2 - j1)
            for k in range(j2 - j1):
                out[j1 + k] = {"start": round(t0 + k * step, 3),
                               "end": round(t0 + (k + 1) * step, 3),
                               "word": script[j1 + k], "probability": 0.0}
    # words only in the script (inserted): squeeze between neighbours
    for j, w in enumerate(out):
        if w is not None:
            continue
        prev = next((out[k] for k in range(j - 1, -1, -1) if out[k]), None)
        nxt = next((out[k] for k in range(j + 1, len(out)) if out[k]), None)
        t = prev["end"] if prev else (nxt["start"] if nxt else 0.0)
        out[j] = {"start": t, "end": t, "word": script[j], "probability": 0.0}
    ratio = matched / max(1, len(script))
    return out, ratio


def all_words(transcript: dict) -> list[dict]:
    return [w for s in transcript["segments"] for w in s["words"]]


# ---------------------------------------------------------------- captions

def srt_time(t: float) -> str:
    ms = max(0, int(round(t * 1000)))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_captions(words: list[dict], max_chars: int, max_words: int, gap: float) -> list[dict]:
    caps, cur = [], []

    def flush():
        if cur:
            caps.append({"start": cur[0]["start"], "end": cur[-1]["end"],
                         "text": " ".join(w["word"] for w in cur)})
            cur.clear()

    for w in words:
        if cur:
            text_len = len(" ".join(x["word"] for x in cur)) + 1 + len(w["word"])
            paused = w["start"] - cur[-1]["end"] > gap
            if text_len > max_chars or len(cur) >= max_words or paused:
                flush()
        cur.append(w)
        if SENTENCE_END.search(w["word"]):
            flush()
    flush()
    # keep captions on screen a little longer, without overlapping the next one
    for i, c in enumerate(caps):
        nxt = caps[i + 1]["start"] if i + 1 < len(caps) else c["end"] + 0.5
        c["end"] = round(min(max(c["end"] + 0.25, c["start"] + 0.8), nxt - 0.02), 3)
    return caps


def write_srt(caps: list[dict], path: Path) -> None:
    lines = []
    for i, c in enumerate(caps, 1):
        lines += [str(i), f"{srt_time(c['start'])} --> {srt_time(c['end'])}", c["text"], ""]
    path.write_text("\n".join(lines))


# ---------------------------------------------------------------- beats

def keywords(text: str, n: int = 3) -> str:
    toks = [t for t in re.findall(r"[a-zA-Z][a-zA-Z'-]+", text.lower())
            if t not in STOPWORDS and len(t) > 3]
    ranked = [w for w, _ in Counter(toks).most_common()]
    # keep first-appearance order among the top words for a readable query
    top = set(ranked[:n])
    seen, out = set(), []
    for t in toks:
        if t in top and t not in seen:
            seen.add(t)
            out.append(t)
    return " ".join(out)


def build_beats(words: list[dict], duration: float, bmin: float, bmax: float) -> list[dict]:
    groups, cur, start = [], [], 0.0
    for w in words:
        cur.append(w)
        length = w["end"] - start
        if (length >= bmin and SENTENCE_END.search(w["word"])) or \
           (length >= bmax * 0.75 and CLAUSE_END.search(w["word"])) or length >= bmax:
            groups.append((start, cur))
            cur = []
            start = w["end"]
    if cur:
        if groups and cur[-1]["end"] - start < bmin:  # merge a short tail
            groups[-1] = (groups[-1][0], groups[-1][1] + cur)
        else:
            groups.append((start, cur))

    beats = []
    for i, (st, ws) in enumerate(groups):
        # beats are contiguous: each runs until the next one starts
        end = groups[i + 1][0] if i + 1 < len(groups) else duration
        text = " ".join(w["word"] for w in ws)
        beats.append({
            "id": f"b{i + 1:03d}", "start": round(st, 3), "end": round(end, 3),
            "text": text, "title": None, "query": keywords(text), "query_source": "auto",
            "media_type": "any", "candidates": [], "selected": None,
            "override": None, "clip_start": 0, "motion": "auto", "notes": "",
        })
    if not beats:
        beats.append({"id": "b001", "start": 0.0, "end": round(duration, 3), "text": "",
                      "query": "", "query_source": "auto", "media_type": "any",
                      "candidates": [], "selected": None, "override": None,
                      "clip_start": 0, "motion": "auto", "notes": ""})
    return beats


def main():
    args = parse_args()
    require_ffmpeg()
    audio = args.audio.expanduser().resolve()
    if not audio.exists():
        die(f"audio file not found: {audio}")
    project = (args.project or audio.parent).expanduser().resolve()
    project.mkdir(parents=True, exist_ok=True)

    transcript = transcribe(args, audio)
    duration = audio_duration(audio)  # container duration; covers trailing silence
    transcript["duration"] = round(duration, 3)
    words = all_words(transcript)
    if not words:
        log("warning: no speech detected")
    if args.script:
        sp = args.script.expanduser().resolve()
        if not sp.exists():
            die(f"script not found: {sp}")
        tokens = script_tokens(read_script(sp))
        if tokens and words:
            words, ratio = align_script(words, tokens)
            transcript["script"] = {"file": sp.name, "match_ratio": round(ratio, 3)}
            transcript["segments"] = [{"id": 0, "start": words[0]["start"],
                                       "end": words[-1]["end"],
                                       "text": " ".join(w["word"] for w in words),
                                       "words": words}]
            log(f"aligned script: {len(tokens)} words, {ratio:.0%} matched the audio")
            if ratio < 0.6:
                log("warning: the script and the audio differ a lot; check that they belong "
                    "together (captions keep the script's words)")

    (project / "transcript.json").write_text(json.dumps(transcript, indent=2, ensure_ascii=False))
    caps = build_captions(words, args.caption_chars, args.caption_words, args.caption_gap)
    write_srt(caps, project / "captions.srt")
    log(f"wrote {project / 'transcript.json'} ({len(words)} words)")
    log(f"wrote {project / 'captions.srt'} ({len(caps)} captions)")

    mpath = project / "manifest.json"
    if mpath.exists() and not args.force_manifest:
        m = load_manifest(mpath)
        m["duration"] = round(duration, 3)
        save_manifest(mpath, m)
        log(f"kept existing beats in {mpath} (use --force-manifest to rebuild them)")
    else:
        m = default_manifest(audio, project)
        m["duration"] = round(duration, 3)
        m["beats"] = build_beats(words, duration, args.beat_min, args.beat_max)
        save_manifest(mpath, m)
        log(f"wrote {mpath} with {len(m['beats'])} draft beats")
    print(json.dumps({"project": str(project), "words": len(words), "captions": len(caps),
                      "beats": len(m["beats"]), "duration": round(duration, 2)}))


if __name__ == "__main__":
    main()
