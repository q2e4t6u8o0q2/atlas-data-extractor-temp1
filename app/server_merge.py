"""Runs ON the Atlas server: merges one company the extractor saved (a bundle folder) into the server's Atlas.

    python server_merge.py <bundle folder> <atlas folder> [--no-prices]

The bundle (made by server_push.py on the PC) holds bundle.json and library/ files for one report. Rules:
  companies.json   add the company if missing; an existing entry keeps its values, missing keys are filled in
  financials.csv   one row per company+year+scope: the PC's non-empty figures win, the server's other figures stay
  approvals.jsonl  append lines the server doesn't have yet
  reports.json     set this report's entry
  links.json       the company's links from the PC replace the server's links from the same reports
  library/         entries, original PDF and tables of this report are copied; index.json is rebuilt
Running it twice changes nothing the second time. A .bak copy is kept of each data file before it changes.
Standard library only: it runs with any Python 3 on the server. Prints one JSON line with what changed.
"""
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path


def _bak(p):
    if p.exists():
        shutil.copy2(p, p.with_name(p.name + ".bak"))


def _write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(p)


def merge_company(data, name, entry):
    p = data / "companies.json"
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"companies": {}}
    cos = d.setdefault("companies", {})
    old = cos.get(name)
    new = dict(entry) if old is None else {**entry, **old}
    if old == new:
        return "unchanged"
    cos[name] = new
    _bak(p)
    _write(p, json.dumps(d, indent=2, ensure_ascii=False) + "\n")
    return "added" if old is None else "updated"


def merge_rows(data, rows):
    p = data / "financials.csv"
    head, have = [], []
    if p.exists():
        with open(p, encoding="utf-8", newline="") as f:
            r = csv.DictReader(f)
            head, have = list(r.fieldnames or []), list(r)
    key = lambda x: (x.get("company"), x.get("fy"), x.get("basis"))  # noqa: E731
    idx = {key(x): i for i, x in enumerate(have)}
    added = updated = 0
    for row in rows:
        head += [c for c in row if c not in head]
        i = idx.get(key(row))
        if i is None:
            have.append(dict(row))
            idx[key(row)] = len(have) - 1
            added += 1
            continue
        merged = dict(have[i])
        merged.update({k: v for k, v in row.items() if v not in (None, "")})
        if merged != have[i]:
            have[i] = merged
            updated += 1
    if added or updated:
        _bak(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=head, extrasaction="ignore")
            w.writeheader()
            w.writerows(have)
        tmp.replace(p)
    return {"added": added, "updated": updated}


def merge_approvals(data, lines):
    p = data / "review" / "approvals.jsonl"
    seen = set()
    if p.exists():
        for ln in p.read_text(encoding="utf-8").splitlines():
            try:
                seen.add(json.dumps(json.loads(ln), sort_keys=True))
            except ValueError:
                pass
    new = [x for x in lines if json.dumps(x, sort_keys=True) not in seen]
    if new:
        _bak(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            for x in new:
                f.write(json.dumps(x, ensure_ascii=False) + "\n")
    return len(new)


def merge_reports(data, reports):
    p = data / "review" / "reports.json"
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    ch = {k: v for k, v in reports.items() if d.get(k) != v}
    if ch:
        d.update(ch)
        _bak(p)
        _write(p, json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    return len(ch)


def merge_links(data, name, doc_key, co):
    if not co:
        return 0
    p = data / "links.json"
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"version": 1, "companies": {}}
    cur = d.setdefault("companies", {}).setdefault(name, {"symbol": co.get("symbol"), "links": []})
    mine = co.get("links", [])
    keys = {x.get("doc_key") for x in mine} | {doc_key}
    links = [x for x in cur.get("links", []) if x.get("doc_key") not in keys] + mine
    if links == cur.get("links"):
        return 0
    cur["links"] = links
    _bak(p)
    _write(p, json.dumps(d, indent=1, ensure_ascii=False) + "\n")
    return len(mine)


def copy_library(src, lib):
    n = 0
    if not src.exists():
        return n
    for f in src.rglob("*"):
        if f.is_file():
            dst = lib / f.relative_to(src)
            if dst.exists() and dst.stat().st_size == f.stat().st_size and dst.read_bytes() == f.read_bytes():
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            n += 1
    return n


def merge_extra(bundle, data):
    """NSE catalogue/XBRL copied; period figures and checks replace only this symbol's rows (all other rows kept)."""
    import csv
    ex = bundle / "extra"
    n = 0
    if not ex.exists():
        return n
    n += copy_library(ex / "filings_nse", data / "filings_nse")
    for fn in ("period_figures.csv", "period_checks.csv"):
        src = ex / fn
        if not src.exists():
            continue
        with open(src, encoding="utf-8", newline="") as f:
            r = csv.DictReader(f)
            new, cols = list(r), r.fieldnames
        if not new:
            continue
        sym = new[0]["symbol"]
        dst = data / fn
        old = []
        if dst.exists():
            with open(dst, encoding="utf-8", newline="") as f:
                old = [x for x in csv.DictReader(f) if x.get("symbol") != sym]
        _bak(dst)
        with open(dst, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(old + new)
        n += len(new)
    return n


def merge(bundle, atlas):
    bundle, atlas = Path(bundle), Path(atlas)
    b = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    data = atlas / "data"
    out = {"company": b["company"], "doc_key": b["doc_key"]}
    out["company_entry"] = merge_company(data, b["company"], b["entry"])
    out["rows"] = merge_rows(data, b.get("rows", []))
    out["approvals"] = merge_approvals(data, b.get("approvals", []))
    out["reports"] = merge_reports(data, b.get("reports", {}))
    out["links"] = merge_links(data, b["company"], b["doc_key"], b.get("links"))
    out["library_files"] = copy_library(bundle / "library", atlas / "library")
    out["period_rows"] = merge_extra(bundle, data)
    return out


def rebuild_index(atlas, py):
    r = subprocess.run([py, "-c", "import library; print(len(library.build_index()))"], cwd=atlas,
                       capture_output=True, text=True, timeout=300)
    return r.stdout.strip() if r.returncode == 0 else "failed: " + (r.stderr.strip().splitlines() or ["?"])[-1]


def fetch_price(atlas, py, symbol):
    r = subprocess.run([py, "-c", "import sys, fetch_prices as f; print(f.fetch(sys.argv[1]))", symbol], cwd=atlas,
                       capture_output=True, text=True, timeout=180)
    return r.stdout.strip() if r.returncode == 0 else "failed: " + (r.stderr.strip().splitlines() or ["?"])[-1]


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    bundle, atlas = Path(args[0]), Path(args[1]).expanduser()
    out = merge(bundle, atlas)
    py = str(atlas / ".venv" / "bin" / "python")
    py = py if Path(py).exists() else sys.executable
    if out["library_files"]:
        out["index"] = rebuild_index(atlas, py)
    sym = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))["entry"].get("symbol")
    if sym and "--no-prices" not in sys.argv and not (atlas / "data" / "prices" / f"{sym.replace('^', '')}.csv").exists():
        out["prices"] = fetch_price(atlas, py, sym)
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
