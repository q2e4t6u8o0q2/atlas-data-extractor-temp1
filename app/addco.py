"""Add a company without Claude (crunch version, 7 Dec 2026).

Manan enters name, NSE symbol, aliases and an annual-report PDF (upload or https link) with the date it became
public. Code then: adds the company to data/companies.json -> ingest.py (pages) -> pdf_tables.py (candidate
figures) -> fincheck.py (code checks). The page shows each candidate beside its PDF page; a candidate passing every
check is approved in one click, a failing one shows why and needs a fix or a written reason.
Approved rows go to data/financials.csv + data/review/approvals.jsonl through pdf_tables.approve (same format as before).

Write paths are one function each (save_companies, register_report, pdf_tables.approve) so the shared data layer
(datalayer/) can take them over later. Nothing here is ever deleted: MarketModel needs delisted companies kept.
"""
import json
import re
import tempfile
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile

import factors as fx

router = APIRouter()
MAX_PDF = 120 * 1024 * 1024
SYMBOL = re.compile(r"^[A-Z0-9&-]{1,20}$")
FY = re.compile(r"^FY20\d{2}$")
UNITS = ("INR crore", "INR lakh", "INR million", "INR thousand")


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- companies.json

def save_companies(cfg):
    p = fx._data() / "companies.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(p)


def add_company(name, symbol, aliases=()):
    """Adds the company; keeps benchmark, macro and every other company. Same name + same symbol = no change."""
    name = re.sub(r"\s+", " ", (name or "")).strip()
    sym = (symbol or "").strip().upper().removesuffix(".NS")
    if len(name) < 2 or len(name) > 80:
        raise ValueError("Company name: 2 to 80 characters")
    if not SYMBOL.match(sym):
        raise ValueError("NSE symbol: capital letters, digits, & or - (e.g. TITAN)")
    sym += ".NS"
    al = sorted({a.strip().lower() for a in aliases if a and a.strip() and a.strip().lower() != name.lower()})
    cfg = fx.companies_cfg()
    cos = cfg.setdefault("companies", {})
    if name in cos:
        if cos[name].get("symbol") != sym:
            raise ValueError(f"{name} is already in Atlas with symbol {cos[name].get('symbol')}")
        new_al = sorted(set(cos[name].get("aliases", [])) | set(al))
        if new_al != cos[name].get("aliases", []):
            cos[name]["aliases"] = new_al
            save_companies(cfg)
        return {"added": False, "company": name, "symbol": sym}
    other = next((n for n, v in cos.items() if v.get("symbol") == sym), None)
    if other:
        raise ValueError(f"Symbol {sym} already belongs to {other}")
    cos[name] = {"symbol": sym, "aliases": al, "added": date.today().isoformat()}
    save_companies(cfg)
    return {"added": True, "company": name, "symbol": sym}


# ---------------------------------------------------------------- reports added through this tool

def _reports_path():
    return fx._data() / "review" / "reports.json"


def reports():
    try:
        return json.loads(_reports_path().read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def register_report(doc_key, info):
    r = reports()
    r[doc_key] = {**r.get(doc_key, {}), **info}
    p = _reports_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(r, indent=1, ensure_ascii=False), encoding="utf-8")


def fetch_pdf(url, dest):
    if not re.match(r"^https://[^\s]+$", url or ""):
        raise ValueError("The report link must start with https://")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Atlas research)", "Accept": "application/pdf,*/*"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as f:
        got = 0
        while chunk := r.read(1 << 20):
            got += len(chunk)
            if got > MAX_PDF:
                raise ValueError("The PDF is over 120 MB")
            f.write(chunk)
    return dest


def _is_pdf(path):
    with open(path, "rb") as f:
        return f.read(5) == b"%PDF-"


def run_report(job, pdf, company, fy, doc, published, url="", symbol=""):
    import ingest
    import pdf_tables as pt

    def step(node, text, **kw):
        job["steps"].append({"node": node, "text": text, "at": _now(), **kw})

    step("read", "Reading pages (about 13 s a page on this PC)")
    key = ingest.auto_key(company, fy, doc, symbol)
    r = ingest.ingest(pdf, company, fy, doc, url, key,
                      progress=lambda i, n: job.update(progress={"page": i, "pages": n}))
    doc_key = r.get("doc_id") or key
    if r.get("skipped") and "different file" in r.get("reason", ""):
        raise ValueError(f"Document key {key} is already used by another file; change the document name")
    step("pages", "Pages already in the library" if r.get("skipped") else f"Pages read: {r.get('pages')}")
    register_report(doc_key, {"company": company, "fy": fy, "doc": doc, "published": published, "url": url,
                              "added_at": _now()})
    step("tables", "Reading the statement tables")
    tr = pt.extract(pdf, company, fy, doc, key=doc_key, url=url)
    if tr.get("error"):
        raise ValueError(tr["error"])
    step("done", f"{tr.get('candidates', 0)} new figures to check", doc_key=doc_key)
    return {"doc_key": doc_key, "statement_pages": tr.get("statement_pages"), "candidates": tr.get("candidates")}


@router.post("/addco")
async def addco(request: Request, name: str = Form(...), symbol: str = Form(...), aliases: str = Form(""),
                fy: str = Form(...), published: str = Form(...), doc: str = Form("Annual Report"),
                url: str = Form(""), file: UploadFile | None = File(None)):
    import api
    api._team(request)
    fy = fy.strip().upper()
    if not FY.match(fy):
        raise HTTPException(400, "Financial year like FY2026 (the year the report covers)")
    try:
        pub = date.fromisoformat(published.strip())
    except ValueError:
        raise HTTPException(400, "Date the report became public: YYYY-MM-DD")
    if pub > date.today():
        raise HTTPException(400, "The public date cannot be in the future")
    doc = re.sub(r"\s+", " ", doc).strip()[:80] or "Annual Report"
    tmp = Path(tempfile.mkdtemp()) / "report.pdf"
    if file is not None and file.filename:
        data = await file.read()
        if len(data) > MAX_PDF:
            raise HTTPException(400, "The PDF is over 120 MB")
        tmp.write_bytes(data)
    elif url.strip():
        try:
            fetch_pdf(url.strip(), tmp)
        except Exception as e:  # noqa: BLE001
            raise HTTPException(400, f"Could not download the PDF: {e}")
    else:
        raise HTTPException(400, "Upload the annual report PDF or paste its https link")
    if not _is_pdf(tmp):
        raise HTTPException(400, "That file is not a PDF")
    try:
        co = add_company(name, symbol, aliases.replace(";", ",").split(","))
    except ValueError as e:
        raise HTTPException(400, str(e))
    job = api.start_job("addco", run_report, tmp, co["company"], fy, doc, pub.isoformat(), url.strip())
    return {"job": job["id"], "company": co}


# ---------------------------------------------------------------- review: candidates + checks beside the page

def _page_texts(doc_key, words_for=()):
    """{page: text}; with words_for, also {page: words} for those pages (word-row fallback of the checks)."""
    import library as lib
    import pymupdf
    pdf = lib.LIB / "originals" / f"{doc_key}.pdf"
    if not pdf.exists():
        return ({}, {}) if words_for else {}
    with pymupdf.open(pdf) as d:
        texts = {i: d[i - 1].get_text("text") for i in range(1, d.page_count + 1)}
        if not words_for:
            return texts
        words = {p: d[p - 1].get_text("words") for q in words_for for p in (q - 1, q, q + 1) if 1 <= p <= d.page_count}
    return texts, words


def _page_tables(doc_key):
    import csv
    import pdf_tables as pt
    out = {}
    tdir = pt.table_dir(doc_key)
    for f in tdir.glob("p*_t*.csv") if tdir.exists() else []:
        page = int(re.match(r"p(\d+)_", f.stem).group(1))
        with open(f, encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        meta = json.loads(f.with_suffix(".json").read_text(encoding="utf-8")) if f.with_suffix(".json").exists() else {}
        out.setdefault(page, []).append({"name": f.stem, "rows": rows, "meta": meta})
    return out


def _stored():
    import csv
    p = fx._data() / "financials.csv"
    with open(p, encoding="utf-8", newline="") as f:
        return {(r["company"], r["fy"], r.get("basis", "")): r for r in csv.DictReader(f)}


def _page_of(page_id):
    try:
        return int(str(page_id).rsplit("-p", 1)[1])
    except (IndexError, ValueError):
        return None


def check_one(c, texts, tables, stored, words=None):
    import fincheck as fc
    import pdf_tables as pt
    p = _page_of(c["page_id"])
    if p is None or p not in texts:
        return {"ok": False, "checks": [{"check": "on_page", "status": "skip", "why": "cited page not found in the stored PDF"}]}
    by_page = {k: [t["rows"] for t in v] for k, v in tables.items()}
    pages = [p] + [q for q in (p + 1, p - 1) if fc._same_statement(texts, p, q)]
    return fc.check_candidate(c, texts[p], texts.get(p - 1, ""), fc.statement_tables(p, texts, by_page, words),
                              pt.value_columns, stored.get((c["company"], c["fy"], c["basis"])), p,
                              chr(10).join(texts[q] for q in pages))


def review_doc(doc_key):
    import fincheck as fc
    import pdf_tables as pt
    cands = [c for c in pt.load_pending() if c.get("doc_key") == doc_key and c.get("status") not in ("superseded",)]
    texts, words = _page_texts(doc_key, {_page_of(c["page_id"]) for c in cands if _page_of(c["page_id"])} or {1})
    tables, stored = _page_tables(doc_key), _stored()
    if not texts:
        raise ValueError(f"No stored PDF for {doc_key}")
    groups = {}
    for c in cands:
        res = check_one(c, texts, tables, stored, words)
        g = groups.setdefault((c["fy"], c["basis"]), {"fy": c["fy"], "basis": c["basis"], "fields": {},
                                                      "approved": False})
        g["approved"] |= c["status"] == "approved"
        g["fields"].setdefault(c["field"], []).append(
            {k: c.get(k, "") for k in ("id", "value", "label", "page_id", "status", "extracted_unit", "parts", "warnings")}
            | {"ok": res["ok"], "verdict": fc.verdict(res["checks"]), "checks": res["checks"]})
    for g in groups.values():   # passing candidates first, then in page order (as numbers: 'p80' before 'p100')
        for f in g["fields"].values():
            f.sort(key=lambda x: (not x["ok"], _page_of(x["page_id"]) or 0, x["page_id"]))
    flags = []
    for p, ts in sorted(tables.items()):
        for t in ts:
            m = t["meta"]
            lab = fc.table_label(m.get("kind"), m.get("basis"), texts.get(p, ""), texts.get(p - 1, ""), p)
            if lab["status"] == "fail":
                flags.append({"page": p, "table": t["name"], "labelled": f"{m.get('basis')} {m.get('kind')}", "why": lab["why"]})
    info = reports().get(doc_key, {})
    return {"doc_key": doc_key, "report": info, "pdf": f"/api/document-pdf/{doc_key}",
            "groups": sorted(groups.values(), key=lambda g: (g["fy"], g["basis"]), reverse=True),
            "table_flags": flags, "fields": list(pt.FIELDS)}


@router.get("/addco/reports")
def addco_reports():
    import library as lib
    import pdf_tables as pt
    pend = pt.load_pending()
    out = []
    for k, v in reports().items():
        mine = [c for c in pend if c.get("doc_key") == k]
        out.append({"doc_key": k, **v, "has_pdf": (lib.LIB / "originals" / f"{k}.pdf").exists(),
                    "candidates": sum(c["status"] == "pending" for c in mine),
                    "approved": sum(c["status"] == "approved" for c in mine)})
    return {"reports": sorted(out, key=lambda r: r.get("added_at", ""), reverse=True),
            "companies": fx.companies_cfg().get("companies", {})}


@router.get("/addco/review/{doc_key}")
def addco_review(doc_key: str):
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", doc_key):
        raise HTTPException(400, "bad document key")
    try:
        return review_doc(doc_key)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.post("/addco/approve")
def addco_approve(request: Request, body: dict = Body(...)):
    """body: doc_key, fy, basis, chosen {field: candidate id}, fixes {field: {value, page_id}}, approver,
    reason (needed only when a chosen figure does not pass every check)."""
    import api
    import pdf_tables as pt
    api._team(request)
    doc_key, fy, basis = body.get("doc_key", ""), body.get("fy", ""), body.get("basis", "")
    approver = str(body.get("approver", "")).strip()
    reason = str(body.get("reason", "")).strip()
    if len(approver) < 2:
        raise HTTPException(400, "Write your name: a person approves figures")
    if basis not in ("standalone", "consolidated"):
        raise HTTPException(400, "Scope must be standalone or consolidated")
    info = reports().get(doc_key)
    if not info or not info.get("published"):
        raise HTTPException(400, "This report has no public date on record; add it again through this page")
    pend = pt.load_pending()
    byid = {c["id"]: c for c in pend}
    chosen = {k: v for k, v in (body.get("chosen") or {}).items() if v}
    for field, fix in (body.get("fixes") or {}).items():   # a corrected value keeps a page as its source
        try:
            val = float(str(fix.get("value")).replace(",", ""))
        except (TypeError, ValueError):
            raise HTTPException(400, f"{field}: not a number")
        base = byid.get(chosen.get(field, "")) or {}
        pid = str(fix.get("page_id") or base.get("page_id", "")).strip()
        if not pid.startswith(doc_key + "-p"):
            raise HTTPException(400, f"{field}: give the page of this report the figure is printed on")
        cid = f"M{len(pend) + 1}"
        c = {"id": cid, "company": info["company"], "fy": fy, "basis": basis, "field": field, "value": val,
             "label": f"corrected by {approver}", "page_id": pid, "table_file": "", "doc_key": doc_key,
             "source_url": info.get("url", ""), "status": "pending", "created_at": _now(),
             "extracted_unit": base.get("extracted_unit", ""), "period": base.get("period", ""), "warnings": "", "parts": ""}
        pend.append(c)
        byid[cid] = c
        chosen[field] = cid
    if not chosen:
        raise HTTPException(400, "Choose at least one figure")
    for field, cid in chosen.items():
        c = byid.get(cid)
        if not c or c["doc_key"] != doc_key or c["fy"] != fy or c["basis"] != basis or c["field"] != field:
            raise HTTPException(400, f"{field}: candidate does not belong to {doc_key} {fy} {basis}")
    texts, words = _page_texts(doc_key, {_page_of(byid[c]["page_id"]) or 1 for c in chosen.values()})
    tables, stored = _page_tables(doc_key), _stored()
    failing = {}
    for field, cid in chosen.items():
        res = check_one(byid[cid], texts, tables, stored, words)
        if not res["ok"]:
            failing[field] = [f"{x['check']}: {x['why']}" for x in res["checks"] if x["status"] in ("fail", "skip")]
    if failing and len(reason) < 5:
        raise HTTPException(400, {"message": "Some figures do not pass every check. Fix them, or write why they are right.",
                                  "failing": failing})
    units = {byid[c].get("extracted_unit") for c in chosen.values()} - {"", None, "unknown"}
    if not units:   # a typed figure: use the unit the report's own figures were read in
        units = {c.get("extracted_unit") for c in pend if c.get("doc_key") == doc_key} - {"", None, "unknown"}
    unit = body.get("unit") or (units.pop() if len(units) == 1 else "")
    if unit not in UNITS:
        raise HTTPException(400, "Confirm the currency unit printed in the report")
    if body.get("fixes"):
        pt.save_pending(pend)
    note = f"approved by {approver} (add-company page); " + (
        "every code check passed" if not failing else f"checks failed ({'; '.join(f'{k}: {v[0]}' for k, v in failing.items())}), reason: {reason}")
    try:
        row = pt.approve(info["company"], fy, basis, chosen, info["published"], unit=unit, note=note)
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "row": row, "checks_passed": not failing}
