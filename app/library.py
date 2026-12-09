"""Library: page-numbered entries, a title + one-line-summary index, and entry lookup.

Layout (all under library/):
  entries/<doc_id>.jsonl   one line per PDF page: id, company, fy, doc, page, printed, heading, text
  index.json               [{id, company, fy, doc, page, title, summary}] built from headers
  fetch_log.csv            url, fetched_at, file, sha256, doc_id, pages, empty_pages
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).parent


def _lib():
    import factors
    return factors.settings()["library"]


LIB = _lib()
ENTRIES = LIB / "entries"
INDEX = LIB / "index.json"
FETCH_LOG = LIB / "fetch_log.csv"

STOP = set("the a an of and or to in for on is are was were by with as at from that this it its be has have had "
           "what why how did does do which who when where into than their there these those not but if about "
           "year years company limited ltd".split())


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def load_entries():
    """All entries as a dict id -> entry."""
    out = {}
    if ENTRIES.exists():
        for f in sorted(ENTRIES.glob("*.jsonl")):
            for line in f.read_text(encoding="utf-8").split("\n"):   # not splitlines(): page text can hold U+2028 etc.
                if line.strip():
                    e = json.loads(line)
                    out[e["id"]] = e
    return out


def load_index():
    return json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else []


def build_index(entries=None):
    """Title + one-line summary per entry, built from the page's own header. Returns the index list."""
    entries = entries if entries is not None else load_entries()
    idx = []
    for e in entries.values():
        body = re.sub(r"\s+", " ", e["text"].replace(e["heading"], "", 1)).strip()
        idx.append({
            "id": e["id"], "company": e["company"], "fy": e["fy"], "doc": e["doc"], "page": e["page"],
            "title": e["heading"] or f"{e['doc']} p.{e['page']}",
            "summary": body[:160],
        })
    idx.sort(key=lambda r: (r["company"], r["fy"], r["doc"], r["page"]))
    LIB.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(idx, ensure_ascii=False, indent=1), encoding="utf-8")
    return idx


def index_text(company=None, fy=None):
    """The index as compact text for the cached prompt: id | doc p.N | title | summary."""
    rows = [r for r in load_index()
            if (not company or r["company"] == company) and (not fy or r["fy"] == fy)]
    return "\n".join(f"{r['id']} | {r['title'][:60]} | {r['summary'][:80]}" for r in rows)


def get_entries(ids):
    """Full original entries for the ids the picker chose. Unknown ids are dropped and reported."""
    all_ = load_entries()
    found = [all_[i] for i in ids if i in all_]
    missing = [i for i in ids if i not in all_]
    return found, missing


def companies():
    return sorted({r["company"] for r in load_index()})


def _tokens(s):
    return [t for t in re.findall(r"[a-z0-9]+", s.lower()) if t not in STOP and len(t) > 1]


def keyword_pick(question, company=None, k=8):
    """Fallback picker (no model): rank index rows by words shared with the question. Returns ids."""
    q = set(_tokens(question))
    scored = []
    for r in load_index():
        if company and r["company"] != company:
            continue
        words = set(_tokens(r["title"] + " " + r["summary"]))
        scored.append((len(q & words), -r["page"], r["id"]))
    scored.sort(reverse=True)
    return [i for s, _, i in scored[:k] if s > 0]
