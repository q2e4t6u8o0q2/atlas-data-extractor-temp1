"""Copy one company from the extractor's data to the Atlas server, after the extractor saved it on this PC.

Off unless a server is set, in app/settings.json:
    {"server": {"host": "1.2.3.4", "user": "me", "key": "C:/Users/me/.ssh/id_ed25519", "dir": "atlas"}}
or with the environment variables ATLAS_SERVER (user@host), ATLAS_SERVER_KEY and ATLAS_SERVER_DIR.
"dir" is the Atlas folder on the server, relative to the home folder (default "atlas").

It sends everything this PC has for the company (companies.json entry, figure rows, approvals, report records,
links, and the report pages/PDF/tables in the library) to <dir>/import/<stamp>-<company>/ over ssh, then runs
server_merge.py there, which adds it to the server's data without overwriting anything else. Sending again is safe.
Uses the ssh and scp commands that come with Windows; the key must not need a password.
"""
import csv
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import factors as fx

HERE = Path(__file__).parent


def config():
    s = {}
    p = HERE / "settings.json"
    if p.exists():
        try:
            s = json.loads(p.read_text(encoding="utf-8-sig")).get("server") or {}
        except ValueError:
            s = {}
    env = os.getenv("ATLAS_SERVER")
    if env:
        user, _, host = env.rpartition("@")
        s = {**s, "host": host, "user": user or s.get("user")}
    s["key"] = os.getenv("ATLAS_SERVER_KEY") or s.get("key")
    s["dir"] = os.getenv("ATLAS_SERVER_DIR") or s.get("dir") or "atlas"
    return s if s.get("host") else None


def bundle(name, doc_key, dest):
    """Write bundle.json + library files for company `name` into folder dest."""
    data, lib = fx._data(), fx.settings()["library"]
    cos = json.loads((data / "companies.json").read_text(encoding="utf-8")).get("companies", {})
    if name not in cos:
        raise ValueError(f"{name} is not in this PC's companies.json")
    with open(data / "financials.csv", encoding="utf-8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["company"] == name]
    appr = []
    ap = data / "review" / "approvals.jsonl"
    if ap.exists():
        for ln in ap.read_text(encoding="utf-8").splitlines():
            try:
                x = json.loads(ln)
            except ValueError:
                continue
            if x.get("company") == name:
                appr.append(x)
    rp = data / "review" / "reports.json"
    reports = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else {}
    reports = {k: v for k, v in reports.items() if v.get("company") == name or k == doc_key}
    lp = data / "links.json"
    links = json.loads(lp.read_text(encoding="utf-8")).get("companies", {}).get(name) if lp.exists() else None
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "bundle.json").write_text(json.dumps({"company": name, "doc_key": doc_key, "entry": cos[name], "rows": rows,
                                                  "approvals": appr, "reports": reports, "links": links},
                                                 ensure_ascii=False), encoding="utf-8")
    for k in reports:
        for rel in (f"entries/{k}.jsonl", f"originals/{k}.pdf"):
            if (lib / rel).exists():
                (dest / "library" / rel).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(lib / rel, dest / "library" / rel)
        if (lib / "tables" / k).is_dir():
            shutil.copytree(lib / "tables" / k, dest / "library" / "tables" / k)
    _extras(name, cos[name], data, lib, dest)
    shutil.copy2(HERE / "server_merge.py", dest / "server_merge.py")
    return dest


def _extras(name, entry, data, lib, dest):
    """Everything gathered beyond the latest report: every library document of the company (older annual reports,
    BRSR; keyed by its document prefix), the NSE catalogue + XBRL, and its per-period figures and checks."""
    sym = (entry.get("symbol") or "").removesuffix(".NS")
    try:
        import ingest
        pre = ingest.company_prefix(name, sym)
    except Exception:  # noqa: BLE001
        pre = sym
    if pre:
        for sub, pat in (("entries", pre + "-*.jsonl"), ("originals", pre + "-*.pdf")):
            for f in (lib / sub).glob(pat) if (lib / sub).is_dir() else []:
                (dest / "library" / sub).mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, dest / "library" / sub / f.name)
        t = lib / "tables"
        for d in (t.glob(pre + "-*") if t.is_dir() else []):
            if d.is_dir() and not (dest / "library" / "tables" / d.name).exists():
                shutil.copytree(d, dest / "library" / "tables" / d.name)
    nse = data / "filings_nse" / sym
    if sym and nse.is_dir():
        shutil.copytree(nse, dest / "extra" / "filings_nse" / sym, ignore=shutil.ignore_patterns("pdf"))
    for fn in ("period_figures.csv", "period_checks.csv"):
        p = data / fn
        if sym and p.exists():
            with open(p, encoding="utf-8", newline="") as f:
                r = csv.DictReader(f)
                rows = [x for x in r if x.get("symbol") == sym]
                cols = r.fieldnames
            (dest / "extra").mkdir(parents=True, exist_ok=True)
            with open(dest / "extra" / fn, "w", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=cols)
                w.writeheader()
                w.writerows(rows)


def _ssh_opts(cfg):
    o = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "StrictHostKeyChecking=accept-new",
         "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
    if cfg.get("key"):
        o += ["-i", str(Path(cfg["key"]).expanduser())]
    return o


def _run(run, cmd, tries=3):
    """Run cmd, up to `tries` times (a dropped connection is the usual failure). Returns (ok, stdout or error)."""
    err = ""
    for i in range(tries):
        try:
            r = run(cmd, capture_output=True, text=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as e:
            err = str(e)
        else:
            if r.returncode == 0:
                return True, r.stdout
            lines = (r.stderr or r.stdout or "").strip().splitlines()
            err = lines[-1] if lines else f"exit {r.returncode}"
        if i < tries - 1:
            time.sleep(3 * (i + 1))
    return False, err


def _result(out):
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError, AttributeError):
        return None


def push(name, doc_key, cfg=None, run=subprocess.run):
    """Send company `name` to the server and merge it there. Returns {"ok": bool, "message": str, "detail": {...}}.
    Figures and report pages go first (small) and are merged at once; the report PDFs follow and are merged after.
    Each upload is tried 3 times. Every step is safe to repeat, so "Send to server again" just runs it all again."""
    cfg = cfg or config()
    if not cfg:
        return {"ok": False, "message": "No server set (settings.json \"server\"); saved on this PC only."}
    target = f"{cfg['user']}@{cfg['host']}" if cfg.get("user") else cfg["host"]
    d = cfg["dir"].strip("/")
    slug = time.strftime("%Y%m%d-%H%M%S-") + (re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-") or "company")
    remote = f"{d}/import/{slug}"
    opts = _ssh_opts(cfg)
    merge = ["ssh", *opts, target, f"python3 '{remote}/server_merge.py' '{remote}' \"$HOME/{d}\""]
    with tempfile.TemporaryDirectory() as tmp:
        local = bundle(name, doc_key, Path(tmp) / slug)
        pdfs = local / "library" / "originals"
        held = Path(tmp) / "originals"
        if pdfs.exists():
            pdfs.rename(held)
        for cmd in (["ssh", *opts, target, f"mkdir -p '{d}/import'"],
                    ["scp", "-r", "-q", *opts, str(local), f"{target}:{d}/import/"]):
            ok, out = _run(run, cmd)
            if not ok:
                return {"ok": False, "message": "Server copy failed: " + out}
        ok, out = _run(run, merge, tries=1)
        detail = _result(out) if ok else None
        if not detail:
            return {"ok": False, "message": "Server merge failed: " + str(out).strip()[-300:]}
        pdf_note = ""
        if held.exists() and any(held.iterdir()):
            ok, out = _run(run, ["ssh", *opts, target, f"mkdir -p '{remote}/library'"])
            if ok:
                ok, out = _run(run, ["scp", "-r", "-q", *opts, str(held), f"{target}:{remote}/library/"])
            if ok:
                ok, out = _run(run, merge, tries=1)
                more = _result(out) if ok else None
                if more:
                    detail["library_files"] = detail.get("library_files", 0) + more.get("library_files", 0)
                    detail["index"] = more.get("index", detail.get("index"))
                else:
                    ok = False
            if not ok:
                pdf_note = f"; the report PDF did not copy ({str(out).strip()[-200:]}), figures are there, send again for the PDF"
    if not pdf_note:
        _run(run, ["ssh", *opts, target, f"rm -rf '{remote}'"], tries=1)   # staging folder no longer needed
    rows = detail.get("rows", {})
    msg = (f"Saved on the server ({cfg['host']}): company {detail.get('company_entry')}, "
           f"{rows.get('added', 0)} figure rows added, {rows.get('updated', 0)} updated, "
           f"{detail.get('library_files', 0)} report files copied, {detail.get('period_rows', 0)} period rows")
    if detail.get("prices"):
        msg += f"; prices: {detail['prices']}"
    return {"ok": True, "message": msg + pdf_note, "detail": detail}
