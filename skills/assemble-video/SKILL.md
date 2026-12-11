---
name: assemble-video
description: Render a reviewed manifest.json into a 1920x1080 30fps YouTube MP4 — scale/crop clips, Ken Burns zoom on stills, cuts locked to beat timestamps, voiceover mixed and loudness-normalised, optional burned-in subtitles. Use when the user wants to render, preview or re-render the video, or change subtitle style, motion or output settings.
---

# Assemble the video

Script: `${CLAUDE_SKILL_DIR}/../../scripts/render_video.py`
(`SCRIPTS=${CLAUDE_SKILL_DIR}/../../scripts`).

## Before rendering
- Confirm the user has reviewed the media picks. If they haven't seen them, show the
  media-scout review table first.
- Make sure every chosen file exists: run
  `python3 "$SCRIPTS/fetch_media.py" --manifest <dir>/manifest.json --download-only`.
  A beat without media becomes a text card. Say so if any exist.

## Render

Quick draft first (half resolution, fast encoder, first 60 s):
```bash
python3 "$SCRIPTS/render_video.py" --manifest <dir>/manifest.json --preview --until 60
```
Full render:
```bash
python3 "$SCRIPTS/render_video.py" --manifest <dir>/manifest.json [--subtitles]
```
- `--subtitles` / `--no-subtitles` overrides `render.burn_subtitles`.
  Many creators upload `captions.srt` to YouTube instead of burning it in, which keeps
  captions searchable and toggleable. Mention that option.
- `--jobs N` sets the number of pieces rendered in parallel (default: half the CPU cores).
- `--transition cut|crossfade` overrides `render.transition`.
- **Caching:** every beat and crossfade is cached in `.render_cache/` by its inputs. After
  a swap, only that beat and its two crossfades are re-rendered (seconds, not minutes), and
  an interrupted render resumes. `--prune` deletes stale pieces, and `--no-cache` forces a rebuild.
- Rough speed on CPU: 1–2× real time for a first 1080p render. Burning in subtitles
  re-encodes the whole video once more. Run long videos in the background.
- Output: `output.mp4` (or `output_preview.mp4` with `--preview`) next to the manifest.

## Settings in `manifest.json` → `render`
| Key | Default | Meaning |
|---|---|---|
| `burn_subtitles` | `false` | burn `captions.srt` into the picture |
| `subtitle_style` | white bold, outline, bottom | libass `force_style`. Sizes are relative to a 288 px-tall canvas, so `FontSize=16` ≈ 60 px at 1080p |
| `ken_burns_zoom` | `1.08` | max zoom for stills (1.0 = off, keep ≤ 1.15 for "subtle") |
| `transition` | `crossfade` | `cut` or `crossfade` between beats |
| `transition_duration` | `0.4` | crossfade length in seconds, centred on the cut |
| `title_duration` | `3.0` | how long a beat's `title` (chapter heading) stays on screen |
| `normalize_audio` | `true` | loudnorm to −14 LUFS (YouTube's playback level) |
| `crf` / `preset` | `20` / `medium` | x264 quality and speed |

Per beat: `motion` (`auto`, `in`, `out`, `left`, `right`, `none`) for stills,
`clip_start` (seconds into the clip) for videos, and `title` for a chapter overlay.
Short clips loop to fill their beat.

## After rendering
Check the result before reporting success:
```bash
ffprobe -v error -show_entries stream=codec_type,width,height,r_frame_rate:format=duration -of compact <dir>/output.mp4
```
Expect h264 1920x1080 30/1 plus AAC, with the duration equal to the voiceover's.
Pull 4–6 frames with `ffmpeg -ss <t> -i output.mp4 -frames:v 1 frame.png` and
look at them (crop, subtitles, no black frames). Then give the user:
- the output path
- `attributions.txt`, for the video description
- `captions.srt`, for upload to YouTube
