---
name: transcribe-sync
description: Transcribe a voiceover audio file into word-level timestamps (transcript.json), readable captions (captions.srt) and a draft manifest.json of timed visual beats, using faster-whisper. Use when the user wants to transcribe narration, get word timings or subtitles for a video, or start a voiceover-to-YouTube-video project.
---

# Transcribe & sync a voiceover

The script lives at `${CLAUDE_SKILL_DIR}/../../scripts/transcribe.py`. Call it
`SCRIPTS=${CLAUDE_SKILL_DIR}/../../scripts` below.

## Steps

1. **Check the toolchain** once per session:
   `python3 "$SCRIPTS/check_setup.py"`. If it reports FAIL, show the user the
   Setup section of the plugin README and stop.

2. **Pick a project folder.** Default: a new folder next to the audio named after
   it (e.g. `./my-episode/`). All outputs go there.

3. **Transcribe:**
   ```bash
   python3 "$SCRIPTS/transcribe.py" <audio> --project <dir> --model small --language en
   ```
   - `--model`: `small` is the default balance. Use `base` for quick drafts,
     `medium` or `large-v3` when accuracy matters (names, jargon) and time allows.
     On CPU, `small` runs at roughly 2–4× real time.
   - Drop `--language` if the narration isn't English (it auto-detects).
   - Beat length: `--beat-min 3 --beat-max 8` (seconds). Use shorter beats for
     punchy edits and longer for calm explainers.
   - It **never overwrites an existing manifest's beats** unless you pass
     `--force-manifest`. Only do that if the user agrees to lose their edits.
   - For a long run (>10 min audio), run it in the background and tell the user.

4. **Check the transcript** for mis-heard words (names, numbers, homophones such as
   "flour/flower"). Fix them in `captions.srt` and in each beat's `text` in
   `manifest.json`. Keep the timings as they are.

5. **Report** the number of words, captions and beats and the duration, plus any
   words you corrected.

## Outputs

| File | Contents |
|---|---|
| `transcript.json` | `segments[]`, each with `words[]` (`start`, `end`, `word`, `probability`) |
| `captions.srt` | ≤42 characters / ≤8 words per caption, split at sentence ends and pauses |
| `manifest.json` | `beats[]`: contiguous `start`/`end`, `text`, a rough auto `query` |

The auto `query` values are crude keyword guesses. The `media-scout` skill
replaces them with good visual search terms.
