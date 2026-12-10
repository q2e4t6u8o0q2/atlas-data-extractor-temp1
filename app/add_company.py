"""Add a company to Atlas: team tool, runs on this PC only, not part of the Atlas site.

    python tools/add_company.py            (opens http://127.0.0.1:8090 in the browser)

Type a company name. The tool:
  1. finds its NSE symbol (NSE's list of listed shares, data/universe/equity.csv)
  2. finds its latest annual report on NSE and downloads it
  3. reads the statement pages (backend/ingest.py, backend/pdf_tables.py)
  4. checks every figure (backend/fincheck.py: on the page, statements add up, matches last year's stored row,
     standalone/consolidated matches the page heading)
  5. shows what it found. Yes = adds the company to data/companies.json and saves the figures that passed every
     check to data/financials.csv + data/review/approvals.jsonl. Figures that fail a check are listed, never saved.

Listens on 127.0.0.1 only and refuses callers from anywhere else.
"""
import argparse
import http.cookiejar
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
import uuid
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent if (HERE.parent / "unpack.py").exists() else HERE   # Atlas repo, or the standalone extractor folder
if ROOT != HERE:
    subprocess.run([sys.executable, str(ROOT / "unpack.py")], check=True, capture_output=True)   # flat module copies
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import Body, FastAPI, HTTPException, Request  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, Response  # noqa: E402

import addco  # noqa: E402
import factors as fx  # noqa: E402
import links_core  # noqa: E402
import pdf_tables as pt  # noqa: E402
import server_push  # noqa: E402
import universe  # noqa: E402

APPROVER = os.environ.get("ATLAS_APPROVER") or os.environ.get("USERNAME") or "this PC"
DOC = "Annual Report"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
NAMES = {"revenue": "Revenue", "other_income": "Other income", "ebitda": "EBITDA", "depreciation": "Depreciation",
         "interest": "Interest (finance costs)", "pbt": "Profit before tax", "tax": "Tax", "pat": "Profit after tax", "net_profit": "Net profit",
         "total_assets": "Total assets", "equity": "Total equity", "borrowings": "Borrowings", "cash": "Cash",
         "cfo": "Cash from operations", "capex": "Capex", "shares_cr": "Shares (crore)"}
JOBS = {}
RUN_LOCK = threading.Lock()   # one report at a time: runs share pending.csv and the library files


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---------------------------------------------------------------- NSE

def _nse():
    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = [("User-Agent", UA), ("Accept-Language", "en-US,en;q=0.9"), ("Referer", "https://www.nseindia.com/")]
    try:
        op.open("https://www.nseindia.com/", timeout=20).read()   # cookies; the home page often answers 403
    except Exception:  # noqa: BLE001
        pass
    return op


def nse_reports(op, symbol):
    """Annual reports NSE lists for a symbol, newest first: {from, to, published, size, url}."""
    q = urllib.parse.urlencode({"index": "equities", "symbol": symbol})
    data = json.loads(op.open(f"https://www.nseindia.com/api/annual-reports?{q}", timeout=40).read())
    out, seen = [], set()
    for r in data.get("data", []) if isinstance(data, dict) else data:
        url, to = (r.get("fileName") or "").strip(), str(r.get("toYr") or "")
        if not url.lower().endswith(".pdf") or not re.fullmatch(r"20\d\d", to) or to in seen:
            continue
        try:
            pub = datetime.strptime(r.get("disseminationDateTime") or r.get("broadcast_dttm", ""), "%d-%b-%Y %H:%M:%S")
        except ValueError:
            continue
        seen.add(to)
        out.append({"from": r.get("fromYr"), "to": to, "published": pub.date().isoformat(), "size": r.get("attFileSize", ""), "url": url})
    return sorted(out, key=lambda r: r["to"], reverse=True)


def _mirrors(url):
    """NSE's list hands out links on nsearchives.nseindia.in; the same files are on nsearchives.nseindia.com. Both sit
    behind a CDN that sometimes ends a big PDF early without an error (Bharti Airtel FY2026: 22.2-22.4 MB of 22.7 MB,
    no end-of-file marker, 0 readable pages), so download() resumes and checks; the other host is the fallback."""
    alt = url.replace("nseindia.in/", "nseindia.com/")
    return [url, alt] if alt != url else [url]


def _expected_size(url):
    """NSE puts the file size in the name: AR_29749_BHARTIARTL_2025_2026_A_22716516_11072026235841.pdf."""
    m = re.search(r"_(\d{5,9})_\d{10,16}\.pdf$", url, flags=re.I)
    return int(m.group(1)) if m else None


def _complete(dest, want):
    """True when the file is the whole PDF: the size NSE's file name states (if it states one), and it opens with at
    least one readable page."""
    if want and Path(dest).stat().st_size != want:
        return False
    with open(dest, "rb") as f:   # a whole PDF ends with %%EOF; a cut-off one stops mid-stream
        f.seek(0, 2)
        f.seek(max(0, f.tell() - 2048))
        if b"%%EOF" not in f.read():
            return False
    try:
        import pymupdf
        with pymupdf.open(dest) as d:
            return d.page_count > 0
    except Exception:  # noqa: BLE001
        return False


def _fetch(op, url, dest, want):
    """Download to dest. When the server stops early (fewer bytes than NSE's file name states), ask for the rest
    with HTTP Range requests and append, up to 8 times."""
    got = 0
    with open(dest, "wb") as f:
        for _ in range(9):
            h = {"Accept": "application/pdf,*/*"}
            if got:
                h["Range"] = f"bytes={got}-"
            with op.open(urllib.request.Request(url, headers=h), timeout=180) as r:
                if got and r.status != 206:      # server ignored the Range: start again from the top
                    f.seek(0)
                    f.truncate()
                    got = 0
                while chunk := r.read(1 << 20):
                    got += len(chunk)
                    if got > addco.MAX_PDF:
                        raise ValueError("the PDF is over 120 MB")
                    f.write(chunk)
            if not want or got >= want:
                break
    if want and got > want:                      # a cut-off response sometimes carries junk after the real end
        with open(dest, "r+b") as f:
            f.truncate(want)


def download(op, url, dest):
    if not url.startswith("https://"):
        raise ValueError("report link is not https")
    want, last = _expected_size(url), "unknown"
    for u in _mirrors(url):
        for attempt in range(2):
            try:
                _fetch(op, u, dest, want)
            except ValueError:
                raise
            except Exception as e:  # noqa: BLE001
                last = f"{type(e).__name__}: {e}"
                continue
            if not addco._is_pdf(dest):
                last = "NSE did not send a PDF (it may be blocking this network)"
                continue
            if _complete(dest, want):
                return
            last = f"incomplete copy from {u.split('/')[2]} ({Path(dest).stat().st_size} bytes" + (f", expected {want})" if want else ")")
    raise ValueError(f"could not download a complete PDF: {last}; try again later")


# ---------------------------------------------------------------- company name -> symbol

def atlas_name(symbol):
    return next((n for n, v in fx.companies_cfg().get("companies", {}).items() if v.get("symbol") == symbol), None)


def matches(q):
    out = []
    for m in universe.search(q, 12):
        if m["symbol"].endswith(".NS") and m.get("kind", "stock") == "stock":
            nm = atlas_name(m["symbol"]) or re.sub(r"\s+(Limited|Ltd\.?)$", "", m["name"], flags=re.I).strip()
            out.append({"symbol": m["symbol"], "short": m["short"], "name": nm, "in_atlas": bool(atlas_name(m["symbol"]))})
    return out[:6]


# ---------------------------------------------------------------- the run

def summary(rv):
    groups = []
    year = int(re.sub(r"\D", "", (rv.get("report") or {}).get("fy", "")) or 0)
    for g in rv["groups"]:
        if g["basis"] not in ("standalone", "consolidated"):   # scope not read: never saved, just noise
            continue
        if year and g["fy"] not in (f"FY{year}", f"FY{year - 1}"):   # a report states this year and last year only
            continue
        ok, bad = [], []
        for f in pt.FIELDS:
            cands = g["fields"].get(f) or []
            best = next((c for c in cands if c["ok"]), None)
            # two pages that both pass every check but print different amounts: the report has the figure twice
            # (a summary table, a restated column) and code cannot tell which is the statement's; a person decides
            other = next((c for c in cands if c["ok"] and best and c["page_id"] != best["page_id"]
                          and abs(float(c["value"]) - float(best["value"])) > 0.005), None)
            if other:
                bad.append({"field": f, "name": NAMES.get(f, f), "value": best["value"], "page": best["page_id"].rsplit("-p", 1)[-1],
                            "why": f"page {other['page_id'].rsplit('-p', 1)[-1]} prints {other['value']} for the same figure"})
            elif best:
                ok.append({"field": f, "name": NAMES.get(f, f), "value": best["value"], "page": best["page_id"].rsplit("-p", 1)[-1],
                           "id": best["id"], "unit": best.get("extracted_unit", "")})
            elif cands:
                c = cands[0]
                why = next((x["why"] for x in c["checks"] if x["status"] in ("fail", "skip")), "a check failed")
                bad.append({"field": f, "name": NAMES.get(f, f), "value": c["value"], "page": c["page_id"].rsplit("-p", 1)[-1], "why": why})
        if ok or bad:
            groups.append({"fy": g["fy"], "basis": g["basis"], "ok": ok, "bad": bad})
    return groups


def run(job, sym, short, name):
    def step(text):
        job["steps"].append({"text": text, "at": _now()})
    if not RUN_LOCK.acquire(blocking=False):
        step("Waiting for the report already being read to finish")
        RUN_LOCK.acquire()
    try:
        _run(job, step, short, name)
    finally:
        RUN_LOCK.release()


def _run(job, step, short, name):
    try:
        step(f"{name} · NSE symbol {short}")
        op = _nse()
        reps = nse_reports(op, short)
        if not reps:
            raise ValueError("NSE lists no annual report for this company")
        r = reps[0]
        fy = f"FY{r['to']}"
        step(f"Latest annual report: {r['from']}-{r['to'][2:]}, filed on NSE {r['published']}, {r['size']}")
        import ingest
        import library as lib
        key = ingest.auto_key(name, fy, DOC, short)
        have = lib.LIB / "originals" / f"{key}.pdf"
        if have.exists() and addco.reports().get(key, {}).get("url") == r["url"] and _complete(have, _expected_size(r["url"])):
            pdf = have
            step("Already downloaded earlier")
        else:
            step("Downloading the report")
            pdf = Path(tempfile.mkdtemp()) / "report.pdf"
            download(op, r["url"], pdf)
        job["report"] = {**r, "fy": fy}
        res = addco.run_report(job, pdf, name, fy, DOC, r["published"], r["url"], short)   # adds its own steps
        job["doc_key"] = res["doc_key"]
        step("Checking every figure")
        job["groups"] = summary(addco.review_doc(res["doc_key"]))
        try:   # links never stop the figures: a failure here only means no links card
            step("Reading company links (subsidiaries, forex, dealers, suppliers' share)")
            job["links"] = links_core.extract(str(pdf))
            job["links"]["bad_quotes"] = [x["id"] for x in links_core.verify(str(pdf), job["links"]["links"])]
            step(f"Found {len(job['links']['links'])} links in {job['links']['seconds']} s")
        except Exception as e:  # noqa: BLE001
            job["links_error"] = str(e)
        try:   # every other official document and period for the company, never only the latest report
            import sources
            job["sources"] = sources.gather(short, name, step=step)
        except Exception as e:  # noqa: BLE001
            job["sources_error"] = str(e)
        job["state"] = "done"
    except Exception as e:  # noqa: BLE001
        job["state"], job["error"] = "failed", str(e)


def save(job):
    """The Yes: company into companies.json, every passing figure into financials.csv (one row per year + scope)."""
    co = addco.add_company(job["name"], job["short"], [])
    pend = {c["id"]: c for c in pt.load_pending()}
    doc_units = {c.get("extracted_unit") for c in pend.values() if c.get("doc_key") == job["doc_key"]} - {"", None, "unknown"}
    saved, skipped = [], []
    for g in job["groups"]:
        if not g["ok"]:
            continue
        units = {x["unit"] for x in g["ok"]} - {"", None, "unknown"} or doc_units
        if len(units) != 1:
            skipped.append(f"{g['fy']} {g['basis']}: currency unit unclear")
            continue
        unit = units.pop()
        if unit not in addco.UNITS:
            skipped.append(f"{g['fy']} {g['basis']}: unit {unit} not supported")
            continue
        chosen = {x["field"]: x["id"] for x in g["ok"] if x["id"] in pend}
        pt.approve(job["name"], g["fy"], g["basis"], chosen, job["report"]["published"], unit=unit,
                   note=f"approved by {APPROVER} (add-company tool); every code check passed")
        saved.append(f"{g['fy']} {g['basis']}: {len(chosen)} figures")
    return {"company": co, "saved": saved, "skipped": skipped}


def links_path():
    return fx._data() / "links.json"


def save_links(job, off=()):
    """Approved links of this report into data/links.json (same shape Atlas reads). Replaces this report's earlier links."""
    items = [x for x in (job.get("links") or {}).get("links", []) if x["id"] not in set(off) and x["id"] not in job["links"].get("bad_quotes", [])
             and x.get("quote") and x.get("page")]
    p = links_path()
    d = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"version": 1, "companies": {}}
    co = d["companies"].setdefault(job["name"], {"symbol": job["short"], "links": []})
    now = _now()
    rep = job["report"]
    new = [{k: v for k, v in x.items() if k != "id"} | {"doc_key": job["doc_key"], "fy": rep["fy"], "report_url": rep["url"],
                                                         "approved_by": APPROVER, "approved_at": now} for x in items]
    co["links"] = [x for x in co["links"] if x.get("doc_key") != job["doc_key"]] + new
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(p)
    return len(new)


# ---------------------------------------------------------------- web

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = (request.headers.get("host") or "").split(":")[0]
    if request.client is None or request.client.host not in ("127.0.0.1", "::1") or host not in ("127.0.0.1", "localhost"):
        return JSONResponse({"detail": "this tool only answers on this PC"}, status_code=403)
    if request.method == "POST" and request.headers.get("x-atlas-tool") != "1":   # blocks other sites posting here
        return JSONResponse({"detail": "missing tool header"}, status_code=403)
    return await call_next(request)


@app.get("/", response_class=HTMLResponse)
def page():
    return PAGE


@app.post("/find")
def find(body: dict = Body(...)):
    q = str(body.get("q", "")).strip()
    if len(q) < 2:
        raise HTTPException(400, "Type at least 2 letters")
    m = matches(q)
    if not m:
        raise HTTPException(404, "No NSE company matches that name")
    return {"matches": m}


@app.post("/start")
def start(body: dict = Body(...)):
    sym = str(body.get("symbol", ""))
    m = next((x for x in matches(sym.removesuffix(".NS")) if x["symbol"] == sym), None)
    if not m:
        raise HTTPException(400, "Unknown NSE symbol")
    busy = next((j for j in JOBS.values() if j["symbol"] == sym and j["state"] == "running"), None)
    if busy:   # pressing Go twice reuses the run already going
        return {"job": busy["id"]}
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = job = {"id": jid, "state": "running", "steps": [], "name": m["name"], "short": m["short"], "symbol": sym,
                       "in_atlas": m["in_atlas"]}
    threading.Thread(target=run, args=(job, sym, m["short"], m["name"]), daemon=True).start()
    return {"job": jid}


@app.get("/job/{jid}")
def job_state(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, "no such run")
    return JOBS[jid]


def export_csv(job):
    """What the run found, as a spreadsheet (opens in Excel): one line per figure, with the report page link."""
    import csv
    import io
    url = (job.get("report") or {}).get("url", "")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["company", "nse_symbol", "year", "scope", "figure", "value", "unit", "page", "passed_every_check",
                "why_not", "report_page_link"])
    for g in job.get("groups", []):
        for x, ok in [(x, True) for x in g["ok"]] + [(x, False) for x in g["bad"]]:
            w.writerow([job["name"], job["short"], g["fy"], g["basis"], x["name"], x["value"], x.get("unit", ""),
                        x["page"], "yes" if ok else "no", "" if ok else x.get("why", ""),
                        f"{url}#page={x['page']}" if url else ""])
    return "﻿" + buf.getvalue()   # BOM: Excel reads it as UTF-8


@app.get("/export/{jid}")
def export(jid: str):
    job = JOBS.get(jid)
    if not job or job["state"] != "done":
        raise HTTPException(400, "Nothing found yet")
    name = re.sub(r"[^A-Za-z0-9]+", "-", f"{job['short']}-{(job.get('report') or {}).get('fy', '')}").strip("-")
    return Response(export_csv(job), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{name}-figures.csv"'})


@app.post("/yes/{jid}")
def yes(jid: str, body: dict = Body(default={})):
    job = JOBS.get(jid)
    if not job or job["state"] != "done":
        raise HTTPException(400, "Nothing to save yet")
    if job.get("result"):
        return job["result"]
    try:
        job["result"] = save(job)
        if job.get("links"):
            job["result"]["links_saved"] = save_links(job, body.get("off") or [])
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e))
    job["result"]["server"] = _push(job)
    return job["result"]


def _push(job):
    """After a save on this PC: send the company to the Atlas server too (off unless settings.json names a server)."""
    if not server_push.config():
        return None
    try:
        return server_push.push(job["name"], job["doc_key"])
    except Exception as e:  # noqa: BLE001  the PC save already worked; report, don't lose it
        return {"ok": False, "message": f"Server copy failed: {e}"}


@app.post("/push/{jid}")
def push_again(jid: str):
    job = JOBS.get(jid)
    if not job or not job.get("result"):
        raise HTTPException(400, "Save on this PC first")
    job["result"]["server"] = _push(job)
    return job["result"]


PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Add a company · Atlas team tool</title>
<style>
:root{color-scheme:light dark;--fg:#16181d;--mute:#6b7280;--line:#e5e7eb;--bg:#fafaf9;--card:#fff;--ok:#15803d;--bad:#b91c1c;--acc:#1d4ed8}
@media(prefers-color-scheme:dark){:root{--fg:#e8e8ea;--mute:#9ca3af;--line:#2a2d34;--bg:#111214;--card:#181a1e;--ok:#4ade80;--bad:#f87171;--acc:#93b4ff}}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;background:var(--bg);color:var(--fg)}
main{max-width:720px;margin:0 auto;padding:28px 18px 60px}h1{font-size:20px;margin:0 0 4px}p.m,.m{color:var(--mute);font-size:13px}
form{display:flex;gap:8px;margin:18px 0}input{flex:1;font:inherit;padding:10px 12px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg)}
button{font:inherit;padding:10px 16px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--fg);cursor:pointer}
button.p{background:var(--acc);border-color:var(--acc);color:#fff}button:disabled{opacity:.5;cursor:default}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:12px 0}
.steps div{padding:2px 0}.steps div:last-child{font-weight:600}.ok{color:var(--ok)}.bad{color:var(--bad)}
.row{display:flex;justify-content:space-between;gap:12px;padding:4px 0;border-bottom:1px solid var(--line)}.row:last-child{border:0}
.row b{font-weight:500}.v{font-variant-numeric:tabular-nums;white-space:nowrap}h2{font-size:15px;margin:0 0 6px}
.alt button{padding:4px 10px;font-size:13px;margin:4px 6px 0 0}.err{color:var(--bad)}
</style>
<main>
<h1>Add a company</h1><p class="m">Atlas team tool on this PC. Finds the latest annual report on NSE, reads it, checks every figure. Nothing is saved until you say yes.</p>
<form id="f"><input id="q" placeholder="Company name, e.g. Asian Paints" autofocus autocomplete="off"><button class="p" id="go">Go</button></form>
<div id="out"></div>
</main>
<script>
const $=s=>document.querySelector(s),out=$('#out');let J=null,timer=null;
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const num=v=>{const n=Number(String(v).replace(/,/g,''));return isNaN(n)?esc(v):n.toLocaleString('en-IN',{maximumFractionDigits:2})};
async function call(path,body){const r=await fetch(path,{method:body===undefined?'GET':'POST',headers:{'Content-Type':'application/json','X-Atlas-Tool':'1'},body:body===undefined?undefined:JSON.stringify(body)});
  const j=await r.json().catch(()=>({}));if(!r.ok)throw new Error(typeof j.detail==='string'?j.detail:JSON.stringify(j.detail));return j}
$('#f').onsubmit=async ev=>{ev.preventDefault();if($('#go').disabled)return;clearInterval(timer);const q=$('#q').value.trim();if(!q)return;
  out.innerHTML='<div class="card m">Looking up '+esc(q)+'…</div>';
  try{const r=await call('/find',{q});start(r.matches[0],r.matches.slice(1))}catch(e){out.innerHTML='<div class="card err">'+esc(e.message)+'</div>'}};
let ALT=[];
async function start(m,alt){ALT=alt||ALT;clearInterval(timer);
  try{const r=await call('/start',{symbol:m.symbol});J=r.job;poll();timer=setInterval(poll,1500)}catch(e){out.innerHTML='<div class="card err">'+esc(e.message)+'</div>'}}
window.pick=i=>{const m=ALT[i];ALT=ALT.filter((_,k)=>k!==i);start(m)};
let OFF=new Set();
const LB={group_company:'Group companies',region_revenue:'International revenue by region'};
function linksCard(j){const L=j.links;if(!L)return j.links_error?'<div class="card err">Links not read: '+esc(j.links_error)+'</div>':'';
  const r=j.report||{};const pg=x=>r.url?'<a href="'+esc(r.url)+'#page='+esc(x.page)+'" target="_blank" rel="noopener">p.'+esc(x.page)+'</a>':'p.'+esc(x.page);
  const lab=t=>t.replace(/_/g,' ');let h='<div class="card"><h2>Company links <span class="m">'+L.links.length+' found in '+L.seconds+' s</span></h2>';
  const c=L.coverage||{};if(c.brsr_page)h+='<p class="m">Checked against the report\\'s own list (p.'+c.brsr_page+'): '+c.matched+' of '+c.listed+' entities found.</p>';
  h+=(L.warnings||[]).map(w=>'<p class="bad">⚠ '+esc(w)+'</p>').join('');
  if((L.bad_quotes||[]).length)h+='<p class="bad">'+L.bad_quotes.length+' links failed the quote check and will not be saved.</p>';
  const by={};L.links.forEach(x=>(by[x.type]=by[x.type]||[]).push(x));
  for(const t in by){h+='<p class="m" style="margin:10px 0 2px"><b>'+esc(lab(t))+'</b></p>'+by[t].map(x=>{
    const who=x.name?esc(x.name)+(x.country?' <span class="m">('+esc(x.country)+')</span>':''):esc(lab(t));
    const tag=x.type==='group_company'?' <span class="m">'+esc(x.relation)+(x.status!=='active'?' · '+esc(x.status.replace(/_/g,' ')):'')+(x.held_via?' · via '+esc(x.held_via):'')+'</span>':'';
    const bad=(L.bad_quotes||[]).includes(x.id);
    return '<label class="row"><b>'+(j.result?'':'<input type="checkbox" value="'+x.id+'" '+(OFF.has(x.id)||bad?'':'checked')+(bad?' disabled':'')+'> ')+who+tag+'</b><span class="v">'+num(x.value)+' <span class="m">'+esc(x.unit)+' '+pg(x)+'</span></span></label>'}).join('')}
  return h+'</div>'}
function serverCard(s){if(!s)return '<div class="card m">Saved on this PC only (no server set in settings.json).</div>';
  return s.ok?'<div class="card ok">'+esc(s.message)+'. Refresh Atlas to see it.</div>':'<div class="card err">Saved on this PC, but not on the server. '+esc(s.message)+' <button id="pushagain">Send to server again</button></div>'}
async function poll(){let j;try{j=await call('/job/'+J)}catch(e){return}
  $('#go').disabled=j.state==='running';if(j.state!=='running')clearInterval(timer);
  const alt=ALT.length?'<div class="alt m">Wrong company? '+ALT.map((m,i)=>'<button onclick="pick('+i+')">'+esc(m.name)+' ('+esc(m.short)+')</button>').join('')+'</div>':'';
  let h='<div class="card"><h2>'+esc(j.name)+' <span class="m">'+esc(j.short)+(j.in_atlas?' · already in Atlas':' · new to Atlas')+'</span></h2>'+alt+
    '<div class="steps m">'+j.steps.map(s=>'<div>'+esc(s.text)+'</div>').join('')+(j.progress&&j.state==='running'?'<div>page '+j.progress.page+' of '+j.progress.pages+'</div>':'')+'</div></div>';
  if(j.state==='failed')h+='<div class="card err">Stopped: '+esc(j.error)+'</div>';
  if(j.state==='done'){let n=0;const r=j.report||{};
    const pg=x=>r.url?'<a href="'+esc(r.url)+'#page='+esc(x.page)+'" target="_blank" rel="noopener">p.'+esc(x.page)+'</a>':'p.'+esc(x.page);
    for(const g of j.groups){n+=g.ok.length;
      h+='<div class="card"><h2>'+esc(g.fy)+' · '+esc(g.basis)+'</h2>'+g.ok.map(x=>'<div class="row"><b><span class="ok">✓</span> '+esc(x.name)+'</b><span class="v">'+num(x.value)+' <span class="m">'+pg(x)+'</span></span></div>').join('')+
        g.bad.map(x=>'<div class="row"><b><span class="bad">✗</span> '+esc(x.name)+'<br><span class="m">'+esc(x.why)+'</span></b><span class="v">'+num(x.value)+' <span class="m">'+pg(x)+'</span></span></div>').join('')+'</div>'}
    h+=linksCard(j);
    h+=j.result?'<div class="card ok">Saved. '+esc(j.result.saved.join('; ')||'no figures')+(j.result.skipped.length?' <span class="bad">Not saved: '+esc(j.result.skipped.join('; '))+'</span>':'')+'</div>'+serverCard(j.result.server):
      '<div class="card"><p>Figures in '+esc(r.published?'the report filed '+r.published:'the report')+', in the unit the report prints (usually ₹ crore). ✓ = passed every check. ✗ = failed a check and will <b>not</b> be saved.</p>'+
      '<button class="p" id="yes" '+(n?'':'disabled')+'>Yes, add '+esc(j.name)+(j.in_atlas?'':' to Atlas')+' and save '+n+' figures'+(j.links?' and the ticked links':'')+'</button> <a href="/export/'+J+'"><button>Save to a file first</button></a> <button onclick="location.reload()">No</button>'+
      '<p class="m">The file opens in Excel: every figure with its value, page, whether it passed, and a link to that page of the report. Saving the file changes nothing in Atlas.</p></div>'}
  out.innerHTML=h;const pa=$('#pushagain');if(pa)pa.onclick=async()=>{pa.disabled=true;pa.textContent='Sending…';try{await call('/push/'+J,{})}catch(e){alert(e.message)}poll()};const y=$('#yes');if(y)y.onclick=async()=>{y.disabled=true;y.textContent='Saving…';
    try{const off=[...document.querySelectorAll('.card input[type=checkbox]')].filter(b=>!b.checked).map(b=>b.value);await call('/yes/'+J,{off});poll()}catch(e){y.disabled=false;y.textContent='Try again';alert(e.message)}}}
</script></html>"""


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Add a company to Atlas (team tool, this PC only)")
    ap.add_argument("--port", type=int, default=8090)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    import socket
    with socket.socket() as sk:
        if sk.connect_ex(("127.0.0.1", a.port)) == 0:
            sys.exit(f"Port {a.port} is already in use (another copy of this tool?). Close it, or run with --port 8095.")
    if not a.no_browser:
        threading.Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{a.port}")).start()
    print(f"Add-company tool: http://127.0.0.1:{a.port}  (Ctrl+C to stop)")
    uvicorn.run(app, host="127.0.0.1", port=a.port, log_level="warning")
