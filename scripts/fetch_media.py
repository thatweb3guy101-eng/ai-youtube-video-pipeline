#!/usr/bin/env python3
"""Find and download B-roll for every beat in manifest.json.

Sources:
  * Pixabay API (needs PIXABAY_API_KEY): horizontal photos and videos
  * Wikimedia Commons API (no key; set COMMONS_CONTACT to an email or URL
    to identify yourself, as Wikimedia's robot policy asks)

For each beat it stores ranked `candidates`, picks one (`selected`), downloads
it into assets/, and rewrites attributions.txt. Edit manifest.json to swap
media, then run with --download-only to fetch your new picks.

Examples:
  python3 fetch_media.py --manifest my-video/manifest.json
  python3 fetch_media.py --manifest my-video/manifest.json --beats b004,b007 --refresh
  python3 fetch_media.py --manifest my-video/manifest.json --download-only
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import chosen_asset, die, load_manifest, log, resolve, save_manifest  # noqa: E402

try:
    import requests
except ImportError:
    die("requests is not installed: pip install -r requirements.txt")

UA = "yt-video-pipeline/0.1 (Claude Code plugin; B-roll fetcher)"
CACHE_TTL = 24 * 3600  # Pixabay asks API users to cache results for 24 hours


class SourceDisabled(Exception):
    pass


class TooBig(Exception):
    pass


# ---------------------------------------------------------------- http

class Http:
    def __init__(self, cache_dir: Path):
        self.s = requests.Session()
        contact = os.environ.get("COMMONS_CONTACT", "").strip()
        self.s.headers["User-Agent"] = UA[:-1] + (f"; {contact})" if contact else ")")
        self.cache_dir = cache_dir
        self.last: dict[str, float] = {}
        self.waited: dict[str, float] = {}       # rate-limit seconds spent, per site
        self.wait_budget = float(os.environ.get("YTVP_WAIT_BUDGET", 600))

    def _pace(self, host: str, gap: float):
        wait = gap - (time.monotonic() - self.last.get(host, 0))
        if wait > 0:
            time.sleep(wait)
        self.last[host] = time.monotonic()

    def get(self, url, params=None, *, gap=1.0, tries=8, stream=False, cache=False,
            redact=None):
        key = None
        if cache:
            key = hashlib.sha256((url + json.dumps(params, sort_keys=True)).encode()).hexdigest()
            f = self.cache_dir / f"{key}.json"
            if f.exists() and time.time() - f.stat().st_mtime < CACHE_TTL:
                return json.loads(f.read_text())
        host = urlparse(url).netloc
        for attempt in range(tries):
            self._pace(host, gap)
            try:
                r = self.s.get(url, params=params, timeout=(15, 120), stream=stream)
            except requests.RequestException as e:
                if attempt == tries - 1:
                    # requests' messages include the URL, which can contain an API key
                    msg = str(e).replace(redact, "***") if redact else str(e)
                    raise RuntimeError(f"{type(e).__name__}: {msg}") from None
                log(f"    network error ({type(e).__name__}), retrying")
                time.sleep(min(2 ** attempt, 30))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                body = "" if stream else r.text[:300]
                if "robot policy" in body:
                    raise SourceDisabled("blocked by Wikimedia robot policy "
                                         "(https://w.wiki/4wJS); set COMMONS_CONTACT")
                try:
                    wait = float(r.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                wait = min(max(wait, 2 ** min(attempt, 5)), 60)
                site = ".".join(host.split(".")[-2:])
                if r.status_code == 429 and self.waited.get(site, 0) + wait > self.wait_budget:
                    raise SourceDisabled(
                        f"{site} rate limits cost over {self.wait_budget:.0f}s this run; "
                        "skipping it for the rest (raise YTVP_WAIT_BUDGET, set "
                        "COMMONS_CONTACT, or rerun later with --beats)")
                self.waited[site] = self.waited.get(site, 0) + wait
                log(f"    HTTP {r.status_code} from {host}, waiting {wait:.0f}s")
                time.sleep(wait)
                continue
            if r.status_code in (401, 403):
                raise SourceDisabled(f"{host} refused the request (HTTP {r.status_code}); "
                                     "check the API key / network policy")
            if r.status_code >= 400:
                msg = r.text[:200] if not stream else ""
                if redact:
                    msg = msg.replace(redact, "***")
                raise RuntimeError(f"HTTP {r.status_code} from {host}: {msg}")
            if stream:
                return r
            data = r.json()
            if key:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
                (self.cache_dir / f"{key}.json").write_text(json.dumps(data))
            return data
        raise RuntimeError(f"gave up on {host} after {tries} tries")

    def download(self, url: str, dest: Path, max_mb: float, gap: float = 0.5) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        r = self.get(url, gap=gap, stream=True)
        limit = max_mb * 1024 * 1024
        size = int(r.headers.get("Content-Length") or 0)
        if size > limit:
            r.close()
            raise TooBig(f"{size / 1e6:.0f} MB exceeds --max-download-mb {max_mb:g}")
        got = 0
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                got += len(chunk)
                if got > limit:
                    r.close()
                    f.close()
                    tmp.unlink(missing_ok=True)
                    raise TooBig(f"over --max-download-mb {max_mb:g}")
                f.write(chunk)
        tmp.replace(dest)
        return dest


def aspect_ok(w, h, kind, tol) -> bool:
    if not w or not h or w <= h:
        return False
    ratio = w / h
    target = 16 / 9
    if kind == "video":
        return abs(ratio - target) <= tol
    # stills get cropped + Ken Burns, so accept 3:2 and wider landscape photos
    return ratio >= 1.45 and ratio <= target + 0.6


def clean(text) -> str:
    text = re.sub(r"<[^>]+>", "", str(text or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


# ---------------------------------------------------------------- pixabay

class Pixabay:
    name = "pixabay"
    API = "https://pixabay.com/api/"

    def __init__(self, http: Http, image_key: str, video_key: str, min_width: int, tol: float):
        self.http, self.min_width, self.tol = http, min_width, tol
        self.image_key, self.video_key = image_key, video_key

    def search(self, query: str, kind: str, n: int) -> list[dict]:
        q = query[:100]
        out = []
        if kind in ("video", "any") and self.video_key:
            data = self.http.get(self.API + "videos/", {
                "key": self.video_key, "q": q, "video_type": "film", "safesearch": "true",
                "per_page": max(n * 4, 10)}, gap=0.7, cache=True, redact=self.video_key)
            for h in data.get("hits", []):
                vids = h.get("videos", {})
                # smallest rendition that is at least 1920 wide, else the biggest one
                rends = sorted((v for v in vids.values() if v.get("url") and v.get("width")),
                               key=lambda v: v["width"])
                if not rends:
                    continue
                best = next((v for v in rends if v["width"] >= 1920), rends[-1])
                if best["width"] < self.min_width or not aspect_ok(
                        best["width"], best["height"], "video", self.tol):
                    continue
                out.append({
                    "source": "pixabay", "id": str(h["id"]), "type": "video",
                    "url": best["url"], "page": h.get("pageURL"),
                    "preview": vids.get("tiny", {}).get("thumbnail") or "",
                    "title": h.get("tags", ""), "author": h.get("user", "Unknown"),
                    "license": "Pixabay Content License",
                    "license_url": "https://pixabay.com/service/license-summary/",
                    "width": best["width"], "height": best["height"],
                    "duration": h.get("duration"), "path": None,
                    "rank": sum(c["type"] == "video" for c in out),
                })
                if sum(c["type"] == "video" for c in out) >= n:
                    break
        if kind in ("image", "any") and self.image_key:
            data = self.http.get(self.API, {
                "key": self.image_key, "q": q, "image_type": "photo",
                "orientation": "horizontal", "min_width": self.min_width,
                "safesearch": "true", "per_page": max(n * 4, 10)},
                gap=0.7, cache=True, redact=self.image_key)
            for h in data.get("hits", []):
                w, hgt = h.get("imageWidth"), h.get("imageHeight")
                if not aspect_ok(w, hgt, "image", self.tol):
                    continue
                # fullHDURL needs Pixabay "full API access"; largeImageURL is 1280px
                url = h.get("fullHDURL") or h.get("imageURL") or h.get("largeImageURL")
                if not url:
                    continue
                if url == h.get("largeImageURL"):  # standard keys only get the 1280px rendition
                    w, hgt = 1280, round(1280 * hgt / w)
                out.append({
                    "source": "pixabay", "id": str(h["id"]), "type": "image",
                    "url": url, "page": h.get("pageURL"),
                    "preview": h.get("previewURL", ""), "title": h.get("tags", ""),
                    "author": h.get("user", "Unknown"),
                    "license": "Pixabay Content License",
                    "license_url": "https://pixabay.com/service/license-summary/",
                    "width": w, "height": hgt, "duration": None, "path": None,
                    "rank": sum(c["type"] == "image" for c in out),
                })
                if sum(c["type"] == "image" for c in out) >= n:
                    break
        return out


# ---------------------------------------------------------------- wikimedia

UNSAFE = re.compile(r"\b(sex|sexual|sexy|nude|nudity|naked|porn\w*|erotic\w*|fetish|"
                    r"genital\w*|penis|vagina|breasts?|nipples?|dildo|vibrator|lingerie|"
                    r"bdsm|xxx|hentai|corpse|gore|autopsy|beheading|execution)\b", re.I)


class Wikimedia:
    name = "wikimedia"
    API = "https://commons.wikimedia.org/w/api.php"

    def __init__(self, http: Http, min_width: int, tol: float, allow_sa: bool,
                 allow_gfdl: bool):
        self.http, self.min_width, self.tol = http, min_width, tol
        self.allow_sa, self.allow_gfdl = allow_sa, allow_gfdl

    def _query(self, query: str, filetype: str, n: int) -> list[dict]:
        params = {"action": "query", "format": "json", "formatversion": 2,
                  "generator": "search", "gsrnamespace": 6,
                  "gsrsearch": f"{query} filetype:{filetype}", "gsrlimit": min(n * 5, 50)}
        if filetype == "video":
            params.update(prop="videoinfo",
                          viprop="url|size|mime|extmetadata|derivatives", viurlwidth=330)
        else:
            params.update(prop="imageinfo", iiprop="url|size|mime|extmetadata",
                          iiurlwidth=2560)
        data = self.http.get(self.API, params, gap=1.5)
        pages = sorted(data.get("query", {}).get("pages", []), key=lambda p: p.get("index", 0))
        return pages

    def _meta(self, info):
        ext = info.get("extmetadata", {})
        g = lambda k: clean(ext.get(k, {}).get("value", ""))  # noqa: E731
        return g("LicenseShortName"), ext.get("LicenseUrl", {}).get("value", ""), \
            g("Artist") or g("Credit") or "Unknown"

    def search(self, query: str, kind: str, n: int) -> list[dict]:
        out = []
        for ftype, ctype in (("video", "video"), ("bitmap", "image")):
            if kind not in (ctype, "any"):
                continue
            got = 0
            for p in self._query(query, ftype, n):
                info = (p.get("videoinfo") or p.get("imageinfo") or [None])[0]
                if not info:
                    continue
                lic, lic_url, author = self._meta(info)
                if not lic or (not self.allow_sa and "SA" in lic.upper()):
                    continue
                # Commons has no safe-search: drop adult or graphic media by its text
                meta = info.get("extmetadata") or {}
                text = " ".join([p.get("title", ""),
                                 str(meta.get("ImageDescription", {}).get("value", "")),
                                 str(meta.get("Categories", {}).get("value", ""))])
                if UNSAFE.search(text):
                    continue
                # GFDL-only media must ship the full licence text; impractical for video
                if not self.allow_gfdl and lic.upper().startswith("GFDL"):
                    continue
                w, h = info.get("width"), info.get("height")
                if not w or w < self.min_width or not aspect_ok(w, h, ctype, self.tol):
                    continue
                if ctype == "video":
                    derivs = [d for d in info.get("derivatives", [])
                              if d.get("height") and d["height"] <= 1080
                              and ("webm" in d.get("type", "") or "mp4" in d.get("type", ""))]
                    best = max(derivs, key=lambda d: d["height"]) if derivs else None
                    url = best["src"] if best else info["url"]
                    w, h = (best["width"], best["height"]) if best else (w, h)
                    dur = info.get("duration")
                else:
                    url, dur = info.get("thumburl") or info["url"], None
                out.append({
                    "source": "wikimedia", "id": p["title"], "type": ctype, "url": url,
                    "page": info.get("descriptionurl", ""),
                    # small standard-width thumbnail for the review page
                    "preview": re.sub(r"/\d+px-", "/330px-", info.get("thumburl", "")),
                    "title": p["title"].removeprefix("File:"), "author": author,
                    "license": lic, "license_url": lic_url,
                    "share_alike": "SA" in lic.upper(),
                    "width": w, "height": h, "duration": dur, "path": None,
                    "rank": got,
                })
                got += 1
                if got >= n:
                    break
        return out


# ---------------------------------------------------------------- main logic

QUERY_STOP = {"and", "the", "for", "with", "of", "in", "on", "at", "to", "a", "an"}


def stem(w: str) -> str:
    w = w.lower()
    for suf in ("ing", "ies", "es", "s", "ed"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


def query_terms(q: str) -> list[str]:
    return [stem(t) for t in re.findall(r"[a-zA-Z0-9]+", q) if t.lower() not in QUERY_STOP]


def relevance(c: dict, terms: list[str]) -> float:
    """How well the candidate's tags/title cover the query terms (0..1).

    Pixabay lists tags most-important first: a term in the first 3 tags counts
    fully, in the first 8 half, later only a little ("stainless steel" as the
    13th tag of a sausage clip shouldn't win a "steel coils" beat). Commons
    titles are short descriptions, so every word counts fully.
    """
    if not terms:
        return 0.0
    title = c.get("title") or ""
    parts = [t for t in title.split(",") if t.strip()] if c.get("source") == "pixabay" else [title]
    weight: dict[str, float] = {}
    for i, part in enumerate(parts):
        w = 1.0 if i < 3 else 0.7 if i < 10 else 0.3
        for tok in re.findall(r"[a-zA-Z0-9]+", part):
            st = stem(tok)
            weight[st] = max(weight.get(st, 0), w)
    score = sum(weight.get(t, 0) for t in terms) / len(terms)
    if c.get("source") != "pixabay":
        score *= 0.6   # free-text titles match words far more loosely than tags
    return score


def rank(cands: list[dict], beat: dict, min_dur: float, query: str | None = None) -> list[dict]:
    want = beat.get("media_type", "any")
    beat_len = beat["end"] - beat["start"]
    terms = query_terms(query or beat.get("query") or "")
    for c in cands:
        r = relevance(c, terms)
        used = c.get("query_used")
        if used and used != (query or beat.get("query")):
            # found by a fallback query (e.g. the video's topic): partial credit for
            # matching that, so an on-topic shot beats a literal but unrelated match
            r = max(r, 0.7 * relevance(c, query_terms(used)))
        c["relevance"] = round(r, 2)

    def score(c):
        s = 0.0
        # does it actually show what was searched for? (dominates everything else)
        s += 120 * c["relevance"] - (90 if c["relevance"] == 0 else 0)
        if want != "any" and c["type"] == want:
            s += 100
        if c["type"] == "video":
            s += 20  # motion beats stills when the beat allows it
            d = c.get("duration") or 0
            if d and d < min(beat_len, min_dur):
                s -= 25  # would need looping
        if c["source"] == "pixabay":
            s += 10  # cleaner stock footage, no attribution burden
        s += min((c.get("width") or 0) / 1920, 1.0) * 10
        if c.get("share_alike"):
            s -= 5
        s -= 8 * c.get("rank", 0)  # trust each source's own relevance order
        return -s

    return sorted(cands, key=score)


def good(c: dict, terms: list[str]) -> bool:
    """Relevant enough: about a third of the query's words in the tags/title."""
    if not terms:
        return True
    return relevance(c, terms) >= 0.34


def simpler_queries(q: str, topic: str = "") -> list[str]:
    """The query itself, then fallbacks.

    With a topic (manifest "topic_query", e.g. "factory"): the last two words, then the
    topic itself. A lone word from a phrase is a poor fallback: "press" from "stamping
    press" finds kettlebell presses. Without a topic: last two words, last word, first word."""
    words = [w for w in q.split() if w.lower() not in QUERY_STOP]
    out = [q]
    if topic:
        alts = (" ".join(words[-2:]), topic)
    else:
        alts = (" ".join(words[-2:]), words[-1] if words else "", words[0] if words else "")
    for alt in alts:
        if alt and alt not in out:
            out.append(alt)
    return out[:4]


def asset_filename(beat_id: str, c: dict) -> str:
    ext = Path(urlparse(c["url"]).path).suffix.lower() or (".mp4" if c["type"] == "video" else ".jpg")
    if len(ext) > 6:
        ext = ".mp4" if c["type"] == "video" else ".jpg"
    slug = re.sub(r"[^A-Za-z0-9]+", "-", Path(c["id"].removeprefix("File:")).stem)[:40].strip("-")
    return f"{beat_id}_{c['source']}_{slug}{ext}"


def write_attributions(manifest: dict, base: Path) -> Path:
    lines = [f"Media credits for: {manifest.get('title', '')}", ""]
    seen = set()
    for b in manifest["beats"]:
        a = chosen_asset(b)
        if not a or a.get("source") == "local":
            continue
        key = (a.get("source"), a.get("id"))
        if key in seen:
            continue
        seen.add(key)
        kind = "Video" if a.get("type") == "video" else "Image"
        if a["source"] == "pixabay":
            line = f"- {kind} by {a.get('author')} from Pixabay — {a.get('page')} ({a.get('license')})"
        else:
            line = (f"- \"{a.get('title')}\" by {a.get('author')}, {a.get('license')}"
                    + (f" ({a['license_url']})" if a.get("license_url") else "")
                    + f", via Wikimedia Commons — {a.get('page')}")
            if a.get("share_alike"):
                line += "  [ShareAlike: derivative works must use the same license]"
        lines.append(line)
    if len(lines) == 2:
        lines.append("(no third-party media selected)")
    path = base / "attributions.txt"
    path.write_text("\n".join(lines) + "\n")
    return path


def parse_args():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    ap.add_argument("--beats", help="comma-separated beat ids to process (default: all)")
    ap.add_argument("--per-source", type=int, default=6,
                    help="candidates to keep per source and media type (default 6)")
    ap.add_argument("--refresh", action="store_true",
                    help="search again even if a beat already has candidates")
    ap.add_argument("--download-only", action="store_true",
                    help="no searching: just download each beat's selected/override asset")
    ap.add_argument("--sources", default=None,
                    help="comma list: pixabay,wikimedia (default: manifest 'sources')")
    ap.add_argument("--min-width", type=int, default=1280)
    ap.add_argument("--aspect-tolerance", type=float, default=0.12,
                    help="allowed |w/h - 16/9| for videos (default 0.12)")
    ap.add_argument("--no-share-alike", action="store_true",
                    help="skip CC BY-SA media (share-alike obliges your video's license)")
    ap.add_argument("--min-clip-seconds", type=float, default=4.0)
    ap.add_argument("--allow-gfdl", action="store_true",
                    help="allow GFDL-only media (needs the full licence text shipped)")
    ap.add_argument("--wikimedia", choices=["always", "fallback", "off"],
                    help="when to search Commons (default: manifest sources.wikimedia; "
                         "'fallback' = only if Pixabay finds fewer than --fallback-min)")
    ap.add_argument("--fallback-min", type=int, default=1,
                    help="Wikimedia fallback: search Commons when Pixabay has fewer relevant results than this")
    ap.add_argument("--max-download-mb", type=float, default=150,
                    help="skip files larger than this (default 150)")
    return ap.parse_args()


def main():
    args = parse_args()
    mpath = args.manifest.resolve()
    base = mpath.parent
    m = load_manifest(mpath)
    assets_dir = resolve(base, m.get("assets_dir", "assets"))
    http = Http(base / ".cache" / "api")

    enabled = (args.sources.split(",") if args.sources
               else [k for k, v in m.get("sources", {}).items() if v])
    wm_mode = args.wikimedia or ("fallback" if m.get("sources", {}).get("wikimedia")
                                 == "fallback" else "always")
    sources = []
    if "pixabay" in enabled:
        shared = os.environ.get("PIXABAY_API_KEY", "").strip()
        img_key = os.environ.get("PIXABAY_IMAGE_API_KEY", "").strip() or shared
        vid_key = os.environ.get("PIXABAY_VIDEO_API_KEY", "").strip() or shared
        if img_key or vid_key:
            sources.append(Pixabay(http, img_key, vid_key, args.min_width,
                                   args.aspect_tolerance))
            if not (img_key and vid_key):
                log("Pixabay: only " + ("image" if img_key else "video") + " key set")
        else:
            log("no Pixabay key (PIXABAY_API_KEY, or PIXABAY_IMAGE_API_KEY / "
                "PIXABAY_VIDEO_API_KEY): skipping Pixabay")
    if "wikimedia" in enabled and wm_mode != "off":
        if not any(s.name == "pixabay" for s in sources):
            wm_mode = "always"  # nothing to fall back from
        log(f"Wikimedia Commons: {wm_mode}")
        if not os.environ.get("COMMONS_CONTACT"):
            log("tip: set COMMONS_CONTACT (email or URL) so Wikimedia doesn't throttle you")
        sources.append(Wikimedia(http, args.min_width, args.aspect_tolerance,
                                 not args.no_share_alike, args.allow_gfdl))
    if not sources and not args.download_only:
        die("no media sources available")

    only = set(args.beats.split(",")) if args.beats else None
    used = {(a.get("source"), a.get("id")) for b in m["beats"]
            if (a := chosen_asset(b)) and (only is None or b["id"] not in only)}
    stats = {"searched": 0, "downloaded": 0, "missing": []}

    todo = [b for b in m["beats"] if not only or b["id"] in only]
    for pos, beat in enumerate(todo, 1):
        bid = beat["id"]
        if beat.get("override"):
            ov = chosen_asset(beat)
            p = resolve(base, ov.get("path"))
            log(f"{bid}: override → {ov.get('path')}" + ("" if p and p.exists() else "  (FILE MISSING)"))
            if not (p and p.exists()):
                stats["missing"].append(bid)
            continue

        if not args.download_only and (args.refresh or not beat.get("candidates")):
            q = (beat.get("query") or "").strip()
            if not q:
                log(f"{bid}: no query, skipping search")
            else:
                log(f"[{pos}/{len(todo)}] {bid}: searching \"{q}\" "
                    f"({beat.get('media_type', 'any')})")
                cands = []

                def search(src, attempt):
                    try:
                        found = src.search(attempt, beat.get("media_type", "any"),
                                           args.per_source)
                    except SourceDisabled as e:
                        log(f"  {src.name} disabled for this run: {e}")
                        sources.remove(src)
                        return []
                    except Exception as e:  # noqa: BLE001
                        log(f"  {src.name} search failed: {e}")
                        return []
                    for c in found:
                        c["query_used"] = attempt
                    known = {(c["source"], c["id"]) for c in cands}
                    new = [c for c in found if (c["source"], c["id"]) not in known]
                    cands.extend(new)
                    return new

                terms = query_terms(q)
                primary = [s_ for s_ in sources if s_.name != "wikimedia"]
                wiki = [s_ for s_ in sources if s_.name == "wikimedia"]
                # 1. Pixabay: the query, then simpler versions until something fits
                topic = (m.get("topic_query") or "").strip()
                for attempt in simpler_queries(q, topic):
                    hits = [c for src in primary for c in search(src, attempt)]
                    if any(good(c, query_terms(attempt)) for c in hits) or not primary:
                        break
                    log(f"  nothing relevant for \"{attempt}\", trying a simpler query")
                # 2. Wikimedia: always, or as a fallback when Pixabay found too little
                n_good = sum(good(c, terms) for c in cands)
                if wiki and wiki[0] in sources and (
                        wm_mode == "always" or n_good < args.fallback_min):
                    for attempt in simpler_queries(q, topic)[:2]:
                        hits = search(wiki[0], attempt)
                        if any(good(c, query_terms(attempt)) for c in hits) \
                                or wiki[0] not in sources:
                            break
                cands = rank(cands, beat, args.min_clip_seconds, q)
                if cands and not good(cands[0], terms):
                    log(f"  LOW relevance ({cands[0]['relevance']}): review this beat")
                beat["candidates"] = cands
                beat["selected"] = None
                stats["searched"] += 1
                log(f"  {len(cands)} candidates")

        cands = beat.get("candidates") or []
        auto = beat.get("selected") is None
        if auto and cands:
            order = sorted(range(len(cands)),
                           key=lambda i: (cands[i]["source"], cands[i]["id"]) in used)
        elif cands:
            order = [beat["selected"]]  # the user's pick: no silent substitution
        else:
            order = []

        a = None
        for idx in order:
            c = cands[idx]
            dest = assets_dir / asset_filename(bid, c)
            if c.get("path") and resolve(base, c["path"]).exists():
                a = c
            elif dest.exists():
                c["path"] = str(dest.relative_to(base))
                a = c
            else:
                try:
                    log(f"  ↓ {c['source']}:{c['id']} → {dest.name}")
                    http.download(c["url"], dest, args.max_download_mb)
                    c["path"] = str(dest.relative_to(base))
                    stats["downloaded"] += 1
                    a = c
                except TooBig as e:
                    log(f"    skipped: {e}")
                    c["skipped"] = str(e)
                except Exception as e:  # noqa: BLE001
                    log(f"    download failed: {e}")
            if a:
                beat["selected"] = idx
                break
            if not auto:
                break

        if not a:
            log(f"{bid}: no media (will render a text card)")
            stats["missing"].append(bid)
        else:
            used.add((a["source"], a["id"]))
        save_manifest(mpath, m)  # save as we go so nothing is lost on interruption

    save_manifest(mpath, m)
    attr = write_attributions(m, base)
    log(f"wrote {attr}")
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
