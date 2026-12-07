"""Market data for the website: symbol directory, quotes, period returns, OHLC series, seasonals, heatmap.
All from the stored daily prices (data/prices/*.csv, Yahoo Finance, end of day). Nothing is real-time."""
import math
from datetime import date, timedelta

import factors as fx
from periods import range_start, period_return


def directory():
    """Every symbol Atlas has prices for: {symbol: {name, kind, company?}}."""
    cfg = fx.companies_cfg()
    out = {}
    for name, v in cfg.get("companies", {}).items():
        out[v["symbol"]] = {"name": name, "kind": "stock", "company": name, "exchange": "NSE",
                            "short": v["symbol"].split(".")[0]}
    b = cfg.get("benchmark", {})
    if b.get("symbol"):
        out[b["symbol"]] = {"name": b.get("name", b["symbol"]), "kind": "index", "exchange": "NSE", "short": "NIFTY 50"}
    for m in cfg.get("macro", []):
        out[m["symbol"]] = {"name": m["name"], "kind": "macro", "key": m["key"], "short": m["key"].upper()}
    out = {s: v for s, v in out.items() if fx.price_file(s).exists()}
    try:   # stocks the user added themselves (prices only)
        import mystocks
        for s, v in mystocks.directory_entries().items():
            out.setdefault(s, v)
    except Exception:  # noqa: BLE001
        pass
    return out


def ohlc(symbol, rng="1Y"):
    rows = fx.load_ohlc(symbol)
    if not rows:
        return []
    start = _range_start(rows[-1]["time"], rng)
    return [r for r in rows if r["time"] >= start] if start else rows


def _range_start(last, rng):
    return range_start(last, rng)


def quote(symbol):
    """Last close, day change, period returns (1W..1Y, YTD), 52-week range. None if no prices."""
    p = fx.load_prices(symbol)
    if len(p) < 2:
        return None
    last_d, last = p[-1]
    prev = p[-2][1]

    def ret(period):
        return period_return(p, period)

    yr = [c for d, c in p if d >= range_start(last_d, "1Y")]
    meta = directory().get(symbol)
    if meta is None:
        import universe
        meta = universe.meta(symbol)
    return {"symbol": symbol, "name": meta.get("name", symbol), "short": meta.get("short", symbol), "kind": meta.get("kind"),
            "company": meta.get("company"), "date": last_d, "last": last, "change": last - prev,
            "change_pct": (last / prev - 1) * 100, "r1w": ret("1W"), "r1m": ret("1M"), "r3m": ret("3M"), "r6m": ret("6M"),
            "rytd": ret("YTD"), "r1y": ret("1Y"), "high52": max(yr), "low52": min(yr),
            "off_high_pct": (last / max(yr) - 1) * 100}


def quotes(symbols=None):
    syms = symbols or list(directory())
    return [q for q in (quote(s) for s in syms) if q]


def monthly_returns(symbol):
    """{year: {month: return %}} from month-end closes."""
    p = fx.load_prices(symbol)
    ends = {}
    for d, c in p:
        ends[d[:7]] = c
    keys = sorted(ends)
    out = {}
    for a, b in zip(keys, keys[1:]):
        y, m = int(b[:4]), int(b[5:7])
        out.setdefault(y, {})[m] = (ends[b] / ends[a] - 1) * 100
    return out


def seasonals(symbol):
    mr = monthly_returns(symbol)
    by_month = {m: [v[m] for v in mr.values() if m in v] for m in range(1, 13)}
    stats = {m: {"avg": sum(v) / len(v), "up_share": sum(x > 0 for x in v) / len(v), "n": len(v)} if v else None
             for m, v in by_month.items()}
    return {"years": {str(y): v for y, v in mr.items()}, "months": stats}


def indicators(symbol):
    """Plain technical readings from closes (computed here, explained on the page)."""
    rows = fx.load_ohlc(symbol)
    c = [r["close"] for r in rows]
    if len(c) < 30:
        return None

    def sma(n):
        return sum(c[-n:]) / n if len(c) >= n else None

    def ema(n):
        k, e = 2 / (n + 1), c[0]
        for x in c[1:]:
            e = x * k + e * (1 - k)
        return e

    gains = [max(0, c[i] - c[i - 1]) for i in range(len(c) - 14, len(c))]
    losses = [max(0, c[i - 1] - c[i]) for i in range(len(c) - 14, len(c))]
    ag, al = sum(gains) / 14, sum(losses) / 14
    rsi = 100 if al == 0 else 100 - 100 / (1 + ag / al)
    macd = ema(12) - ema(26)
    rets = [math.log(c[i] / c[i - 1]) for i in range(len(c) - 63, len(c))] if len(c) >= 64 else []
    vol = (sum((r - sum(rets) / len(rets)) ** 2 for r in rets) / (len(rets) - 1)) ** 0.5 * math.sqrt(252) * 100 if rets else None
    last = c[-1]
    return {"symbol": symbol, "date": rows[-1]["time"], "close": last, "sma20": sma(20), "sma50": sma(50),
            "sma200": sma(200), "ema20": ema(20), "rsi14": rsi, "macd": macd, "vol63_pct": vol, "volatility_basis": "63 observed trading-session returns; annualized with 252 sessions/year",
            "above_sma50": sma(50) is not None and last > sma(50),
            "above_sma200": sma(200) is not None and last > sma(200)}
