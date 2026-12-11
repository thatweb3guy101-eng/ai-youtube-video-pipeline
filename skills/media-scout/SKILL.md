---
name: media-scout
description: Choose and download B-roll for each beat of a video manifest.json — write visual search queries, search Pixabay and Wikimedia Commons for horizontal 16:9 photos and clips, pick the best candidates, download them to assets/ and write attributions.txt. Use when the user wants stock footage or images matched to a voiceover/script, or wants to swap, review or re-source the media for a beat.
---

# Scout media for each beat

Script: `${CLAUDE_SKILL_DIR}/../../scripts/fetch_media.py`
(`SCRIPTS=${CLAUDE_SKILL_DIR}/../../scripts`). It needs a `manifest.json` made by
the `transcribe-sync` skill.

## 1. Write search queries (this is the step where your judgment matters most)

Read every beat's `text` in `manifest.json` and set its `query` to what a viewer
should **see** while hearing it. Then set `query_source` to `"claude"`. Rules:

- 1–2 concrete, filmable nouns, in the words stock sites tag footage with:
  `welder`, `forklift warehouse`, `robot arm`, `container ship`, `calculator money`.
  Not abstract or technical phrases: `cost of materials` finds nothing, and
  `stamping press` or `steel bars` match unrelated tags (kettlebell presses, ski T-bar
  lifts). Stock libraries have little specialised industrial footage, so expect
  to reuse clips (see section 3) rather than to find an exact match for every beat.
- For abstract lines, use a visual metaphor: "cash tied up for months" →
  `hourglass` or `padlock money`. "Growth kills you" → `cracked glass`.
- Names and history: search the subject itself (`Toyota factory 1950s`,
  `Bethlehem Steel`). Wikimedia Commons is strong on historical and real-place
  media; Pixabay is strong on generic, polished stock.
- Vary the queries between neighbouring beats so the edit doesn't repeat itself.
- Set `media_type` to `"video"` when motion matters (machines, crowds, traffic),
  to `"image"` for places, objects and archival subjects, and leave `"any"` otherwise.
- Keep the queries in English (both APIs index English best).

- Set the manifest's top-level `topic_query` to the video's visual world in one or two
  words (`factory`, `kitchen`, `city traffic`). When a query finds nothing relevant,
  the search falls back to its last two words and then to this topic, so the beat
  still gets an on-topic shot instead of a random literal match.

Save the manifest. Don't change `start`, `end` or `id`.

## 2. Search and download

```bash
python3 "$SCRIPTS/fetch_media.py" --manifest <dir>/manifest.json
```
For more than ~40 beats, run it in the background. It saves after every beat, so if it's
interrupted, rerunning it picks up where it stopped.
Useful flags:
- `--beats b004,b009 --refresh` re-searches just those beats after you change their queries.
- `--download-only` makes no searches and only fetches each beat's current pick (after swaps).
- `--no-share-alike` excludes CC BY-SA media. Suggest it if the user will
  monetise or wants an all-rights-reserved video.
- `--per-source 10` gives more choices per beat (default 6).
- `--max-download-mb 150` skips huge Commons originals.
- `--wikimedia always|fallback|off`: the default `fallback` only queries Commons when
  Pixabay finds nothing relevant. This keeps a 150-beat video well inside
  Wikimedia's rate limits. Use `always` for historical or real-place subjects.

Environment:
- `PIXABAY_API_KEY`: without it, Pixabay is skipped (Commons only).
- `COMMONS_CONTACT`: an email or URL the user chooses to share with Wikimedia.
  Without it, Wikimedia may throttle or block the client. Never fill it in with
  the user's details yourself; ask.

Wikimedia rate-limits are handled automatically (it waits as long as
`Retry-After` says). If the output says Wikimedia was blocked by its robot policy,
tell the user and suggest `COMMONS_CONTACT`. Don't try to get around the block.

## 3. Review the picks yourself before handing over

Don't read the whole manifest (it's large for long videos). Use:
```bash
python3 "$SCRIPTS/review.py" --manifest <dir>/manifest.json --summary   # compact table
python3 "$SCRIPTS/review.py" --manifest <dir>/manifest.json --sheets    # review/sheet_NN.png
```
Start with beats the summary flags `LOW` (the pick's tags barely match the query:
the search fell back to a simpler query or found little). Then look at every contact
sheet image (12 beats per sheet; `--per-sheet 24` for long videos). Each shows the chosen
frame, the query, the narration and the pick. Tags can match while the picture is still
wrong for the story (a "conveyor belt" that carries sushi in a steel-mill video), so
the visual check matters more than the flag. Flag beats where the picture
contradicts or ignores the narration, shows text or watermarks, repeats a
neighbour, or is a text card. To fix one:
- If another candidate fits better, set `selected` to its index (candidate titles are
  in the manifest: read just that beat).
- If none fits, write a better `query`, then run `--beats <id> --refresh`.
- After changing `selected`, run `--download-only --beats <ids>`.
- After a round of fixes, check just those beats:
  `review.py --sheets --beats <ids>` writes `review/recheck_NN.png`.
- When stock has nothing fitting (specialised machinery, abstract lines), reuse a
  strong clip from a distant part of the video instead of accepting junk: set the
  beat's `override` to that clip's `path` (from the other beat's chosen candidate) and
  say so in `notes`. Keep reused clips at least a minute apart.
Fix every clearly wrong pick (off-topic, wrong era or place, brand logos that clash
with the narration, a near-duplicate of the previous beat); leave pure taste calls
to the user.

## 4. Chapter titles (optional, long videos)
Where the narration clearly starts a new section, set that beat's `"title"` (≤ 40
chars, e.g. `"Part 2: The Five Leaks"`). It overlays for `render.title_duration` seconds.
Use 3–8 per 15 minutes, not more.

## 5. Hand the review to the user

```bash
python3 "$SCRIPTS/review.py" --manifest <dir>/manifest.json --serve   # http://127.0.0.1:8765/review/
```
Tell them the review page shows every beat with its narration, the chosen clip and the
alternatives. Clicking an alternative picks it, and they can edit the query, chapter title
or their own file path, then click **Save to manifest**. (`--html` writes the same page
for opening as a file. Its "Download changes" file goes back in with
`review.py --apply review-changes.json`.) The server blocks the shell, so run it in the
background and stop it when they're done.

For short videos, a table in chat is fine:

| Beat | Time | Narration (short) | Media | Source / license |
|---|---|---|---|---|

Manual swaps in `manifest.json`:
- pick another candidate: `"selected": 2`
- use their own file: `"override": "assets/my-shot.mp4"` (path relative to the manifest)
- start a clip later: `"clip_start": 12.5`
- image motion: `"motion": "in" | "out" | "left" | "right" | "none"`

After any change: run `fetch_media.py` (it searches new or emptied queries and downloads
new picks), then render. Only the changed beats are re-rendered.

## Licensing notes to pass on
- Pixabay Content License: attribution not required, but `attributions.txt`
  credits it anyway. Do not resell the files as-is.
- Commons media: CC BY / BY-SA require credit. Paste `attributions.txt` into the
  video description. BY-SA can oblige the final video to use the same license.
- GFDL-only files are skipped by default (`--allow-gfdl` to include them).
