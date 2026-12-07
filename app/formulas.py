"""Formula helpers. The approved library itself now lives in data/formulas.json (see formula_system.py).
Code does all maths; models never calculate.

Every function returns a dict: value, formula, inputs, sources.
Missing input -> value None (never zero).
"""


def _r(name, formula, value, inputs, sources):
    return {"name": name, "formula": formula,
            "value": None if value is None else round(value, 4),
            "inputs": inputs, "sources": sorted(set(sources))}


def _missing(*vals):
    return any(v is None for v in vals)


def _split(s):
    return [x.strip() for x in str(s or "").split(";") if x.strip()]


def _get(row, key):
    """(value, [source ids]). A figure's own `<key>_src` column wins over the row-level `source`.
    Several ids may be separated by ';'."""
    if row is None:
        return None, []
    v = row.get(key)
    return (None if v in (None, "") else float(v)), _split(row.get(f"{key}_src") or row.get("source"))


def growth(name, cur, prev, key):
    a, s1 = _get(cur, key)
    b, s2 = _get(prev, key)
    val = None if _missing(a, b) or b == 0 else (a - b) / abs(b)
    return _r(name, f"({key} this year - {key} last year) / |{key} last year|", val,
              {f"{key}_this_year": a, f"{key}_last_year": b}, s1 + s2)


def ratio(name, row, num, den, formula=None):
    a, s1 = _get(row, num)
    b, s2 = _get(row, den)
    val = None if _missing(a, b) or b == 0 else a / b
    return _r(name, formula or f"{num} / {den}", val, {num: a, den: b}, s1 + s2)


def free_cash_flow(row):
    cfo, s1 = _get(row, "cfo")
    capex, s2 = _get(row, "capex")
    val = None if _missing(cfo, capex) else cfo - capex
    return _r("free_cash_flow", "cfo - capex", val, {"cfo": cfo, "capex": capex}, s1 + s2)


def compute_all(cur, prev):
    """Run every approved formula in data/formulas.json (formula_system) for one company-year against the prior year.
    Each result keeps the old shape (name, formula, value, inputs, sources) and adds unit, status and checks.
    A result whose period/unit/range checks fail hard has value None and status "blocked"."""
    import formula_system
    return formula_system.run_all(cur, prev)
