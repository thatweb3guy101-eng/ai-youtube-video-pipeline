---
name: pixabay
description: Search and download royalty-free stock images and videos from Pixabay. Use when the user asks for stock footage, B-roll, background images or stock photos.
---

# Pixabay stock media

The API keys are in environment variables. Always reference them by name;
never print, echo or log their values, and never write them into files.

- Images: $PIXABAY_IMAGE_API_KEY
- Videos: $PIXABAY_VIDEO_API_KEY

Pixabay issues one key that works for both endpoints. If either variable is
empty, fall back to `$PIXABAY_API_KEY`. If all of them are empty, stop and tell the
user to add the key to their environment settings.

For a whole video project (a `manifest.json` with beats), use the `media-scout`
skill instead. It runs these searches for every beat, filters for 16:9 and
writes `attributions.txt`. Use the commands below for one-off searches.

## Search images
```bash
curl -s --get "https://pixabay.com/api/" \
  --data-urlencode "key=${PIXABAY_IMAGE_API_KEY:-$PIXABAY_API_KEY}" \
  --data-urlencode "q=SEARCH TERMS" \
  -d image_type=photo -d per_page=20
```
For 16:9 video use, add `-d orientation=horizontal -d min_width=1920`.

## Search videos
```bash
curl -s --get "https://pixabay.com/api/videos/" \
  --data-urlencode "key=${PIXABAY_VIDEO_API_KEY:-$PIXABAY_API_KEY}" \
  --data-urlencode "q=SEARCH TERMS" \
  -d per_page=20
```
Queries are limited to 100 characters. Pipe the output through `jq` or `python3 -m json.tool`
to read it. Never echo the request URL, because it contains the key.

## Download
Results are JSON. Images: use `largeImageURL` from `hits`.
Videos: use `videos.large.url`, or `videos.medium.url` if large is empty.
(`large` is often 4K and large in size. For 1080p projects, `medium` at 1920 wide is enough.)
Download each file into `./assets/pixabay/` and credit Pixabay in the project notes,
e.g. `Video by <user> from Pixabay — <pageURL>`.
Pixabay doesn't allow hotlinking: always download files, never link to them.
Pixabay also asks API users to cache search results for 24 hours rather than
repeating identical requests.
