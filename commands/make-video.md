---
description: Turn a voiceover audio file and/or a script into a 1920x1080 YouTube video (voiceover → transcribe → pick B-roll → review manifest.json → render → thumbnail + SEO kit)
argument-hint: <audio and/or script> [project-dir] [--subtitles] [--yes] [--voice NAME] [--model small]
allowed-tools: Bash(python3:*), Bash(ffprobe:*), Bash(ffmpeg:*), Bash(ls:*), Bash(mkdir:*), Read, Edit, Write
---

Make a YouTube video from: **$ARGUMENTS**

Scripts are in `${CLAUDE_PLUGIN_ROOT}/scripts`. Work in this order, and keep
`manifest.json` as the single source of truth between steps.

## Parse the arguments
- Inputs: an audio file, a script file (.txt/.md/.docx), or both, in any order. A
  script may also be pasted after the arguments. If neither is given or a file doesn't
  exist, ask for it and stop.
- Optional project dir (an argument that is a folder). Default: `./videos/<slug>/`,
  named after the script's title or the audio file.
- `--voice NAME`: voice for a generated voiceover (script only).
- `--subtitles`: burn in captions. `--yes`: skip the review pause.
  `--model X`: Whisper model (default `small`).

## 1. Setup check
Run `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/check_setup.py"`. On FAIL, show what's
missing plus the Setup section of `${CLAUDE_PLUGIN_ROOT}/README.md`, and stop.
If `PIXABAY_API_KEY` isn't set, say that only Wikimedia Commons will be used.

Before anything else, read the script (if there is one) and write the short
brief described in the `autopilot` skill (topic, audience, tone, visual world, named
subjects). Every choice below follows it.

## 1b. Voiceover (script only)
No audio? Run `voiceover.py <script> --project <dir> [--voice NAME]` (see the
`autopilot` skill for engines and what to tell the user).

## 2. Transcribe (skill: transcribe-sync)
Follow the `transcribe-sync` skill: run `transcribe.py`, passing `--script <dir>/script.txt`
when there's a script so captions use its exact wording. Without a script, fix
obviously mis-heard words in the beat texts and `captions.srt`.
If `<project>/manifest.json` already exists with media chosen, **don't rebuild it**:
ask whether to reuse it (the default) or start over.

## 3. Find media (skill: media-scout)
Follow the `media-scout` skill: write a visual `query` and `media_type` for
every beat, run `fetch_media.py`, then review the picks yourself and fix weak ones.

## 4. Review checkpoint
Unless `--yes` was given, **stop here.**
- **Short videos (≤ ~30 beats):** show the review table from the media-scout skill.
- **Long videos:** start the review page in the background
  (`review.py --manifest <dir>/manifest.json --serve`), give its URL, and summarise
  the run: the number of beats, text cards, share-alike picks, and anything you already fixed.
Explain how to swap (click an alternative in the page, or edit `selected`, `override`,
`clip_start`, `motion` or `title` in `manifest.json`). Ask them to reply "render" or
describe changes. Don't render until they do. When they ask for changes, apply them, run
`fetch_media.py` (it searches emptied queries and downloads new picks), and show the
updated rows (`review.py --summary`).

## 5. Render (skill: assemble-video)
Follow the `assemble-video` skill: for videos longer than 2 minutes, offer a
`--preview --until 60` draft first. Run long renders in the background and report
progress from its log. Re-renders after changes reuse cached beats. Then do the full render, with `--subtitles`
if requested, and verify the output with ffprobe and a few frames.

## 6. Publish kit and SEO (skill: publish-kit)
The full render already created `thumbnail.jpg` (+ 2 alternates), `seo.json` (keyword
research from YouTube autocomplete) and `youtube_upload.md` with automatic defaults.
Follow the `publish-kit` skill: confirm the primary keyword, write the thumbnail
headline, check or choose the background, pick the final hashtags, write 3 titles
(keyword in the first 60 characters) and the SEO description. Then re-run
`thumbnail.py`, `seo.py` and `suggest_tags.py` until the SEO checklist is clean.
Look at the final thumbnail image before handing it over.

## 7. Hand-off
Report the upload file (`<keyword>.mp4`) and output path, its duration and resolution,
the primary keyword, the number of beats using text
cards (if any), and show the thumbnail. Give the chosen hashtags and title options inline,
and point to `youtube_upload.md` (description with chapters, credits and hashtags, plus
the Tags field) and `captions.srt` (upload to YouTube as subtitles).
