"""Gather one company from every official source, not one document (replaces 'latest annual report only').

  gather(symbol, name) ->
     catalogue    every NSE document FY2022-26: annual reports, results, BRSR, presentations, concalls, ratings,
                  shareholding, pledges (nse_filings.catalogue)
     periods      figures for every quarter and year, standalone + consolidated, with file + element (results XBRL)
     older_docs   older annual reports / BRSR read as text and put in the library, citable by page (read_level "text")
     checks       disagreements: quarters vs year, restated filings, XBRL vs the annual report figure; never a silent pick
     coverage     counts, for the report

Official sources only (NSE), no AI. Per-field sources tried, in order (what summary() in add_company.py now shows):
  1 results XBRL, the period itself        (exact, element name)
  2 annual report statement tables         (page)
  3 the same figure in the next year's report (comparative column)   -> a mismatch is flagged
"""
import json

import backfill_nse_docs as bf
import nse_filings as nf


def gather(symbol, name, fy_from=2022, fy_to=2026, older=True, step=lambda *a, **k: None):
    symbol = symbol.upper()
    step(f"Listing every NSE filing for {symbol}, FY{fy_from}-FY{fy_to}")
    cov = nf.collect(symbol, name, fy_from, fy_to)
    step(f"{cov['documents']} documents, {cov['periods']} periods x {cov['fields']} fields, {cov['disagreements']} disagreements flagged")
    out = {"coverage": cov, "older_docs": {"ingested": [], "gaps": []}}
    if older:
        step("Reading older annual reports and BRSR as text (citable by page)")
        try:
            out["older_docs"] = bf.run(symbol, name, ("annual_report", "brsr"), fy_from, fy_to - 1)
        except Exception as e:  # noqa: BLE001  one failing download never stops the rest
            out["older_docs"]["error"] = f"{type(e).__name__}: {e}"
    out["checks"] = [c for c in _checks(symbol) if c["status"] == "differs"]
    return out


def _checks(symbol):
    import csv
    p = nf.fx._data() / "period_checks.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if r["symbol"] == symbol]


def table(symbol, field="revenue", scope="consolidated"):
    """Per-period values with their provenance, newest first: [(period, value, source file)]."""
    return sorted(((r["period"], float(r["value"]), r["source"]) for r in nf.load_periods(symbol, scope) if r["field"] == field), reverse=True)
