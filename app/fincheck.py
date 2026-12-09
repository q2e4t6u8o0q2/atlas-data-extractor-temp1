"""Code checks on extracted figures before anyone approves them (crunch version, 7 Dec 2026).

Models and the table extractor only PROPOSE figures. These checks decide what Manan has to look at:
  on_page    the value is printed on the cited page
  statement  the cited page is the right statement (income / balance / cash flow) with the right scope
             (standalone / consolidated) in its title; a note page is never a statement
  adds_up    the statement on that page adds up (assets = equity + liabilities, totals = their parts)
  stored     last year's column (or this year's) agrees with the row already stored in financials.csv

Each check gives one of: pass, fail (with the reason), skip (could not be checked: blocks one-click approval),
na (does not apply: does not block). A candidate is one-click approvable only when nothing is fail or skip.

Plain inputs only (page text, table rows, stored rows), so the shared data layer (datalayer/) can reuse this.
"""
import re

INCOME_FIELDS = {"revenue", "net_profit", "pbt", "interest", "depreciation", "other_income", "ebitda"}
BALANCE_FIELDS = {"equity", "borrowings"}
CASHFLOW_FIELDS = {"cfo", "capex"}
STORED_COL = {"revenue": "revenue", "net_profit": "net_profit", "interest": "interest", "equity": "equity",
              "borrowings": "total_debt", "cfo": "cfo", "capex": "capex"}
SCALE_TO_CRORE = {"INR crore": 1, "INR lakh": .01, "INR million": .1, "INR thousand": .0001}
KIND_WORD = {"income": "income statement", "balance": "balance sheet", "cashflow": "cash flow statement"}


def field_kind(field):
    return "income" if field in INCOME_FIELDS else "balance" if field in BALANCE_FIELDS else \
        "cashflow" if field in CASHFLOW_FIELDS else None


# ---------------------------------------------------------------- numbers printed on a page

_NUM = re.compile(r"\(?[-−–]?\s?\d[\d,]*(?:\.\d+)?\)?")


def page_numbers(text):
    """Every number printed on the page as an absolute value (Indian grouping, brackets, long minus all read)."""
    out = set()
    for m in _NUM.finditer(text or ""):
        s = re.sub(r"[()\s,−–-]", "", m.group())
        if not s or s == ".":
            continue
        try:
            out.add(round(abs(float(s)), 2))
        except ValueError:
            pass
    return out


def on_page(value, text, parts=None):
    """parts: the printed values a summed figure was built from (borrowings = current + non-current)."""
    nums = page_numbers(text)
    want = [float(p) for p in parts] if parts else [float(value)]
    missing = [w for w in want if not any(abs(abs(w) - n) <= 0.005 for n in nums) and abs(w) > 0.005]
    if not missing:
        return {"check": "on_page", "status": "pass",
                "why": "printed on the page" + (f" ({len(want)} parts added up)" if parts else "")}
    return {"check": "on_page", "status": "fail",
            "why": "not printed on the cited page: " + ", ".join(f"{m:,.2f}" for m in missing)}


# ---------------------------------------------------------------- what statement a page is

TITLE = re.compile(
    r"^\s*(?:[A-Z]\.\s+)?(?P<scope>standalone|consolidated)?\s*(?:audited\s+)?"
    r"(?P<what>balance sheet|(?:statement of )?profit (?:and|&) loss account|statement of profit (?:and|&) loss|"
    r"statement of (?:the )?cash ?flows?|cash ?flow statement|"
    r"statement of (?:audited\s+)?(?:(?P<scope2>standalone|consolidated)\s+)?(?:audited\s+)?financial results|"
    r"(?:audited\s+)?(?P<scope3>standalone|consolidated)?\s*financial results|statement of assets and liabilities)\b",
    re.I)
BODY = {"cashflow": re.compile(r"cash flows? (?:from|generated from|used in) (?:operating|investing|financing) activities", re.I),
        "balance": re.compile(r"total equity and liabilities|total assets", re.I),
        "income": re.compile(r"profit (?:for the (?:year|period)|before tax)", re.I)}
CONTD = re.compile(r"\((?:contd|continued)", re.I)
DATED = re.compile(r"\b(?:as at|as on|for the (?:year|quarter|period|half)|(?:year|quarter|period) ended)\b", re.I)
NOTE_HEAD = re.compile(r"^\s*(?:notes?\b|note \d|[A-Z]\.\s|\d+(?:\.\d+)*\s)", re.I)
# what may follow a title on its line: nothing, a bracket or punctuation, or its date. Anything else is a sentence
# that happens to start with the words ('Balance Sheet growth even in a tight...', Bajaj Finance p.86)
# a note reference: '2.1, 2.3', '(Refer to note 2.2)', and lettered notes '31(B)' / '47(b)' (Tata Motors FY26)
NOTE_REF = re.compile(r"(?:\(?\s*refer(?:\s+to)?\s+notes?|notes?|and|\d+\s*\(\s*[a-z]{1,3}\s*\)|[\d.,()\s])+", re.I)
NOTES_RUNNING = re.compile(r"^\s*notes? (?:to|forming part of)\b", re.I)
PROSE = re.compile(r"\b(?:is|are|was|were|our|we|below|following|sets forth|table)\b", re.I)
TITLE_REST = re.compile(r"^\s*(?:$|[(\[,:.\-–—/]|(?:as at|as on|for the|for year|year ended|of the)\b)", re.I)


def _kind_of(what):
    w = what.lower()
    if "balance" in w or "assets and liabilities" in w:
        return "balance"
    if "cash" in w:
        return "cashflow"
    return "income"


def page_titles(text):
    """Statement titles printed on the page: [{kind, basis, title}]. A spread can carry two (balance sheet + P&L).
    A title with no scope word reads as standalone: Indian filings always title group accounts 'Consolidated'."""
    out, seen = [], set()
    # one space between words: 'Statement of  Cash Flows' (DMart FY26) and tabs (ONGC FY26) are the same title
    lines = [re.sub(r"\s+", " ", l).strip() for l in (text or "").splitlines() if l.strip()]
    # some reports put the title last in the PDF's text order (Aether FY26, Tata Motors FY26): a line that is only
    # the title counts when the page's own header, its first lines, carries the date ('As at March 31,' / 'Year
    # ended', after the unit and 'Particulars') and the title names its scope (AP p.73's 'Balance Sheet' column
    # header has none)
    top_dated = any(DATED.search(l) for l in lines[:8])
    # a page under a notes running head is a note, even when a note reprints a statement (Tata Motors FY26 note 47,
    # p.448-449: the company's statements excluding its joint operation)
    if any(NOTES_RUNNING.match(l) for l in lines[:2]):
        return []
    for i, line in enumerate(lines):
        if len(line) > 110:
            continue
        m = TITLE.match(line)
        # a title starts with a capital (sentences in notes run on in lower case) and has no prose after it
        if not m or line[0].islower() or not TITLE_REST.match(line[m.end():]):
            continue
        # a heading followed by a sentence is a section of prose about the statement (Tata Motors FY26 MD&A p.221:
        # 'Balance Sheet' then 'Below is a break up of ... our consolidated balance sheet as at March 31, 2026')
        if i + 1 < len(lines) and PROSE.search(lines[i + 1]):
            continue
        # an unscoped title printed last in the text order (Tata Motors FY26 standalone p.375-377 put 'Balance
        # Sheet' in the page footer): it counts when it sits in the page's last lines under a dated header
        last = top_dated and i >= len(lines) - 6 and not line[m.end():].strip()
        # a real title carries its date ('as at 31st March', 'for the year ended'); column headers like
        # 'Balance Sheet / Deferred Tax' inside a note table do not
        # a title that stands alone on its line may have the unit line, 'Particulars' and 'Note' before its date
        # (TCS, Infosys, Bajaj Finance), so look up to 6 lines on; a title with text after it keeps the 1-line rule
        ahead = lines[i + 1:i + 7] if not line[m.end():].strip() else lines[i + 1:i + 2]
        if not DATED.search(line[m.end():] + " " + " ".join(ahead)) and not CONTD.search(line) \
                and not (top_dated and not line[m.end():].strip() and (m.group("scope") or m.group("scope2") or m.group("scope3"))) \
                and not last:
            continue
        scope = (m.group("scope") or m.group("scope2") or m.group("scope3") or "").lower()
        if (_kind_of(m.group("what")), scope) in seen:
            continue
        seen.add((_kind_of(m.group("what")), scope))
        out.append({"kind": _kind_of(m.group("what")), "basis": scope or "standalone", "title": line,
                    "scope_printed": bool(scope), "results": "financial results" in m.group("what").lower()})
    return out


def page_statements(text, prev_text=""):
    """Titles on this page; a page with none continues the previous page's statement only if its body shows it
    (results PDFs put the cash flow on the page after its title). Notes never inherit."""
    own = page_titles(text)
    if own:
        if all(CONTD.search(t["title"]) for t in own):
            return own, "continued (title says so)"
        return own, "title on the page"
    first = next((l for l in (text or "").splitlines() if l.strip()), "")
    if prev_text and not NOTE_HEAD.match(first):
        inherited = [t for t in page_titles(prev_text) if BODY[t["kind"]].search(text or "")]
        if inherited:
            return inherited, "continued from the previous page"
    return [], ""


def _first_words(text, n=12):
    words = " ".join((text or "").split()).split(" ")[:n]
    return " ".join(words)


def statement(field, basis, text, prev_text="", page=None):
    kind = field_kind(field)
    if kind is None:
        return {"check": "statement", "status": "na", "why": "no statement rule for this field"}
    titles, how = page_statements(text, prev_text)
    pg = f"page {page}" if page else "the page"
    if not titles:
        return {"check": "statement", "status": "fail",
                "why": f"{pg} has no statement title (it starts '{_first_words(text)}'), so it is not the {basis} {KIND_WORD[kind]}"}
    same = [t for t in titles if t["kind"] == kind]
    if not same:
        return {"check": "statement", "status": "fail",
                "why": f"{pg} is the {', '.join(KIND_WORD[t['kind']] for t in titles)}, not the {KIND_WORD[kind]}"}
    if not any(t["basis"] == basis for t in same):
        return {"check": "statement", "status": "fail",
                "why": f"labelled {basis}, but the title on {pg} says '{same[0]['title']}'"}
    t = next(t for t in same if t["basis"] == basis)
    note = "" if t["scope_printed"] else " (no scope word in the title, read as standalone)"
    return {"check": "statement", "status": "pass", "why": f"'{t['title']}' ({how}){note}"}


def table_label(kind, basis, text, prev_text="", page=None):
    """Is the extractor's label for a whole table (kind + basis) right? Catches note tables called statements."""
    if kind not in KIND_WORD:
        return {"check": "table_label", "status": "na", "why": "table not labelled as a statement"}
    field = {"income": "revenue", "balance": "equity", "cashflow": "cfo"}[kind]
    r = statement(field, basis, text, prev_text, page)
    r["check"] = "table_label"
    return r


# ---------------------------------------------------------------- does the statement add up

def _norm(label):
    label = re.sub(r"\s+", " ", (label or "")).strip().lower()
    label = re.sub(r"^[\(\[]?[a-z0-9ivx]{1,4}[\)\].]\s+", "", label)
    label = re.sub(r"^(?:i{1,3}|iv|vi{0,3}|ix|xi{0,3})\s+(?=[a-z(])", "", label)   # bare 'I Revenue', 'VII Profit' (ONGC)
    label = re.sub(r"^[-–]\s*", "", label)                      # '- Other financial assets'
    return re.sub(r"^total\s*[-–]\s*", "total ", label)          # 'TOTAL - ASSETS' (results PDFs)


def _val(s):
    s = (s or "").strip().replace("−", "-").replace("–", "-")
    if s in ("", "-"):
        return 0.0 if s == "-" else None
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[(),\s₹`]", "", s)
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def _split_row(r, n=2):
    """(label, [values]) of a printed row: the last n number cells are the year columns (latest first, as Indian
    statements print them; quarter columns in results come before the year columns). The text cells before them are
    the label, even when the layout split it over cells. A row with fewer numbers is a heading or a note reference."""
    nums = [i for i, c in enumerate(r) if c and re.search(r"\d|^\s*-\s*$", c) and _val(c) is not None]
    first = next((i for i, c in enumerate(r) if c and _val(c) is None), None)
    label = " ".join(c for i, c in enumerate(r) if c and _val(c) is None and (not nums or i < nums[-1]))
    if len(nums) < n:
        return _norm(label or (r[0] if r else "")), []
    take = nums[-n:]
    label = " ".join(c for i, c in enumerate(r) if i < take[0] and c and _val(c) is None) or (r[first] if first is not None else "")
    return _norm(label), [_val(r[i]) for i in take]


def _row_values(rows, pattern, n=2, block_until=None):
    """{column rank: value} for the first row whose label matches; rank 0 = latest year, 1 = the year before.
    block_until: when the matching row is only a heading (REVENUE FROM OPERATIONS with its lines below), add up the
    lines under it until a row matching block_until."""
    rx = re.compile(pattern, re.I)
    for k, r in enumerate(rows):
        label, vals = _split_row(r, n)
        if not rx.search(label):
            continue
        if vals:
            return dict(enumerate(vals))
        if block_until:
            stop, tot = re.compile(block_until, re.I), None
            for r2 in rows[k + 1:]:
                l2, v2 = _split_row(r2, n)
                if stop.search(l2):
                    break
                if v2:
                    tot = [a + b for a, b in zip(tot, v2)] if tot else list(v2)
            if tot:
                return dict(enumerate(tot))
    return None


# Profit before tax as Indian statements print it: plain, or before the share of associates' profit (Reliance FY26),
# never 'before exceptional items and tax' (that is a line above it)
PBT = r"^profit before tax\b(?!.*exceptional)|^profit before share of (?!.*exceptional)(?:net )?(?:profit|\(?loss\)?|profit ?/ ?\(loss\)).*\band tax\b"

# A part may be a tuple of patterns: tried in order, the first that finds a row with values wins. The loose cash
# flow forms ('Cash flow from/(used in) financing activities' with no 'Net', DMart FY26) come after the 'Net' form,
# so a 'Cash flow from operating activities' subtotal before tax is never taken when the net line is printed.
IDENTITIES = {
    "balance": [("total assets = total equity and liabilities", r"^total assets\b",
                 [r"^total (?:equity and liabilities|liabilities and equity)\b"], "eq")],
    # 'total income = revenue + other income' was tried and dropped: revenue is often a heading over its lines and
    # results pages print it in many shapes, so it raised false alarms on correct figures.
    "income": [("profit for the year = profit before tax - tax", r"^(?:net )?profit (?:for the (?:year|period)|after tax)\b(?!.*attributable)",
                [PBT, r"^(?:total )?tax expenses?\b|^total tax\b|^income tax expense\b"], "diff")],
    "cashflow": [("net change in cash = operating + investing + financing",
                  # '(A+B+C)' marks the net change row even when its words print oddly (Aether FY26)
                  # the row must be about cash: 'Net change in other short-term borrowings' is a financing line
                  # (Tata Motors FY26 p.272)
                  r"^net (?:increase|decrease|change|\(decrease\)|increase ?/ ?\(decrease\))(?=.*\bcash\b)|\(a ?\+ ?b ?\+ ?c\)",
                  [(r"net cash .*operating activities", r"^cash (?:flows? )?(?:generated )?(?:from|used in)\b.*operating activities"),
                   (r"net cash .*investing activities", r"^cash (?:flows? )?(?:generated )?(?:from|used in)\b.*investing activities"),
                   (r"net cash .*financing activities(?!.*\(a ?\+)",
                    r"^cash (?:flows? )?(?:generated )?(?:from|used in)\b.*financing activities(?!.*\(a ?\+)")], "sum",
                  # added only when printed between the financing total and the net change (HDFC Bank, SBI). The same
                  # words also appear inside operating activities (Asian Paints, Reliance) and after the net change
                  # (Infosys), where they are not part of this sum
                  [r"^(?:net )?effect of\b.*(?:exchange|foreign currency|translation)"])],
}
CASH_OPEN = r"^cash and cash equivalents (?:at (?:the )?(?:beginning|start)\b|as at 1st april\b)"
CASH_CLOSE = r"^cash and cash equivalents (?:at (?:the )?end of\b|as at 31st march\b)"


def _between(tables, after, before, pattern):
    """{column rank: value} of the first row matching `pattern` printed after the row matching `after` and before the
    row matching `before`, in print order across the statement's pages; {} when there is none in that slot."""
    first = lambda rx: next((k for k, (l, v) in enumerate(seq) if v and any(re.search(x, l, re.I) for x in
                                                                           (rx if isinstance(rx, tuple) else (rx,)))), None)
    seq = [_split_row(r, 2) for rows in tables for r in rows]   # printed lines first (statement_tables' order)
    a, b = first(after), first(before)
    if a is None or b is None:
        return {}
    for label, vals in seq[a + 1:b]:
        if vals and re.search(pattern, label, re.I):
            return dict(enumerate(vals))
    return {}


def _plain_totals(rows):
    """Values of the rows labelled just 'Total', in print order (bank Forms A and B use no other total label)."""
    out = []
    for r in rows:
        label, vals = _split_row(r, 2)
        if label == "total" and vals:
            out.append(vals)
    return out


def _bank_identity(kind, tables):
    """Banks print Form A (balance sheet: 'Capital and liabilities ... Total' = 'Assets ... Total') and Form B
    (profit and loss account: income 'Total' - expenditure 'Total' = net profit). [(name, printed, parts give)]."""
    rows = [r for t in tables[:1] for r in t]   # the statement's own page: totals of an overleaf page are another block
    labels = {_split_row(r, 2)[0] for r in rows}
    totals = _plain_totals(rows)
    if kind == "balance" and "capital and liabilities" in labels and len(totals) >= 2:
        return [("capital and liabilities = assets (bank form)", totals[1][i], totals[0][i]) for i in (0, 1)]
    if kind == "income" and {"interest earned", "interest expended"} <= labels and len(totals) >= 2:
        net = _row_values(rows, r"^(?:consolidated )?net profit (?:for the (?:year|period))\b", 2)
        if net:
            return [("net profit = income - expenditure (bank form)", net[i], totals[0][i] - totals[1][i])
                    for i in (0, 1) if i in net]
    return []


def adds_up(kind, tables, cols_of):
    """tables: row lists of the statement (its page, plus a page it continues on); cols_of(rows) -> value columns,
    latest year first. Rows are looked up across all tables, so a cash flow split over two pages still adds up.
    Every identity found must hold for each year, within rounding. None found = skip (not a pass)."""
    if kind not in IDENTITIES:
        return {"check": "adds_up", "status": "na", "why": "no arithmetic rule for this field"}

    def lookup(pattern):
        for one in (pattern if isinstance(pattern, tuple) else (pattern,)):
            block = r"^other income\b|^total income\b" if "revenue" in one else None
            merged = {}
            for rows in tables:
                for i, v in (_row_values(rows, one, 2, block) or {}).items():
                    merged.setdefault(i, v)
            if merged:
                return merged
        return {}

    found, bad = [], []
    for name, total_rx, part_rx, how, *optional in IDENTITIES[kind]:
        total, parts = lookup(total_rx), [lookup(p) for p in part_rx]
        extra = [_between(tables, part_rx[-1], total_rx, p) for p in (optional[0] if optional else [])]
        tax_lines = None
        if how == "diff" and not parts[1]:   # no total tax line: current + deferred tax, printed with their own signs
            cur, dfd = lookup(r"^current tax\b"), lookup(r"^deferred tax\b")
            tax_lines = {i: (cur[i], dfd.get(i, 0.0)) for i in cur}
        for i, t in total.items():
            if tax_lines is not None:
                if i not in tax_lines or parts[0].get(i) is None:
                    continue
                c, dt = tax_lines[i]
                # expenses printed negative (HUL: (3,163)) are added; printed positive (Titan: 1,740) are taken off
                got = parts[0][i] + c + dt if c < 0 else parts[0][i] - c - dt
            else:
                ps = [p.get(i) for p in parts]
                if any(p is None for p in ps):
                    continue
                got = ps[0] if how == "eq" else ps[0] - abs(ps[1]) if how == "diff" else \
                    sum(ps) + sum(x.get(i, 0.0) for x in extra)
            found.append(name)
            if abs(got - t) > max(1.0, abs(t) * 0.0005):
                # a net change printed without its brackets (DMart FY26 consolidated: '452.04' for a fall from 355.48
                # to (96.56)) still adds up when closing cash - opening cash agrees with the parts
                opening, closing = lookup(CASH_OPEN), lookup(CASH_CLOSE)
                if how == "sum" and abs(abs(got) - abs(t)) <= max(1.0, abs(t) * 0.0005) and i in opening \
                        and i in closing and abs(closing[i] - opening[i] - got) <= max(1.0, abs(got) * 0.0005):
                    continue
                bad.append(f"{name}: printed {t:,.2f}, parts give {got:,.2f}")
    if not found and tables:
        for name, t, got in _bank_identity(kind, list(tables)):
            found.append(name)
            if abs(got - t) > max(1.0, abs(t) * 0.0005):
                bad.append(f"{name}: printed {t:,.2f}, parts give {got:,.2f}")
    if bad:
        return {"check": "adds_up", "status": "fail", "why": "; ".join(dict.fromkeys(bad))}
    if found:
        return {"check": "adds_up", "status": "pass", "why": "; ".join(dict.fromkeys(found))}
    return {"check": "adds_up", "status": "skip", "why": f"no totals found to check the {KIND_WORD[kind]}"}


def _same_statement(texts, a, b):
    """Does page b carry on the statement of page a? Either b says so (contd. / no title but the body shows it),
    or both print a title of the same statement and scope (a statement re-titled on each page)."""
    if b not in texts or a not in texts:
        return False
    lo, hi = min(a, b), max(a, b)
    st_hi, how = page_statements(texts[hi], texts[lo])
    if how.startswith("continued"):
        return True
    st_lo = page_titles(texts[lo])
    return bool({(t["kind"], t["basis"]) for t in st_lo} & {(t["kind"], t["basis"]) for t in st_hi})


def continuation_pages(texts, pages):
    """Pages that carry on a statement from one of `pages` (a cash flow whose financing part is overleaf)."""
    return sorted({p + 1 for p in pages if p + 1 not in pages and _same_statement(texts, p, p + 1)})


def _halves(words):
    """A printed spread (two A4 pages on one PDF page) -> [left words, right words]; any other page -> [words].
    Reading the halves apart stops a line in one column from breaking a row in the other (Asian Paints FY26)."""
    if not words or max(w[2] for w in words) < 900:
        return [words]
    mid = (min(w[0] for w in words) + max(w[2] for w in words)) / 2
    for g in sorted(range(int(mid) - 60, int(mid) + 60), key=lambda g: abs(g - mid)):
        if any(w[0] < g < w[2] for w in words):
            continue
        sides = [[w for w in words if w[2] <= g], [w for w in words if w[0] >= g]]
        # both sides must hold labels and amounts: a gutter between one table's labels and its numbers is no spread
        if all(sum(bool(re.search(r"\d,\d{3}|\d\.\d\d", w[4])) for w in s) >= 10
               and sum(bool(re.search(r"[A-Za-z]{3}", w[4])) for w in s) >= 10 for s in sides):
            return sides
    return [words]


def _name_equity_total(rows):
    """'Equity Share Capital / Other Equity / [attributable, non-controlling] / <amounts with no label>': name that
    last line 'Total equity', only when it is exactly the sum of the lines above."""
    def last2(r):
        v = [_val(c) for c in r[1:]][-2:]
        return v if len(v) == 2 and None not in v else None
    for i, r in enumerate(rows):
        if _norm(r[0]) != "other equity" or not i or "equity share capital" not in _norm(rows[i - 1][0]):
            continue
        share, other, nci = last2(rows[i - 1]), last2(r), [0, 0]
        if not share or not other:
            continue
        for r2 in rows[i + 1:i + 5]:
            if "non-controlling" in _norm(r2[0]) and last2(r2):
                nci = last2(r2)
            elif not r2[0].strip() and last2(r2):
                if all(abs(t - a - b - c) <= 0.05 for t, a, b, c in zip(last2(r2), share, other, nci)):
                    r2[0] = "Total equity"
                break
    return rows


def revenue_block(rows):
    """A 'Revenue from operations' heading with its lines below and no total of its own -> (heading, [this year's
    parts], [last year's parts]), only when the lines plus other income equal the printed total income."""
    for i, r in enumerate(rows):
        label, vals = _split_row(r, 2)
        if not re.fullmatch(r"(?:i\.? )?revenue from operations", label) or vals:
            continue
        parts = []
        for k, r2 in enumerate(rows[i + 1:], i + 1):
            l2, v2 = _split_row(r2, 2)
            if re.search(r"other income", l2) and v2:
                total = next((v for l, v in (_split_row(x, 2) for x in rows[k + 1:k + 3])
                              if l.startswith("total income") and v), None)
                if parts and total and all(abs(sum(p[c] for p in parts) + v2[c] - total[c]) <= 0.05 for c in (0, 1)):
                    return r[0], [p[0] for p in parts], [p[1] for p in parts]
                break
            if v2:
                parts.append(v2)
    return None


def rows_from_words(words):
    """Printed lines as rows, from PyMuPDF words (x0, y0, x1, y1, text, ...): the fallback when the table reader
    finds no table on a page (results PDFs). Each row = [label, number, number, ...]."""
    return _name_equity_total([r for side in _halves(words or []) for r in _rows(side)])


def _rows(words):
    lines = []
    for w in sorted(words, key=lambda w: ((w[1] + w[3]) / 2, w[0])):
        yc = (w[1] + w[3]) / 2
        if lines and abs(lines[-1][0] - yc) <= 2.5:
            lines[-1][1].append(w)
        else:
            lines.append([yc, [w]])
    rows = []
    for _, ws in lines:   # a spread prints two statements side by side: text after numbers starts a new row
        ws.sort(key=lambda w: w[0])
        label, nums = [], []
        ws = [w for w in ws if w[4] not in ("₹", "Rs.", "Rs")]   # a currency sign printed as its own word
        for k, w in enumerate(ws):
            t = re.sub(r"^(\(?-?\(?)\s*(?:₹|Rs\.?)\s*", r"\1", w[4])   # '₹11,499.44', '-₹3,830.75' (Aether FY26)
            nxt = re.sub(r"^(\(?-?\(?)\s*(?:₹|Rs\.?)\s*", r"\1", ws[k + 1][4]) if k + 1 < len(ws) else ""
            dash_in_text = t in ("-", "–") and nxt and not re.fullmatch(r"\(?-?[\d,]+(?:\.\d+)?\)?|-", nxt)
            if re.fullmatch(r"\(?-?[\d,]+(?:\.\d+)?\)?|-", t) and not dash_in_text and not (
                    not nums and len(label) and re.fullmatch(r"\(\w+", label[-1] or "")):   # '(IX - X)' is text
                nums.append(t)
                continue
            # text after numbers, or text far right of text (the other column of a two-column page, Aether FY26:
            # 'Financial assets' ... 'Borrowings' on one line), starts a new row
            if nums or (label and k and w[0] - ws[k - 1][2] > 120):
                rows.append([" ".join(label)] + nums)
                label, nums = [], []
            label.append(t)
        rows.append([" ".join(label)] + nums)
    merged = []   # results PDFs print 'Total -' on one line and 'Equity 49,008 49,609' under it
    for r in rows:
        if merged and re.fullmatch(r"total", merged[-1][0].strip(), re.I) and all(x == "-" for x in merged[-1][1:]):
            merged[-1] = ["Total " + r[0]] + r[1:]
        # a label printed a line above its amounts, the amounts' line holding only a note reference before them:
        # 'Depreciation and amortization expenses' / '2.1, 2.3  2,394  2,619' (Infosys FY26),
        # '... net of sale proceeds' / '(Refer to note 2.2)  (2,727)  (2,237)'
        elif merged and len(merged[-1]) == 1 and re.search(r"[a-z]{3}", merged[-1][0], re.I) \
                and NOTE_REF.fullmatch(r[0]) and re.search(r"\d|refer|note", r[0], re.I) and len(r) >= 3:
            merged[-1] = [merged[-1][0]] + r[1:]
        # a lettered note reference wrapped over two lines: 'Total revenue from operations 31' / '(B) 77,399 52,557'
        # (Tata Motors FY26 standalone p.376)
        elif merged and len(merged[-1]) == 2 and re.fullmatch(r"\d{1,3}", merged[-1][1].strip()) \
                and re.search(r"[a-z]{3}", merged[-1][0], re.I) and len(r) >= 3 \
                and re.fullmatch(r"\(\s*[a-z]{1,3}\s*\)", r[0].strip(), re.I):
            merged[-1] = [merged[-1][0]] + r[1:]
        else:
            merged.append(r)
    return _subtotal_columns(merged)


def _subtotal_columns(rows):
    """Some statements print a block's subtotal in its own column beside the block's last line: 'Current tax 1,097.25'
    / 'Earlier years tax 11.64' / 'Deferred tax (497.31) 611.58 | 510.67 1,111.89' (Kaveri Seed FY26). Read as two
    numbers per year, the last two numbers would be last year's line and last year's subtotal. When the lines above
    add up to the second and fourth numbers, split the row into the line and a 'Total <heading>' row."""
    out = []
    for r in rows:
        vals = [_val(c) for c in r[1:]]
        if len(r) == 5 and None not in vals and out:
            a, b, c, d = vals
            parts, heading = [], None
            for prev in reversed(out):
                pv = [_val(x) for x in prev[1:]]
                if len(prev) == 3 and None not in pv:
                    parts.append(pv)
                    continue
                if len(prev) == 1:
                    heading = prev[0]
                break
            if parts and heading and abs(sum(p[0] for p in parts) + a - b) <= 0.02 \
                    and abs(sum(p[1] for p in parts) + c - d) <= 0.02:
                name = re.sub(r"^less\s*:?\s*", "", _norm(heading)).rstrip(":").strip()
                out += [[r[0], r[1], r[3]], [f"Total {name}", r[2], r[4]]]
                continue
        out.append(r)
    return out


def statement_tables(page, texts, tables_by_page, words_by_page=None):
    """Rows of the statement on `page` and of the pages it runs onto. Printed lines (from words) come first, since
    the table reader sometimes glues cells; its tables follow as a fallback."""
    def of(p):
        out = []
        if words_by_page and p in words_by_page:
            out.append(rows_from_words(words_by_page[p]))
        return out + list(tables_by_page.get(p, []))
    out = of(page)
    for q in (page + 1, page - 1):
        if _same_statement(texts, page, q):
            out += of(q)
    return out


# ---------------------------------------------------------------- agrees with what is already stored

def stored(field, value, unit, stored_row):
    col = STORED_COL.get(field)
    if not col:
        return {"check": "stored", "status": "na", "why": "field is not stored in financials.csv"}
    if not stored_row or stored_row.get(col) in (None, ""):
        return {"check": "stored", "status": "na", "why": "no stored figure for this year yet"}
    try:
        old = float(stored_row[col])
    except ValueError:
        return {"check": "stored", "status": "skip", "why": f"stored value '{stored_row[col]}' is not a number"}
    new = abs(float(value)) * SCALE_TO_CRORE.get(unit or "INR crore", 1) if field == "capex" else \
        float(value) * SCALE_TO_CRORE.get(unit or "INR crore", 1)
    src = stored_row.get(f"{col}_src") or stored_row.get("source") or "?"
    if abs(new - old) <= max(0.5, abs(old) * 0.001):
        return {"check": "stored", "status": "pass", "why": f"matches the stored {old:,.2f} ({src})"}
    return {"check": "stored", "status": "fail",
            "why": f"stored {old:,.2f} ({src}), this filing says {new:,.2f}: restated, or a wrong pick?"}


# ---------------------------------------------------------------- one candidate, all checks

def check_candidate(c, text, prev_text="", tables=(), cols_of=None, stored_row=None, page=None, statement_text=None):
    """c: a pending.csv row (field, value, basis, extracted_unit, parts). Returns {ok, checks}.
    statement_text: the text of every page of the statement; the printed parts of a summed figure may sit on its
    second page (borrowings split over a balance sheet's two pages)."""
    parts = [p for p in str(c.get("parts") or "").split(";") if p.strip()]
    checks = [on_page(c["value"], (statement_text or text) if parts else text, parts or None),
              statement(c["field"], c["basis"], text, prev_text, page),
              adds_up(field_kind(c["field"]), list(tables), cols_of) if cols_of else
              {"check": "adds_up", "status": "skip", "why": "statement tables not available"},
              stored(c["field"], c["value"], c.get("extracted_unit") or "INR crore", stored_row)]
    return {"ok": all(x["status"] in ("pass", "na") for x in checks), "checks": checks}


def verdict(checks):
    bad = [x for x in checks if x["status"] in ("fail", "skip")]
    return "pass" if not bad else "fail" if any(x["status"] == "fail" for x in bad) else "unchecked"
