"""Every official filing NSE holds for a company, and its figures for every period (9 Dec 2026).

Before this, the Data Extractor read ONE document per company (the latest annual report) and Atlas had figures for
the current year and the comparative year only. This module asks NSE's own APIs (official, free, no AI) for:

  annual_report     annual reports (PDF, and the older ZIP filings)           /api/annual-reports
  results           quarterly + annual results, standalone and consolidated   /api/corporates-financial-results (XBRL)
  brsr              Business Responsibility and Sustainability Reports        /api/corporate-bussiness-sustainabilitiy
  presentation      investor presentations                                    corporate announcements
  concall           earnings-call transcripts (and audio/video links)         corporate announcements
  credit_rating     credit-rating letters (CRISIL, ICRA, CARE, India Ratings) corporate announcements
  shareholding      promoter / public holding by quarter                      /api/corporate-share-holdings-master
  pledge            promoter shares pledged                                   /api/corporate-pledgedata

Figures come from the results XBRL: every quarter (3 months) and year-to-date column, standalone and consolidated,
in INR crore, each with its provenance (XBRL file + element + context). Checks, never silent picks:
  quarters_vs_year   Q1+Q2+Q3+Q4 of a flow (revenue, profit ...) against the annual filing's full-year figure
  restated           the same company, period, scope and field filed twice with different values
  vs_annual_report   the XBRL full-year figure against the figure approved from the annual report (financials.csv)
A disagreement above 0.5% is written to period_checks.csv with both values and both sources.

  python nse_filings.py RELIANCE "Reliance Industries" [--from 2022] [--to 2026]

Writes <ATLAS_DATA>/filings_nse/<SYMBOL>/catalogue.json and xbrl/*.xml, <ATLAS_DATA>/period_figures.csv,
<ATLAS_DATA>/period_checks.csv. PDFs are listed, not downloaded (fetch_docs() downloads them on request).
"""
import csv
import http.cookiejar
import json
import re
import time
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path

import factors as fx

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
API = "https://www.nseindia.com/api/"
CRORE = 1e7
TOL = 0.005   # 0.5%: below this two figures agree (rounding in crore vs lakh vs million filings)

# results XBRL element -> Atlas field (first element present wins; a later one is only a fallback name)
XBRL = {
    "revenue": ("RevenueFromOperations", "InterestEarned"),
    "other_income": ("OtherIncome",),
    "total_income": ("Income",),
    "employee_cost": ("EmployeeBenefitExpense",),
    "interest": ("FinanceCosts", "InterestExpended"),
    "depreciation": ("DepreciationDepletionAndAmortisationExpense",),
    "total_expenses": ("Expenses",),
    "pbt_before_exceptional": ("ProfitBeforeExceptionalItemsAndTax",),
    "exceptional": ("ExceptionalItemsBeforeTax",),
    "pbt": ("ProfitBeforeTax", "ProfitLossBeforeTax"),
    "tax": ("TaxExpense",),
    "net_profit": ("ProfitLossForPeriod", "ProfitLossForThePeriod"),
    "pat_owners": ("ProfitOrLossAttributableToOwnersOfParent",),
    "eps_basic": ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", "BasicEarningsLossPerShareFromContinuingOperations"),
    "equity_capital": ("PaidUpValueOfEquityShareCapital",),
    "total_assets": ("Assets",),
    "equity": ("EquityAttributableToOwnersOfParent", "Equity"),
    "borrowings_noncurrent": ("BorrowingsNoncurrent", "NoncurrentFinancialLiabilitiesBorrowings"),
    "borrowings_current": ("BorrowingsCurrent", "CurrentFinancialLiabilitiesBorrowings"),
    "cash": ("CashAndCashEquivalents",),
    "cfo": ("CashFlowsFromUsedInOperatingActivities",),
}
FLOWS = {"revenue", "other_income", "total_income", "employee_cost", "interest", "depreciation", "total_expenses",
         "pbt_before_exceptional", "exceptional", "pbt", "tax", "net_profit", "pat_owners", "cfo"}
PER_SHARE = {"eps_basic"}
FIG_COLS = ["symbol", "company", "fy", "period", "period_start", "period_end", "months", "scope", "field", "value",
            "unit", "source", "doc", "element", "context", "filed"]
CHECK_COLS = ["symbol", "fy", "period", "scope", "field", "check", "value_a", "source_a", "value_b", "source_b",
              "diff_pct", "status"]


# ---------------------------------------------------------------- NSE session

class NSE:
    """One cookie session (NSE's API answers only after its home page has set cookies). Polite: ~1 call a second."""

    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.op.addheaders = [("User-Agent", UA), ("Accept-Language", "en-US,en;q=0.9"),
                              ("Referer", "https://www.nseindia.com/")]
        try:
            self.op.open("https://www.nseindia.com/", timeout=20).read()
        except Exception:  # noqa: BLE001  the home page often answers 403 but still sets the cookies
            pass
        self._last = 0.0

    def get(self, path, raw=False, tries=3):
        url = path if path.startswith("http") else API + path
        for i in range(tries):
            wait = 0.8 - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            try:
                with self.op.open(url, timeout=60) as r:
                    b = r.read()
                return b if raw else json.loads(b)
            except Exception:  # noqa: BLE001
                if i == tries - 1:
                    raise
                time.sleep(2 * (i + 1))


# ---------------------------------------------------------------- dates and years

def fy_of(d):
    """Indian financial year (April-March) a date falls in: 2025-06-30 -> 2026 ... FY2026 ends 31 Mar 2026."""
    return d.year + 1 if d.month >= 4 else d.year


def _d(s, *fmts):
    """A date from NSE's many formats ('06-Feb-2025 23:15:57', '30-SEP-2026', '2024-12-31'), or None."""
    s = (s or "").strip()
    for f in fmts or ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y", "%Y-%m-%d", "%d-%B-%Y", "%d-%m-%Y"):
        for t in (s, s[:11], s[:10]):
            try:
                return datetime.strptime(t.title() if "%b" in f or "%B" in f else t, f).date()
            except ValueError:
                continue
    return None


def _quarter_label(start, end):
    months = (end.year - start.year) * 12 + end.month - start.month + 1
    fy = fy_of(end)
    if months == 12:
        return f"FY{fy}", months
    if months == 3:
        q = {6: 1, 9: 2, 12: 3, 3: 4}.get(end.month)
        return (f"Q{q}FY{fy}" if q else f"3M-{end.isoformat()}"), months
    return f"{months}M-FY{fy}", months   # half year / nine months (year to date)


# ---------------------------------------------------------------- catalogue

ANN = [  # (kind, test on "desc | attachment text")
    ("presentation", re.compile(r"investor presentation|analyst presentation|earnings presentation|\bpresentation\b", re.I)),
    ("concall", re.compile(r"transcript", re.I)),
    ("concall_audio", re.compile(r"audio recording|video recording|recording of the (earnings|con)", re.I)),
    ("credit_rating", re.compile(r"credit rating", re.I)),
    ("results_pdf", re.compile(r"financial results? for the (quarter|year|period)|^financial result updates$", re.I)),
]


def _ann_kind(desc, text):
    blob = f"{desc} | {text}"
    if re.search(r"credit rating", desc, re.I):
        return "credit_rating"
    for kind, rx in ANN:
        if kind == "credit_rating":
            continue
        if rx.search(blob):
            if kind == "presentation" and re.search(r"schedule of|intimation of|will be (held|hosted)", blob, re.I):
                continue   # a notice that a meeting will happen, not the presentation itself
            if kind == "concall" and not re.search(r"call|meet|conference", blob, re.I):
                continue
            return kind
    return None


def catalogue(nse, symbol, fy_from=2022, fy_to=2026):
    """Every official document NSE lists for the company in FY{fy_from}..FY{fy_to}: [{kind, fy, period, scope,
    title, url, filed, source, xbrl?}] plus the shareholding and pledge rows themselves."""
    q = urllib.parse.quote(symbol)
    docs = []

    def keep(fy):
        return fy is not None and fy_from <= fy <= fy_to

    for r in (nse.get(f"annual-reports?index=equities&symbol={q}") or {}).get("data", []):
        try:
            fy = int(r.get("toYr"))
        except (TypeError, ValueError):
            continue
        if keep(fy) and r.get("fileName"):
            docs.append({"kind": "annual_report", "fy": fy, "period": f"FY{fy}", "scope": "", "title": f"Annual Report {r.get('fromYr')}-{str(fy)[2:]}",
                         "url": r["fileName"].strip(), "filed": str(_d(r.get("disseminationDateTime") or r.get("broadcast_dttm")) or ""),
                         "format": "zip" if r["fileName"].lower().endswith(".zip") else "pdf", "source": "NSE annual reports"})

    for period in ("Quarterly", "Annual"):
        rows = nse.get(f"corporates-financial-results?index=equities&symbol={q}&period={period}")
        for r in rows if isinstance(rows, list) else (rows or {}).get("data", []):
            s, e = _d(r.get("fromDate")), _d(r.get("toDate"))
            if not s or not e or not keep(fy_of(e)):
                continue
            label, _ = _quarter_label(s, e)
            scope = "consolidated" if (r.get("consolidated") or "").lower().startswith("consol") else "standalone"
            docs.append({"kind": "results", "fy": fy_of(e), "period": label if period == "Quarterly" else f"FY{fy_of(e)}",
                         "scope": scope, "title": f"Results {r.get('fromDate')} to {r.get('toDate')} ({r.get('consolidated')}, {r.get('audited')})",
                         "url": r.get("xbrl") or "", "xbrl": r.get("xbrl") or "", "filed": str(_d(r.get("filingDate") or r.get("broadCastDate")) or ""),
                         "cumulative": r.get("cumulative"), "filing_period": period, "source": "NSE financial results (XBRL)"})

    # since early 2025 results are filed as "Integrated Filing - Financials" (a separate list; XBRL in the in-capmkt namespace)
    integ, seen_seq = [], set()
    y0 = max(2025, fy_from - 1)          # the list answers only its latest 20 rows unless asked by date window
    for y in range(y0, date.today().year + 1):
        for a, b in ((f"01-01-{y}", f"30-06-{y}"), (f"01-07-{y}", f"31-12-{y}")):
            got = nse.get(f"integrated-filing-results?index=equities&symbol={q}&from_date={a}&to_date={b}")
            for r in got if isinstance(got, list) else (got or {}).get("data", []):
                if r.get("seq_Id") not in seen_seq:
                    seen_seq.add(r.get("seq_Id"))
                    integ.append(r)
    for r in integ:
        e = _d(r.get("qe_Date"))
        if not e or "financ" not in (r.get("type") or "").lower() or not r.get("xbrl") or not keep(fy_of(e)):
            continue
        scope = "consolidated" if (r.get("consolidated") or "").lower().startswith("consol") else "standalone"
        docs.append({"kind": "results", "fy": fy_of(e), "period": f"to {e.isoformat()}", "scope": scope,
                     "title": f"Integrated filing (financials), quarter ended {r.get('qe_Date')} ({r.get('consolidated')}, {r.get('audited')})",
                     "url": r.get("ixbrl") or r["xbrl"], "xbrl": r["xbrl"], "filed": str(_d(r.get("broadcast_Date")) or ""),
                     "revised": r.get("revised_Date"), "filing_period": "Integrated", "source": "NSE integrated filing (XBRL)"})

    for r in (nse.get(f"corporate-bussiness-sustainabilitiy?index=equities&symbol={q}") or {}).get("data", []):
        try:
            fy = int(r.get("fyTo"))
        except (TypeError, ValueError):
            continue
        if keep(fy):
            docs.append({"kind": "brsr", "fy": fy, "period": f"FY{fy}", "scope": "", "title": f"BRSR {r.get('fyFrom')}-{str(fy)[2:]}",
                         "url": r.get("attachmentFile") or "", "xbrl": r.get("xbrlFile") or "",
                         "filed": str(_d(r.get("submissionDate")) or ""), "source": "NSE BRSR"})

    start = date(fy_from - 1, 4, 1).strftime("%d-%m-%Y")
    end = min(date(fy_to, 3, 31), date.today()).strftime("%d-%m-%Y") if fy_to < fy_of(date.today()) else date.today().strftime("%d-%m-%Y")
    for r in nse.get(f"corporate-announcements?index=equities&symbol={q}&from_date={start}&to_date={end}") or []:
        kind = _ann_kind(r.get("desc") or "", r.get("attchmntText") or "")
        when = _d(r.get("an_dt") or r.get("sort_date"))
        if not kind or not when or not keep(fy_of(when)) or not r.get("attchmntFile"):
            continue
        docs.append({"kind": kind, "fy": fy_of(when), "period": f"FY{fy_of(when)}", "scope": "",
                     "title": (r.get("attchmntText") or r.get("desc") or "")[:200], "url": r["attchmntFile"],
                     "filed": str(when), "source": f"NSE announcement: {r.get('desc')}"})

    holding = []
    for r in (nse.get(f"corporate-share-holdings-master?index=equities&symbol={q}") or []):
        when = _d(r.get("date"), "%d-%b-%Y")
        if when and keep(fy_of(when)):
            holding.append({"date": str(when), "fy": fy_of(when), "promoter_pct": r.get("pr_and_prgrp"),
                            "public_pct": r.get("public_val"), "employee_trusts_pct": r.get("employeeTrusts"),
                            "filed": str(_d(r.get("broadcastDate")) or ""), "source": "NSE shareholding pattern",
                            "url": r.get("xbrl") or ""})
    pledges = []
    for r in ((nse.get(f"corporate-pledgedata?index=equities&symbol={q}") or {}).get("data", [])):
        pledges.append({"filed": str(_d(r.get("broadcastDt")) or ""), "promoter_holding_pct": (r.get("percPromoterHolding") or "").strip(),
                        "promoter_shares_pledged_pct": (r.get("percPromoterShares") or "").strip(),
                        "pledged_pct_of_total": (r.get("percSharesPledged") or "").strip(), "source": "NSE pledge data"})
    return {"symbol": symbol, "fy_from": fy_from, "fy_to": fy_to, "documents": docs, "shareholding": holding, "pledges": pledges,
            "built": datetime.now().isoformat(timespec="seconds")}


# ---------------------------------------------------------------- figures from results XBRL

def parse_xbrl(xml, url=""):
    """Rows {period, period_start, period_end, months, scope, field, value (crore or per share), element, context}."""
    def facts(ctx):
        out = {}
        for m in re.finditer(r"<in-(?:bse-fin|capmkt):([A-Za-z0-9]+)\b[^>]*contextRef=\"" + re.escape(ctx) + r"\"[^>]*>([^<]*)<", xml):
            out.setdefault(m.group(1), m.group(2).strip())
        return out
    contexts = sorted(set(re.findall(r"contextRef=\"([A-Za-z]+D)\"", xml)))   # OneD (period), FourD (year to date) ...
    rows = []
    for ctx in contexts:
        f = facts(ctx)
        s, e = _d(f.get("DateOfStartOfReportingPeriod", ""), "%Y-%m-%d"), _d(f.get("DateOfEndOfReportingPeriod", ""), "%Y-%m-%d")
        if not s or not e:
            continue
        scope = "consolidated" if "consol" in (f.get("NatureOfReportStandaloneConsolidated") or "").lower() else "standalone"
        label, months = _quarter_label(s, e)
        for field, names in XBRL.items():
            el = next((n for n in names if f.get(n) not in (None, "")), None)
            if not el:
                continue
            try:
                v = float(f[el])
            except ValueError:
                continue
            rows.append({"period": label, "period_start": s.isoformat(), "period_end": e.isoformat(), "months": months,
                         "scope": scope, "field": field, "value": round(v if field in PER_SHARE else v / CRORE, 2),
                         "unit": "INR" if field in PER_SHARE else "INR crore", "element": el, "context": ctx})
    return rows


def figures(nse, cat, store_dir):
    out, seen = [], set()
    for d in cat["documents"]:
        if d["kind"] != "results" or not d.get("xbrl") or d["xbrl"] in seen:
            continue
        seen.add(d["xbrl"])
        f = store_dir / "xbrl" / Path(urllib.parse.urlparse(d["xbrl"]).path).name
        if not f.exists():
            f.parent.mkdir(parents=True, exist_ok=True)
            try:
                f.write_bytes(nse.get(d["xbrl"], raw=True))
            except Exception as e:  # noqa: BLE001
                d["error"] = f"XBRL not downloaded: {type(e).__name__}"
                continue
        for r in parse_xbrl(f.read_text(encoding="utf-8", errors="replace"), d["xbrl"]):
            out.append({"symbol": cat["symbol"], "fy": fy_of(date.fromisoformat(r["period_end"])), **r,
                        "source": d["xbrl"], "doc": d["title"], "filed": d["filed"]})
    return out


# ---------------------------------------------------------------- cross-checks

def _pct(a, b):
    base = max(abs(a), abs(b))
    return 0.0 if base == 0 else abs(a - b) / base


def checks(rows, approved=()):
    """Disagreements between sources, each with both values and both sources. Nothing is picked silently."""
    out = []
    by = {}
    for r in rows:
        by.setdefault((r["symbol"], r["period"], r["scope"], r["field"]), []).append(r)
    for (sym, period, scope, field), rs in by.items():   # the same period filed more than once
        vals = {}
        for r in rs:
            vals.setdefault(round(float(r["value"]), 2), r)
        if len(vals) > 1:
            (a, ra), (b, rb) = list(vals.items())[:2]
            out.append({"symbol": sym, "fy": ra["fy"], "period": period, "scope": scope, "field": field, "check": "restated",
                        "value_a": a, "source_a": ra["source"], "value_b": b, "source_b": rb["source"],
                        "diff_pct": round(_pct(a, b) * 100, 2), "status": "differs" if _pct(a, b) > TOL else "agrees"})
    years = {(r["symbol"], r["fy"], r["scope"], r["field"]) for r in rows if r["field"] in FLOWS}
    for sym, fy, scope, field in years:   # four quarters against the full year
        year = by.get((sym, f"FY{fy}", scope, field))
        qs = [by.get((sym, f"Q{q}FY{fy}", scope, field)) for q in (1, 2, 3, 4)]
        if not year or not all(qs):
            continue
        total = round(sum(float(q[0]["value"]) for q in qs), 2)
        y = float(year[0]["value"])
        out.append({"symbol": sym, "fy": fy, "period": f"FY{fy}", "scope": scope, "field": field, "check": "quarters_vs_year",
                    "value_a": total, "source_a": "Q1+Q2+Q3+Q4 results XBRL", "value_b": y, "source_b": year[0]["source"],
                    "diff_pct": round(_pct(total, y) * 100, 2), "status": "differs" if _pct(total, y) > TOL else "agrees"})
    for a in approved:   # the annual report's approved figure against the full-year XBRL
        x = by.get((a["symbol"], f"FY{a['fy']}", a["scope"], a["field"]))
        if not x or a.get("value") in (None, ""):
            continue
        v, y = float(a["value"]), float(x[0]["value"])
        out.append({"symbol": a["symbol"], "fy": a["fy"], "period": f"FY{a['fy']}", "scope": a["scope"], "field": a["field"],
                    "check": "vs_annual_report", "value_a": v, "source_a": a.get("source") or "financials.csv (annual report)",
                    "value_b": y, "source_b": x[0]["source"], "diff_pct": round(_pct(v, y) * 100, 2),
                    "status": "differs" if _pct(v, y) > TOL else "agrees"})
    return out


def _approved(symbol, company):
    """Annual-report figures Atlas already approved (financials.csv), in the same field names, for vs_annual_report."""
    p = fx._data() / "financials.csv"
    if not p.exists() or not company:
        return []
    out = []
    with open(p, encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("company") != company:
                continue
            try:
                fy = int(re.sub(r"\D", "", r.get("fy", "")))
            except ValueError:
                continue
            for field in ("revenue", "net_profit", "pbt", "interest", "depreciation", "cfo"):
                if r.get(field) not in (None, ""):
                    out.append({"symbol": symbol, "fy": fy, "scope": (r.get("basis") or "consolidated").lower(), "field": field,
                                "value": r[field], "source": f"financials.csv ({r.get('source') or 'annual report'})"})
    return out


# ---------------------------------------------------------------- write

def _rewrite(path, cols, rows, symbol):
    old = []
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            old = [r for r in csv.DictReader(f) if r.get("symbol") != symbol]
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(old + rows)
    tmp.replace(path)


def collect(symbol, company="", fy_from=2022, fy_to=2026, nse=None):
    """Catalogue + per-period figures + checks for one company. Returns a coverage summary."""
    symbol = symbol.upper().removesuffix(".NS")
    nse = nse or NSE()
    d = fx._data() / "filings_nse" / symbol
    cat = catalogue(nse, symbol, fy_from, fy_to)
    rows = figures(nse, cat, d)
    for r in rows:
        r["company"] = company
    chk = checks(rows, _approved(symbol, company))
    d.mkdir(parents=True, exist_ok=True)
    (d / "catalogue.json").write_text(json.dumps(cat, indent=1), encoding="utf-8")
    _rewrite(fx._data() / "period_figures.csv", FIG_COLS, rows, symbol)
    _rewrite(fx._data() / "period_checks.csv", CHECK_COLS, chk, symbol)
    return coverage(cat, rows, chk)


def coverage(cat, rows, chk):
    """{kind: {fy: count}}, plus figure counts and disagreements: the grid Manan asked for."""
    grid = {}
    for doc in cat["documents"]:
        grid.setdefault(doc["kind"], {}).setdefault(doc["fy"], 0)
        grid[doc["kind"]][doc["fy"]] += 1
    for h in cat["shareholding"]:
        grid.setdefault("shareholding", {}).setdefault(h["fy"], 0)
        grid["shareholding"][h["fy"]] += 1
    periods = sorted({(r["period"], r["scope"]) for r in rows})
    return {"symbol": cat["symbol"], "documents": len(cat["documents"]), "grid": grid, "pledge_rows": len(cat["pledges"]),
            "figures": len(rows), "periods": len(periods), "fields": len({r["field"] for r in rows}),
            "checks": len(chk), "disagreements": sum(1 for c in chk if c["status"] == "differs")}


def load_periods(symbol, scope=None):
    p = fx._data() / "period_figures.csv"
    if not p.exists():
        return []
    sym = symbol.upper().removesuffix(".NS")
    with open(p, encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if r["symbol"] == sym and (not scope or r["scope"] == scope)]


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("symbol")
    ap.add_argument("company", nargs="?", default="")
    ap.add_argument("--from", dest="fy_from", type=int, default=2022)
    ap.add_argument("--to", dest="fy_to", type=int, default=2026)
    a = ap.parse_args()
    print(json.dumps(collect(a.symbol, a.company, a.fy_from, a.fy_to), indent=1))


# ---------------------------------------------------------------- API: trends and YoY from filings

try:
    from fastapi import APIRouter, HTTPException
    router = APIRouter()

    @router.get("/periods/{symbol}")
    def api_periods(symbol: str, scope: str = "consolidated", field: str = ""):
        """Per-period figures from NSE results XBRL, with YoY (same quarter last year) and the disagreements found."""
        if not re.fullmatch(r"[A-Za-z0-9&\-]{1,20}(\.NS)?", symbol or ""):
            raise HTTPException(400, "bad symbol")
        rows = [r for r in load_periods(symbol, scope) if not field or r["field"] == field]
        idx = {(r["field"], r["period"]): float(r["value"]) for r in rows}
        for r in rows:
            m = re.match(r"^(Q[1-4]|6M-|9M-|)FY(\d{4})$", r["period"])
            if m:
                prev = idx.get((r["field"], f"{m.group(1)}FY{int(m.group(2)) - 1}"))
                v = float(r["value"])
                r["yoy_pct"] = round((v / prev - 1) * 100, 1) if prev not in (None, 0) and prev > 0 and v >= 0 else None
        p = fx._data() / "period_checks.csv"
        chk = []
        if p.exists():
            sym = symbol.upper().removesuffix(".NS")
            with open(p, encoding="utf-8", newline="") as f:
                chk = [c for c in csv.DictReader(f) if c["symbol"] == sym and c["scope"] == scope and c["status"] == "differs"]
        cat = fx._data() / "filings_nse" / symbol.upper().removesuffix(".NS") / "catalogue.json"
        docs = json.loads(cat.read_text(encoding="utf-8"))["documents"] if cat.exists() else []
        return {"symbol": symbol, "scope": scope, "rows": rows, "disagreements": chk, "documents": docs,
                "source": "NSE financial results XBRL (official), INR crore; YoY = same period a year earlier"}
    @router.get("/sections/{symbol}")
    def api_sections(symbol: str):
        """Which company-page sections have real data for this company, and the data itself where it is small.
        The page used to hard-code 'Does not exist' for every company but Asian Paints (GONE in company-tabs.js);
        it should switch each section on from this answer instead. Each key: {has: bool, n: count, source}."""
        if not re.fullmatch(r"[A-Za-z0-9&\-]{1,20}(\.NS)?", symbol or ""):
            raise HTTPException(400, "bad symbol")
        sym = symbol.upper().removesuffix(".NS")
        cp = fx._data() / "filings_nse" / sym / "catalogue.json"
        cat = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else {"documents": [], "shareholding": [], "pledges": []}
        docs = cat["documents"]
        per = load_periods(sym, "consolidated") or load_periods(sym)
        quarters = sorted({r["period"] for r in per if re.match(r"^Q[1-4]FY", r["period"])})
        by = lambda k: [d for d in docs if d["kind"] == k]
        sec = lambda rows, src: {"has": bool(rows), "n": len(rows), "source": src}
        return {"symbol": sym, "sections": {
            "s-D05 quarterly": sec(quarters, "NSE results XBRL"),
            "c-income financial history": sec(sorted({r["period"] for r in per if re.match(r"^FY", r["period"])}), "NSE results XBRL"),
            "c-transcripts": sec(by("concall"), "NSE announcements: concall transcripts"),
            "c-filings": sec(docs, "NSE filings"),
            "c-own-changes ownership": sec(cat["shareholding"], "NSE shareholding pattern"),
            "pledges": sec(cat["pledges"], "NSE pledge data"),
            "credit_ratings": sec(by("credit_rating"), "NSE announcements"),
            "presentations": sec(by("presentation"), "NSE announcements"),
            "brsr": sec(by("brsr"), "NSE BRSR"),
        }, "shareholding": cat["shareholding"], "transcripts": by("concall"), "presentations": by("presentation")}
except ImportError:  # pragma: no cover  (the command line works without FastAPI)
    router = None
