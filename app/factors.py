"""Factor values for one company as of one date, using only data known at that date's close.

Filing factors use the latest financials.csv row whose `published` date is on or before the as-of date
(a row with no `published` date is used but flagged as a look-ahead risk). Market factors use only price
rows dated on or before the as-of date.

Prices live in data/prices/<SYMBOL>.csv (date,close[,volume]); symbols come from data/companies.json.
"""
import csv
import json
import math
import os
from datetime import date, timedelta
from pathlib import Path

from formulas import _get, compute_all, growth, ratio

ROOT = Path(__file__).parent


def settings():
    """Where the extractor keeps its data. By default next to the program (app/data, app/library). To save straight
    into Atlas instead, set ATLAS_DATA (and optionally ATLAS_LIBRARY), the same variables Atlas reads, in the environment, or put the same
    keys in app/settings.json: {"data_dir": "D:/.../atlas-kanishk/data", "library_dir": "D:/.../atlas-kanishk/library"}.
    Library defaults to a folder called `library` next to the data folder, which is Atlas's layout."""
    cfg = {}
    p = ROOT / "settings.json"
    if p.exists():
        try:
            cfg = json.loads(p.read_text(encoding="utf-8-sig"))   # PowerShell 5 writes a BOM
        except ValueError:
            cfg = {}
    env_data = os.getenv("ATLAS_DATA") or os.getenv("ATLAS_DATA_DIR")   # ATLAS_DATA: the same name Atlas itself reads
    data = env_data or cfg.get("data_dir")
    lib = os.getenv("ATLAS_LIBRARY") or os.getenv("ATLAS_LIBRARY_DIR") or cfg.get("library_dir")
    data = Path(data) if data else ROOT / "data"
    if lib:
        lib = Path(lib)
    else:
        lib = data.parent / "library" if (env_data or cfg.get("data_dir")) else ROOT / "library"
    return {"data": data, "library": lib}


def _data():
    return settings()["data"]


def companies_cfg():
    p = _data() / "companies.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"companies": {}}


def symbol_of(company):
    return companies_cfg().get("companies", {}).get(company, {}).get("symbol")


def price_file(symbol):
    """Stored daily prices. Atlas's own symbols live in data/prices/; any other stock someone opened in the price
    studio lives in data/prices_extra/ (see universe.py). Writers use data/prices/ unless the file is an extra."""
    main = _data() / "prices" / (symbol.replace("^", "") + ".csv")
    if not main.exists():
        extra = _data() / "prices_extra" / (symbol.replace("^", "") + ".csv")
        if extra.exists():
            return extra
    return main


def load_prices(symbol):
    """[(iso_date, close)] sorted by date. Empty list if no file."""
    if not symbol or not price_file(symbol).exists():
        return []
    with open(price_file(symbol), encoding="utf-8", newline="") as f:
        rows = [(r["date"][:10], float(r["close"])) for r in csv.DictReader(f) if r.get("close")]
    return sorted(rows)


def load_ohlc(symbol):
    """[{time, open, high, low, close, volume}] for charts. Old close-only files give open=high=low=close."""
    if not symbol or not price_file(symbol).exists():
        return []
    out = []
    with open(price_file(symbol), encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            if not r.get("close"):
                continue
            c = float(r["close"])
            out.append({"time": r["date"][:10], "open": float(r.get("open") or c), "high": float(r.get("high") or c),
                        "low": float(r.get("low") or c), "close": c, "volume": float(r.get("volume") or 0)})
    return sorted(out, key=lambda x: x["time"])


def index_at(prices, as_of):
    """Index of the last price row dated on or before as_of, or None."""
    i = None
    for k, (d, _) in enumerate(prices):
        if d <= as_of:
            i = k
        else:
            break
    return i


def _close_on_or_before(prices, d):
    i = index_at(prices, d)
    return None if i is None else prices[i][1]


def financial_rows(company):
    with open(_data() / "financials.csv", encoding="utf-8", newline="") as f:
        return sorted((r for r in csv.DictReader(f) if r["company"] == company), key=lambda r: r["fy"])


def rows_known_at(company, as_of):
    """Rows public by as_of. Returns (rows, warnings)."""
    rows, warn = [], []
    for r in financial_rows(company):
        pub = (r.get("published") or "").strip()
        if not pub:
            rows.append(r)
            warn.append(f"{r['fy']} has no published date: possible look-ahead")
        elif pub <= as_of:
            rows.append(r)
    return rows, warn


def _v(value, formula, sources, inputs=None):
    return {"value": None if value is None else round(value, 4), "formula": formula,
            "sources": sorted(set(sources)), "inputs": inputs or {}}


def _num(row, key):
    try:
        return float(row[key]) if row and row.get(key) not in (None, "") else None
    except ValueError:
        return None


def _excess_return(prices, bench, i, n):
    if i is None or i - n < 0:
        return None, None
    d0, d1 = prices[i - n][0], prices[i][0]
    s = prices[i][1] / prices[i - n][1] - 1
    b0, b1 = _close_on_or_before(bench, d0), _close_on_or_before(bench, d1)
    if b0 is None or b1 is None:
        return None, None
    return s - (b1 / b0 - 1), (d0, d1)


def compute(company, as_of=None):
    """{company, as_of, fy, values: {factor: {value, formula, sources, inputs}}, warnings}"""
    cfg = companies_cfg()
    symbol = symbol_of(company)
    bench_symbol = cfg.get("benchmark", {}).get("symbol", "^NSEI")
    prices, bench = load_prices(symbol), load_prices(bench_symbol)
    as_of = as_of or (prices[-1][0] if prices else date.today().isoformat())
    warnings = []
    if not prices:
        warnings.append(f"no price file for {company} ({symbol or 'no symbol in companies.json'}): "
                        "market factors not available")
    elif not bench:
        warnings.append(f"no benchmark price file ({bench_symbol}): relative momentum not available")

    values = {}
    rows, w = rows_known_at(company, as_of)
    warnings += w
    cur = rows[-1] if rows else None
    prev = rows[-2] if len(rows) > 1 else None
    if cur:
        c = compute_all(cur, prev)
        for k in ("revenue_growth", "net_profit_growth", "ebitda_margin", "net_margin", "return_on_equity",
                  "debt_to_equity", "interest_coverage", "cash_conversion"):
            values[k] = _v(c[k]["value"], c[k]["formula"], c[k]["sources"], c[k]["inputs"])
        nm, nm0 = c["net_margin"]["value"], c["net_margin_last_year"]["value"]
        values["net_margin_change"] = _v(None if nm is None or nm0 is None else nm - nm0,
                                         "net_margin - net_margin_last_year",
                                         c["net_margin"]["sources"] + c["net_margin_last_year"]["sources"])
        for nm_, key_ in (("ebitda_growth", "ebitda"), ("cfo_growth", "cfo")):
            g = growth(nm_, cur, prev, key_)
            values[nm_] = _v(g["value"], g["formula"], g["sources"], g["inputs"])
        em, em0 = c["ebitda_margin"]["value"], None
        if prev:
            r0 = ratio("ebitda_margin_prev", prev, "ebitda", "revenue")
            em0 = r0["value"]
            em_src = c["ebitda_margin"]["sources"] + r0["sources"]
        values["ebitda_margin_change"] = _v(None if em is None or em0 is None else em - em0,
                                            "ebitda_margin - last year's ebitda_margin",
                                            em_src if prev else c["ebitda_margin"]["sources"])
        roe, roe0 = c["return_on_equity"]["value"], None
        if prev:
            r1 = ratio("roe_prev", prev, "net_profit", "equity")
            roe0 = r1["value"]
            roe_src = c["return_on_equity"]["sources"] + r1["sources"]
        values["roe_change"] = _v(None if roe is None or roe0 is None else roe - roe0,
                                  "return_on_equity - last year's return_on_equity",
                                  roe_src if prev else c["return_on_equity"]["sources"])
        fcf, rev = c["free_cash_flow"]["value"], _num(cur, "revenue")
        values["fcf_margin"] = _v(None if fcf is None or not rev else fcf / rev, "(cfo - capex) / revenue",
                                  c["free_cash_flow"]["sources"] + _get(cur, "revenue")[1],
                                  {"free_cash_flow": fcf, "revenue": rev})
    else:
        warnings.append(f"no financials published by {as_of}: filing factors not available")

    i = index_at(prices, as_of) if prices else None
    if prices and i is None:
        warnings.append(f"no price on or before {as_of}")
    px_src = [f"prices:{symbol}@{prices[i][0]}"] if i is not None else []
    bench_src = [f"prices:{bench_symbol}"] if bench else []

    # valuation: needs a price and shares outstanding (crore shares) with figures in INR crore
    np_, shares = _num(cur, "net_profit"), _num(cur, "shares_cr")
    ey = None
    if i is not None and np_ is not None and shares and cur.get("unit", "").strip().lower() == "inr crore":
        mcap = prices[i][1] * shares
        ey = np_ / mcap if mcap else None
    values["earnings_yield"] = _v(ey, "net_profit / (close x shares_cr)",
                                  px_src + ([s for s in (cur.get("shares_cr_src") or cur.get("source") or "").split(";")
                                             if s.strip()] if cur else []),
                                  {"close": prices[i][1] if i is not None else None, "shares_cr": shares,
                                   "net_profit": np_})

    for name, n in (("momentum_1m", 21), ("momentum_3m", 63), ("momentum_6m", 126)):
        x, span = _excess_return(prices, bench, i, n) if bench else (None, None)
        values[name] = _v(x, f"{n}-trading-session return - Nifty 50 same-session return", px_src + bench_src,
                          {"from": span[0], "to": span[1]} if span else {})

    hi = None
    if i is not None and i >= 251:
        hi = prices[i][1] / max(c_ for _, c_ in prices[i - 251:i + 1]) - 1
    values["off_52w_high"] = _v(hi, "close / max(close, last 252 trading sessions) - 1", px_src)

    mom121 = None
    if i is not None and i - 252 >= 0 and bench:
        d0, d1 = prices[i - 252][0], prices[i - 21][0]
        b0, b1 = _close_on_or_before(bench, d0), _close_on_or_before(bench, d1)
        if b0 is not None and b1 is not None:
            mom121 = (prices[i - 21][1] / prices[i - 252][1] - 1) - (b1 / b0 - 1)
    values["momentum_12_1"] = _v(mom121, "(return from 252 to 21 trading sessions ago) - Nifty 50's same window", px_src + bench_src)

    dma = None
    if i is not None and i >= 199:
        dma = prices[i][1] / (sum(c_ for _, c_ in prices[i - 199:i + 1]) / 200) - 1
    values["above_200dma"] = _v(dma, "close / 200-session average close - 1", px_src)

    dd = None
    if i is not None and i >= 126:
        peak, worst = prices[i - 126][1], 0.0
        for _, c_ in prices[i - 126:i + 1]:
            peak = max(peak, c_)
            worst = min(worst, c_ / peak - 1)
        dd = worst
    values["max_drawdown_6m"] = _v(dd, "worst peak-to-close fall over the last 126 trading sessions", px_src)

    vol = None
    if i is not None and i >= 63:
        r = [math.log(prices[k][1] / prices[k - 1][1]) for k in range(i - 62, i + 1)]
        m = sum(r) / len(r)
        vol = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1)) * math.sqrt(252)
    values["volatility_3m"] = _v(vol, "stdev(daily log returns, 63 trading sessions) x sqrt(252 sessions/year)", px_src)

    # ---------- world view ----------
    values.update(world_factors(company, as_of, cfg, warnings))

    # ---------- factors you add by hand (data/manual_factors.csv) ----------
    values.update(manual_factors(company, as_of, values, warnings))

    return {"company": company, "symbol": symbol, "as_of": as_of, "fy": cur["fy"] if cur else None,
            "price_date": prices[i][0] if i is not None else None,
            "values": values, "warnings": warnings}


# ---------- world view: macro shocks x exposure, and tagged events ----------

MACRO_LOOKBACK = 63      # trading days (about 3 months)
EVENT_WINDOW = 30        # calendar days an event keeps counting, fading linearly to zero


def exposures():
    p = _data() / "exposures.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def events_file():
    return _data() / "events.csv"


EVENT_FIELDS = ["date", "event_type", "severity", "regions", "summary", "source_url", "added_by", "added_at"]


def load_events():
    if not events_file().exists():
        return None
    with open(events_file(), encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def world_factors(company, as_of, cfg, warnings):
    out = {}
    ex = exposures()
    cx = ex.get("macro", {}).get(company, {})
    for m in cfg.get("macro", []):
        name = f"macro_{m['key']}"
        e = cx.get(m["key"])
        if not e:
            out[name] = _v(None, f"not applicable: no exposure set for {company} in exposures.json", []) | {"na": True}
            continue
        ser = load_prices(m["symbol"])
        # use the last close dated BEFORE as_of: global markets close after India's 3:30 pm IST close
        prev_day = (date.fromisoformat(as_of) - timedelta(days=1)).isoformat()
        j = index_at(ser, prev_day) if ser else None
        if j is None or j - MACRO_LOOKBACK < 0:
            out[name] = _v(None, f"not enough {m['name']} history", [])
            if not ser:
                warnings.append(f"no price file for {m['symbol']} ({m['name']})")
            continue
        chg = ser[j][1] / ser[j - MACRO_LOOKBACK][1] - 1
        out[name] = _v(e * chg, f"exposure x {MACRO_LOOKBACK}-trading-session change in {m['name']}",
                       [f"prices:{m['symbol']}@{ser[j][0]}", f"exposures.json:{ex.get('version', '')}"],
                       {"exposure": e, "change": round(chg, 4), "from": ser[j - MACRO_LOOKBACK][0], "to": ser[j][0]})

    evs = load_events()
    if evs is None:
        out["world_events"] = _v(None, "no events file (data/events.csv)", [])
        return out
    ev_ex = ex.get("events", {})
    d_as_of = date.fromisoformat(as_of)
    total, used = 0.0, []
    for ev in evs:
        # point in time: the event must have happened AND been recorded by as_of
        if ev["date"] > as_of or (ev.get("added_at") or "")[:10] > as_of:
            continue
        age = (d_as_of - date.fromisoformat(ev["date"])).days
        e = ev_ex.get(ev["event_type"], {}).get(company)
        if age > EVENT_WINDOW or not e:
            continue
        part = e * int(ev["severity"]) / 3 * (1 - age / EVENT_WINDOW)
        used.append({"date": ev["date"], "event_type": ev["event_type"], "severity": int(ev["severity"]),
                     "exposure": e, "part": round(part, 4), "summary": ev["summary"],
                     "source_url": ev["source_url"]})
    # many headlines report the same story: within each event type only the strongest one counts
    strongest = {}
    for u in used:
        if abs(u["part"]) > abs(strongest.get(u["event_type"], {"part": 0})["part"]):
            strongest[u["event_type"]] = u
    for u in used:
        u["counted"] = strongest.get(u["event_type"]) is u
    total = sum(u["part"] for u in strongest.values())
    out["world_events"] = _v(max(-1.0, min(1.0, total)),
                             f"strongest event per type: exposure x severity/3 x fade over {EVENT_WINDOW} calendar days, "
                             "summed across types, clipped to -1..1",
                             [u["source_url"] for u in used] or ["events.csv: none in window"],
                             {"events": used})
    return out


def manual_factors(company, as_of, have, warnings):
    """Any factor named in weights.json that code does not compute is read from data/manual_factors.csv:
    company,factor,date,value,source   (latest row dated on or before as_of; source = a link or page id)."""
    from analysis import load_weights
    wanted = [f["name"] for f in load_weights()["factors"] if f["name"] not in have]
    if not wanted:
        return {}
    path = _data() / "manual_factors.csv"
    rows = []
    if path.exists():
        with open(path, encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
    out = {}
    for name in wanted:
        cand = sorted((r for r in rows if r["company"] == company and r["factor"] == name
                       and r["date"] <= as_of and r.get("value") not in (None, "")), key=lambda r: r["date"])
        if cand:
            r = cand[-1]
            if not (r.get("source") or "").strip():
                warnings.append(f"manual factor {name} for {company} has no source")
            out[name] = _v(float(r["value"]), f"entered by hand on {r['date']}", [r.get("source") or "no source"])
        else:
            out[name] = _v(None, "no manual value yet (data/manual_factors.csv)", [])
    return out
