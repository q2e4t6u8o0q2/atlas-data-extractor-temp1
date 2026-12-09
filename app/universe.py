"""Every NSE stock, not just the companies Atlas analyses (16 Oct 2026).

Lists come from NSE (tools/fetch_universe.py saves them in data/universe/ with source and date):
  equity.csv     all NSE-listed shares (symbol, name, ISIN)
  <index>.csv    members of NIFTY 50, BANK, IT, 500 ... (name, industry, symbol)

What this gives the app:
  search(q)          find any listed share (plus Atlas's own symbols: indices, commodities, currencies)
  lists()/members()  ready-made watchlists from the NSE index lists
  quotes(symbols)    last price and day change for many symbols in one Yahoo call (cached a few minutes)
  ensure_prices(s)   a chart for any stock: daily history is fetched from Yahoo the first time it is opened and
                     kept in data/prices_extra/ (refreshed when older than 12 hours). These stocks get charts and
                     prices only; Atlas analysis, scores and filings stay on the covered companies.
Prices are Yahoo Finance (unofficial; may lag the exchange).
"""
import csv
import json
import re
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException

import factors as fx

router = APIRouter()
ROOT = Path(__file__).parent
TICK = re.compile(r"^[A-Z0-9&\-]{1,20}(\.[A-Z]{1,3})?$")   # NSE/BSE and other Yahoo suffixes (.SS, .NYB ...)
_lock = threading.Lock()
_sym_locks = {}
_cache = {}
QUOTE_TTL = 300
REFRESH_S = 12 * 3600


def _dir():
    return fx._data() / "universe"


def extra_dir():
    return fx._data() / "prices_extra"


def _read(name):
    p = _dir() / f"{name}.csv"
    if not p.exists():
        return []
    with open(p, encoding="utf-8-sig", newline="") as f:
        return [{k.strip(): (v or "").strip() for k, v in r.items() if k} for r in csv.DictReader(f)]


def sources():
    p = _dir() / "sources.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _load():
    """{symbol.NS: {name, short, isin, industry}} built once per file change."""
    p = _dir() / "equity.csv"
    stamp = p.stat().st_mtime if p.exists() else 0
    hit = _cache.get("eq")
    if hit and hit[0] == stamp:
        return hit[1]
    out = {}
    for r in _read("equity"):
        if r.get("SERIES") not in ("EQ", "BE", "BZ", "SM", "ST", ""):
            continue
        s = r.get("SYMBOL")
        if s:
            out[s + ".NS"] = {"name": r.get("NAME OF COMPANY") or s, "short": s, "isin": r.get("ISIN NUMBER", ""),
                              "kind": "stock", "exchange": "NSE"}
    for r in _read("nifty500"):   # industry for the 500 biggest
        s = (r.get("Symbol") or "") + ".NS"
        if s in out:
            out[s]["industry"] = r.get("Industry", "")
    _cache["eq"] = (stamp, out)
    return out


def meta(symbol):
    """Name and kind for any symbol: Atlas's own directory first, then the NSE list."""
    import market
    d = market.directory().get(symbol)
    if d:
        return d
    m = _load().get(symbol)
    if m:
        return m
    if symbol.endswith(".BO"):
        return {"name": symbol[:-3], "short": symbol[:-3], "kind": "stock", "exchange": "BSE"}
    return {}


def _plain(s):
    """Name as people type it: '&' and 'and' are the same, dots and extra spaces dropped ('Oil and Natural Gas'
    finds 'Oil & Natural Gas Corporation Limited')."""
    s = re.sub(r"\s*&\s*", " AND ", (s or "").upper())
    return re.sub(r"\s+", " ", re.sub(r"[.,]", "", s)).strip()


_SUFFIX = re.compile(r"\s+(LIMITED|LTD|INC|CO|COMPANY|CORP|CORPORATION)$")


def _core(s):
    """_plain() without a trailing 'Limited' / 'Ltd' ('Bharti Airtel Ltd' = 'Bharti Airtel Limited')."""
    s = _plain(s)
    while True:
        t = _SUFFIX.sub("", s)
        if t == s or not t:
            return s
        s = t


def _acronyms(name):
    """Initials of a company name: 'Larsen & Toubro Limited' -> {'L&T', 'LT'}, 'State Bank of India' -> {'SBOI'}."""
    words = [w for w in _core(name).split() if w]
    a = "".join("&" if w == "AND" else w[0] for w in words)
    return {a, a.replace("&", "")} if len(words) > 1 else set()


def _words_match(q, name):
    """Every word of the query starts a different word of the name, in order ('Sun Pharma' ~ 'Sun Pharmaceutical')."""
    qw, i = q.split(), 0
    for w in name.split():
        if i < len(qw) and w.startswith(qw[i]):
            i += 1
    return i == len(qw)


def search(q, limit=20):
    raw, q = (q or "").strip().upper(), _core(q)   # symbols keep their '&' (M&M); names are compared plain
    raw_core = _SUFFIX.sub("", raw)
    if not q:
        return []
    import market
    pool = {}
    for s, v in market.directory().items():
        pool[s] = dict(v, symbol=s, atlas=bool(v.get("company")))
    for s, v in _load().items():
        pool.setdefault(s, dict(v, symbol=s, atlas=False))
    alias = {}   # Atlas's own aliases for covered companies ('hul' -> HINDUNILVR.NS)
    for v in fx.companies_cfg().get("companies", {}).values():
        for a in v.get("aliases", []):
            alias.setdefault(_core(a), set()).add(v.get("symbol"))
    scored = []
    for s, v in pool.items():
        short, name = (v.get("short") or s).upper(), _plain(v.get("name"))
        if short in (raw, raw_core) or s in alias.get(q, ()):
            sc = 0
        elif short.startswith(raw_core):
            sc = 1
        elif name.startswith(q) or _core(name) == q or raw_core.replace(" ", "") in _acronyms(v.get("name")):
            sc = 2
        elif _words_match(q, name):
            sc = 3
        elif raw_core in short or q in name:
            sc = 4
        else:
            continue
        # same score: covered companies, then the big ones (they carry an index industry), then short symbols
        scored.append((sc, 0 if v.get("atlas") else 1, 0 if v.get("industry") else 1, len(short), s, v))
    scored.sort(key=lambda x: x[:5])
    return [{"symbol": s, "short": v.get("short") or s, "name": v.get("name", ""), "kind": v.get("kind", "stock"),
             "exchange": v.get("exchange", ""), "industry": v.get("industry", ""), "atlas": v.get("atlas", False)}
            for *_, s, v in scored[:limit]]


def lists():
    src = sources()
    out = []
    for key, v in src.items():
        if key == "equity":
            continue
        out.append({"key": key, "name": v.get("name", key), "count": v.get("rows"), "fetched": v.get("fetched"),
                    "source": v.get("url")})
    order = ["nifty50", "niftynext50", "niftybank", "niftyit", "niftyfin", "niftyauto", "niftyfmcg", "niftypharma",
             "niftymetal", "niftyenergy", "niftyrealty", "nifty100", "niftymidcap100", "niftysmallcap100", "nifty500"]
    out.sort(key=lambda x: order.index(x["key"]) if x["key"] in order else 99)
    return out


def members(key):
    if not re.match(r"^[a-z0-9]+$", key or ""):
        raise HTTPException(400, "bad list")
    rows = _read(key)
    if not rows:
        raise HTTPException(404, "list not downloaded yet (run tools/fetch_universe.py)")
    return [{"symbol": r.get("Symbol", "") + ".NS", "short": r.get("Symbol", ""), "name": r.get("Company Name", ""),
             "industry": r.get("Industry", "")} for r in rows if r.get("Symbol")]


# ---------------------------------------------------------------- prices for any stock

def has_prices(symbol):
    return fx.price_file(symbol).exists()


def _extra_file(symbol):
    return extra_dir() / (symbol.replace("^", "") + ".csv")


def ensure_prices(symbol):
    """Make sure a chart can be drawn for `symbol`. Returns None when ready, or a reason it could not be fetched."""
    main = fx._data() / "prices" / (symbol.replace("^", "") + ".csv")
    if main.exists():
        return None
    ex = _extra_file(symbol)
    if ex.exists() and time.time() - ex.stat().st_mtime < REFRESH_S:
        return None
    if not (TICK.match(symbol) or symbol.startswith("^") or "=" in symbol or symbol.endswith("-USD")):
        return "not a ticker Atlas can look up"
    with _lock:
        lk = _sym_locks.setdefault(symbol, threading.Lock())
    with lk:
        if ex.exists() and time.time() - ex.stat().st_mtime < REFRESH_S:
            return None
        try:
            import yfinance as yf
            df = yf.Ticker(symbol).history(period="10y", interval="1d", auto_adjust=True)
        except Exception as e:  # noqa: BLE001
            return f"Yahoo Finance unreachable ({type(e).__name__})" if not ex.exists() else None
        if df is None or df.empty:
            return "Yahoo Finance has no prices for this symbol" if not ex.exists() else None
        ex.parent.mkdir(parents=True, exist_ok=True)
        tmp = ex.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["date", "open", "high", "low", "close", "volume"])
            for idx, r in df.iterrows():
                if r["Close"] == r["Close"]:
                    w.writerow([idx.strftime("%Y-%m-%d"), round(float(r["Open"]), 4), round(float(r["High"]), 4),
                                round(float(r["Low"]), 4), round(float(r["Close"]), 4), int(r.get("Volume", 0) or 0)])
        tmp.replace(ex)
    return None


def quotes(symbols):
    """{symbol: {price, change, change_pct, as_of}} from one batched Yahoo download; each symbol cached 5 minutes."""
    symbols = [s for s in dict.fromkeys(symbols) if s][:120]
    now = time.time()
    out, need = {}, []
    for s in symbols:
        hit = _cache.get(("q", s))
        if hit and now - hit[0] < QUOTE_TTL:
            out[s] = hit[1]
        else:
            need.append(s)
    for attempt in range(2):   # Yahoo often drops part of a big batch; ask again once for the ones it skipped
        need = [s for s in need if s not in out]
        if not need:
            break
        try:
            import yfinance as yf
            d = yf.download(need, period="1mo", interval="1d", group_by="ticker", progress=False, auto_adjust=False,
                            threads=attempt == 0)
            for s in need:
                try:
                    c = (d[s]["Close"] if len(need) > 1 else d["Close"]).dropna()
                    if hasattr(c, "columns"):
                        c = c.iloc[:, 0]
                    if len(c) == 0:
                        continue
                    last, prev = float(c.iloc[-1]), (float(c.iloc[-2]) if len(c) > 1 else None)
                    from periods import period_return
                    observed = [(i.strftime("%Y-%m-%d"), float(v)) for i, v in c.items()]
                    q = {"week_pct": period_return(observed, "1W"), "price": last, "change": (last - prev) if prev else None,
                         "change_pct": ((last / prev - 1) * 100) if prev else None,
                         "as_of": c.index[-1].strftime("%Y-%m-%d"), "spark": [round(float(v), 2) for v in c.tolist()]}
                    out[s] = q
                    _cache[("q", s)] = (now, q)
                except Exception:  # noqa: BLE001
                    continue
        except Exception:  # noqa: BLE001
            pass
    ref = max([v["as_of"] for v in out.values() if v.get("as_of")] or [_last_session()])
    for s in symbols:   # fall back to stored closes for anything Yahoo did not return
        if s not in out:
            import market
            q = market.quote(s)
            if q:
                d = str(q["date"] or "")[:10]
                out[s] = {"price": q["last"], "change": q["change"], "change_pct": q["change_pct"], "as_of": q["date"],
                          "stored": True, "stale": bool(d) and d < ref, "week_pct": q.get("r1w")}
    return out


def _last_session():
    """Date of the most recent weekday close in India (today after 15:30 IST, else the weekday before).
    NSE holidays are not known here, so on a holiday a one-day-old close can be marked stale."""
    import datetime as dt
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    d = now.date() if (now.hour, now.minute) >= (15, 30) else now.date() - dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d.isoformat()


# ---------------------------------------------------------------- API

@router.get("/universe/search")
def api_search(q: str = "", limit: int = 20):
    return search(q, min(max(limit, 1), 50))


@router.get("/universe/lists")
def api_lists():
    return {"lists": lists(), "count": len(_load()), "source": (sources().get("equity") or {})}


@router.get("/universe/list/{key}")
def api_members(key: str):
    return members(key)


@router.get("/universe/quotes")
def api_quotes(symbols: str = ""):
    return quotes([s.strip() for s in symbols.split(",") if s.strip()])


@router.get("/universe/meta/{symbol}")
def api_meta(symbol: str):
    m = meta(symbol)
    if not m:
        raise HTTPException(404, "unknown symbol")
    return dict(m, symbol=symbol, prices=has_prices(symbol))
