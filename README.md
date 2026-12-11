# yt-video-pipeline

A Claude Code plugin that turns a **voiceover audio file, a script, or both** into a
**1920×1080, 30 fps YouTube video** with stock B-roll cut to the narration, a
thumbnail and an SEO upload kit.

**Autopilot:** with the plugin installed, just post an audio file or a script (attach
it, or paste the text) and Claude builds the whole video without stopping. Write
"no video" in a message, or set `YTVP_AUTOPILOT=0`, to turn that off.

```
script.md ──voiceover.py──▶ voiceover.wav       (only when there's no audio)
voiceover ──transcribe.py [--script]──▶ transcript.json · captions.srt · manifest.json (beats)
                                              │
               Claude writes a visual query for every beat
                                              ▼
              fetch_media.py ──▶ assets/ · attributions.txt · manifest.json (candidates)
                                              │
         review.py ──▶ summary · contact sheets · review page (click to swap)
                                              ▼
             render_video.py ──▶ output.mp4 (1920x1080, 30 fps, −14 LUFS, crossfades,
                                 chapter titles, optional subs; cached per beat)
                                              ▼   (automatic after a full render)
   thumbnail.py · seo.py · suggest_tags.py ──▶ thumbnail.jpg (+2) · seo.json · <keyword>.mp4
                         youtube_upload.md (keywords, titles, description, hashtags, tags,
                                            chapters, credits, SEO checklist)
```

## What's inside

```
yt-video-pipeline/
├── .claude-plugin/plugin.json      plugin manifest
├── commands/make-video.md          /make-video: runs the whole workflow
├── hooks/
│   ├── hooks.json                  autopilot trigger (UserPromptSubmit)
│   └── detect_video_input.py       spots posted audio / scripts
├── skills/
│   ├── autopilot/SKILL.md          post audio or a script → finished video, no pauses
│   ├── transcribe-sync/SKILL.md    audio → word timings, captions, draft beats
│   ├── media-scout/SKILL.md        queries → Pixabay/Commons search → picks → downloads
│   ├── assemble-video/SKILL.md     manifest → rendered MP4
│   ├── publish-kit/SKILL.md        SEO keyword, thumbnail headline, hashtags, titles, description
│   └── pixabay/SKILL.md            one-off Pixabay searches with curl
├── scripts/
│   ├── voiceover.py                script → voiceover (ElevenLabs, OpenAI, Piper or gTTS)
│   ├── transcribe.py               faster-whisper, word-level timestamps, script alignment
│   ├── fetch_media.py              Pixabay + Wikimedia Commons search and download
│   ├── render_video.py             FFmpeg render: crop, Ken Burns, crossfades, titles, subs, mix
│   ├── review.py                   summary table, contact sheets, review page and server
│   ├── thumbnail.py                1280x720 thumbnail: best frame + bold headline
│   ├── seo.py                      YouTube autocomplete keyword research + SEO checklist
│   ├── suggest_tags.py             hashtags, Tags field, chapters, youtube_upload.md
│   ├── check_setup.py              dependency check
│   └── common.py                   shared helpers
└── requirements.txt
```

## Setup

### 1. FFmpeg (with libx264, libass and libfreetype; standard builds have them)
| OS | Command |
|---|---|
| macOS | `brew install ffmpeg` |
| Ubuntu/Debian | `sudo apt install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` (then restart the terminal) |

### 2. Python packages (Python 3.9+)
```bash
cd yt-video-pipeline
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```
Voiceovers from a script use, in order of preference: ElevenLabs if
`ELEVENLABS_API_KEY` is set, OpenAI if `OPENAI_API_KEY` is set, otherwise
[Piper](https://github.com/OHF-Voice/piper1-gpl) (`pip install piper-tts`; free and
local, its voice downloads to `~/.cache/piper` on first use, about 120 MB). Piper is clear
but slightly synthetic; use a paid voice for published videos.

The first transcription downloads the Whisper model (`small` ≈ 480 MB) to
`~/.cache/huggingface`. With an NVIDIA GPU and CUDA 12 + cuDNN 9, faster-whisper
uses it automatically.

### 3. API access
```bash
export PIXABAY_API_KEY="your-key"           # free: https://pixabay.com/api/docs/
export COMMONS_CONTACT="you@example.com"    # any email/URL you're OK sharing with Wikimedia
```
- Without `PIXABAY_API_KEY`, only Wikimedia Commons is searched. Pixabay issues one key for
  both images and videos. If you keep separate ones, `PIXABAY_IMAGE_API_KEY` and
  `PIXABAY_VIDEO_API_KEY` take precedence over `PIXABAY_API_KEY` for each endpoint.
- Keys are never printed or saved: the scripts redact them from error messages, and
  cached search results don't contain them.
- Wikimedia's [robot policy](https://w.wiki/4wJS) asks automated clients for a contact
  address in their User-Agent. Without one you may be throttled or blocked.
- Put both lines in `~/.zshrc` / `~/.bashrc` so Claude Code inherits them.

### 4. Install the plugin in Claude Code
Install it where you run Claude Code (your computer, or a cloud environment's setup
script), so it's there in every session.

Permanent install from GitHub, in Claude Code:
```
/plugin marketplace add thatweb3guy101-eng/ai-youtube-video-pipeline
/plugin install yt-video-pipeline@ai-youtube-video-pipeline
```
(Claude Code 2.1.275+ can do both in one step:
`/plugin install yt-video-pipeline --marketplace thatweb3guy101-eng/ai-youtube-video-pipeline`.)
If the repository is private, Claude Code needs your GitHub login (`gh auth login`
or a git credential) to fetch it.

To try it from a local copy instead:

```bash
claude --plugin-dir ./yt-video-pipeline
```
Then check the dependencies:
```bash
python3 yt-video-pipeline/scripts/check_setup.py
```

## Usage

In Claude Code, either post the audio and/or script (autopilot), or:
```
/make-video ~/Videos/episode-12.mp3
/make-video scripts/ep13.md                         # script only: voiceover generated
/make-video ~/Videos/ep14.wav scripts/ep14.md       # both: captions use the script's words
/make-video ~/Videos/episode-12.mp3 ./ep12 --subtitles
/make-video ~/Videos/episode-12.mp3 --yes          # skip the review pause
```
Claude reads the script first and writes a short brief (topic, tone, visual world),
then transcribes, writes a search query per beat from its meaning in the story,
fetches media and reviews every pick on contact sheets. With `/make-video` it then
**pauses** and shows a table of beats and media (autopilot and `--yes` don't). Edit `manifest.json` (or just tell Claude what to change)
and reply "render".

You can also ask for one step at a time ("transcribe this", "find better B-roll
for beat 7", "re-render with subtitles"); the matching skill picks it up.

### Without Claude (plain CLI)
```bash
S=yt-video-pipeline/scripts
python3 $S/voiceover.py ep12-script.md --project ep12          # only if there's no audio
python3 $S/transcribe.py ep12/voiceover.wav --project ep12 --language en --script ep12/script.txt
# edit ep12/manifest.json → give each beat a good "query"
python3 $S/fetch_media.py --manifest ep12/manifest.json
python3 $S/review.py --manifest ep12/manifest.json --serve   # http://127.0.0.1:8765/review/
# click alternatives / edit queries, "Save to manifest", then:
python3 $S/fetch_media.py --manifest ep12/manifest.json      # searches edited queries, downloads new picks
python3 $S/render_video.py --manifest ep12/manifest.json --preview --until 60   # quick draft
python3 $S/render_video.py --manifest ep12/manifest.json --subtitles
# ↑ also writes thumbnail.jpg + youtube_upload.md. To refine them:
python3 $S/thumbnail.py --manifest ep12/manifest.json --text "THE CASH GAP" --beat b014
python3 $S/seo.py --manifest ep12/manifest.json
python3 $S/suggest_tags.py --manifest ep12/manifest.json
```
Each script has `--help` listing all its options.

## manifest.json

```jsonc
{
  "version": 1,
  "audio": "episode.mp3",               // paths are relative to the manifest
  "duration": 912.4,
  "captions": "captions.srt",
  "output": "output.mp4",
  "video":  { "width": 1920, "height": 1080, "fps": 30 },
  "render": {
    "burn_subtitles": false,
    "subtitle_style": "FontName=DejaVu Sans,FontSize=16,...",   // libass force_style
    "ken_burns_zoom": 1.08,
    "transition": "crossfade", "transition_duration": 0.4,     // or "cut"
    "title_duration": 3.0,                                      // chapter title overlay
    "normalize_audio": true,                                    // −14 LUFS
    "crf": 20, "preset": "medium"
  },
  "sources": { "pixabay": true, "wikimedia": "fallback" },  // true = always, false = never
  "beats": [
    {
      "id": "b008", "start": 38.9, "end": 45.12,
      "text": "You don't buy $200 of flour. You buy $80,000 of steel…",
      "title": null,                        // e.g. "Part 2: The Five Leaks" → chapter overlay
      "query": "steel coils", "query_source": "claude",
      "media_type": "any",                  // "video" | "image" | "any"
      "candidates": [ { "source": "wikimedia", "type": "image", "title": "Coils .jpg",
                        "author": "…", "license": "CC BY-SA 4.0", "page": "…",
                        "url": "…", "width": 4000, "height": 2248, "path": "assets/…" } ],
      "selected": 0,                        // ← change to pick another candidate
      "override": null,                     // ← or "my-footage/shot.mp4" to use your own file
      "clip_start": 0,                      // seconds into a video clip
      "motion": "auto",                     // stills: auto | in | out | left | right | none
      "notes": ""
    }
  ]
}
```
**Swapping media:** change `selected` or set `override`, then run
`fetch_media.py --download-only` and re-render. Beats are contiguous: each lasts
until the next one's `start`. To merge two beats, delete the second one. To split
a beat, copy it and give the copy a later `start`.

## Thumbnail and upload kit
After every full render (not `--preview`/`--until`; skip with `--no-publish-kit`):
- **`thumbnail.jpg`** (1280×720, < 2 MB): a frame is sampled from every beat's
  *source* media (so burned-in subtitles never appear), scored for colour, contrast and
  sharpness (share-alike media is penalised), and the best one gets a darkened left side,
  an accent bar and a 2–3 line headline (last line in the accent colour).
  `thumbnail_2.jpg` and `thumbnail_3.jpg` are alternates.
- **`youtube_upload.md`** + `publish.json`: ranked hashtag candidates from the narration,
  the chosen hashtags (first 3 appear above the title, max 15), a YouTube Studio Tags line
  (≤ 500 chars), chapters from beat `title`s (checked against YouTube's rules: 0:00 start,
  ≥ 3 chapters, ≥ 10 s each), credits from `attributions.txt`, and slots for title ideas and
  a description hook.

- **`seo.json`** (from `seo.py`): keyword seeds from the narration are sent to YouTube's
  public search autocomplete (about 8 anonymous requests, cached 7 days) to find what
  people actually search. Phrases the video doesn't cover are dropped. It picks a
  primary keyword plus secondaries, puts them first in the Tags field, hard-links the
  video as `<primary-keyword>.mp4`, and adds an **SEO checklist** to
  `youtube_upload.md`: keyword in the title's first 60 characters, title ≤ 70
  characters, keyword in the description's opening, description length, hashtags,
  chapters, captions file and thumbnail. `--offline` skips the lookups.

With Claude, the `publish-kit` skill confirms the keyword, writes the headline, picks the final hashtags and
drafts titles and description into `manifest.json` → `publish`, then regenerates both.

## How the render works
- **Clips:** scaled to cover 1920×1080 and center-cropped, played from `clip_start`,
  looped if shorter than the beat.
- **Stills:** upscaled 2× and run through FFmpeg `zoompan`. `auto` cycles zoom-in,
  pan-right, zoom-out and pan-left, with a gentle maximum zoom (`ken_burns_zoom`, 1.08).
- **Sync:** every beat gets an exact frame count from its timestamps (rounded on a
  shared 30 fps grid), so cuts never drift from the voice.
- **Crossfades:** each beat renders a few extra frames on either side. Neighbouring
  overlaps are blended into a 0.4 s dissolve centred on the cut, so the total length is
  unchanged. Use `"transition": "cut"` for hard cuts.
- **Chapter titles:** a beat's `title` fades in over its first seconds, centred on a
  translucent box.
- **Caching:** every beat and crossfade is cached in `.render_cache/` under a hash of
  everything that affects it. Swap one clip and only that beat and its two crossfades
  re-render. An interrupted render resumes. `--prune` cleans out stale pieces.
- **Missing media:** the beat becomes a dark text card with its narration.
- **Output:** segments are joined, and the voiceover is loudness-normalised to −14 LUFS
  and muxed in. Captions are optionally burned in. H.264 + AAC 48 kHz, `+faststart`.

## Licensing
`attributions.txt` lists every third-party asset used. Paste it into your video description.
- **Pixabay Content License:** free to use, attribution not required (but appreciated).
  Don't redistribute the files standalone. Pixabay also asks API users to cache
  search results for 24 h, which the script does (in `.cache/`).
- **Wikimedia Commons:** each file has its own license. CC BY needs credit. CC BY-SA
  needs credit and may require your video to carry the same license (use
  `--no-share-alike` to avoid it). GFDL-only files are skipped by default.
- Check anything with identifiable people, logos or trademarks before monetising.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `HTTP 429` from Wikimedia | normal, the script waits it out. Set `COMMONS_CONTACT` to reduce it |
| "robot policy" | set `COMMONS_CONTACT`, wait a while, retry |
| Pixabay `HTTP 400` | the query is over 100 characters or invalid. Shorten it |
| Pixabay images look soft | the standard API serves 1280 px images. Prefer `media_type: "video"`, or request Pixabay full API access (it unlocks `fullHDURL`) |
| Mis-heard words | use `--model medium` / `large-v3`, or edit `captions.srt` and the beat `text` |
| Subtitles too big or small | change `FontSize` in `render.subtitle_style` |
| Slow render | `--jobs 4`, `preset: "veryfast"`, or use `--preview` while iterating |
| Disk filling up | `render_video.py --prune` and delete unused `assets/`. The cache holds ~1× the output size per render setting |
