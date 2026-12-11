#!/usr/bin/env python3
"""YouTube SEO research and checks for a pipeline project.

1. Builds keyword seeds from the transcript (the same ranking suggest_tags.py uses)
   plus the video title and chapter titles.
2. Asks YouTube's public search autocomplete what people actually type for each seed
   (a handful of anonymous requests, cached for 7 days; nothing about you is sent).
3. Keeps only phrases the video really covers, scores them, and picks a primary
   keyword plus secondary keywords.
4. Checks the publish fields against YouTube best practice (title length and keyword
   position, description opening, hashtags, chapters, captions, thumbnail) and writes
   seo.json. suggest_tags.py folds this into youtube_upload.md.
5. Hard-links the rendered video as <primary-keyword>.mp4 for upload.

  python3 seo.py --manifest my-video/manifest.json
  python3 seo.py --manifest my-video/manifest.json --offline   # no autocomplete lookups
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import load_manifest, log, resolve  # noqa: E402

SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
CACHE_DAYS = 7
# words a searcher adds that the video doesn't need to "contain"
MODIFIERS = {"explained", "explain", "explanation", "how", "why", "what", "is", "are", "does",
             "do", "work", "works", "the", "of", "a", "an", "to", "for", "in", "and", "vs",
             "documentary", "history", "business", "economics", "beginners", "example",
             "examples", "meaning", "definition", "simple", "guide", "story", "real", "rise",
             "fall", "future", "making", "made", "inside", "secret", "secrets", "truth"}
GENERIC = {"united", "states", "america", "american", "usa", "us", "world", "people", "thing",
           "things", "video", "videos", "today", "new", "year", "years", "time"}
NOISE = re.compile(r"\b(hindi|tamil|urdu|bangla|bengali|telugu|malayalam|kannada|marathi|"
                   r"gujarati|punjabi|nepali|cfa|ca|cma|mba|bcom|b\.com|class|chapter|ncert|"
                   r"pdf|ppt|notes|mcq|quiz|exam|lecture|tutorial|excel|calculator|formula|"
                   r"ratio|meme|song|lyrics|reaction|live|shorts|tiktok)\b", re.I)


def words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9']+", text.lower())


def stem(w: str) -> str:
    for suf in ("ies", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


class Suggest:
    def __init__(self, cache_dir: Path, offline: bool):
        self.dir = cache_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline
        self.calls = 0

    def get(self, q: str) -> list[str]:
        f = self.dir / (hashlib.sha256(q.encode()).hexdigest()[:24] + ".json")
        if f.exists() and time.time() - f.stat().st_mtime < CACHE_DAYS * 86400:
            return json.loads(f.read_text())
        if self.offline:
            return []
        import requests
        try:
            if self.calls:
                time.sleep(0.4)
            self.calls += 1
            r = requests.get(SUGGEST_URL, params={"client": "firefox", "ds": "yt", "hl": "en",
                                                  "q": q},
                             headers={"User-Agent": "Mozilla/5.0 (compatible; yt-video-pipeline)"},
                             timeout=15)
            r.raise_for_status()
            out = [s for s in r.json()[1] if isinstance(s, str)]
        except Exception as e:  # noqa: BLE001
            log(f"  autocomplete lookup failed for {q!r}: {e}")
            return []
        f.write_text(json.dumps(out))
        return out


def research(m: dict, base: Path, offline: bool, max_seeds: int) -> dict:
    from suggest_tags import candidates, is_content, words_of
    text = " ".join(b.get("text", "") for b in m["beats"])
    vocab = {stem(w) for w in words(text)}
    boost = {w.lower() for b in m["beats"] if b.get("title") for w in words_of(b["title"])}
    boost |= {w.lower() for w in words_of(m.get("title") or "")}
    boost = {w for w in boost if is_content(w)}
    cands = candidates(text, boost, 30)

    title = (m.get("title") or "").strip()
    title_words = {stem(w) for w in words(title)} | {
        stem(w) for b in m["beats"] if b.get("title") for w in words(b["title"])}
    # seed phrases: content n-grams scored by how central their words are
    tw = words(text)
    freq: dict[str, int] = {}
    for w in tw:
        if is_content(w):
            freq[stem(w)] = freq.get(stem(w), 0) + 1
    grams: dict[str, float] = {}
    for n in (3, 2):
        for i in range(len(tw) - n + 1):
            g = tw[i:i + n]
            if not (is_content(g[0]) and is_content(g[-1])):
                continue
            if any(not is_content(w) and w != "of" for w in g[1:-1]):
                continue
            key = " ".join(g)
            sc = sum(freq.get(stem(w), 0) for w in g if is_content(w))
            sc += 3 * sum(stem(w) in title_words for w in g)
            grams[key] = max(grams.get(key, 0), sc + (1 if n == 3 else 0))
    seeds: list[str] = []
    for s_ in [c["phrase"].lower() for c in cands if " " in c["phrase"]][: max_seeds // 2]:
        seeds.append(s_)
    for g, _ in sorted(grams.items(), key=lambda kv: -kv[1]):
        if len(seeds) >= max_seeds:
            break
        if not any(set(g.split()) <= set(x.split()) or set(x.split()) <= set(g.split())
                   for x in seeds):
            seeds.append(g)
    by_freq = [w for w, _ in sorted(freq.items(), key=lambda kv: -kv[1])]
    core, core25 = set(by_freq[:40]), set(by_freq[:25])
    top_word = max(freq, key=freq.get) if freq else None
    if top_word and len(seeds) < max_seeds:
        seeds.append(next((w for w in tw if stem(w) == top_word), top_word))
    seeds = seeds[:max_seeds]

    sug = Suggest(base / ".cache" / "seo", offline)
    scores: dict[str, dict] = {}

    def covered(phrase: str) -> bool:
        ws = words(phrase)
        content = [w for w in ws if w not in MODIFIERS]
        return bool(content) and all(stem(w) in vocab for w in content)

    beat_sets = [{stem(w) for w in words(b.get("text", ""))} for b in m["beats"]]
    title_set = title_words

    def mentions(phrase: str) -> int:
        """Beats that contain every content word of the phrase."""
        ws = {stem(w) for w in words(phrase) if w not in MODIFIERS}
        return sum(ws <= bs for bs in beat_sets) if ws else 0

    def on_topic(phrase: str) -> float:
        ws = {stem(w) for w in words(phrase) if w not in MODIFIERS}
        return len(ws & title_set) / len(ws) if ws else 0.0

    for seed in seeds:
        for rank, s in enumerate(sug.get(seed)):
            s = s.strip().lower()
            if not s.isascii() or NOISE.search(s) or not (2 <= len(s.split()) <= 6):
                continue
            if not covered(s) or all(w in GENERIC for w in words(s) if w not in MODIFIERS):
                continue
            # stay on the seed's subject: every content word is in the seed, the
            # titles, or among the narration's most frequent words
            allowed = {stem(w) for w in words(seed)} | title_words | core
            content = [stem(w) for w in words(s) if w not in MODIFIERS]
            if any(w not in allowed for w in content) or \
                    not any(w in title_words or w in core25 for w in content):
                continue
            e = scores.setdefault(s, {"phrase": s, "demand": 0.0, "seeds": []})
            e["demand"] += 1.0 / (rank + 1) + (0.5 if s == seed else 0)
            e["seeds"].append(seed)
    for e in scores.values():
        e["mentions"] = mentions(e["phrase"])
        e["on_topic"] = round(on_topic(e["phrase"]), 2)
        e["score"] = round(e["demand"] * 10 + math.log1p(e["mentions"]) * 4
                           + e["on_topic"] * 12
                           + (2 if len(e["phrase"].split()) in (2, 3, 4) else 0), 2)
        e["demand"] = round(e["demand"], 3)
    ranked = sorted(scores.values(), key=lambda e: -e["score"])
    # the video must actually talk about the primary keyword
    need = 2 if len(m["beats"]) > 30 else 1
    primary = next((e for e in ranked if e["mentions"] >= need), ranked[0] if ranked else None)
    if primary is None and cands:
        primary = {"phrase": seeds[0] if seeds else cands[0]["phrase"].lower(),
                   "demand": 0, "mentions": mentions(cands[0]["phrase"]), "seeds": [],
                   "score": 0, "note": "no autocomplete data; taken from the transcript"}
    secondary = []
    for e in ranked:
        if primary and e["phrase"] == primary["phrase"]:
            continue
        if any(set(words(e["phrase"])) <= set(words(x["phrase"]))
               for x in secondary + ([primary] if primary else [])):
            continue
        secondary.append(e)
        if len(secondary) == 6:
            break
    return {"seeds": seeds, "primary": primary, "secondary": secondary,
            "related_searches": [e["phrase"] for e in ranked[:20]],
            "lookups": sug.calls, "offline": offline}


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:80] or "video"


def checks(m: dict, base: Path, seo: dict) -> list[dict]:
    """YouTube best-practice checks on the publish fields. Each: ok / warn / todo."""
    pub = m.get("publish") or {}
    kw = (seo.get("primary") or {}).get("phrase", "")
    kw_words = [w for w in words(kw) if w not in MODIFIERS]

    def has_kw(text: str, limit: int | None = None) -> bool:
        t = " ".join(stem(w) for w in words(text[:limit] if limit else text))
        return bool(kw_words) and all(stem(w) in t.split() for w in kw_words)

    out = []

    def add(name, status, detail):
        out.append({"check": name, "status": status, "detail": detail})

    titles = pub.get("title_ideas") or []
    if not titles:
        add("Title", "todo", "write 3 title ideas (publish.title_ideas)")
    else:
        t = titles[0]
        if len(t) > 70:
            add("Title length", "warn", f"first title is {len(t)} chars; keep ≤ 70 so it isn't cut off")
        else:
            add("Title length", "ok", f"{len(t)} chars")
        if kw and has_kw(t, 60):
            add("Keyword in title", "ok", f"“{kw}” is in the first 60 characters")
        elif kw:
            add("Keyword in title", "warn", f"put “{kw}” (or its words) early in the title")
    desc = pub.get("description") or ""
    if not desc:
        add("Description", "todo", "write a 2–3 sentence hook (publish.description)")
    else:
        first = " ".join(desc.split()[:30])
        add("Keyword in description opening", "ok" if has_kw(first) else "warn",
            f"first ~30 words {'mention' if has_kw(first) else 'should mention'} “{kw}”")
        n = len(desc.split())
        add("Description depth", "ok" if n >= 60 else "warn",
            f"{n} words; 100–250 words with 2–3 secondary keywords helps search")
    tags = pub.get("hashtags") or []
    if not tags:
        add("Hashtags", "todo", "choose 3–5 hashtags (publish.hashtags)")
    elif len(tags) > 15:
        add("Hashtags", "warn", f"{len(tags)} hashtags; over 15 makes YouTube ignore all of them")
    else:
        add("Hashtags", "ok", f"{len(tags)} chosen; the first 3 show above the title")
    titled = [b for b in m["beats"] if b.get("title")]
    if len(titled) >= 2:
        add("Chapters", "ok", f"{len(titled) + (0 if m['beats'][0].get('title') else 1)} chapters "
            "(chapters can appear as key moments in Google search)")
    elif (m.get("duration") or 0) > 180:
        add("Chapters", "warn", "add chapter titles (3+) for a video this long")
    add("Captions file", "ok" if (base / "captions.srt").exists() else "warn",
        "upload captions.srt (search indexes uploaded captions, not burned-in text)")
    th = base / "thumbnail.jpg"
    if th.exists():
        mb = th.stat().st_size / 1e6
        add("Thumbnail", "ok" if mb < 2 else "warn", f"thumbnail.jpg {mb:.2f} MB (limit 2 MB)")
        if not pub.get("thumbnail_text"):
            add("Thumbnail text", "todo", "set a 2–5 word headline (publish.thumbnail_text)")
    else:
        add("Thumbnail", "todo", "run thumbnail.py")
    dur = m.get("duration") or 0
    if dur >= 480:
        add("Length", "ok", f"{dur / 60:.1f} min: long enough for mid-roll ads (8+ min)")
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    ap.add_argument("--offline", action="store_true", help="skip autocomplete lookups")
    ap.add_argument("--max-seeds", type=int, default=8)
    ap.add_argument("--no-link", action="store_true", help="don't create <keyword>.mp4")
    args = ap.parse_args()
    mpath = args.manifest.resolve()
    base = mpath.parent
    m = load_manifest(mpath)

    old = base / "seo.json"
    old_upload = (json.loads(old.read_text()).get("upload_file") if old.exists() else None)
    seo = research(m, base, args.offline, args.max_seeds)
    seo["checks"] = checks(m, base, seo)

    video = resolve(base, m.get("output", "output.mp4"))
    seo["upload_file"] = None
    if seo.get("primary") and video and video.exists() and not args.no_link:
        dest = base / f"{slug(seo['primary']['phrase'])}.mp4"
        if dest != video:
            if dest.exists():
                dest.unlink()
            try:
                os.link(video, dest)          # no extra disk space
            except OSError:
                import shutil
                shutil.copy2(video, dest)
            seo["upload_file"] = dest.name
    if old_upload and old_upload != seo["upload_file"]:
        stale = base / old_upload            # earlier keyword name: remove our old link
        if stale.exists() and stale != video and stale.suffix == ".mp4":
            stale.unlink()
    (base / "seo.json").write_text(json.dumps(seo, indent=2, ensure_ascii=False))
    p = seo.get("primary") or {}
    log(f"primary keyword: {p.get('phrase')!r}; secondary: "
        f"{[e['phrase'] for e in seo['secondary']]}")
    log(f"wrote {base / 'seo.json'} ({seo['lookups']} autocomplete lookups)")
    print(json.dumps({"primary": p.get("phrase"),
                      "secondary": [e["phrase"] for e in seo["secondary"]],
                      "upload_file": seo["upload_file"],
                      "todo": [c["check"] for c in seo["checks"] if c["status"] != "ok"]},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
