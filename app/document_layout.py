"""Layout-aware PDF extraction. Text, tables, missing cells, and uncertain pages stay distinct.

No model or network calls. The original text and page coordinates remain available for
review; no numeric candidate is approved by this module. Scans are explicitly flagged.
"""
import re
from decimal import Decimal, InvalidOperation

VERSION = "layout-2"
MISSING = {"", "-", "–", "—", "na", "n/a", "nil"}


def typed_cell(value):
    text = re.sub(r"\s+", " ", str(value if value is not None else "")).strip()
    if text.lower() in MISSING:
        return {"text": text, "type": "missing", "value": None}
    # Keep dates, year ranges, footnote references, units and words as text.
    cleaned = text.replace("−", "-")
    cleaned = re.sub(r"^(\(?)\s*(?:₹|Rs\.?|INR)\s*", r"\1", cleaned)   # '₹11,499.44', '(₹ 12.30)' (Aether FY26)
    percent = cleaned.endswith("%")
    cleaned = cleaned.removesuffix("%").strip()
    if cleaned.startswith("(") != cleaned.endswith(")"):
        return {"text": text, "type": "text", "value": None}
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    cleaned = cleaned.strip("()")
    if re.fullmatch(r"[+-]?(?:\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?", cleaned):
        try:
            n = Decimal(cleaned.replace(",", "")) * (-1 if negative else 1)
            if percent:
                n /= 100
            return {"text": text, "type": "percentage" if percent else "number", "value": float(n)}
        except InvalidOperation:
            pass
    return {"text": text, "type": "text", "value": None}


def normalize_rows(rows):
    width = max((len(r) for r in rows), default=0)
    return [[re.sub(r"\s+", " ", str(c or "")).strip() for c in r] + [""] * (width - len(r))
            for r in rows if any(str(c or "").strip() for c in r)]


def credible_table(rows):
    if len(rows) < 3 or max(map(len, rows), default=0) < 2:
        return False
    numeric_rows = sum(any(typed_cell(c)["type"] in ("number", "percentage") for c in r[1:])
                       and bool(re.search(r"[A-Za-z]", r[0])) for r in rows)
    return numeric_rows >= 2


def structured_rows(page, table, method):
    rows = normalize_rows(table.extract())
    if method != "text" or not rows:
        return rows
    # Text detection often invents columns inside a long line-item label. Use the
    # dated amount columns as anchors and recover the whole label by geometry.
    dated = [j for j in range(1, len(rows[0])) if any(re.search(r"\b(?:19|20)\d{2}\b", r[j]) for r in rows[:5])]
    notes = next((j for r in rows[:5] for j, c in enumerate(r) if re.fullmatch(r"notes?", c, re.I)), None)
    if len(dated) < 2:
        return rows
    boundary = notes if notes is not None else min(dated)
    out = []
    original = table.extract()
    words = page.get_text("words")
    for index, r in enumerate(original):
        if re.search(r"as per our report of even date", " ".join(str(c or "") for c in r), re.I):
            break
        cells = table.rows[index].cells
        edge = next((cells[j][0] for j in range(boundary, len(cells)) if cells[j]), None)
        if edge is None:
            continue
        rowbox = table.rows[index].bbox
        label_words = [w for w in words if table.bbox[0] <= (w[0] + w[2]) / 2 < edge
                       and rowbox[1] <= (w[1] + w[3]) / 2 < rowbox[3]]
        label_words.sort(key=lambda w: (round(w[1], 1), w[0]))
        label = " ".join(w[4] for w in label_words)
        def whole_cell(j):
            box = cells[j] if j < len(cells) else None
            if not box:
                return ""
            # The detector may place its edge inside the final glyph (often a
            # negative amount's closing bracket). Keep whole source words whose
            # centres lie in this cell rather than clipping their characters.
            selected = [w for w in words if box[0] <= (w[0] + w[2]) / 2 < box[2]
                        and rowbox[1] <= (w[1] + w[3]) / 2 < rowbox[3]]
            selected.sort(key=lambda w: (round(w[1], 1), w[0]))
            return " ".join(w[4] for w in selected)
        values = [whole_cell(j) for j in dated]
        out.append([label] + ([whole_cell(notes)] if notes is not None else []) + values)
    return normalize_rows(out)


def table_quality(rows):
    if not credible_table(rows):
        return -1
    # A merged numeric column is not a usable cell. Prefer complete headers and
    # aligned values over the first detector that happens to return a rectangle.
    merged = sum(len(c) > 160 or len(re.findall(r"\d[\d,.]*", c)) > 4 for r in rows for c in r[1:])
    dated = sum(any(re.search(r"\b(?:19|20)\d{2}\b", r[j]) for r in rows[:5]) for j in range(1, len(rows[0])))
    numeric = sum(typed_cell(c)["type"] == "number" for r in rows for c in r[1:])
    return numeric + dated * 40 - merged * 50


def markdown(rows):
    clean = [[c.replace("|", "\\|") for c in r] for r in rows]
    if not clean:
        return ""
    return "\n".join(["| " + " | ".join(clean[0]) + " |", "| " + " | ".join(["---"] * len(clean[0])) + " |"]
                     + ["| " + " | ".join(r) + " |" for r in clean[1:]])


def extract_page(page):
    raw = page.get_text("text", sort=True).strip()
    tables, warnings = [], []
    if len(raw) < 40:
        return {"text": raw, "raw_text": raw, "blocks": [], "tables": [], "content_type": "needs_ocr",
                "warnings": ["Too little selectable text; OCR or manual transcription required."], "extraction_version": VERSION}
    try:
        rect = page.rect
        clips = [(0, 0, rect.width, rect.height)]
        if rect.width / rect.height > 1.3:
            # Annual-report spreads contain two printed pages on one PDF page.
            clips = [(0, 0, rect.width / 2, rect.height), (rect.width / 2, 0, rect.width, rect.height)]
        for clip in clips:
            candidates = []
            for strategy in ("lines_strict", "text"):
                found = page.find_tables(strategy=strategy, clip=clip)
                for t in found.tables:
                    rows = structured_rows(page, t, strategy)
                    score = table_quality(rows)
                    if score < 0:
                        continue
                    bbox = list(t.bbox)
                    if strategy == "text":
                        for index, row in enumerate(t.extract()):
                            if re.search(r"as per our report of even date", " ".join(str(c or "") for c in row), re.I):
                                bbox[3] = t.rows[index].bbox[1]
                                break
                    candidates.append({"bbox": bbox, "rows": rows,
                        "cells": [[typed_cell(c) for c in r] for r in rows], "score": score,
                        "method": "pymupdf-" + strategy,
                        "warnings": ["Geometric extraction: confirm headers, units and columns against the original PDF."]})
            # Pick the strongest overlapping rectangle. Independent tables survive.
            chosen = []
            for t in sorted(candidates, key=lambda x: x["score"], reverse=True):
                a = t["bbox"]
                def overlap(b):
                    area = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
                    return area / max(1, min((a[2]-a[0])*(a[3]-a[1]), (b[2]-b[0])*(b[3]-b[1])))
                if not any(overlap(c["bbox"]) > .5 for c in chosen):
                    chosen.append(t)
            tables.extend(sorted(chosen, key=lambda t: t["bbox"][1]))
    except Exception as e:
        warnings.append(f"Table detection failed ({type(e).__name__}); retained original text for review.")
    boxes = [t["bbox"] for t in tables]
    blocks = []
    # Work at line level: a text block can straddle a table and its surrounding note.
    for block in page.get_text("dict", sort=True)["blocks"]:
        for line in block.get("lines", []):
            box = line["bbox"]
            cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            if any(b[0] <= cx <= b[2] and b[1] <= cy <= b[3] for b in boxes):
                continue
            text = " ".join(s["text"] for s in line["spans"]).strip()
            if text:
                blocks.append({"type": "text", "bbox": list(box), "text": text})
    parts = blocks + [{"type": "table", "bbox": t["bbox"], "text": markdown(t["rows"])} for t in tables]
    wide = page.rect.width / page.rect.height > 1.3
    parts.sort(key=lambda b: (int(wide and (b["bbox"][0] + b["bbox"][2]) / 2 > page.rect.width / 2),
                              round(b["bbox"][1], 1), b["bbox"][0]))
    if not tables and len(re.findall(r"\d[\d,.]*", raw)) > 20:
        warnings.append("Numeric page with no reliable table structure: check the original before using its figures.")
    return {"text": "\n\n".join(b["text"] for b in parts), "raw_text": raw, "blocks": blocks, "tables": tables,
            "content_type": "mixed" if tables and blocks else "table" if tables else "text",
            "warnings": warnings, "extraction_version": VERSION}
