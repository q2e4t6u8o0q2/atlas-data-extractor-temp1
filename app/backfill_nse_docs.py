"""Bring the older official documents of a company into the library (text-only read, citable with page numbers).

  python backfill_nse_docs.py SYMBOL "Company name" [--kinds annual_report,brsr] [--from 2022] [--to 2025]

Reads data/filings_nse/<SYMBOL>/catalogue.json (nse_filings.py). Downloads each PDF (a .zip filing is opened and its
largest PDF used), checks it is complete, and ingests it as <PREFIX>-FY<year>-AR|BRSR with text_only=True. The catalogue
entry gets read_level="text" and library_id, so queue_full_reads.py can later upgrade it to a full table read.
Gaps (no document for a year) are listed, never invented."""
import argparse
import io
import json
import re
import zipfile
from pathlib import Path

import factors as fx
import ingest
import nse_filings as nf
import pymupdf

LABEL = {"annual_report": "Annual Report", "brsr": "BRSR"}


def _pdf_ok(b):
    try:
        with pymupdf.open(stream=b, filetype="pdf") as d:
            return d.page_count > 0 and b"%%EOF" in b[-2048:]
    except Exception:  # noqa: BLE001
        return False


def _fetch(nse, url):
    """Try the .in host, then the .com mirror (one of them often 404s or truncates a file the other serves)."""
    alts = [url, url.replace("nsearchives.nseindia.in", "nsearchives.nseindia.com") if ".nseindia.in" in url
            else url.replace(".nseindia.com", ".nseindia.in")]
    last = None
    for u in alts:
        try:
            b = _fetch_one(nse, u)
            if b:
                return b
        except Exception as e:  # noqa: BLE001
            last = e
    if last:
        raise last
    return None


def _fetch_one(nse, url):
    want = re.search(r"_(\d{6,9})_\d{10,14}\.(?:pdf|zip)$", url)
    for _ in range(6):
        b = nse.get(url, raw=True)
        if url.lower().endswith(".zip"):
            try:
                z = zipfile.ZipFile(io.BytesIO(b))
                pdfs = sorted((i for i in z.infolist() if i.filename.lower().endswith(".pdf")), key=lambda i: -i.file_size)
                return z.read(pdfs[0]) if pdfs else None
            except zipfile.BadZipFile:
                continue
        if want and len(b) > int(want.group(1)):
            b = b[:int(want.group(1))]
        if _pdf_ok(b) and (not want or len(b) >= int(want.group(1))):
            return b
    return None


def run(symbol, company, kinds=("annual_report", "brsr"), fy_from=2022, fy_to=2025):
    symbol = symbol.upper()
    cp = fx._data() / "filings_nse" / symbol / "catalogue.json"
    cat = json.loads(cp.read_text(encoding="utf-8"))
    nse, done, gaps = nf.NSE(), [], []
    have = {k for k in range(fy_from, fy_to + 1)}
    for kind in kinds:
        years = set()
        for d in cat["documents"]:
            if d["kind"] != kind or not (fy_from <= d["fy"] <= fy_to) or not d["url"]:
                continue
            years.add(d["fy"])
            if d.get("library_id"):
                continue
            doc = LABEL[kind]
            key = ingest.auto_key(company, f"FY{d['fy']}", doc, symbol)   # same prefix as the company's other documents, else its NSE symbol
            if key in done:
                key += "B"   # a second filing for the same year (revised report)
            tmp = fx._data() / "filings_nse" / symbol / "pdf" / f"{key}.pdf"
            tmp.parent.mkdir(parents=True, exist_ok=True)
            try:
                b = _fetch(nse, d["url"])
                if not b:
                    raise ValueError("download incomplete or no PDF inside the zip")
                tmp.write_bytes(b)
                r = ingest.ingest(tmp, company, f"FY{d['fy']}", doc, d["url"], key, text_only=True)
            except Exception as e:  # noqa: BLE001  one bad document never stops the others
                d["error"] = f"{type(e).__name__}: {e}"[:200]
                gaps.append((kind, d["fy"], d["error"]))
                continue
            d["library_id"] = r.get("doc_id") or key
            d["read_level"] = "text"
            d["pages"] = r.get("pages")
            done.append(d["library_id"])
        gaps += [(kind, y, "no document on NSE") for y in sorted(have - years)]
    cp.write_text(json.dumps(cat, indent=1), encoding="utf-8")
    return {"symbol": symbol, "ingested": done, "gaps": gaps}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("company")
    ap.add_argument("--kinds", default="annual_report,brsr")
    ap.add_argument("--from", dest="a", type=int, default=2022)
    ap.add_argument("--to", dest="b", type=int, default=2025)
    x = ap.parse_args()
    print(json.dumps(run(x.symbol, x.company, x.kinds.split(","), x.a, x.b)))
