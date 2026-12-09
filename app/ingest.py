"""Ingest a PDF into the library: one entry per page with the real PDF page number.

  python ingest.py --pdf report.pdf --company "Example Ltd" --fy FY2025 --doc "Annual Report FY2025" [--url https://...] [--key AP-FY25-AR]

Page numbers are PDF page numbers (what the viewer shows). `printed` holds the page number printed on the page,
when one is detected. Pages with no extractable text are counted as empty and need OCR; they are never guessed.
Every ingest is logged to library/fetch_log.csv with a SHA-256 fingerprint. Re-ingesting an identical file is skipped.
"""
import argparse
import csv
import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pymupdf

import library as lib
from document_layout import extract_page


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm_line(s):
    """Line with digits and separators removed, so 'Annual Report | 65' and 'Annual Report | 66' match."""
    return re.sub(r"[\d| \s\-–—]+", " ", s).strip().lower()


def running_lines(page_texts, share=0.2):
    """Lines (as _norm_line) that repeat on at least `share` of pages: running headers and footers."""
    from collections import Counter
    c = Counter()
    for t in page_texts:
        seen = {_norm_line(l) for l in t.splitlines()[:4] + t.splitlines()[-3:] if l.strip()}
        c.update(seen)
    cut = max(3, share * len(page_texts))
    return {k for k, v in c.items() if v >= cut}


def heading_of(text, skip=frozenset()):
    """First line that looks like a title: has letters, 3 to 90 chars, not a running header."""
    for line in text.splitlines():
        s = line.strip()
        if 3 <= len(s) <= 90 and re.search(r"[A-Za-z]{3}", s) and _norm_line(s) not in skip:
            return s
    return ""


def printed_page(text):
    """A bare number on the first or last non-empty line, if there is one."""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    for cand in (lines[-1:] + lines[:1]):
        if re.fullmatch(r"\d{1,4}", cand):
            return int(cand)
    return None


def already_logged(digest):
    if lib.FETCH_LOG.exists():
        with open(lib.FETCH_LOG, encoding="utf-8", newline="") as f:
            return any(r["sha256"] == digest for r in csv.DictReader(f))
    return False


def company_prefix(company, symbol=""):
    """The document-key prefix for a company, the same one every time: the prefix its documents already use in the
    library (HUL for Hindustan Unilever, set by hand earlier), else its NSE symbol from companies.json, else initials.
    Before, 'Hindustan Unilever' gave HU- while its results were HUL-, so approvals and chat missed the new report."""
    ini = lambda s: "".join(w[0] for w in re.findall(r"[A-Za-z0-9]+", s) if w.lower() not in ("ltd", "limited"))[:5].upper()
    norm = lambda n: re.sub(r"[^a-z0-9]", "", re.sub(r"(?<![a-z])(limited|ltd|pvt|private)(?![a-z])", "", n.lower()))
    want = norm(company)
    seen = {}
    if lib.ENTRIES.exists():
        for f in sorted(lib.ENTRIES.glob("*.jsonl")):
            try:
                with open(f, encoding="utf-8") as fh:
                    first = json.loads(fh.readline() or "{}")
            except (OSError, ValueError):
                continue
            if norm(str(first.get("company", ""))) == want:
                seen.setdefault(f.stem.split("-FY")[0].split("-Q")[0], 0)
    if seen:
        return sorted(seen, key=lambda k: (len(k) < 3, -len(k)))[0] if len(seen) > 1 else next(iter(seen))
    try:
        import factors as fx
        for name, c in (fx.companies_cfg() or {}).items():
            if norm(name) == want or want in {norm(a) for a in c.get("aliases", [])}:
                sym = re.sub(r"\.(NS|BO)$", "", c.get("symbol", ""))
                if re.fullmatch(r"[A-Za-z0-9&]{2,20}", sym):
                    return sym.upper().replace("&", "")
    except Exception:  # noqa: BLE001
        pass
    return re.sub(r"[^A-Z0-9]", "", symbol.upper()) or ini(company)   # the NSE symbol is unique; initials are not (Infosys and ITC were both I-)


def auto_key(company, fy, doc, symbol=""):
    """Short readable document key, e.g. 'Asian Paints', 'FY2025', 'Annual Report' -> 'ASIANPAINT-FY2025-AR'
    (prefix: see company_prefix, so the same company always gets the same one)."""
    ini = lambda s: "".join(w[0] for w in re.findall(r"[A-Za-z0-9]+", s) if w.lower() not in ("ltd", "limited"))[:5].upper()
    return f"{company_prefix(company, symbol)}-{lib.slug(fy).upper()}-{ini(doc)}"


def ingest(pdf, company, fy, doc, url="", key="", refresh=False, progress=None, text_only=False):
    """text_only: plain page text only (about 0.05 s a page instead of 4-15 s), enough to cite doc + page in chat;
    each page row says read="text" so a full table read can be queued later (queue_full_reads.py)."""
    pdf = Path(pdf)
    digest = sha256(pdf)
    logged = []
    if lib.FETCH_LOG.exists():
        with open(lib.FETCH_LOG, encoding="utf-8", newline="") as f:
            logged = list(csv.DictReader(f))
    old = next((r for r in logged if r["sha256"] == digest), None)
    if old and not refresh:
        return {"skipped": True, "reason": "identical file already ingested", "sha256": digest, "doc_id": old["doc_id"]}
    doc_id = key or auto_key(company, fy, doc)
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", doc_id) or doc_id in (".", ".."):
        raise ValueError("Document key must contain only letters, numbers, dots, underscores or hyphens")
    if (lib.ENTRIES / f"{doc_id}.jsonl").exists() and not (refresh and old and old["doc_id"] == doc_id):
        return {"skipped": True, "reason": f"key {doc_id} already used by a different file; pass --key",
                "sha256": digest}
    lib.ENTRIES.mkdir(parents=True, exist_ok=True)
    originals = lib.LIB / "originals"
    originals.mkdir(parents=True, exist_ok=True)
    original = originals / f"{doc_id}.pdf"
    if original.resolve() != pdf.resolve():
        shutil.copyfile(pdf, original)
    rows, empty = [], []
    with pymupdf.open(pdf) as d:
        n = d.page_count
        pages = []
        for i, p in enumerate(d, start=1):
            if text_only:
                t = p.get_text()
                pages.append((i, {"text": t, "raw_text": t, "read": "text"}))
            else:
                pages.append((i, {**extract_page(p), "read": "full"}))
            if progress and (i % 10 == 0 or i == n):
                progress(i, n)
    skip = running_lines([p["raw_text"] for _, p in pages if len(p["raw_text"]) >= 40])
    for i, layout in pages:
        text = layout["text"]
        if len(text) < 40:
            empty.append(i)
        rows.append({"id": f"{doc_id}-p{i}", "company": company, "fy": fy, "doc": doc, "page": i,
                     "printed": printed_page(layout["raw_text"]), "heading": heading_of(layout["raw_text"], skip), **layout})
    (lib.ENTRIES / f"{doc_id}.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    new = not lib.FETCH_LOG.exists()
    with open(lib.FETCH_LOG, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["url", "fetched_at", "file", "sha256", "doc_id", "pages", "empty_pages"])
        w.writerow([url, datetime.now(timezone.utc).isoformat(timespec="seconds"), pdf.name, digest, doc_id, n,
                    " ".join(map(str, empty))])
    lib.build_index()
    import fetchlog
    fetchlog.register(pdf, "library-ingest", url, "person:ingest", company=company, title=doc)
    fetchlog.register(lib.ENTRIES / f"{doc_id}.jsonl", "library-ingest", url, "person:ingest", company=company,
                      title=f"{doc} (pages)")
    return {"skipped": False, "doc_id": doc_id, "pages": n, "entries": len(rows), "empty_pages": empty,
            "sha256": digest}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--company", required=True)
    ap.add_argument("--fy", required=True)
    ap.add_argument("--doc", required=True)
    ap.add_argument("--url", default="")
    ap.add_argument("--key", default="", help="short document key, e.g. AP-FY25-AR (default: derived)")
    a = ap.parse_args()
    r = ingest(a.pdf, a.company, a.fy, a.doc, a.url, a.key)
    if r["skipped"]:
        print("Skipped:", r["reason"])
    else:
        print(f"Ingested {r['doc_id']}: {r['entries']} of {r['pages']} pages have text.")
        if r["empty_pages"]:
            print(f"  {len(r['empty_pages'])} page(s) have no text and need OCR: {r['empty_pages'][:20]}")
        print("  Index rebuilt. Fetch log updated.")
