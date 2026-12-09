"""Country and company links from an annual report: plain PyMuPDF text, no model.
(Links Extractor v2: wrapped country names, relation/status/held_via/prev_pct on group companies,
coverage check against the BRSR list, region revenue, trading-house and dealer concentration, MSME share.)

A link is one stated fact with the page it is on and a quote copied from that page. No quote, no link.
  group_company          subsidiary / joint venture / associate and its country of incorporation (% held)
  forex_earned / _outgo  foreign exchange earnings and outgo (Board's report)
  revenue_outside_india  revenue from outside India, when printed
  export_share           exports as % of turnover (BRSR question 19b)
  inputs_from_india      % of inputs sourced directly from within India (BRSR principle 8)
Approved links are saved to data/links.json.
"""
import json
import re
from datetime import datetime, timezone
from pathlib import Path

LABELS = {"group_company": "Group companies", "forex_earned": "Foreign exchange earned",
          "forex_outgo": "Foreign exchange outgo", "revenue_outside_india": "Revenue outside India",
          "export_share": "Exports share of turnover", "inputs_from_india": "Inputs bought within India",
          "msme_share": "Inputs bought from MSMEs / small producers", "region_revenue": "International revenue by region",
          "purchases_trading_houses": "Purchases through trading houses", "trading_houses_count": "Trading houses bought from",
          "purchases_top10_trading_houses": "Top 10 trading houses, share of trading-house purchases",
          "sales_via_dealers": "Sales through dealers and distributors", "dealer_count": "Dealers and distributors sold to",
          "sales_top10_dealers": "Top 10 dealers, share of dealer sales"}

_C = """Afghanistan|Albania|Algeria|Angola|Argentina|Armenia|Australia|Austria|Azerbaijan|Bahamas|Bahrain|Bangladesh|
Barbados|Belarus|Belgium|Belize|Benin|Bermuda|Bhutan|Bolivia|Bosnia and Herzegovina|Botswana|Brazil|Brunei|Bulgaria|
Burkina Faso|Burundi|Cambodia|Cameroon|Canada|Cayman Islands|Chad|Chile|China|Colombia|Congo|Costa Rica|Croatia|Cuba|
Cyprus|Czech Republic|Denmark|Djibouti|Dominican Republic|Ecuador|Egypt|El Salvador|Estonia|Ethiopia|Fiji|Finland|France|
Gabon|Gambia|Georgia|Germany|Ghana|Gibraltar|Greece|Guatemala|Guernsey|Guinea|Guyana|Haiti|Honduras|Hong Kong|Hungary|
Iceland|India|Indonesia|Iran|Iraq|Ireland|Isle of Man|Israel|Italy|Ivory Coast|Jamaica|Japan|Jersey|Jordan|Kazakhstan|
Kenya|Kuwait|Kyrgyzstan|Laos|Latvia|Lebanon|Lesotho|Liberia|Libya|Lithuania|Luxembourg|Macau|Madagascar|Malawi|Malaysia|
Maldives|Mali|Malta|Mauritius|Mexico|Moldova|Mongolia|Montenegro|Morocco|Mozambique|Myanmar|Namibia|Nepal|Netherlands|
New Zealand|Nicaragua|Niger|Nigeria|North Macedonia|Norway|Oman|Pakistan|Panama|Papua New Guinea|Paraguay|Peru|
Philippines|Poland|Portugal|Qatar|Romania|Russia|Rwanda|Samoa|Saudi Arabia|Senegal|Serbia|Seychelles|Sierra Leone|
Singapore|Slovakia|Slovenia|Solomon Islands|Somalia|South Africa|South Korea|Spain|Sri Lanka|Sudan|Suriname|Sweden|
Switzerland|Syria|Taiwan|Tajikistan|Tanzania|Thailand|Togo|Trinidad and Tobago|Tunisia|Turkey|Turkmenistan|Uganda|Ukraine|
United Arab Emirates|United Kingdom|United States|Uruguay|Uzbekistan|Vanuatu|Venezuela|Vietnam|Yemen|Zambia|Zimbabwe|
British Virgin Islands""".replace("\n", "").split("|")
_ALIAS = {"uae": "United Arab Emirates", "dubai": "United Arab Emirates", "uk": "United Kingdom",
          "england": "United Kingdom", "englandandwales": "United Kingdom", "greatbritain": "United Kingdom",
          "scotland": "United Kingdom", "usa": "United States", "us": "United States",
          "unitedstatesofamerica": "United States", "korea": "South Korea", "republicofkorea": "South Korea",
          "thenetherlands": "Netherlands", "holland": "Netherlands", "turkiye": "Turkey", "vietnam": "Vietnam",
          "czechia": "Czech Republic", "russianfederation": "Russia", "peoplesrepublicofchina": "China",
          "srilanka": "Sri Lanka", "bvi": "British Virgin Islands"}


def _key(s):
    return re.sub(r"[^a-z]", "", s.lower())


_COUNTRY = {_key(c): c for c in _C} | _ALIAS


def country_of(line):
    """The country a whole line names ('Sultanate of Oman', 'Isle of Man, U.K.', 'U.A.E'), else None."""
    s = re.sub(r"[*^#@$]+$", "", line.strip()).strip()
    if not s or len(s) > 45:
        return None
    s = s.split(",")[0]
    s = re.sub(r"^(the\s+)?(republic|sultanate|kingdom|state|federation) of\s+", "", s, flags=re.I)
    return _COUNTRY.get(_key(s))


def norm(s):
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x08\x0b-\x1f]", " ", (s or "").replace("\xad", ""))).strip()


def on_page(quote, text):
    """The quote, spacing aside, is printed on the page word for word."""
    q = norm(quote)
    return bool(q) and q in norm(text)


def _lines(text):
    return [norm(x) for x in text.splitlines() if x.strip()]


_NUM = re.compile(r"^\(?-?\d[\d,]*(\.\d+)?\)?\s*%?[*^#]*$")
_DASH = re.compile(r"^[-–—]+$")
_NOT_NAME = re.compile(r"^(name of|country( of)?$|incorporation|% of|holdingb|as at|accounting period|sl\b|no\.?$|"
                       r"[*^#]|note \d|[a-z]\)|[ivx]+\))|:\s*$|\d{2}\.\d{2}\.\d{4}|"
                       r"\d{1,2}\s*(st|nd|rd|th)?\s+[A-Z][a-z]{2,8}\.?\s+\d{4}", re.I)


def _num(s):
    return float(re.sub(r"[^\d.]", "", s))


def _join_wrapped(lines):
    """Join 'United Arab' + 'Emirates', 'United States of' + 'America', 'The Kingdom of' + 'Saudi Arabia' into one line."""
    out, i = [], 0
    while i < len(lines):
        cur = lines[i]
        if i + 1 < len(lines) and not country_of(cur) and len(cur) < 30 and country_of(cur + " " + lines[i + 1]):
            out.append(cur + " " + lines[i + 1])
            i += 2
            continue
        out.append(cur)
        i += 1
    return out


_VIA = re.compile(r"\(\s*(?:wholly[\s-]owned\s+|100%\s+)?(?:step-down\s+)?subsidiary\s+of\s+([^)]+?)\s*\)", re.I)
_ASSOC = re.compile(r"\s*[-–]\s*(associate|joint venture)( company| entity)?\s*$", re.I)
_MARK = re.compile(r"([*^#@$]+)\s*$")
_FOOT = re.compile(r"^([*^#@$]+)\s*(\S.*)$")
_STATUS = re.compile(r"liquidat|ceased|struck off|dissol|divest|wound up|sold its", re.I)


def _heading(lines, i):
    """Nearest heading above row i that says subsidiary / associate / joint venture."""
    for prev in reversed(lines[max(0, i - 60):i]):
        low = prev.lower()
        if len(prev) > 170 or re.search(r"\d|limited|\bllc\b", low) or not re.search(r"subsidiar|associate|joint venture|jointly controlled", low):
            continue
        if re.search(r"associate", low) and re.search(r"joint|jointly", low):
            return "associate_or_jv"
        if re.search(r"associate", low):
            return "associate"
        if re.search(r"joint venture|jointly controlled", low):
            return "jv"
        return "subsidiary"
    return "subsidiary"


def _years_newest_first(lines, i):
    ys = [int(y) for prev in lines[max(0, i - 25):i] for y in re.findall(r"(?:31\.03\.|31st March\s+|March\s+31,?\s+)(20\d\d)", prev)]
    return not (len(ys) >= 2 and ys[0] < ys[1])


def _group_companies(lines):
    """Rows of a 'Name | Country of incorporation | % held' table, read from the page's lines."""
    lines = _join_wrapped(lines)
    foot = {}
    for l in lines:
        m = _FOOT.match(l)
        if m and len(m.group(2)) > 15:
            foot.setdefault(m.group(1), []).append(m.group(2))
    out = []
    for i, line in enumerate(lines[:-1]):
        c = country_of(line)
        pct = lines[i + 1]
        if not c or not (_NUM.match(pct) or _DASH.match(pct)):
            continue
        name = []
        for prev in reversed(lines[max(0, i - 3):i]):
            if _NUM.match(prev) or _DASH.match(prev) or prev.upper() == "NA" or _NOT_NAME.search(prev) or country_of(prev):
                break
            name.insert(0, prev)
        raw = " ".join(name)
        full = re.sub(r"\s*\((refer|formerly|erstwhile)[^)]*\)", "", raw, flags=re.I)
        marks = [m.group(1) for m in (_MARK.search(full.strip()), _MARK.search(pct)) if m]
        full = re.sub(r"[\s*^#@$]+$", "", full).strip()
        via = _VIA.search(full)
        held_via = via.group(1).strip() if via else ""
        if via:
            full = (full[:via.start()] + full[via.end():]).strip()
        rel = _heading(lines, i)
        am = _ASSOC.search(full)
        if am:
            rel = "associate" if am.group(1).lower() == "associate" else "jv"
            full = full[:am.start()].strip()
        if len(full) < 4 or not full[0].isupper() or _DASH.match(pct) or _num(pct) > 100:   # '-' = no longer held
            continue
        prev_pct = None
        if i + 2 < len(lines) and _NUM.match(lines[i + 2]):
            a, b = _num(pct), _num(lines[i + 2])
            if not _years_newest_first(lines, i):
                a, b = b, a
            pct_now, prev_pct = a, b
        else:
            pct_now = _num(pct)
        notes = [t for m in marks for t in foot.get(m, [])]
        status = "active"
        if any(len(foot.get(m, [])) > 1 for m in marks):
            status = "check_note"            # the same mark is used for different footnotes on this page
        elif any(_STATUS.search(n) for n in notes):
            status = "liquidation_or_ceased" if re.search(r"liquidat|ceased|wound up", " ".join(notes), re.I) else "check_note"
        out.append({"type": "group_company", "name": full, "country": c, "value": pct_now, "prev_value": prev_pct,
                    "relation": rel, "held_via": held_via, "status": status, "note": " | ".join(notes)[:300],
                    "unit": "% held, as printed", "quote": " ".join(name + [line, pct])})
    return out


def _unit(lines, i):
    for prev in reversed(lines[:i + 1]):
        m = re.search(r"\bin\s+(crore|lakh|lac|million|thousand)s?\b", prev, re.I)
        if m:
            return "INR " + m.group(1).lower().replace("lac", "lakh").replace("lakhh", "lakh")
    return ""


def _newer_column(lines, i):
    """0 if this year's column is printed first (usual), 1 if last year's is."""
    years = [int(y) for prev in lines[max(0, i - 8):i] for y in re.findall(r"\b(20\d\d)-\d\d\b", prev)]
    return 1 if len(years) >= 2 and years[-2] < years[-1] else 0


def _forex(lines):
    out = []
    for i, line in enumerate(lines):
        m = re.search(r"foreign exchange.{0,30}?\b(earned|earnings?|inflows?|outgo|used|outflows?)\b", line, re.I)
        if not m or re.search(r"earnings (and|&) outgo", line, re.I):   # the section heading
            continue
        j = next((k for k in range(i + 1, min(i + 4, len(lines))) if _NUM.match(lines[k])), None)
        if j is None:
            continue
        nums = [x for x in lines[j:j + 2] if _NUM.match(x)]
        col = min(_newer_column(lines, i), len(nums) - 1)
        kind = "forex_outgo" if re.match(r"outgo|used|outflow", m.group(1), re.I) else "forex_earned"
        out.append({"type": kind, "value": _num(nums[col]), "unit": _unit(lines, i), "name": "", "country": "",
                    "quote": " ".join(lines[i:j + col + 1])})
    return out


_AMT = r"(\d[\d,]*(?:\.\d+)?)"
_TEXT_PATTERNS = [
    # (type, pattern on the page's text with spacing collapsed, unit; None = read the unit off the page)
    ("revenue_outside_india", rf"[₹`K]\s?{_AMT} crores? international business revenue", "INR crore"),
    ("revenue_outside_india", rf"(?:revenue|sales)[^.]{{0,40}}?outside india[^.0-9%]{{0,20}}?{_AMT}(?![\d%])", None),
    ("revenue_outside_india", rf"\boutside india (\d[\d,]*\.\d+)", None),
    ("export_share", r"contribution of exports as a percentage of (?:the )?total turnover[^%]{0,90}?\b(\d+(?:\.\d+)?) ?%",
     "% of turnover"),
    ("inputs_from_india", r"(?:directly )?(?:from )?within india ?:? ?(\d+(?:\.\d+)?) ?%", "% of inputs by value"),
    ("msme_share", r"directly sourced from msmes ?/ ?small producers ?:? ?(\d+(?:\.\d+)?) ?%", "% of inputs by value"),
    ("purchases_trading_houses", r"purchases from trading houses as % of total purchases ?:? ?(\d+(?:\.\d+)?) ?%", "% of purchases"),
    ("trading_houses_count", r"number of trading houses where purchases are made from ?:? ?(\d[\d,]*)", "count"),
    ("purchases_top10_trading_houses", r"purchases from top 10 trading houses as % of total purchases from trading houses ?:? ?(\d+(?:\.\d+)?) ?%", "% of trading-house purchases"),
    ("sales_via_dealers", r"sales to dealers? ?/ ?distributors as % of total sales ?:? ?(\d+(?:\.\d+)?) ?%", "% of sales"),
    ("dealer_count", r"number of dealers? ?/ ?distributors to whom sales are made ?:? ?(\d[\d,]*)", "count"),
    ("sales_top10_dealers", r"sales to top 10 dealers? ?/ ?distributors as % of total sales to dealers? ?/ ?distributors ?:? ?(\d+(?:\.\d+)?) ?%", "% of dealer sales"),
]

_REGION = re.compile(r"\b([A-Z][a-z]+(?: [A-Z][a-z]+)?)\s+((?:[A-Z][A-Za-z.]+(?:,| and)? ?){1,8}?)\s*[₹`K]\s?(\d[\d,]*(?:\.\d+)?) (?i:crores?) (\d+)% (?i:of international business)")


def _text_facts(lines):
    flat = " ".join(lines)
    out = []
    for kind, pat, unit in _TEXT_PATTERNS:
        for m in re.finditer(pat, flat, re.I):
            quote = m.group(0)
            if kind == "inputs_from_india" and not re.search(r"msme|input|sourced|purchases|directly",
                                                             flat[max(0, m.start() - 300):m.start()], re.I):
                continue
            if kind == "revenue_outside_india" and unit is None:
                if not re.search(r"revenue|sales", flat[max(0, m.start() - 300):m.end()], re.I):
                    continue
            u = unit or _unit([flat[:m.start()]], 0)
            out.append({"type": kind, "value": _num(m.group(1)), "unit": u, "name": "", "country": "", "quote": quote})
    for m in _REGION.finditer(flat):
        out.append({"type": "region_revenue", "value": _num(m.group(3)), "unit": f"INR crore, {m.group(4)}% of international business",
                    "name": m.group(1), "country": m.group(2).strip(" ,"), "quote": m.group(0)})
    return out


_SHORT_UNIT = {"mm": "INR million", "mn": "INR million", "million": "INR million", "cr": "INR crore",
               "crore": "INR crore", "crores": "INR crore", "lakh": "INR lakh", "lakhs": "INR lakh"}


def _forex_inline(lines):
    """'Foreign Exchange Earnings and Outgo ... Earning: ₹ 2,397.34 MM  Outgo: ₹ 574.44 MM' (no table)."""
    flat, out = " ".join(lines), []
    if not re.search(r"foreign exchange", flat, re.I):
        return out
    for m in re.finditer(rf"\b(earnings?|outgo) ?: ?[₹`] ?{_AMT} ?(MM|Mn|million|crores?|cr|lakhs?)\b", flat, re.I):
        if re.search(r"foreign exchange", flat[max(0, m.start() - 300):m.start()], re.I):
            out.append({"type": "forex_outgo" if m.group(1).lower() == "outgo" else "forex_earned",
                        "value": _num(m.group(2)), "unit": _SHORT_UNIT[m.group(3).lower()], "name": "", "country": "",
                        "quote": m.group(0)})
    return out


_WANTED = re.compile(r"country of incorporation|foreign exchange|outside india|international business revenue|"
                     r"contribution of exports|within india|trading houses|dealers? ?/ ?distributors|msmes ?/ ?small|"
                     r"of international business", re.I)


def from_pages(texts):
    """{page number: page text} -> links, each with its page and a quote that is on that page."""
    out, seen = [], set()
    for page, text in sorted(texts.items()):
        flat = norm(text)
        if not _WANTED.search(flat):
            continue
        lines = _lines(text)
        found = _forex(lines) + _forex_inline(lines) + _text_facts(lines)
        if re.search(r"country of incorporation", flat, re.I):
            found += _group_companies(lines)
        for x in found:
            key = (x["type"], _key(re.sub(r"\s*\([A-Z]{2,8}\)$", "", x["name"])))   # the first page that states it wins
            if key in seen or not on_page(x["quote"], text):
                continue
            seen.add(key)
            out.append({**x, "page": page, "quote": norm(x["quote"]), "method": "report-text"})
    _mark_jv(out, texts)
    for i, x in enumerate(out):
        x["id"] = f"L{i + 1}"
    return out


def from_pdf(pdf):
    import pymupdf
    with pymupdf.open(pdf) as d:
        return from_pages({i: p.get_text("text") for i, p in enumerate(d, 1)})


# ---------------------------------------------------------------- JV promotion, coverage, verify

_SUFFIX = re.compile(r"\b(limited|ltd|private|pvt|llc|l l c|w l l|wll|fzco|fze|dmcc|spc|inc|co|company|sae|s a e|share|the)\b")


def name_key(name):
    base = re.sub(r"\(.*?\)", "", name.split(",")[0].lower())
    base = _SUFFIX.sub(" ", re.sub(r"[^a-z0-9 ]", " ", base))
    return re.sub(r"[^a-z0-9]", "", base)


def _mark_jv(out, texts):
    """A subsidiary-table row that another page calls a joint venture is a JV (page named in `relation_page`)."""
    flats = {p: norm(t) for p, t in texts.items()}
    for x in out:
        if x["type"] != "group_company" or x["relation"] == "jv":
            continue
        short = re.escape(re.sub(r"\s*\([“\"‘']?[A-Za-z]{2,8}[”\"’']?\)\s*$", "", x["name"]).strip())
        pat = re.compile(short + r"[^.]{0,50}?(?:\bis\b|,)\s+(?:a|the)\s+(?:second\s+)?(?:50:50\s+)?joint venture\b", re.I)
        for p, flat in sorted(flats.items()):
            if p != x["page"] and pat.search(flat):
                x["relation"], x["relation_page"] = "jv", p
                break


_BRSR_ROW = re.compile(r"\b(\d{1,2})\.?\s+([A-Z][^\d]{3,90}?)\s+(Step-down Subsidiary|Subsidiary|Associate|Joint Venture|Joint venture)\s+(\d+(?:\.\d+)?)")


def brsr_list(texts):
    """The 'Names of holding/subsidiary/associate companies/joint ventures' list in the BRSR, a second count of entities."""
    for page, text in sorted(texts.items()):
        flat = norm(text)
        if re.search(r"names of holding ?/ ?subsidiary ?/ ?associate", flat, re.I) or \
                re.search(r"subsidiary/ ?associate companies/joint ventures", flat, re.I):
            rows = {}
            for m in _BRSR_ROW.finditer(flat):
                nm = m.group(2).strip()
                if nm.lower().startswith(("name of", "s. no")):
                    continue
                rows[name_key(nm)] = nm
            if len(rows) >= 2:
                return page, rows
    return None, {}


def coverage(links_, texts):
    """{'brsr_page', 'listed', 'found', 'missing': [...]}: which BRSR-listed entities the group_company links did not catch."""
    page, rows = brsr_list(texts)
    found = {name_key(x["name"]) for x in links_ if x["type"] == "group_company"}
    # a row can be listed on the BRSR page across a page break, so rows may legitimately be a subset of the table
    missing = [nm for k, nm in rows.items() if k not in found and not any(k in f or f in k for f in found if len(f) > 5 and len(k) > 5)]
    return {"brsr_page": page, "listed": len(rows), "matched": len(rows) - len(missing), "missing": missing,
            "group_company_links": len(found)}


def verify(pdf, links_):
    """Re-open the PDF and re-check that every quote is word for word on its page. Returns the links that fail."""
    import pymupdf
    bad = []
    with pymupdf.open(pdf) as d:
        for x in links_:
            ok = 1 <= x["page"] <= len(d) and on_page(x["quote"], d[x["page"] - 1].get_text("text"))
            if not ok:
                bad.append(x)
    return bad


def extract(pdf):
    """Everything in one call: {'links', 'coverage', 'pages', 'seconds'}."""
    import time
    import pymupdf
    t = time.time()
    with pymupdf.open(pdf) as d:
        texts = {i: p.get_text("text") for i, p in enumerate(d, 1)}
    found = from_pages(texts)
    kinds = {x["type"] for x in found}
    warn = []
    if "group_company" not in kinds:
        warn.append("no group-company table found: check the notes to the consolidated accounts by hand")
    if not kinds & {"forex_earned", "forex_outgo"}:
        warn.append("no foreign exchange earnings/outgo found: the Board's report annexure may be an image or a layout the patterns miss")
    cov = coverage(found, texts)
    if cov["brsr_page"] is None:
        warn.append("no BRSR list of subsidiaries found: entity count could not be cross-checked")
    elif cov["missing"]:
        warn.append(f"{len(cov['missing'])} entities in the BRSR list were not found in the tables: " + "; ".join(cov["missing"][:6]))
    return {"links": found, "coverage": cov, "warnings": warn, "pages": len(texts), "seconds": round(time.time() - t, 1)}
