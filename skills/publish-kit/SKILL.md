---
name: publish-kit
description: After a video is rendered, do YouTube SEO keyword research and create its thumbnail (1280x720 with a bold headline), hashtags, tags, title ideas, chapters and an SEO description in youtube_upload.md. Use when the user wants a thumbnail, SEO, keywords, hashtags, tags, a title or description, chapters, or anything for uploading or publishing a finished video.
---

# Publish kit: thumbnail, hashtags, upload sheet

Scripts: `SCRIPTS=${CLAUDE_SKILL_DIR}/../../scripts`. A full `render_video.py` run
already ran both scripts with automatic defaults. This skill is where your judgment
turns those defaults into a good kit. Settings live in `manifest.json` → `publish`.

## 1. Thumbnail headline and background
1. Write the headline: **2–5 words**, concrete, curiosity or stakes, never the
   full title. For example "THE CASH GAP", "WHY FACTORIES GO BROKE" or "$80K FROZEN". Set
   `publish.thumbnail_text`. The last line is drawn in the accent colour, so put the
   payoff word(s) last.
2. Look at the auto picks: `thumbnail.jpg`, `thumbnail_2.jpg` and `thumbnail_3.jpg`
   in the project folder (read the images). If none has a strong subject, choose
   a beat whose media is a striking, uncluttered image that fits the headline, and set
   `publish.thumbnail_beat` (optionally pass `--time` for the moment within a clip).
   Avoid share-alike (CC BY-SA) backgrounds: the script penalises them because the
   thumbnail would inherit the licence.
3. Re-run:
   ```bash
   python3 "$SCRIPTS/thumbnail.py" --manifest <dir>/manifest.json
   ```
   Options: `--text`, `--beat`, `--time`, `--accent "#22D3EE"`, `--font /path/Bold.ttf`.
   Check the result image: the text must be readable at small size, not cover
   the subject's face, and stay inside the frame.

## 2. SEO keywords
`seo.py` asks YouTube's public autocomplete what people search for around the
video's topics and keeps only phrases the narration actually covers.
1. Read `seo.json`: `primary` (main keyword), `secondary`, `related_searches`.
   If `primary` doesn't describe what the whole video is about, pick the best phrase
   from `related_searches` instead and use it consistently below. Never target a
   keyword the video doesn't deliver on: that hurts retention, which ranks videos
   far more than metadata does.
2. Everything below is built around the primary keyword. If the run printed
   lookups failed (offline), reason from the transcript's own phrases.

## 3. Hashtags, title and description
1. Read `publish.json` → `hashtag_candidates` (ranked from the narration).
2. Choose the hashtags and set `publish.hashtags`:
   - 3–5 hashtags. The **first 3 appear above the video title**, so put the most
     searchable, topic-defining ones first.
   - Mix one broad tag (`#Manufacturing`), one or two specific ones (`#CashFlow`,
     `#BethlehemSteel`) and optionally a format tag (`#BusinessExplained`, `#Documentary`).
   - Drop junk candidates (verbs, fragments like `#DescribedEarlier`, vague words).
   - Never use more than 15 (YouTube then ignores all of them), and use no misleading or
     unrelated trending tags (that breaks YouTube's spam policy).
   The first hashtag should be the primary keyword as a hashtag when it's ≤ 25 characters.
3. Set `publish.title_ideas`: 3 options of ≤ 70 characters, specific and honest.
   The first (recommended) one has the **primary keyword in its first 60 characters**,
   plus a curiosity or stakes element: "The Economics of Manufacturing: Why Factories
   Go Broke". Vary the angle across the three (keyword-first, question, story).
4. Set `publish.description` (100–250 words):
   - **First sentence** contains the primary keyword and states the payoff (only the
     first ~150 characters show before "more" and in search results).
   - Then 2–3 sentences of what viewers learn, naturally using 2–3 secondary keywords.
   - No keyword stuffing or lists of tags in the description.
   Chapters, credits and hashtags are appended automatically.
5. Rebuild the kit and re-check:
   ```bash
   python3 "$SCRIPTS/seo.py" --manifest <dir>/manifest.json
   python3 "$SCRIPTS/suggest_tags.py" --manifest <dir>/manifest.json
   ```
   Fix anything the **SEO checklist** in `youtube_upload.md` marks ⚠️ or 📝, then
   run both again. The Tags field already starts with the primary and secondary keywords.

## 4. Hand off
Give the user:
- the primary keyword and the recommended title
- the upload file: `<primary-keyword>.mp4` (a keyword file name; same video as output.mp4)
- `thumbnail.jpg` (and the alternates)
- `youtube_upload.md`: title options, description with chapters, credits and hashtags,
  plus the comma-separated Tags field
- a reminder to upload `captions.srt` as subtitles

Mention any warnings from `publish.json`. For example, chapters need ≥ 3 entries, the first at
0:00, each ≥ 10 s. Chapters come from beat `title`s.
