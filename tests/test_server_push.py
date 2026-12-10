"""Server copy: the merge adds once and never twice, leaves other data alone; the push runs ssh/scp/merge in order.
Run: python -m pytest tests"""
import csv
import json
import subprocess
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))

import server_merge as sm  # noqa: E402

HEAD = ["company", "fy", "basis", "unit", "published", "revenue", "net_profit", "source"]


def _csv(p, rows, head=HEAD):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=head)
        w.writeheader()
        w.writerows(rows)


def _read(p):
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _server(tmp):
    atlas = tmp / "atlas"
    data = atlas / "data"
    data.mkdir(parents=True)
    (data / "companies.json").write_text(json.dumps({"benchmark": {"symbol": "^NSEI"}, "companies": {
        "Titan": {"symbol": "TITAN.NS", "aliases": ["titan"]}}}), encoding="utf-8")
    _csv(data / "financials.csv", [
        {"company": "Titan", "fy": "FY2026", "basis": "consolidated", "unit": "INR crore", "revenue": "100", "net_profit": "9"},
        {"company": "Aether", "fy": "FY2025", "basis": "standalone", "unit": "INR crore", "revenue": "50", "net_profit": "4"}])
    (data / "review").mkdir()
    (data / "review" / "approvals.jsonl").write_text(json.dumps({"company": "Titan", "fy": "FY2026"}) + "\n", encoding="utf-8")
    return atlas


def _bundle(tmp):
    b = tmp / "bundle"
    (b / "library" / "entries").mkdir(parents=True)
    (b / "library" / "entries" / "AI-FY2026-AR.jsonl").write_text('{"id": "AI-FY2026-AR-p1"}\n', encoding="utf-8")
    (b / "library" / "tables" / "AI-FY2026-AR").mkdir(parents=True)
    (b / "library" / "tables" / "AI-FY2026-AR" / "active.json").write_text("{}", encoding="utf-8")
    (b / "bundle.json").write_text(json.dumps({
        "company": "Aether", "doc_key": "AI-FY2026-AR", "entry": {"symbol": "AETHER.NS", "aliases": []},
        "rows": [{"company": "Aether", "fy": "FY2026", "basis": "standalone", "unit": "INR crore", "revenue": "60",
                  "net_profit": "5", "cfo": "7"},
                 {"company": "Aether", "fy": "FY2025", "basis": "standalone", "unit": "INR crore", "revenue": "51",
                  "net_profit": ""}],
        "approvals": [{"company": "Aether", "fy": "FY2026", "row": {"revenue": 60}}],
        "reports": {"AI-FY2026-AR": {"company": "Aether", "fy": "FY2026"}},
        "links": {"symbol": "AETHER", "links": [{"kind": "subsidiary", "doc_key": "AI-FY2026-AR", "page": 3}]},
    }), encoding="utf-8")
    return b


def test_merge_adds_once_and_keeps_other_data(tmp_path):
    atlas, b = _server(tmp_path), _bundle(tmp_path)
    out = sm.merge(b, atlas)
    assert out["company_entry"] == "added"
    assert out["rows"] == {"added": 1, "updated": 1}
    assert out["approvals"] == 1 and out["reports"] == 1 and out["links"] == 1 and out["library_files"] == 2
    data = atlas / "data"
    cos = json.loads((data / "companies.json").read_text(encoding="utf-8"))
    assert cos["companies"]["Titan"] == {"symbol": "TITAN.NS", "aliases": ["titan"]}   # untouched
    assert cos["benchmark"] == {"symbol": "^NSEI"}
    rows = {(r["company"], r["fy"]): r for r in _read(data / "financials.csv")}
    assert rows[("Titan", "FY2026")]["revenue"] == "100"                         # other company untouched
    assert rows[("Aether", "FY2025")]["revenue"] == "51"                         # PC figure wins
    assert rows[("Aether", "FY2025")]["net_profit"] == "4"                       # blank on the PC keeps the server's
    assert rows[("Aether", "FY2026")]["cfo"] == "7"                              # new column kept
    assert (atlas / "library" / "entries" / "AI-FY2026-AR.jsonl").exists()
    assert (data / "financials.csv.bak").exists()

    before = {f: (data / f).read_bytes() for f in ("companies.json", "financials.csv", "review/approvals.jsonl",
                                                   "review/reports.json", "links.json")}
    again = sm.merge(b, atlas)
    assert again["company_entry"] == "unchanged"
    assert again["rows"] == {"added": 0, "updated": 0}
    assert again["approvals"] == 0 and again["reports"] == 0 and again["links"] == 0 and again["library_files"] == 0
    assert before == {f: (data / f).read_bytes() for f in before}


def test_links_replace_same_report_only(tmp_path):
    atlas, b = _server(tmp_path), _bundle(tmp_path)
    (atlas / "data" / "links.json").write_text(json.dumps({"version": 1, "companies": {"Aether": {"symbol": "AETHER", "links": [
        {"kind": "old", "doc_key": "AI-FY2026-AR"}, {"kind": "keep", "doc_key": "AI-FY2025-AR"}]}}}), encoding="utf-8")
    sm.merge(b, atlas)
    kinds = [x["kind"] for x in json.loads((atlas / "data" / "links.json").read_text(encoding="utf-8"))["companies"]["Aether"]["links"]]
    assert kinds == ["keep", "subsidiary"]


def test_push_runs_ssh_scp_merge(tmp_path, monkeypatch):
    import factors as fx
    import server_push as sp
    data, lib = tmp_path / "data", tmp_path / "library"
    (data / "review").mkdir(parents=True)
    (data / "companies.json").write_text(json.dumps({"companies": {"Aether": {"symbol": "AETHER.NS"}}}), encoding="utf-8")
    _csv(data / "financials.csv", [{"company": "Aether", "fy": "FY2026", "basis": "standalone", "revenue": "60"},
                                   {"company": "Other", "fy": "FY2026", "basis": "standalone", "revenue": "1"}])
    (data / "review" / "reports.json").write_text(json.dumps({"AI-FY2026-AR": {"company": "Aether"}}), encoding="utf-8")
    (lib / "originals").mkdir(parents=True)
    (lib / "originals" / "AI-FY2026-AR.pdf").write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(fx, "settings", lambda: {"data": data, "library": lib})
    monkeypatch.setattr(fx, "_data", lambda: data)
    calls, seen = [], {"pdf": []}

    def fake(cmd, **kw):
        calls.append(cmd[0] + (":merge" if "server_merge.py" in cmd[-1] else ""))
        if cmd[0] == "scp":
            src = Path(cmd[-2])
            if (src / "bundle.json").exists():
                seen["bundle"] = json.loads((src / "bundle.json").read_text(encoding="utf-8"))
                seen["merge"] = (src / "server_merge.py").exists()
                seen["pdf_in_first"] = (src / "library" / "originals").exists()
            else:
                seen["pdf"] = [f.name for f in src.iterdir()]
        out = json.dumps({"company_entry": "added", "rows": {"added": 1, "updated": 0}, "library_files": 1}) \
            if "server_merge.py" in cmd[-1] else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    r = sp.push("Aether", "AI-FY2026-AR", cfg={"host": "h", "user": "u", "key": "", "dir": "atlas"}, run=fake)
    assert calls == ["ssh", "scp", "ssh:merge", "ssh", "scp", "ssh:merge", "ssh"]
    assert r["ok"] and "1 figure rows added" in r["message"] and "2 report files" in r["message"]
    assert [x["company"] for x in seen["bundle"]["rows"]] == ["Aether"]
    assert seen["merge"] and not seen["pdf_in_first"] and seen["pdf"] == ["AI-FY2026-AR.pdf"]


def test_push_retries_dropped_upload(tmp_path, monkeypatch):
    import factors as fx
    import server_push as sp
    data = tmp_path / "data"
    data.mkdir()
    (data / "companies.json").write_text(json.dumps({"companies": {"A": {}}}), encoding="utf-8")
    _csv(data / "financials.csv", [])
    monkeypatch.setattr(fx, "settings", lambda: {"data": data, "library": tmp_path / "lib"})
    monkeypatch.setattr(fx, "_data", lambda: data)
    monkeypatch.setattr(sp.time, "sleep", lambda s: None)
    n = {"scp": 0}

    def fake(cmd, **kw):
        if cmd[0] == "scp":
            n["scp"] += 1
            if n["scp"] == 1:
                return subprocess.CompletedProcess(cmd, 1, "", "lost connection")
        out = json.dumps({"company_entry": "added", "rows": {}}) if "server_merge.py" in cmd[-1] else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    r = sp.push("A", "K", cfg={"host": "h", "dir": "atlas"}, run=fake)
    assert r["ok"] and n["scp"] == 2


def test_push_reports_failure(tmp_path, monkeypatch):
    import factors as fx
    import server_push as sp
    data = tmp_path / "data"
    data.mkdir()
    (data / "companies.json").write_text(json.dumps({"companies": {"A": {}}}), encoding="utf-8")
    _csv(data / "financials.csv", [])
    monkeypatch.setattr(fx, "settings", lambda: {"data": data, "library": tmp_path / "lib"})
    monkeypatch.setattr(fx, "_data", lambda: data)
    monkeypatch.setattr(sp.time, "sleep", lambda s: None)
    r = sp.push("A", "K", cfg={"host": "h", "dir": "atlas"},
                run=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 255, "", "ssh: connect to host h port 22: timed out"))
    assert not r["ok"] and "timed out" in r["message"]


def test_merge_extra_replaces_only_that_symbol(tmp_path):
    data = tmp_path / "atlas" / "data"
    head = ["symbol", "company", "period", "field", "value"]
    _csv(data / "period_figures.csv", [{"symbol": "TITAN", "company": "Titan", "period": "old", "field": "revenue", "value": "1"},
                                       {"symbol": "ITC", "company": "ITC", "period": "FY2025", "field": "revenue", "value": "7"}], head)
    b = tmp_path / "bundle"
    _csv(b / "extra" / "period_figures.csv", [{"symbol": "TITAN", "company": "Titan", "period": "Q1-FY2026", "field": "revenue", "value": "9"}], head)
    (b / "extra" / "filings_nse" / "TITAN").mkdir(parents=True)
    (b / "extra" / "filings_nse" / "TITAN" / "catalogue.json").write_text("{}", encoding="utf-8")
    assert sm.merge_extra(b, data) == 2
    rows = _read(data / "period_figures.csv")
    assert {(r["symbol"], r["period"]) for r in rows} == {("ITC", "FY2025"), ("TITAN", "Q1-FY2026")}
    assert (data / "filings_nse" / "TITAN" / "catalogue.json").exists()
    assert sm.merge_extra(b, data) == 1 and len(_read(data / "period_figures.csv")) == 2   # repeat is safe
