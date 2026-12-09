"""Extractor checks that need no network: company-name matching, complete-download check, data-folder config.
Run: python -m pytest tests   (from the extractor folder, with the packages in requirements.txt)"""
import os
import sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
sys.path.insert(0, str(APP))
os.environ["ATLAS_OFFLINE"] = "1"

import pytest  # noqa: E402


def top(q):
    import add_company as ac
    return [m["symbol"] for m in ac.matches(q)]


@pytest.mark.parametrize("query,symbol", [
    ("Bharti Airtel Ltd", "BHARTIARTL.NS"), ("Bharti Airtel Limited", "BHARTIARTL.NS"), ("BHARTIARTL", "BHARTIARTL.NS"),
    ("Reliance", "RELIANCE.NS"), ("Reliance Industries Ltd", "RELIANCE.NS"), ("TCS", "TCS.NS"), ("Infosys", "INFY.NS"),
    ("HDFC Bank", "HDFCBANK.NS"), ("ITC", "ITC.NS"), ("L&T", "LT.NS"), ("Larsen and Toubro", "LT.NS"),
    ("SBI", "SBIN.NS"), ("State Bank of India", "SBIN.NS"), ("Maruti", "MARUTI.NS"), ("Maruti Suzuki India Ltd", "MARUTI.NS"),
    ("Sun Pharma", "SUNPHARMA.NS"), ("Adani Ports", "ADANIPORTS.NS"),
])
def test_names_people_type_find_the_company_first(query, symbol):
    assert top(query)[0] == symbol


def test_expected_size_is_read_from_nse_file_name():
    import add_company as ac
    u = "https://nsearchives.nseindia.in/annual_reports/AR_29749_BHARTIARTL_2025_2026_A_22716516_11072026235841.pdf"
    assert ac._expected_size(u) == 22716516
    assert ac._expected_size("https://x.example/report.pdf") is None
    assert ac._mirrors(u)[0] == u and ac._mirrors(u)[1].startswith("https://nsearchives.nseindia.com/")


def test_cut_off_pdf_is_not_accepted(tmp_path):
    import add_company as ac
    import pymupdf
    good = tmp_path / "good.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Balance sheet")
    doc.save(good)
    assert ac._complete(good, good.stat().st_size)
    assert not ac._complete(good, good.stat().st_size + 1)           # size differs from the one NSE's name states
    cut = tmp_path / "cut.pdf"
    cut.write_bytes(good.read_bytes()[: good.stat().st_size // 2])    # no xref / end marker: opens with 0 pages
    assert not ac._complete(cut, None)


def test_data_folder_comes_from_config(tmp_path, monkeypatch):
    import factors
    for k in ("ATLAS_DATA", "ATLAS_DATA_DIR", "ATLAS_LIBRARY", "ATLAS_LIBRARY_DIR"):
        monkeypatch.delenv(k, raising=False)
    assert factors.settings()["data"] == APP / "data" or (APP / "settings.json").exists()
    monkeypatch.setenv("ATLAS_DATA", str(tmp_path / "atlas" / "data"))
    s = factors.settings()
    assert s["data"] == tmp_path / "atlas" / "data"
    assert s["library"] == tmp_path / "atlas" / "library"            # Atlas layout: library next to data
    monkeypatch.setenv("ATLAS_LIBRARY", str(tmp_path / "lib"))
    assert factors.settings()["library"] == tmp_path / "lib"


def test_gather_lists_every_year_and_period_not_one_document(monkeypatch):
    """The extractor used to read the latest annual report only. gather() must return the catalogue, per-period figures,
    older documents and disagreements for the company."""
    import sources
    calls = {}
    monkeypatch.setattr(sources.nf, "collect", lambda s, n, a, b: {"documents": 100, "periods": 70, "fields": 16, "disagreements": 2})
    monkeypatch.setattr(sources.bf, "run", lambda s, n, k, a, b: calls.update(kinds=k, span=(a, b)) or {"ingested": ["X-FY2025-AR"], "gaps": []})
    monkeypatch.setattr(sources, "_checks", lambda s: [{"status": "differs"}, {"status": "agrees"}])
    out = sources.gather("TCS", "Tata Consultancy Services")
    assert out["coverage"]["periods"] == 70 and calls["kinds"] == ("annual_report", "brsr") and calls["span"] == (2022, 2025)
    assert len(out["checks"]) == 1   # only disagreements are reported, with both values and sources in the csv


def test_document_key_uses_nse_symbol_not_initials(tmp_path, monkeypatch):
    import ingest, library
    monkeypatch.setattr(library, "ENTRIES", tmp_path / "none")
    assert ingest.auto_key("Infosys", "FY2026", "Annual Report", "INFY") != ingest.auto_key("ITC", "FY2026", "Annual Report", "ITC")
