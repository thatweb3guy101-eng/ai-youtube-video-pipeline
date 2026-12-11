#!/usr/bin/env python3
"""Review the media chosen for every beat of manifest.json.

Modes (combine freely):
  --summary          compact table on stdout (default if no mode is given)
  --sheets           review/sheet_01.png ... contact sheets of the chosen media
  --html             review/index.html: thumbnails, narration, alternatives;
                     click to pick, edit query/title/override, then "Download changes"
  --serve [PORT]     like --html, plus a local server whose "Save" button writes
                     straight into manifest.json (http://127.0.0.1:8765/review/)
  --apply FILE       apply a changes file downloaded from the review page

After changes: run fetch_media.py (new queries are searched automatically, new
picks downloaded), then render_video.py (only changed beats are re-rendered).
"""
from __future__ import annotations

import argparse
import functools
import hashlib
import html
import http.server
import json
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import chosen_asset, die, load_manifest, log, probe, resolve, save_manifest  # noqa: E402

EDITABLE = {"selected", "query", "media_type", "title", "override", "clip_start", "motion",
            "notes"}
TW, TH = 480, 270  # thumbnail size


def fmt_t(s: float) -> str:
    return f"{int(s // 60)}:{s % 60:04.1f}"


def short(s, n):
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


# ---------------------------------------------------------------- summary

def summary(m: dict) -> str:
    rows = ["id    time         dur  type  src        query                      | pick"
            "                                  | narration"]
    flags_total = {"card": 0, "share_alike": 0, "looped": 0, "low": 0}
    for b in m["beats"]:
        a = chosen_asset(b)
        dur = b["end"] - b["start"]
        if a:
            kind = a.get("type", "file")[:5]
            src = a.get("source", "local")[:9]
            pick = short(a.get("title") or Path(a.get("path", "")).name, 36)
            flags = []
            if a.get("relevance") is not None and a["relevance"] < 0.34:
                flags.append("LOW")
                flags_total["low"] += 1
            if a.get("share_alike"):
                flags.append("SA")
                flags_total["share_alike"] += 1
            if a.get("type") == "video" and a.get("duration") and a["duration"] < dur:
                flags.append("loop")
                flags_total["looped"] += 1
            if flags:
                pick += " [" + ",".join(flags) + "]"
        else:
            kind, src, pick = "-", "-", "(TEXT CARD: no media)"
            flags_total["card"] += 1
        title = f" «{b['title']}»" if b.get("title") else ""
        rows.append(f"{b['id']:5} {fmt_t(b['start']):>6}-{fmt_t(b['end']):<6} {dur:4.1f} "
                    f"{kind:5} {src:10} {short(b.get('query'), 26):26} | {pick:37} | "
                    f"{short(b.get('text'), 70)}{title}")
    rows.append(f"\n{len(m['beats'])} beats; text cards: {flags_total['card']}, "
                f"low relevance: {flags_total['low']}, "
                f"share-alike: {flags_total['share_alike']}, looped clips: {flags_total['looped']}")
    return "\n".join(rows)


# ---------------------------------------------------------------- thumbnails

def thumb_for(base: Path, beat: dict, out_dir: Path) -> Path:
    """A 480x270 frame of the beat's chosen media (cached by file fingerprint)."""
    a = chosen_asset(beat)
    path = resolve(base, a.get("path")) if a else None
    if path and path.exists():
        st = path.stat()
        key = hashlib.sha1(f"{path}|{st.st_size}|{st.st_mtime}|{beat.get('clip_start', 0)}"
                           .encode()).hexdigest()[:12]
    else:
        path, key = None, "card"
    out = out_dir / f"{beat['id']}_{key}.jpg"
    if out.exists():
        return out
    vf = (f"scale={TW}:{TH}:force_original_aspect_ratio=increase,crop={TW}:{TH}")
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error"]
    if path is None:
        cmd += ["-f", "lavfi", "-i", f"color=c=0x374151:s={TW}x{TH}"]
    else:
        info = probe(path)
        if not info["is_image"]:
            t = float(beat.get("clip_start") or 0) + min(1.0, (info["duration"] or 2) / 2)
            cmd += ["-ss", f"{t:.2f}"]
        cmd += ["-i", str(path)]
    subprocess.run(cmd + ["-frames:v", "1", "-vf", vf, "-q:v", "4", str(out)],
                   capture_output=True)
    return out


def make_thumbs(base: Path, m: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=4) as ex:
        res = list(ex.map(lambda b: thumb_for(base, b, out_dir), m["beats"]))
    return {b["id"]: p for b, p in zip(m["beats"], res)}


def make_sheets(base: Path, m: dict, review: Path, per_sheet: int = 12,
                only: set[str] | None = None) -> list[Path]:
    thumbs = make_thumbs(base, m, review / "thumbs")
    lab_dir = review / "labels"
    lab_dir.mkdir(parents=True, exist_ok=True)
    sheets = []
    beats = [b for b in m["beats"] if not only or b["id"] in only]
    prefix = "recheck" if only else "sheet"
    for s in range(0, len(beats), per_sheet):
        chunk = beats[s:s + per_sheet]
        cells = []
        for b in chunk:
            a = chosen_asset(b)
            pick = (a.get("title") or Path(a.get("path", "")).name) if a else "TEXT CARD"
            label = (f"{b['id']}  {fmt_t(b['start'])}  q: {short(b.get('query'), 30)}\n"
                     + textwrap.fill(short(b.get("text"), 110), 56) + "\n"
                     + f"pick: {short(pick, 50)}")
            lf = lab_dir / f"{b['id']}.txt"
            lf.write_text(label)
            cell = lab_dir / f"{b['id']}_cell.png"
            subprocess.run(
                ["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                 "-i", str(thumbs[b["id"]]), "-vf",
                 f"pad={TW}:{TH + 92}:0:0:color=0x111827,"
                 f"drawtext=textfile='{lf.name}':expansion=none:fontcolor=white:fontsize=15:"
                 f"line_spacing=4:x=8:y={TH + 8}", "-frames:v", "1", cell.name],
                cwd=lab_dir, capture_output=True)
            cells.append(cell)
        blank = lab_dir / "_blank.png"
        if not blank.exists():
            subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                            "-f", "lavfi", "-i", f"color=c=0x111827:s={TW}x{TH + 92}",
                            "-frames:v", "1", str(blank)], capture_output=True, check=True)
        while len(cells) % 4:
            cells.append(blank)  # fill the last grid row
        cols = 4
        sheet = review / f"{prefix}_{s // per_sheet + 1:02d}.png"
        inputs = sum((["-i", str(c)] for c in cells), [])
        n = len(cells)
        stack = "".join(f"[{i}:v]" for i in range(n))
        layout = "|".join(f"{(i % cols) * TW}_{(i // cols) * (TH + 92)}" for i in range(n))
        subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-y", "-loglevel", "error",
                        *inputs, "-filter_complex",
                        f"{stack}xstack=inputs={n}:layout={layout}", "-frames:v", "1",
                        str(sheet)], capture_output=True, check=True)
        sheets.append(sheet)
        log(f"wrote {sheet}  ({chunk[0]['id']}–{chunk[-1]['id']})")
    return sheets


# ---------------------------------------------------------------- html

PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Review: __TITLE__</title>
<style>
:root{--bg:#f6f7f9;--card:#fff;--ink:#14171c;--mute:#5d6673;--line:#e3e6ea;--acc:#2563eb;--warn:#b45309}
@media(prefers-color-scheme:dark){:root{--bg:#0f1115;--card:#181b21;--ink:#e8eaee;--mute:#9aa3ae;--line:#2a2f37;--acc:#60a5fa;--warn:#f59e0b}}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--ink)}
header{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line);padding:10px 20px;display:flex;gap:12px;align-items:center;flex-wrap:wrap}
header h1{font-size:16px;margin:0 12px 0 0}header .stat{color:var(--mute)}
button{font:inherit;padding:6px 12px;border-radius:6px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}
button.primary{background:var(--acc);border-color:var(--acc);color:#fff}button:disabled{opacity:.5;cursor:default}
main{max-width:1280px;margin:0 auto;padding:16px 20px 80px}
.beat{display:grid;grid-template-columns:150px 1fr 300px;gap:16px;background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px;margin-bottom:12px}
.beat.changed{outline:2px solid var(--acc)}.beat.card{border-left:4px solid var(--warn)}
.meta{color:var(--mute);font-size:13px}.meta b{color:var(--ink);font-size:15px;display:block}
.chapter{color:var(--acc);font-weight:600;margin-top:6px}
.text{font-size:15px}.fields{display:grid;grid-template-columns:auto 1fr;gap:4px 8px;margin-top:10px;font-size:13px;align-items:center}
.fields input,.fields select{font:inherit;padding:4px 6px;border:1px solid var(--line);border-radius:5px;background:var(--bg);color:var(--ink);width:100%}
.pick img,.pick video{width:300px;height:169px;object-fit:cover;border-radius:6px;background:#000;display:block}
.pick .cap{font-size:12px;color:var(--mute);margin-top:4px;word-break:break-word}
.cands{grid-column:1/-1;display:flex;gap:8px;overflow-x:auto;padding-top:4px}
.cand{flex:0 0 160px;width:160px;min-width:0;border:2px solid transparent;border-radius:6px;cursor:pointer;font-size:11px;color:var(--mute);background:var(--bg)}
.cand.sel{border-color:var(--acc)}.cand img,.cand .noimg{width:156px;height:88px;object-fit:cover;display:block;border-radius:4px 4px 0 0;background:#333}.cand .noimg{display:flex;align-items:center;justify-content:center;color:#aaa;padding:0}
.cand div{padding:3px 5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.tag{display:inline-block;padding:0 5px;border-radius:4px;background:var(--line);color:var(--ink);margin-right:3px}
.sa{color:var(--warn)}.hide{display:none}
</style></head><body>
<header><h1>__TITLE__</h1><span class="stat" id="stat"></span>
<label><input type="checkbox" id="onlyWeak"> only text cards / flagged</label>
<span style="flex:1"></span>
<button id="dl">Download changes</button><button id="save" class="primary hide">Save to manifest</button></header>
<main id="list"></main>
<script>
const DATA = __DATA__;
const changes = {};
const $ = (t, a = {}, ...kids) => { const e = document.createElement(t);
  for (const [k, v] of Object.entries(a)) k === 'class' ? e.className = v : k.startsWith('on') ? e[k] = v : e.setAttribute(k, v);
  kids.flat().forEach(k => e.append(k)); return e; };
const fmt = s => `${Math.floor(s/60)}:${(s%60).toFixed(1).padStart(4,'0')}`;
function set(id, k, v) { (changes[id] ??= {})[k] = v; document.getElementById(id).classList.add('changed'); stat(); }
function stat() { const n = Object.keys(changes).length;
  document.getElementById('stat').textContent = `${DATA.beats.length} beats · ${DATA.beats.filter(b=>!b.pick).length} text cards · ${n} changed`; }
function render() {
  const list = document.getElementById('list'); list.replaceChildren();
  for (const b of DATA.beats) {
    const flagged = !b.pick || b.pick.share_alike || (b.pick.relevance ?? 1) < 0.34;
    const row = $('section', {id: b.id, class: 'beat' + (b.pick ? '' : ' card') + (changes[b.id] ? ' changed' : ''), 'data-flag': flagged ? 1 : 0});
    const meta = $('div', {class: 'meta'}, $('b', {}, b.id), `${fmt(b.start)} – ${fmt(b.end)}`, $('br'), `${(b.end-b.start).toFixed(1)}s`);
    if (b.title) meta.append($('div', {class: 'chapter'}, '§ ' + b.title));
    const f = (label, key, val, el) => { const inp = el || $('input', {value: val ?? ''});
      inp.onchange = () => set(b.id, key, inp.value); return [$('label', {}, label), inp]; };
    const mt = $('select', {}, ...['any','video','image'].map(o => { const op = $('option', {value:o}, o); if (o === b.media_type) op.selected = true; return op; }));
    const mo = $('select', {}, ...['auto','in','out','left','right','none'].map(o => { const op = $('option', {value:o}, o); if (o === (b.motion||'auto')) op.selected = true; return op; }));
    const fields = $('div', {class: 'fields'}, f('query', 'query', b.query), f('type', 'media_type', null, mt),
      f('chapter title', 'title', b.title), f('own file', 'override', b.override_path), f('clip start (s)', 'clip_start', b.clip_start), f('still motion', 'motion', null, mo));
    const mid = $('div', {}, $('div', {class: 'text'}, b.text), fields);
    const pick = $('div', {class: 'pick'});
    if (b.pick && b.pick.local && b.pick.type === 'video') pick.append($('video', {src: b.pick.local, poster: b.thumb, preload: 'none', controls: ''}));
    else pick.append($('img', {src: b.thumb, loading: 'lazy'}));
    const capText = !b.pick ? 'No media: renders as a text card'
      : b.pick.source === 'local' ? `Your file — ${b.pick.title}`
      : [b.pick.source, b.pick.type, b.pick.license].filter(Boolean).join(' · ') + ` — ${b.pick.title}`;
    pick.append($('div', {class: 'cap'}, capText,
      b.pick && b.pick.page ? [' ', $('a', {href: b.pick.page, target: '_blank'}, 'source')] : []));
    const cands = $('div', {class: 'cands'}, ...b.candidates.map((c, i) => {
      const el = $('div', {class: 'cand' + (i === b.selected ? ' sel' : ''), title: c.title,
        onclick: () => { row.querySelectorAll('.cand').forEach(x => x.classList.remove('sel')); el.classList.add('sel'); set(b.id, 'selected', i); }},
        c.preview ? $('img', {src: c.preview, loading: 'lazy', referrerpolicy: 'no-referrer',
          onerror: function () { this.replaceWith($('div', {class: 'noimg'}, 'no preview')); }})
          : $('div', {class: 'noimg'}, 'no preview'),
        $('div', {}, $('span', {class: 'tag'}, c.type), c.source, c.share_alike ? $('span', {class: 'sa'}, ' SA') : ''),
        $('div', {}, c.title));
      return el; }));
    row.append(meta, mid, pick, cands); list.append(row);
  }
  stat(); filter();
}
function filter() { const on = document.getElementById('onlyWeak').checked;
  document.querySelectorAll('.beat').forEach(r => r.classList.toggle('hide', on && r.dataset.flag !== '1')); }
document.getElementById('onlyWeak').onchange = filter;
document.getElementById('dl').onclick = () => { const a = $('a', {href: URL.createObjectURL(new Blob([JSON.stringify(changes, null, 2)], {type: 'application/json'})), download: 'review-changes.json'}); a.click(); };
if (location.protocol.startsWith('http')) { const s = document.getElementById('save'); s.classList.remove('hide');
  s.onclick = async () => { s.disabled = true; const r = await fetch('/api/save', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(changes)});
    const j = await r.json(); s.disabled = false; alert(j.message || j.error); if (r.ok) { for (const k in changes) delete changes[k]; location.reload(); } }; }
render();
</script></body></html>"""


def page_data(base: Path, m: dict, review: Path) -> dict:
    thumbs = make_thumbs(base, m, review / "thumbs")
    beats = []
    for b in m["beats"]:
        a = chosen_asset(b)
        pick = None
        if a:
            local = resolve(base, a.get("path"))
            pick = {k: a.get(k) for k in ("source", "type", "license", "title", "page",
                                          "share_alike", "relevance")}
            pick["title"] = pick["title"] or (Path(a["path"]).name if a.get("path") else "")
            pick["local"] = (Path("..") / local.relative_to(base)).as_posix() \
                if local and local.exists() and local.is_relative_to(base) else None
        ov = b.get("override")
        beats.append({
            "id": b["id"], "start": b["start"], "end": b["end"], "text": b.get("text", ""),
            "title": b.get("title") or "", "query": b.get("query", ""),
            "media_type": b.get("media_type", "any"), "motion": b.get("motion", "auto"),
            "clip_start": b.get("clip_start", 0), "selected": b.get("selected"),
            "override_path": (ov.get("path") if isinstance(ov, dict) else ov) or "",
            "thumb": "thumbs/" + thumbs[b["id"]].name, "pick": pick,
            "candidates": [{k: c.get(k) for k in ("source", "type", "title", "preview",
                                                  "license", "share_alike")}
                           for c in b.get("candidates") or []],
        })
    return {"title": m.get("title", ""), "beats": beats}


def write_html(base: Path, m: dict, review: Path) -> Path:
    data = page_data(base, m, review)
    out = review / "index.html"
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    out.write_text(PAGE.replace("__TITLE__", html.escape(data["title"] or "video"))
                   .replace("__DATA__", blob))
    log(f"wrote {out}")
    return out


# ---------------------------------------------------------------- apply

def apply_changes(mpath: Path, changes: dict) -> str:
    m = load_manifest(mpath)
    by_id = {b["id"]: b for b in m["beats"]}
    requery, repick, notes = [], [], []
    for bid, ch in changes.items():
        b = by_id.get(bid)
        if not b or not isinstance(ch, dict):
            notes.append(f"unknown beat {bid}")
            continue
        for k, v in ch.items():
            if k not in EDITABLE:
                notes.append(f"{bid}: ignored field {k}")
                continue
            if k == "selected":
                v = int(v)
                if not 0 <= v < len(b.get("candidates") or []):
                    notes.append(f"{bid}: no candidate {v}")
                    continue
                b["selected"] = v
                b["override"] = None
                repick.append(bid)
            elif k == "query":
                if (v or "").strip() != (b.get("query") or ""):
                    b["query"], b["query_source"] = v.strip(), "user"
                    b["candidates"], b["selected"] = [], None  # fetch_media searches it again
                    requery.append(bid)
            elif k == "clip_start":
                b["clip_start"] = float(v or 0)
            elif k in ("title", "override", "notes"):
                b[k] = (v or "").strip() or None
            else:
                b[k] = v
    save_manifest(mpath, m)
    msg = f"applied changes to {len(changes)} beat(s)."
    if requery or repick:
        msg += (" Next: fetch_media.py --manifest manifest.json"
                f"{' --beats ' + ','.join(requery + repick)}"
                " (searches new queries, downloads new picks), then render_video.py.")
    if notes:
        msg += " Notes: " + "; ".join(notes)
    return msg


def serve(base: Path, mpath: Path, port: int):
    review_dir = base / "review"

    class Handler(http.server.SimpleHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            if self.path != "/api/save":
                self.send_error(404)
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                changes = json.loads(self.rfile.read(n) or b"{}")
                msg = apply_changes(mpath, changes)
                write_html(base, load_manifest(mpath), review_dir)
                body, code = {"message": msg}, 200
                log(msg)
            except Exception as e:  # noqa: BLE001
                body, code = {"error": str(e)}, 400
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    handler = functools.partial(Handler, directory=str(base))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    log(f"review page: http://127.0.0.1:{port}/review/  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--manifest", type=Path, default=Path("manifest.json"))
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--sheets", action="store_true")
    ap.add_argument("--per-sheet", type=int, default=12)
    ap.add_argument("--beats", help="with --sheets: only these beat ids (comma separated), "
                                    "written as review/recheck_NN.png")
    ap.add_argument("--html", action="store_true")
    ap.add_argument("--serve", nargs="?", const=8765, type=int, metavar="PORT")
    ap.add_argument("--apply", type=Path, metavar="FILE")
    args = ap.parse_args()
    mpath = args.manifest.resolve()
    base = mpath.parent
    review = base / "review"

    if args.apply:
        try:
            changes = json.loads(args.apply.read_text())
        except (OSError, json.JSONDecodeError) as e:
            die(f"cannot read {args.apply}: {e}")
        print(apply_changes(mpath, changes))
    m = load_manifest(mpath)
    if not (args.sheets or args.html or args.serve or args.apply) or args.summary:
        print(summary(m))
    if args.sheets:
        only = set(args.beats.split(",")) if args.beats else None
        for old in review.glob("recheck_*.png") if only else []:
            old.unlink()
        for s in make_sheets(base, m, review, args.per_sheet, only):
            print(s)
    if args.html or args.serve:
        write_html(base, m, review)
    if args.serve:
        serve(base, mpath, args.serve)


if __name__ == "__main__":
    main()
