"""PDF tables with Docling -> candidate figures -> review queue (a person approves before anything is used).

  python pdf_tables.py --pdf "Financial-Statements.pdf" --company "Asian Paints" --fy FY2026 --doc "Annual Report FY2026" \
                       [--key AP-FY2026-AR] [--url https://...] [--pages 120-180]

Steps:
1. ingest.py stores every page as a library entry (page-numbered, citeable).
2. PyMuPDF finds the statement pages (profit and loss, balance sheet, cash flow); only those go to Docling,
   because Docling is slow on CPU. Override with --pages.
3. Docling reads the tables. Each table is saved as CSV under library/tables/<doc_key>/.
4. Code matches line items (revenue, profit, borrowings, cash flow...) and writes candidates to
   data/review/pending.csv with the page id, the table file and the original label. Nothing goes to
   financials.csv until someone approves it in the app's Review tab (the Whimsical "checked only" rule).
"""
import argparse
import csv
import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path

import pymupdf

import factors as fx
import fetchlog
import fincheck
import ingest
import library as lib
from document_layout import extract_page, normalize_rows, typed_cell

STATEMENT_HINTS = re.compile(r"statement of profit and loss|balance sheet|statement of cash flows?|cash flow statement|"
                             r"financial results|statement of assets and liabilities|cash flows? from operating activities",
                             re.I)
NOT_STATEMENT = re.compile(r"(?:notes?|schedules?) (to|forming part of)|auditor'?s report|independent auditor", re.I)
MAX_STATEMENT_PAGES = 24

# field -> (label regex, how to combine several matches)
# Labels are matched after fincheck._norm (lower case, numbering like 'I', '(a)', 'iv.' taken off). They cover the
# three formats Indian annual reports use: Schedule III companies, NBFCs (Division III) and banks (Forms A and B of
# the Banking Regulation Act). Each line is only taken from a page of its own statement (see _kind_ok).
FIELDS = {
    # NBFCs print the lines under 'Revenue from operations' and a 'Total revenue from operations' row; banks call
    # their top line 'Interest earned'
    "revenue":    (r"^(?:total )?revenue from operations\b|^interest earned\b", "first"),
    # banks print 'Consolidated Net Profit for the year before Minority Interest' (HDFC Bank)
    "net_profit": (r"^(?:consolidated )?(profit|net profit) (for the (year|period)|after tax)\b(?!.*attributable to non)", "first"),
    # never 'before exceptional items and tax'; 'before share of profit of associates ... and tax' is the consolidated
    # PBT when the associates' share is added after tax (Reliance FY26)
    "pbt":        (r"^profit before tax\b(?!.*exceptional)|^profit before share of (?!.*exceptional).*\band tax\b", "first"),
    "interest":   (r"^finance costs?\b|^interest expended\b", "first"),
    # 'Depreciation and amortisation expense', 'Depreciation / Amortisation and Depletion Expense' (Reliance),
    # 'Depletion, depreciation, amortisation and impairment' (ONGC); not 'Depreciation on fixed assets' (a cash flow
    # adjustment) or a reserve
    "depreciation": (r"^(?:depletion,? )?depreciation\b(?!.*\b(?:on|written|reserve)\b)", "first"),
    "other_income": (r"^other income\b", "first"),
    "equity":     (r"^total equity\b(?!\s+and\s+liabilities)|^equity attributable to (the )?(equity )?(share)?holders of the (parent|company)", "first"),
    # NBFC debt is printed as debt securities + borrowings (other than debt securities) + subordinated liabilities
    "borrowings": (r"^(non-current |current )?borrowings\b|^debt securities\b|^subordinated liabilities\b", "sum"),
    "cfo":        (r"^net cash\b(?!.*\bbefore\b).*\boperating activities\b", "first"),
    # 'Purchase of property, plant and equipment', 'Payment for purchase of ...' (TCS), 'Expenditure on Property,
    # Plant and Equipment' (Reliance), 'Purchase of fixed assets' (banks); a verb is required so the balance sheet's
    # own 'Property, plant and equipment' line never matches
    # SBI prints only the net '(Increase)/Decrease in Fixed Assets'
    "capex":      (r"^(?:payments? (?:for|towards) (?:(?:the )?(?:purchase|acquisition)s? of )?|(?:purchase|acquisition)s? of |"
                   r"(?:capital )?expenditure (?:on|for) |\(increase\) ?/ ?decrease in )"
                   r"(?:property,? plant (?:and|&) equipments?|fixed assets|tangible (?:fixed )?assets)\b", "first"),
}
# when the main pattern finds nothing: lines added up to make the field (banks print no 'Total equity')
# Ind AS companies with no 'Total equity' line (Tata Motors FY26 consolidated) print 'Equity share capital' and
# 'Other equity'; 'Equity share capital to be issued' is a separate line that the $ keeps out
FALLBACK_SUM = {"equity": [r"^(?:share |equity share )?capital$", r"^(?:reserves (?:and|&) surplus|other equity)$"]}
NUM = re.compile(r"^\(?-?[\d,]+(\.\d+)?\)?$")


def _num(s):
    c = typed_cell(s)
    return c["value"] if c["type"] == "number" else None


def statement_pages(pdf):
    """Pages whose top carries a statement title, not notes or audit reports, with numbers on them."""
    out = []
    with pymupdf.open(pdf) as d:
        for i, p in enumerate(d):
            t = p.get_text("text")
            top = t[:600]
            if STATEMENT_HINTS.search(top) and not NOT_STATEMENT.search(top) and len(re.findall(r"\d[\d,]{3,}", t)) >= 15:
                out.append(i + 1)
    return out[:MAX_STATEMENT_PAGES]


def _subset(pdf, pages, out):
    with pymupdf.open(pdf) as src, pymupdf.open() as dst:
        for p in pages:
            dst.insert_pdf(src, from_page=p - 1, to_page=p - 1)
        dst.save(out)
    return out


def docling_tables(pdf, pages):
    """[(original_page, rows)] where rows is a list of lists of strings. Runs Docling on just those pages."""
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    opts = PdfPipelineOptions()
    opts.do_ocr = False
    opts.do_table_structure = True
    conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    tmp = Path(pdf).with_suffix(".statements.pdf")
    _subset(pdf, pages, tmp)
    try:
        doc = conv.convert(str(tmp)).document
    finally:
        tmp.unlink(missing_ok=True)
    out = []
    for t in doc.tables:
        try:
            df = t.export_to_dataframe(doc=doc)
        except TypeError:
            df = t.export_to_dataframe()
        rows = [[str(c) for c in df.columns]] + [[str(x) for x in r] for r in df.itertuples(index=False)]
        sub_page = t.prov[0].page_no if t.prov else 1
        out.append((pages[sub_page - 1] if 0 < sub_page <= len(pages) else None, rows))
    return out


def basis_of(text):
    # Absence of a scope label is not evidence of standalone accounting.
    if re.search(r"\bstandalone\s+(?:and|&)\s+consolidated\b|\bconsolidated\s+(?:and|&)\s+standalone\b", text[:1000], re.I):
        return "unknown"
    explicit = set(re.findall(r"\b(standalone|consolidated)\s+(?:financial statements|balance sheet|statement|results)", text, re.I))
    explicit = {s.lower() for s in explicit}
    if len(explicit) == 1:
        return explicit.pop()
    top = text[:1000]
    c = bool(re.search(r"\bconsolidated\b", top, re.I))
    s = bool(re.search(r"\bstandalone\b", top, re.I))
    return "consolidated" if c and not s else "standalone" if s and not c else "unknown"


# The rupee sign is often a glyph of the report's own font that the PDF text layer gives as another character:
# '(H crore)' TCS, '(C in crore)' Bajaj Finance, '(I in crore)' Reliance, '(` in crore)' Infosys. One character in
# that slot, right after the bracket, stands for the currency.
RUPEE = r"₹|rupees?|\brs\.?|\binr\b|\(\s*(?:[^\w\s(]|[a-z])\s+(?:in\s+)?(?:crore|lakh|million|thousand|mn|mm|[‘'’]?\s*0{3})"


def unit_of(text):
    t = text.lower()
    for word in ("crore", "lakh"):   # Indian units: the amounts are rupees whatever glyph the sign became
        if re.search(r"\b" + word + r"s?\b", t):
            return "INR " + word
    rupee = re.search(RUPEE, t)
    if re.search(r"\bmillions?\b|\bin\s+(?:mm|mn)\b", t):   # '₹ in MM', '(INR in MM)' = millions
        return "INR million" if rupee else "unknown"
    # banks: '(₹ in ‘000)'
    if re.search(r"\bthousands?\b|\bin\s*[‘'’]?\s*0{3}\s*\)", t):
        return "INR thousand" if rupee else "unknown"
    if re.search(r"\(\s*0{3}s? omitted\s*\)", t):   # SBI: '(000s omitted)', amounts in Indian grouping, rupees
        return "INR thousand"
    return "unknown"


def native_tables(pdf, pages, layouts=None):
    """Production-capable geometric extraction; Docling is an explicit optional engine."""
    out = []
    with pymupdf.open(pdf) as d:
        for p in pages:
            groups = {}
            layout = (layouts or {}).get(p) or extract_page(d[p - 1])
            for table in layout["tables"]:
                rows = table["rows"]
                key = (statement_kind(" ".join(c for r in rows for c in r)), tuple(y for _, y in value_columns(rows)))
                if key[0] == "balance" and key[1] and key in groups:
                    # A balance sheet may continue across the two halves of a spread.
                    groups[key].extend(rows[1:])
                else:
                    groups.setdefault(key, []).extend(rows)
            out.extend((p, rows) for rows in groups.values())
    return out


def statement_kind(text):
    t = text.lower()
    if re.search(r"cash flows?|operating activities", t):
        return "cashflow"
    if re.search(r"balance sheet|total (equity|assets)|assets and liabilities", t):
        return "balance"
    if re.search(r"profit (and|&) loss|revenue from operations|financial results", t):
        return "income"
    return "other"


YEAR_COL = re.compile(r"year ended|twelve months|12 months", re.I)


def year_columns(rows):
    """Results tables have quarter columns and year columns; pick the two 'year ended' columns if headed so."""
    head = rows[:4]
    width = max(len(r) for r in head) if head else 0
    cols = [j for j in range(1, width) if any(j < len(r) and YEAR_COL.search(r[j] or "") for r in head)]
    return cols[:2] if len(cols) >= 2 else None


def value_columns(rows):
    """Locate dated annual/as-at columns. No note-number heuristics or shifting blanks."""
    head = rows[:next((i for i, r in enumerate(rows) if r and any(re.search(rx, r[0].lower()) for rx, _ in FIELDS.values())), min(4, len(rows)))]
    width = max((len(r) for r in head), default=0)
    out = []
    for j in range(1, width):
        h = " ".join(r[j] for r in head if j < len(r))
        if re.search(r"\bnotes?\b|quarter|three months|six months|nine months", h, re.I):
            continue
        years = re.findall(r"\b(?:19|20)\d{2}\b(?![.,]\d)", h)   # an amount like 1921.00 is no year
        yrange = re.search(r"\b((?:19|20)\d{2})\s*[-–/]\s*(\d{2})\b", h)
        year = int(years[-1]) if years else None
        if yrange:
            year = int(yrange[1][:2] + yrange[2])
        if year:
            out.append((j, year))
    return sorted(out, key=lambda x: x[1], reverse=True)[:2]


def match_rows(rows):
    """Find our line items in one table. Returns {field: [(label, current, previous)]}.
    Annual-report statements: Particulars | Note | this year | last year (note column skipped).
    Quarterly results: the two 'Year ended' columns are used."""
    found = {}
    rows = normalize_rows(rows)
    ycols = [j for j, _ in value_columns(rows)]
    if not ycols:
        return found
    labelled = []
    for r in rows[1:]:
        if not r:
            continue
        label = fincheck._norm(r[0])   # one label rule for the reader and the checks ('I Revenue', '(a) ', 'iv. ')
        nums = [_num(r[j]) if j < len(r) else None for j in ycols]
        if len(nums) < 1:
            continue
        labelled.append((label, r[0].strip(), nums))
        for field, (rx, _) in FIELDS.items():
            if re.search(rx, label):
                found.setdefault(field, []).append((r[0].strip(), nums[0], nums[1] if len(nums) > 1 else None))
    # a heading row with no amounts is no hit: keep only lines that carry a number, so 'Revenue from operations'
    # over its lines does not crowd out 'Total revenue from operations' (NBFCs)
    found = {f: [h for h in hits if h[1] is not None or h[2] is not None] for f, hits in found.items()}
    found = {f: hits for f, hits in found.items() if hits}
    # capital + other equity is the owners' share only: a group with minority holders prints 'Non-controlling
    # interests' as a third part, and the two-part sum would understate its total equity
    has_nci = any(re.search(r"non.?controlling interest|minority interest", lab) for lab, _, _ in labelled)
    for field, parts in FALLBACK_SUM.items():
        if field in found or (field == "equity" and has_nci):
            continue
        hits = [next(((raw, n[0], n[1] if len(n) > 1 else None) for lab, raw, n in labelled
                      if re.search(rx, lab) and n[0] is not None), None) for rx in parts]
        if all(hits):
            found[field] = hits
    return found


def table_meta(rows, page_text, prev_text=""):
    """What the extractor thinks a table is: scope, unit, statement kind, dated columns, warnings."""
    unit, cols = unit_of(page_text), value_columns(rows)
    # the statement's own dated title settles the scope, and a page continuing it (no title of its own) takes the
    # previous page's. Words elsewhere on the page come second: many reports print 'Standalone Financial
    # Statements | Consolidated Financial Statements' as a navigation strip on every page (ONGC FY26), so reading
    # the page top for scope words gives 'unknown' or the wrong scope. A title with no scope word reads as
    # standalone (group accounts are always titled 'Consolidated').
    scopes = {t["basis"] for t in fincheck.page_statements(page_text, prev_text)[0]}
    basis = scopes.pop() if len(scopes) == 1 else basis_of(page_text)
    issues = [s for s, bad in (("Accounting scope needs review", basis == "unknown"),
                              ("Unit needs review", unit == "unknown"),
                              ("Annual columns not identified", not cols)) if bad]
    return {"basis": basis, "unit": unit, "kind": statement_kind(" ".join(c for row in rows for c in row)),
            "warnings": issues, "columns": cols}


def table_candidates(rows, meta, company, page_id):
    """Candidate figures in one table (no files written). A summed field keeps its printed parts in `parts`."""
    out = []
    for field, hits in match_rows(rows).items():
        # hits from FALLBACK_SUM (no line matched the field's own pattern) are parts to add up
        from_parts = field in FALLBACK_SUM and not any(re.search(FIELDS[field][0], fincheck._norm(h[0])) for h in hits)
        combine = "sum" if from_parts else FIELDS[field][1]
        groups = [hits] if combine == "sum" else [[h] for h in hits[:2]]
        for g in groups:
            for col, (_, period_year) in enumerate(meta["columns"], 1):
                vals = [h[col] for h in g if h[col] is not None]
                if not vals or (combine == "sum" and len(vals) != len(g)):
                    continue
                out.append({"company": company, "fy": f"FY{period_year}", "basis": meta["basis"], "field": field,
                            "value": round(sum(vals), 2), "label": " + ".join(h[0] for h in g), "page_id": page_id,
                            "extracted_unit": meta["unit"], "period": "as_at" if meta["kind"] == "balance" else "annual",
                            "warnings": "; ".join(meta["warnings"]),
                            "parts": ";".join(str(v) for v in vals) if combine == "sum" and len(vals) > 1 else ""})
    return out


COMPANY_LINE = re.compile(r"^[A-Z][\w&.,'\- ]{2,80}\b(?:limited|ltd\.?)$", re.I)
NAME_NOISE = {"limited", "ltd", "the", "company", "co", "and", "of", "india", "corporation", "corp"}


def _name_words(name):
    return {w for w in re.findall(r"[a-z0-9]+", (name or "").lower().replace("&", " and ")) if w not in NAME_NOISE}


def other_entity(page_text, company):
    """True when the page's header (its first lines) names a company that is not the report's: every line there
    that is a company name ('... Limited') must carry the report company's own words."""
    own = _name_words(company)
    if not own:
        return False
    lines = [re.sub(r"\s+", " ", l).strip() for l in (page_text or "").splitlines() if l.strip()][:10]
    names = [l for l in lines if COMPANY_LINE.match(l)]
    return any(not own <= _name_words(n) for n in names)


def kind_ok(field, page_text, prev_text=""):
    """Take a line only from a page of its own statement. A cash flow prints 'Profit after tax' and 'Depreciation'
    as adjustments (HDFC Bank, ONGC); proposing them as income lines only fills the review with wrong pages. A page
    with no statement title (and not continuing one) is not judged here: the statement check decides."""
    titles = fincheck.page_statements(page_text, prev_text)[0]
    return not titles or fincheck.field_kind(field) in {t["kind"] for t in titles}


def word_candidates(words, page_text, company, page_id, fy, prev_text=""):
    """Candidates from the printed lines of a statement page (PyMuPDF words), for pages where the table reader
    misses rows (results PDFs, labels split over cells). The last two numbers on a line are this year and last
    year, as Indian statements print them; `fy` is the report's year."""
    import fincheck
    y = int(re.sub(r"\D", "", fy) or 0)
    if not y:
        return []
    rows = [["Particulars", f"Year ended 31.03.{y}", f"Year ended 31.03.{y - 1}"]]
    printed = fincheck.rows_from_words(words)
    for r in printed:
        label, vals = fincheck._split_row(r, 2)
        if vals and label:
            rows.append([label] + [f"{v:.2f}" for v in vals])
    block, parts = fincheck.revenue_block(printed), {}
    if block:   # revenue printed as separate lines only: add them up and keep the printed parts
        _, now, before = block
        rows.append(["Revenue from operations", f"{sum(now):.2f}", f"{sum(before):.2f}"])
        parts = {round(sum(v), 2): ";".join(str(x) for x in v) for v in (now, before) if len(v) > 1}
    meta = table_meta(rows, page_text, prev_text)
    meta["kind"] = "lines"
    out = table_candidates(rows, meta, company, page_id)
    for c in out:
        if c["field"] == "revenue" and c["value"] in parts:
            c["parts"] = parts[c["value"]]
    return out


REVIEW = lambda: fx._data() / "review" / "pending.csv"
REVIEW_FIELDS = ["id", "company", "fy", "basis", "field", "value", "label", "page_id", "table_file", "doc_key",
                 "source_url", "status", "created_at", "extracted_unit", "period", "warnings", "parts"]


def load_pending():
    p = REVIEW()
    if not p.exists():
        return []
    with open(p, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def save_pending(rows):
    p = REVIEW()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=REVIEW_FIELDS)
        w.writeheader()
        w.writerows(rows)


def table_dir(doc_key):
    root = lib.LIB / "tables" / doc_key
    active = root / "active.json"
    if active.exists():
        name = json.loads(active.read_text(encoding="utf-8")).get("directory")
        if name == "native-v2":
            return root / name
    return root


def _prev_fy(fy):
    m = re.match(r"FY(\d{4})", fy)
    return f"FY{int(m.group(1)) - 1}" if m else fy + "-prev"


def _page_no(page_id):
    return int(str(page_id).rsplit("-p", 1)[1])


def join_pages(fresh, texts):
    """A summed field (borrowings) whose lines sit on two pages of one statement: ONGC FY26 prints non-current
    borrowings on p.308 and current borrowings on p.309 of one balance sheet. Each page alone gives half the debt,
    and the two halves read as two different answers. Join them into one candidate on the first page, keeping the
    printed parts, and drop the halves."""
    sums = {f for f, (_, how) in FIELDS.items() if how == "sum"}
    out = list(fresh)
    pages = sorted({_page_no(c["page_id"]) for c, _ in fresh})
    for p in pages:
        if p + 1 not in pages or not fincheck._same_statement(texts, p, p + 1):
            continue
        for field in sums:
            for key in {(c["fy"], c["basis"]) for c, _ in out if c["field"] == field}:
                half = lambda q: [(c, e) for c, e in out if c["field"] == field and (c["fy"], c["basis"]) == key
                                  and _page_no(c["page_id"]) == q]
                a, b = half(p), half(p + 1)
                if not a or not b:
                    continue
                first, second = a[0][0], b[0][0]
                parts = [x for c in (first, second) for x in (c["parts"].split(";") if c.get("parts") else [str(c["value"])])]
                joined = {**first, "value": round(sum(float(x) for x in parts), 2), "parts": ";".join(parts),
                          "label": f"{first['label']} + {second['label']} (p.{p + 1})"}
                out = [x for x in out if x not in a and x not in b] + [(joined, {**a[0][1], "table_file": ""})]
    return out


def extract(pdf, company, fy, doc, key="", url="", pages=None, tables=None, engine="native"):
    """Ingest pages, read statement tables, queue candidates. `tables` lets tests skip Docling."""
    pdf = Path(pdf)
    r = ingest.ingest(pdf, company, fy, doc, url, key)
    doc_key = key or (r.get("doc_id") or ingest.auto_key(company, fy, doc))
    with pymupdf.open(pdf) as d:
        texts = {i: d[i - 1].get_text("text") for i in range(1, d.page_count + 1)}
    if not pages:
        # Pages with a dated statement title (anywhere on the page: a cash flow under the changes-in-equity table)
        # and the pages they run onto are always read. Pages that only mention a statement near the top fill the
        # rest of the budget. The cap used to cut the sorted union, so 30 'Schedules forming part of the Balance
        # Sheet' pages before the statements (SBI FY26) pushed the real ones out.
        titled = {p for p, t in texts.items() if fincheck.page_titles(t)}
        titled |= set(fincheck.continuation_pages(texts, sorted(titled)))
        hinted = [p for p in statement_pages(pdf) if p not in titled]
        pages = sorted(titled | set(hinted[:max(0, MAX_STATEMENT_PAGES + 8 - len(titled))]))
    # An annual report's Board's report prints a 'Financial Results' summary (Reliance FY26 p.80: standalone and
    # consolidated side by side, so the last two amounts on a line are the consolidated years). When the report has
    # its own statements, read figures from them only; 'Financial results' titles stay for results PDFs.
    statements_printed = any(not t["results"] for p in pages for t in fincheck.page_titles(texts.get(p, "")))
    if statements_printed:
        pages = [p for p in pages
                 if not (fincheck.page_titles(texts.get(p, "")) and all(t["results"] for t in fincheck.page_titles(texts[p])))]
    # Some reports reprint a subsidiary's statements (Reliance FY26 p.183-184: Reliance Retail Ventures Limited's
    # consolidated balance sheet and profit and loss). Their titles read like the company's own, so a page whose
    # header names a different company is not read.
    pages = [p for p in pages if not other_entity(texts.get(p, ""), company)]
    if not pages:
        return {"ingest": r, "error": "no statement pages found; pass --pages"}
    if tables is None:
        layouts = {e["page"]: e for e in lib.load_entries().values()
                   if e["id"].startswith(doc_key + "-p") and e.get("extraction_version")}
        tables = docling_tables(pdf, pages) if engine == "docling" else native_tables(pdf, pages, layouts)
    page_text = {p: texts[p] for p in pages if p in texts}
    table_root = lib.LIB / "tables" / doc_key
    tdir = table_root / "native-v2" if engine == "native" else table_root
    tdir.mkdir(parents=True, exist_ok=True)
    pending = load_pending()
    if engine == "native" and not (table_root / "active.json").exists():
        for candidate in pending:
            if candidate["doc_key"] == doc_key and candidate["status"] == "pending":
                candidate["status"] = "superseded"
    have = {(x["company"], x["fy"], x["basis"], x["field"], x["page_id"], str(x["value"])) for x in pending if x["status"] != "superseded"}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    fresh = []   # (candidate, extra columns) from both readers, queued after summed fields are joined
    for n, (page, rows) in enumerate(tables, 1):
        if page is None:
            continue
        tf = tdir / f"p{page}_t{n}.csv"
        with open(tf, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)
        meta = table_meta(rows, page_text.get(page, ""), texts.get(page - 1, ""))
        tf.with_suffix(".json").write_text(json.dumps({**meta, "engine": engine, "page": page}), encoding="utf-8")
        for c in table_candidates(rows, meta, company, f"{doc_key}-p{page}"):
            if kind_ok(c["field"], page_text.get(page, ""), texts.get(page - 1, "")):
                fresh.append((c, {"table_file": str(tf.relative_to(lib.LIB.parent))}))
    if engine == "native":   # printed lines of each statement page: rows the table reader missed
        with pymupdf.open(pdf) as d:
            for page in pages:
                if page > d.page_count:
                    continue
                for c in word_candidates(d[page - 1].get_text("words"), page_text.get(page, ""), company,
                                         f"{doc_key}-p{page}", fy, texts.get(page - 1, "")):
                    if kind_ok(c["field"], page_text.get(page, ""), texts.get(page - 1, "")):
                        fresh.append(({**c, "label": c["label"] + " (printed line)"}, {"table_file": ""}))
    fresh = join_pages(fresh, texts)
    added = 0
    for c, extra in fresh:
        k = (company, c["fy"], c["basis"], c["field"], c["page_id"], str(c["value"]))
        if k in have:
            continue
        have.add(k)
        pending.append({"id": f"C{len(pending) + 1}", **c, **extra, "doc_key": doc_key, "source_url": url,
                        "status": "pending", "created_at": now})
        added += 1
    save_pending(pending)
    if engine == "native":
        (table_root / "active.json").write_text(json.dumps({"directory": "native-v2"}), encoding="utf-8")
    fetchlog.log(engine + "-tables", url or str(pdf), file=pdf, rows=len(tables), note=f"{added} candidates queued")
    return {"ingest": r, "doc_key": doc_key, "statement_pages": pages, "tables": len(tables), "candidates": added}


# ---------------- approval (called by the app's Review tab) ----------------

DERIVED = {  # computed by code from approved line items; the formula is shown in the review
    "ebitda": ("pbt + interest + depreciation - other_income", ("pbt", "interest", "depreciation", "other_income")),
}
TARGET = {"revenue": "revenue", "net_profit": "net_profit", "interest": "interest", "equity": "equity",
          "borrowings": "total_debt", "cfo": "cfo", "capex": "capex"}


def approve(company, fy, basis, chosen, published, unit="INR crore", shares_cr="", note="", scope_confirmed=False):
    """chosen: {field: candidate id}. Writes one financials.csv row with per-figure page ids. Capex is stored
    as a positive outflow. Returns the row written."""
    pend = {p["id"]: p for p in load_pending()}
    if basis not in ("standalone", "consolidated"):
        raise ValueError("Confirm standalone or consolidated scope before approval")
    scales = {"INR crore": 1, "INR lakh": .01, "INR million": .1, "INR thousand": .0001}
    if unit not in scales:
        raise ValueError("Select the currency unit printed in the filing")
    vals, srcs = {}, {}
    for field, cid in chosen.items():
        c = pend[cid]
        if c["company"] != company or c["fy"] != fy or c["field"] != field:
            raise ValueError("Candidate company, period or field does not match approval")
        if c["basis"] != basis and not (c["basis"] == "unknown" and scope_confirmed):
            raise ValueError("Candidate accounting scope does not match; review the original page")
        if c.get("extracted_unit") not in (None, "", "unknown", unit):
            raise ValueError("Selected unit differs from the extracted filing unit")
        v = float(c["value"]) * scales[unit]
        if not math.isfinite(v):
            raise ValueError("Financial values must be finite numbers")
        vals[field] = abs(v) if field == "capex" else v
        srcs[field] = c["page_id"]
    row = {"company": company, "fy": fy, "basis": basis, "unit": "INR crore", "published": published,
           "shares_cr": shares_cr, "source": ";".join(sorted(set(srcs.values())))}
    for f, col in TARGET.items():
        if f in vals:
            row[col], row[f"{col}_src"] = vals[f], srcs[f]
    form, need = DERIVED["ebitda"]
    if all(n in vals for n in need):
        row["ebitda"] = round(vals["pbt"] + vals["interest"] + vals["depreciation"] - vals["other_income"], 2)
        row["ebitda_src"] = ";".join(sorted({srcs[n] for n in need}))
    path = fx._data() / "financials.csv"
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    old = next((r for r in rows if r["company"] == company and r["fy"] == fy and r.get("basis") == basis), None)
    if old:   # approving some figures keeps the other figures already stored for that year (7 Dec 2026 fix)
        for col in list(TARGET.values()) + ["ebitda"]:
            if col not in row and old.get(col) not in (None, ""):
                row[col], row[f"{col}_src"] = old[col], old.get(f"{col}_src", "")
        srcs_all = {s for k, v in row.items() if k.endswith("_src") for s in str(v).split(";") if s}
        row["source"] = ";".join(sorted(srcs_all)) or row["source"]
        if not row.get("shares_cr") and old.get("shares_cr"):
            row["shares_cr"] = old["shares_cr"]
    rows = [r for r in rows if not (r["company"] == company and r["fy"] == fy and r.get("basis") == basis)]
    rows.append(row)
    cols = list(dict.fromkeys(["company", "fy", "basis", "unit", "published", "revenue", "ebitda", "net_profit",
                               "total_debt", "equity", "cfo", "capex", "interest", "shares_cr", "source"]
                              + [k for r in rows for k in r]))
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)
    for p in pend.values():
        if p["id"] in chosen.values():
            p["status"] = "approved"
        elif p["company"] == company and p["fy"] == fy and p["basis"] == basis and p["status"] == "pending":
            p["status"] = "not used"
    save_pending(list(pend.values()))
    fetchlog.register(path, "review-approval", "", "person:review", note=f"{company} {fy} approved")
    log = fx._data() / "review" / "approvals.jsonl"
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "company": company,
                            "fy": fy, "basis": basis, "chosen": chosen, "row": row, "note": note}) + "\n")
    return row


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", required=True)
    ap.add_argument("--company", required=True)
    ap.add_argument("--fy", required=True)
    ap.add_argument("--doc", required=True)
    ap.add_argument("--key", default="")
    ap.add_argument("--url", default="")
    ap.add_argument("--pages", default="", help="e.g. 120-180 or 12,13,40")
    a = ap.parse_args()
    pages = None
    if a.pages:
        pages = []
        for part in a.pages.split(","):
            lo, _, hi = part.partition("-")
            pages += list(range(int(lo), int(hi or lo) + 1))
    print(json.dumps(extract(a.pdf, a.company, a.fy, a.doc, a.key, a.url, pages), indent=1, default=str))
