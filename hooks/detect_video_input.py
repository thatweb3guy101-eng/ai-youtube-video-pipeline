#!/usr/bin/env python3
"""UserPromptSubmit hook: spot a posted voiceover and/or video script.

Reads the hook JSON on stdin. When the prompt carries an audio file, a script file,
or a long block of narration-like prose, it adds context that tells Claude to run the
`autopilot` skill. It never blocks the prompt and prints nothing otherwise.

Turn it off with the environment variable YTVP_AUTOPILOT=0, or by writing
"no video" in the message.
"""
import json
import os
import re
import sys

AUDIO = r"mp3|wav|m4a|aac|flac|ogg|opus|wma|aiff?"
TEXT = r"txt|md|markdown|docx|rtf|fountain"
PATH = r"""(?:@?"([^"\n]+)"|@?'([^'\n]+)'|@?((?:~|\.{0,2}/|[A-Za-z]:\\)[^\s"']+))"""


def paths(prompt: str):
    for m in re.finditer(PATH, prompt):
        p = next(g for g in m.groups() if g)
        yield p


def main():
    if os.environ.get("YTVP_AUTOPILOT", "1") == "0":
        return
    try:
        data = json.load(sys.stdin)
    except Exception:  # noqa: BLE001
        return
    prompt = data.get("prompt") or ""
    low = prompt.lower()
    if "no video" in low or low.lstrip().startswith("/"):
        return

    audio = [p for p in paths(prompt) if re.search(rf"\.(?:{AUDIO})$", p, re.I)]
    texts = [p for p in paths(prompt) if re.search(rf"\.(?:{TEXT})$", p, re.I)]
    # a text attachment counts as a script when the message says so or is little else
    rest = re.sub(PATH, " ", prompt).strip()
    said_script = bool(re.search(r"\b(script|voice ?over|narration|video)\b", low))
    script_files = [p for p in texts
                    if said_script or (len(rest.split()) <= 4 and "?" not in rest)]
    # pasted narration: long prose, not code or logs
    prose = rest if len(rest.split()) >= 150 else ""
    if prose:
        codey = len(re.findall(r"[{};<>=`$]|^\s*(def|class|import|function)\b", prose, re.M))
        sentences = len(re.findall(r"[.!?](\s|$)", prose))
        if codey > 8 or sentences < 6:
            prose = ""

    if not (audio or script_files or prose):
        return

    found = []
    if audio:
        found.append("voiceover audio: " + ", ".join(audio))
    if script_files:
        found.append("script file: " + ", ".join(script_files))
    if prose:
        found.append(f"a pasted script of about {len(prose.split())} words in the message")
    sure = bool(audio or (script_files and said_script))
    ctx = (
        "[yt-video-pipeline autopilot] The user posted " + "; ".join(found) + ". "
        + ("" if sure else "If this text is meant as a video script (not a question, "
           "draft to edit, or something else), ")
        + "Follow the `autopilot` skill of the yt-video-pipeline plugin: build the full "
        "1920x1080 YouTube video in context (voiceover from the script if there's no "
        "audio, captions aligned to the script, B-roll chosen for each beat's meaning, "
        "self-review, render, thumbnail, SEO upload kit) without stopping for "
        "confirmation, unless the message asks for something else or says to wait. "
        "The user can turn this off by writing \"no video\"."
    )
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                             "additionalContext": ctx}}))


if __name__ == "__main__":
    main()
