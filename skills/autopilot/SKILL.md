---
name: autopilot
description: End-to-end YouTube video production whenever the user posts a voiceover audio file, a video script, or both. Builds the 1920x1080 video in context (voiceover from the script if needed, script-accurate captions, B-roll that matches each beat's meaning, self-review, render, thumbnail, SEO upload kit) without stopping for confirmation. Use when a message contains an audio file or a script meant for a video, or says "make a video from this".
---

# Autopilot: script and/or audio → finished, SEO-ready YouTube video

Scripts: `SCRIPTS=${CLAUDE_SKILL_DIR}/../../scripts`. This skill strings the other
skills together (`transcribe-sync`, `media-scout`, `assemble-video`, `publish-kit`)
and runs them **without pausing for approval**: the user asked for every post to
become a finished video. Stop and ask only when something blocks the work
(a missing tool or key, an unreadable file, a script and audio that clearly don't
match). If the message also gives instructions (style, length, "wait for my OK"),
those win over this skill.

## 0. Inputs and project folder
- **Audio only:** the narration is the source of truth.
- **Script only:** you'll generate the voiceover (step 2).
- **Both:** use the audio, and align captions to the script's exact wording.
- A script can be a .txt/.md/.docx file or text pasted into the message. Save pasted
  text to `<project>/script.md` exactly as given.
- Project folder: `./videos/<slug>/` where `<slug>` comes from the script's title or
  first line (or the audio's file name), e.g. `./videos/why-factories-go-broke/`.
  If that folder already has a `manifest.json` with media chosen, reuse it instead of
  starting over, unless the inputs changed.
- Run `python3 "$SCRIPTS/check_setup.py"` once. Without a Pixabay key, continue with
  Wikimedia Commons only and say so at the end.

## 1. Understand the video first (this is what "in context" means)
Before any tool runs, read the whole script (or, for audio-only, do it right after
transcription in step 3). Write a short brief for yourself, kept in
`manifest.json` → `notes`:
- the topic in one line, the audience, and the tone (documentary, upbeat, serious)
- the visual world: era, places, industries, recurring subjects (for example "1950s Japan,
  Toyota, assembly lines" vs "modern US factories")
- named people, companies and events that need real (archival) media
- a working title
Every later choice (queries, chapter titles, thumbnail, keywords) must follow this brief.

## 2. Voiceover (script only)
```bash
python3 "$SCRIPTS/voiceover.py" <script> --project <dir>
```
It picks the best available engine: ElevenLabs (`ELEVENLABS_API_KEY`) or OpenAI
(`OPENAI_API_KEY`) if a key is set, otherwise local Piper (free, a bit synthetic).
It strips headings, `[B-ROLL: ...]` notes and stage directions like `(pause)`, writes
`voiceover.wav` and the cleaned `script.txt`. Use `--voice`/`--speed` if the user named a
voice or pace. Mention in the hand-off which engine was used; if it was Piper or gTTS,
say a natural voice needs an ElevenLabs or OpenAI key added in the environment settings
(never ask for the key in chat).

## 3. Transcribe and align (skill: transcribe-sync)
```bash
python3 "$SCRIPTS/transcribe.py" <dir>/voiceover.<ext> --project <dir> --language en \
    [--script <dir>/script.txt]
```
With `--script`, captions use the script's words with Whisper's timings. If it warns the
match is low (< 60 %), check whether the script and audio belong together; if they
don't, ask. Without a script, fix misheard words as the transcribe-sync skill says.

## 4. Media (skill: media-scout), in context
Follow the media-scout skill, with these autopilot rules:
- Write each beat's `query` from **what the beat means in the story**, using the brief:
  "Toyota nearly went bankrupt" → `old japanese car factory` (media_type `any`),
  not `bankrupt`. Abstract lines get a concrete visual metaphor that fits the
  topic's world (money worries in a factory story → `factory owner office paperwork`,
  not `stock market chart`).
- Keep visual continuity: reuse a subject across consecutive beats about the same
  idea, and avoid jumping between unrelated settings.
- Use `media_type: image` and `--wikimedia always` for named people, historic events
  and specific companies; Pixabay rarely has them.
- Add 3–8 chapter `title`s per 15 minutes at real topic changes (also used for
  YouTube chapters and SEO).
- Run `fetch_media.py`, then **review every contact sheet yourself**
  (`review.py --summary` and `--sheets`; read each sheet image). Fix every pick that is
  off-topic, wrong era or place, has visible brand logos/text that conflict with the
  narration, or is a near-duplicate of the beat before. Beats flagged `LOW` in the summary
  need a look first. Re-query, pick another candidate, or accept a text card for truly
  abstract lines. Repeat until no wrong picks remain.

## 5. Render (skill: assemble-video)
Full render straight away (no preview pause), in the background for videos over
2 minutes; follow its log. Burn in subtitles only if the user asked; the captions
file is uploaded to YouTube separately, which is better for search. Verify with
ffprobe (1920x1080, 30 fps, duration matches the audio) and look at 4–6 frames.

## 6. Publish kit and SEO (skill: publish-kit)
The render already made thumbnails, `seo.json` and `youtube_upload.md`. Follow the
publish-kit skill fully: primary keyword, thumbnail headline and background, hashtags,
3 titles (keyword in the first 60 characters), and the SEO description. Re-run
`seo.py` and `suggest_tags.py` until the SEO checklist has no ⚠️ or 📝 left. Look at
the final thumbnail.

## 7. Hand-off (one message)
- the video: the upload file `<keyword>.mp4` (and `output.mp4`), length, resolution
- the thumbnail image (show it) and the recommended title + 2 alternatives
- primary keyword, hashtags, and where the description/tags/chapters are
  (`youtube_upload.md`), plus `captions.srt` to upload as subtitles
- what you fixed during review, any text cards left, the voice engine used, and
  licence notes (share-alike picks, credits included in the description)
- how to change things: "tell me which beat or time to swap", or
  `review.py --serve` for the click-to-swap page; re-renders reuse cached beats
