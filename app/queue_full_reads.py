"""Upgrade text-only library documents to a full table read (run on the server, in the background; NOT run on a laptop).

  python queue_full_reads.py            # list what is queued
  python queue_full_reads.py --run      # read them one by one, slowest last, resumable

A document is queued when its catalogue entry has read_level == "text". A full read takes ~4-15 s a page
(find_tables twice a page), so 11 companies x 4 older annual reports is about 40 hours of CPU: let it run overnight.
After the read the catalogue entry becomes read_level="full" and the library entry is replaced (same id)."""
import json
import sys

import factors as fx
import ingest


def queued():
    out = []
    for cp in sorted((fx._data() / "filings_nse").glob("*/catalogue.json")):
        cat = json.loads(cp.read_text(encoding="utf-8"))
        for d in cat["documents"]:
            if d.get("read_level") == "text" and d.get("library_id"):
                out.append((cp, cat, d))
    return sorted(out, key=lambda t: t[2].get("pages") or 0)


if __name__ == "__main__":
    q = queued()
    for cp, cat, d in q:
        print(cat["symbol"], d["library_id"], d.get("pages"), "pages")
    if "--run" in sys.argv:
        for cp, cat, d in q:
            pdf = fx._data() / "filings_nse" / cat["symbol"] / "pdf" / f"{d['library_id']}.pdf"
            first = next(iter(ingest.lib.ENTRIES.glob(d["library_id"] + ".jsonl")), None)
            comp = json.loads(first.read_text(encoding="utf-8").splitlines()[0])["company"] if first else cat["symbol"]
            ingest.ingest(pdf, comp, f"FY{d['fy']}", "Annual Report" if d["kind"] == "annual_report" else "BRSR",
                          d["url"], d["library_id"], refresh=True)
            d["read_level"] = "full"
            cp.write_text(json.dumps(cat, indent=1), encoding="utf-8")
