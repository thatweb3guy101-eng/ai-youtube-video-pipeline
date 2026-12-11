#!/usr/bin/env python3
"""Suggest hashtags and build a YouTube upload kit from the transcript.

Writes, next to the manifest:
  publish.json       ranked hashtag/keyword candidates, chapters, warnings
  youtube_upload.md  ready-to-fill upload sheet: title ideas, description with
                     chapters + credits + hashtags, a Tags-field line, thumbnails

Hashtag candidates come from the narration: repeated two-word phrases
("cash flow"), names ("Bethlehem Steel"), frequent content words, and words in
chapter titles. Claude (publish-kit skill) then picks the final set and writes
the title/description; anything set in manifest `publish.hashtags` is used as-is.

Example:
  python3 suggest_tags.py --manifest my-video/manifest.json
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import load_manifest, log, resolve  # noqa: E402
from transcribe import STOPWORDS  # noqa: E402

EXTRA_STOP = set("""
also around another anything away back called comes doing done else enough every everything
first going half here last little long look means might much nothing often once other
people place point really since single someone something still story take takes talk
talked tell then there these thing those three times today told took twice under used
using whole without years year days week weeks month months moment instead inside
almost always become becomes became actually maybe perhaps suddenly simply exactly
""".split())
STOP = STOPWORDS | EXTRA_STOP
GENERIC = {"video", "channel", "subscribe", "watching", "thank", "thanks", "like", "next",
           "company", "companies", "building", "buildings", "cost", "costs", "american",
           "products", "product", "number", "numbers", "world", "part", "parts", "order",
           "orders", "work", "make", "makes", "making", "price", "prices", "money"}


def words_of(text: str) -> list[str]:
    return re.findall(r"[A-Za-z][A-Za-z'’-]*[A-Za-z]|[A-Za-z]", text)


def is_content(w: str) -> bool:
    lw = w.lower().strip("'’-")
    return len(lw) >= 4 and lw not in STOP and lw not in GENERIC and not lw.endswith("'s")


def hashtag(phrase: str) -> str:
    parts = re.findall(r"[A-Za-z0-9]+", phrase)
    tag = "".join(p if p.isupper() and len(p) > 1 else p[:1].upper() + p[1:].lower()
                  for p in parts)
    return "#" + tag[:30]


def fmt_ts(s: float) -> str:
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def candidates(text: str, boost_words: set[str], n: int = 25) -> list[dict]:
    sentences = re.split(r"(?<=[.!?])\s+", text)
    uni, bi, tri, names = Counter(), Counter(), Counter(), Counter()
    for sent in sentences:
        ws = words_of(sent)
        for i, w in enumerate(ws):
            if is_content(w):
                uni[w.lower()] += 1
            if i + 1 < len(ws) and is_content(w) and is_content(ws[i + 1]):
                bi[f"{w.lower()} {ws[i + 1].lower()}"] += 1
                if i + 2 < len(ws) and is_content(ws[i + 2]):
                    tri[f"{w.lower()} {ws[i + 1].lower()} {ws[i + 2].lower()}"] += 1
        # capitalised runs not at sentence start: names, companies, places
        run = []
        for i, w in enumerate(ws + ["."]):
            if (i > 0 and w[:1].isupper() and w.lower() not in STOP
                    and w.lower() not in GENERIC and len(w) > 1):
                run.append(w)
            else:
                if run:
                    names[" ".join(run)] += 1
                run = []
    scored = {}
    for phrase, c in bi.items():
        if c >= 2:
            scored[phrase] = c * 3.0
    for phrase, c in tri.items():
        if c >= 2:
            scored[phrase] = c * 4.0
            for sub_ in (" ".join(phrase.split()[:2]), " ".join(phrase.split()[1:])):
                if bi.get(sub_, 0) <= c:  # the pair only occurs inside the triple
                    scored.pop(sub_, None)
    for phrase, c in names.items():
        if c >= 2 or len(phrase.split()) > 1:
            scored[phrase] = max(scored.get(phrase, 0), c * 2.5)
    for w, c in uni.items():
        if c >= 3:
            scored[w] = max(scored.get(w, 0), float(c))
    for k in list(scored):
        if any(b in boost_words for b in k.lower().split()):
            scored[k] *= 1.5
    # drop single words already covered by a stronger phrase containing them
    ranked = sorted(scored.items(), key=lambda kv: -kv[1])
    out, seen_tags = [], set()
    for phrase, sc in ranked:
        if " " not in phrase and any(phrase in p.lower().split() and s >= sc
                                     for p, s in ranked if " " in p):
            continue
        if phrase in scored and any(phrase in p and p != phrase and scored.get(p, 0) >= sc
                                    for p in scored if p.count(" ") > phrase.count(" ")):
            continue
        tag = hashtag(phrase)
        if tag.lower() in seen_tags or len(tag) < 4:
            continue
        seen_tags.add(tag.lower())
        out.append({"hashtag": tag, "phrase": phrase, "score": round(sc, 1)})
        if len(out) >= n:
            break
    return out


def chapters(m: dict) -> tuple[list[dict], list[str]]:
    warn = []
    titled = [b for b in sorted(m["beats"], key=lambda b: b["start"]) if b.get("title")]
    if not titled:
        return [], ["no beat has a `title`, so no chapters (YouTube needs ≥3)"]
    ch = [{"start": b["start"], "title": b["title"]} for b in titled]
    if ch[0]["start"] > 0.5:
        ch.insert(0, {"start": 0.0, "title": "Intro"})
    else:
        ch[0]["start"] = 0.0
    end = m.get("duration") or m["beats"][-1]["end"]
    keep = []
    for i, c in enumerate(ch):
        nxt = ch[i + 1]["start"] if i + 1 < len(ch) else end
        if nxt - c["start"] < 10 and i > 0:
            warn.append(f"chapter '{c['title']}' is under 10 s, merged into the previous one")
            continue
        keep.append(c)
    if len(keep) < 3:
        warn.append("fewer than 3 chapters: YouTube won't show chapters")
    for c in keep:
        c["timestamp"] = fmt_ts(c["start"])
    return keep, warn


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    ap.add_argument("--count", type=int, default=20, help="hashtag candidates to list")
    args = ap.parse_args()
    mpath = args.manifest.resolve()
    base = mpath.parent
    m = load_manifest(mpath)
    pub = m.get("publish") or {}

    text = " ".join(b.get("text", "") for b in m["beats"])
    boost = {w.lower() for b in m["beats"] if b.get("title") for w in words_of(b["title"])}
    boost |= {w.lower() for w in words_of(m.get("title") or "")}
    boost = {w for w in boost if is_content(w)}
    cands = candidates(text, boost, args.count)
    chosen = pub.get("hashtags") or [c["hashtag"] for c in cands[:3]]
    chosen = [h if h.startswith("#") else "#" + h for h in chosen][:15]
    chs, warnings = chapters(m)

    seo_path = base / "seo.json"
    seo = json.loads(seo_path.read_text()) if seo_path.exists() else {}
    tag_src = []
    if seo.get("primary"):
        tag_src.append(seo["primary"]["phrase"])
    tag_src += [e["phrase"] for e in seo.get("secondary", [])]
    tag_src += seo.get("related_searches", [])
    tag_src += [c["phrase"].lower() for c in cands]
    tags_field, total = [], 0
    for t in tag_src:  # YouTube Studio "Tags": comma separated, ≤ 500 characters
        t = t.lower()
        if t in tags_field:
            continue
        if total + len(t) + 2 > 500:
            break
        tags_field.append(t)
        total += len(t) + 2

    attr_path = base / "attributions.txt"
    credits = attr_path.read_text().strip() if attr_path.exists() else ""
    credit_lines = [ln for ln in credits.splitlines() if ln.startswith("- ")]
    thumbs = sorted(p.name for p in base.glob("thumbnail*.jpg"))
    out_video = resolve(base, m.get("output", "output.mp4"))

    data = {"title": m.get("title"), "hashtags": chosen, "hashtag_candidates": cands,
            "tags_field": tags_field, "chapters": chs, "warnings": warnings,
            "thumbnails": thumbs,
            "video": out_video.name if out_video and out_video.exists() else None}
    (base / "publish.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))

    titles = pub.get("title_ideas") or []
    hook = pub.get("description") or ""
    md = [f"# YouTube upload kit: {m.get('title', '')}", ""]
    md += ["## Video", f"`{data['video'] or 'output.mp4 (not rendered yet)'}`", ""]
    if seo.get("primary"):
        md += ["## SEO keywords", "",
               f"- **Primary:** {seo['primary']['phrase']} (put it in the title's first 60 "
               "characters, the description's first sentence, and say it in the first 30 s)",
               "- **Secondary:** " + ", ".join(e["phrase"] for e in seo.get("secondary", [])),
               "- **What people search (YouTube autocomplete):** "
               + ", ".join(seo.get("related_searches", [])[:12]), ""]
        if seo.get("upload_file"):
            md += [f"Upload `{seo['upload_file']}` (same video, keyword file name).", ""]
    md += ["## Title ideas (≤ 70 characters)"]
    md += [f"- {t}" for t in titles] or ["- <!-- TODO(claude): 3 title options -->"]
    md += ["", "## Description (paste into YouTube)", "", "```"]
    md += [hook or "<!-- TODO(claude): 2–3 sentence hook + what the viewer will learn -->", ""]
    if chs:
        md += ["Chapters:"] + [f"{c['timestamp']} {c['title']}" for c in chs] + [""]
    if credit_lines:
        md += ["Footage & images:"] + credit_lines + [""]
    md += [" ".join(chosen), "```", ""]
    md += ["## Hashtags",
           "The first 3 hashtags in the description appear above the title. "
           "More than 15 makes YouTube ignore all of them.", "",
           "Chosen: " + " ".join(chosen), "",
           "Candidates (ranked): " + " ".join(c["hashtag"] for c in cands), ""]
    md += ["## Tags field (YouTube Studio → Details → Tags)", "", ", ".join(tags_field), ""]
    md += ["## Thumbnail", ""]
    md += [f"- `{t}`" for t in thumbs] or ["- (none yet: run thumbnail.py)"]
    md += ["", "Upload `thumbnail.jpg` (1280×720, < 2 MB) under Details → Thumbnail.", ""]
    md += ["## Captions", "",
           "Upload `captions.srt` under Subtitles (better for search than burned-in text).", ""]
    if seo.get("checks"):
        icon = {"ok": "✅", "warn": "⚠️", "todo": "📝"}
        md += ["## SEO checklist", ""]
        md += [f"- {icon.get(c['status'], '-')} **{c['check']}**: {c['detail']}"
               for c in seo["checks"]]
        md += ["", "Run seo.py again after editing the publish fields to refresh this list.", ""]
    if warnings:
        md += ["## Warnings", ""] + [f"- {w}" for w in warnings] + [""]
    (base / "youtube_upload.md").write_text("\n".join(md))
    log(f"wrote {base / 'publish.json'} and {base / 'youtube_upload.md'}")
    print(json.dumps({"hashtags": chosen, "candidates": [c["hashtag"] for c in cands],
                      "chapters": len(chs), "warnings": warnings}, ensure_ascii=False))


if __name__ == "__main__":
    main()
