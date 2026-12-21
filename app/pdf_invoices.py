"""Read Billtrust invoice PDFs (Plumbers' Supply, Portland Group, Ferguson) into orders.

The invoices are made by a computer, so the text is exact: no OCR or AI. Each value is
found by its printed label ("Invoice #", "PO #", ...), and the item table is split into
columns by its header. The same vendor uses more than one layout (older invoices say
"INVOICE NUMBER" and have separate ITEM NO. / DESCRIPTION columns; newer ones say
"Invoice #" with one "Product and Description" column), so labels and column names are
matched loosely. An invoice is only accepted when its items add up to the subtotal and
the subtotal plus tax and charges equals the total, so a misread number is refused, never saved.
"""
import io
import re
from datetime import date, datetime

import pdfplumber

from app.store import person_from_job_name

# Each vendor's own name, as printed on its invoices: catches a PDF uploaded under the wrong vendor.
VENDOR_MARKS = {
    "Plumbers' Supply": ("plumberssupplyco", "plumbers' supply", "plumbers’ supply", "plumbers supply"),
    "Portland Group": ("portland group", "theportlandgroup"),
    "Ferguson": ("ferguson",),
}

# The same field under each label it's printed with (compared in capitals).
LABELS = {
    "invoice": ("INVOICE NUMBER", "INVOICE #", "INVOICE NO.", "INVOICE NO"),
    "invoice_date": ("INVOICE DATE",),
    "due_date": ("DUE DATE",),
    # The job. Ferguson prints it under JOB NAME (its CUSTOMER ORDER NUMBER is usually blank).
    "po": ("PURCHASE ORDER NUMBER", "PO #", "PO NUMBER", "P.O. #", "P.O. NUMBER", "JOB NAME", "CUSTOMER ORDER NUMBER"),
    "ordered_by": ("ORDERED BY",),
}
SUBTOTAL_LABELS = ("subtotal", "sub-total", "sub total", "invoice sub-total", "invoice subtotal")
TOTAL_LABELS = ("amount due", "invoice total", "total due", "total")

MONEY = re.compile(r"^\(?-?\$?[\d,]*\d\.\d\d-?\)?$")  # 1,234.56  -5.00  5.00-  ($5.00)
LINE_GAP = 3  # Words this close vertically are on the same line (points).


class PdfInvoiceError(ValueError):
    """This PDF can't be read as an invoice; the message is safe to show."""


def _cents(text: str) -> int:
    negative = text.startswith("-") or text.endswith("-") or text.startswith("(")
    cents = round(float(re.sub(r"[^\d.]", "", text)) * 100)
    return -cents if negative else cents


def _date(text: str) -> date | None:
    for fmt in ("%m/%d/%y", "%m/%d/%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            pass
    return None


def _text(word: dict) -> str:
    return word["text"].strip()


def _lines(words: list[dict]) -> list[list[dict]]:
    """Words grouped into lines, top to bottom, each line left to right."""
    lines: list[list[dict]] = []
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if lines and abs(lines[-1][0]["top"] - word["top"]) <= LINE_GAP:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def _value_below(words: list[dict], field: str) -> str:
    """The value printed under a field's label, e.g. "Invoice #" -> 6478827-00. Labels are
    tried in the order listed, and one with nothing under it is skipped."""
    for head in (w for label in LABELS[field] for w in words if _text(w).upper() == label):
        below = [
            w for w in words
            if 2 < w["top"] - head["top"] < 20 and _text(w)
            and w["x0"] < head["x1"] and w["x1"] > head["x0"]
        ]
        if below:
            middle = head["x0"] + head["x1"]
            return _text(min(below, key=lambda w: (round(w["top"]), abs(w["x0"] + w["x1"] - middle))))
    return ""


def _column_name(header_text: str) -> str | None:
    """What an item table header means: "SHIP QTY" / "Shipped" -> qty, and so on."""
    t = header_text.lower().strip()
    if t == "description":
        return "description"
    if "description" in t:
        return "product_desc"  # "Product and Description": the code, with the description under it.
    if "amount" in t:
        return "amount"
    if "price" in t:
        return "unit_price"
    if "ship" in t:
        return "qty"
    if "backorder" in t or "b.o." in t:
        return "backorder"
    if t.startswith("order"):
        return "order_qty"
    if t in ("u/m", "um", "uom", "qty um", "qty u/m"):
        return "uom"
    if t.startswith("item") or t in ("product", "product #", "part #"):
        return "product"
    if t == "line":
        return "line"
    return None


def _columns(page, header: list[dict]) -> list[tuple[float, float, str]]:
    """(left, right, name) for each column. A header cell's drawn border gives exact edges
    when it frames only that one header; otherwise columns meet halfway between headers."""
    named = [(w, _column_name(_text(w))) for w in header]
    named = [(w, n) for w, n in named if n]
    columns = []
    for word, name in named:
        middle = (word["x0"] + word["x1"]) / 2
        cells = [
            r for r in page.rects
            if r["top"] - 1 <= word["top"] <= r["bottom"] and r["x0"] <= middle <= r["x1"]
            and r["x1"] - r["x0"] > 5
            and sum(r["x0"] <= (w["x0"] + w["x1"]) / 2 <= r["x1"] for w, _ in named) == 1
        ]
        cell = min(cells, key=lambda r: r["x1"] - r["x0"], default=None)
        columns.append([cell["x0"], cell["x1"], name] if cell else [word["x0"], word["x1"], name])
    columns.sort()
    for left, right in zip(columns, columns[1:]):  # Close any gaps between neighbouring columns.
        if left[1] < right[0]:
            left[1] = right[0] = (left[1] + right[0]) / 2
    columns[0][0], columns[-1][1] = 0, page.width
    return [tuple(c) for c in columns]


def _item_header(words: list[dict]) -> list[dict] | None:
    """The item table's header line (it has a description column and an amount column)."""
    for line in _lines(words):
        names = {_column_name(_text(w)) for w in line}
        if "amount" in names and names & {"description", "product_desc"}:
            return line
    return None


def _items(page, words: list[dict], stop_top: float) -> list[dict] | None:
    """Item rows on one page; None if the page has no item table."""
    header = _item_header(words)
    if header is None:
        return None
    columns = _columns(page, header)
    header_top = header[0]["top"]
    items: list[dict] = []
    for line in _lines([w for w in words if header_top + LINE_GAP < w["top"] < stop_top and _text(w)]):
        cells: dict[str, str] = {}
        for word in line:
            middle = (word["x0"] + word["x1"]) / 2
            name = next((n for left, right, n in columns if left <= middle < right), None)
            if name:
                cells[name] = f"{cells.get(name, '')} {_text(word)}".strip()
        amount = cells.get("amount", "")
        if MONEY.match(amount):
            product, description = cells.get("product", ""), cells.get("description", "")
            if "product_desc" in cells:  # First line holds the code (and maybe the start of the description).
                code, _, rest = cells["product_desc"].partition(" ")
                product, description = product or code, (description + " " + rest).strip()
            items.append({
                "product": product,
                "description": description,
                "qty": cells.get("qty") or cells.get("order_qty", ""),
                "unit_price": cells.get("unit_price", ""),
                "uom": cells.get("uom", ""),
                "ext_cents": _cents(amount),
            })
        elif items and not amount:
            more = cells.get("description") or cells.get("product_desc")
            if more:  # A description on the lines under its item.
                items[-1]["description"] = f"{items[-1]['description']} {more}".strip()
    return items


def _totals(words: list[dict]) -> tuple[float, dict[str, int]] | None:
    """The totals block: where it starts, and {label: cents}, e.g. {"Subtotal": 7875,
    "Taxes": 492, "Total": 8367}. None if this page has no totals."""
    start = next((w for w in words if _text(w).lower() in SUBTOTAL_LABELS), None)
    if start is None:
        return None
    totals: dict[str, int] = {}
    block = [w for w in words if w["top"] >= start["top"] - 1 and w["x0"] >= start["x0"] - 60 and _text(w)]
    for line in _lines(block):
        if len(line) >= 2 and MONEY.match(_text(line[-1])):
            label = " ".join(_text(w) for w in line[:-1]).rstrip(":")
            totals.setdefault(label, _cents(_text(line[-1])))
    return start["top"], totals


def _due_from_terms(words: list[dict], invoice_date: date | None) -> date | None:
    """For invoices that print terms but no due date: "NET 10TH PROX" is the 10th of the next month."""
    match = re.search(r"NET\s*(\d{1,2})(?:ST|ND|RD|TH)\s+PROX", " ".join(_text(w) for w in words).upper())
    if not match or invoice_date is None:
        return None
    year, month = (invoice_date.year + 1, 1) if invoice_date.month == 12 else (invoice_date.year, invoice_date.month + 1)
    try:
        return date(year, month, int(match.group(1)))
    except ValueError:
        return None


def _invoice(pages: list) -> dict:
    first = pages[0]["words"]
    number = pages[0]["number"]
    order = {
        "order_id": number,
        "job_name": _value_below(first, "po"),
        "picked_up_by": person_from_job_name(_value_below(first, "ordered_by")),
        "purchased_on": _date(_value_below(first, "invoice_date")),
        "items": [],
    }
    order["due_on"] = _date(_value_below(first, "due_date")) or _due_from_terms(first, order["purchased_on"])
    totals = None
    for page in pages:
        found = _totals(page["words"])
        read = _items(page["page"], page["words"], found[0] if found else page["page"].height)
        if read:
            order["items"] += read
        if found:
            totals = found[1]
    subtotal_label = next((k for k in totals or {} if k.lower() in SUBTOTAL_LABELS), None)
    if subtotal_label is None:
        raise PdfInvoiceError(f"Invoice {number}: couldn't find the Subtotal and Total.")
    if not order["items"]:
        raise PdfInvoiceError(f"Invoice {number}: couldn't find any items.")

    subtotal = totals.pop(subtotal_label)
    due_label = next((k for want in TOTAL_LABELS for k in totals if k.lower() == want), None)
    if due_label is None:
        raise PdfInvoiceError(f"Invoice {number}: couldn't find the Total.")
    total = totals.pop(due_label)
    items_sum = sum(i["ext_cents"] for i in order["items"])
    if items_sum != subtotal:
        raise PdfInvoiceError(
            f"Invoice {number}: the items add up to ${items_sum / 100:,.2f} but the subtotal is "
            f"${subtotal / 100:,.2f}, so something was misread. Nothing was saved from this invoice.")
    # Tax is kept on its own; any other charge (freight, fees...) becomes a line, so lines + tax = total.
    order["tax_cents"] = sum(v for k, v in totals.items() if "tax" in k.lower())
    for label, cents in totals.items():
        if "tax" not in label.lower() and cents:
            order["items"].append({"product": "", "description": label, "qty": "", "unit_price": "",
                                   "uom": "", "ext_cents": cents})
    order["total_cents"] = sum(i["ext_cents"] for i in order["items"]) + order["tax_cents"]
    if order["total_cents"] != total:
        raise PdfInvoiceError(
            f"Invoice {number}: subtotal, tax and charges come to ${order['total_cents'] / 100:,.2f} but the "
            f"total is ${total / 100:,.2f}. Nothing was saved from this invoice.")
    return order


def parse_pdf(raw: bytes, vendor: str) -> tuple[list[dict], list[str], int]:
    """(orders, problems, skipped pages). One order per invoice in the PDF: a Billtrust download
    can hold many invoices, an invoice can run over several pages, and statement or blank
    pages in between are skipped. An invoice that can't be read is listed in problems; the
    others are still returned."""
    if not raw.startswith(b"%PDF"):
        raise PdfInvoiceError("This isn't a PDF file.")
    try:
        pdf = pdfplumber.open(io.BytesIO(raw))
    except Exception:
        raise PdfInvoiceError("This PDF couldn't be opened. It may be damaged or password-protected.") from None
    with pdf:
        pages = []
        for page in pdf.pages:
            words = page.extract_words(keep_blank_chars=True, x_tolerance=2)
            pages.append({"page": page, "words": words, "number": _value_below(words, "invoice"),
                          "items": _item_header(words) is not None,
                          "totals": any(_text(w).lower() == "subtotal" for w in words)})
        text = " ".join(_text(w) for p in pages for w in p["words"]).lower()
        if not text.strip():
            raise PdfInvoiceError("This PDF has no text in it (it may be a scan), so it can't be read.")
        others = [v for v, marks in VENDOR_MARKS.items() if v != vendor and any(m in text for m in marks)]
        if others and not any(m in text for m in VENDOR_MARKS.get(vendor, ())):
            raise PdfInvoiceError(f"This looks like a {others[0]} invoice, not {vendor}. Use the {others[0]} upload button.")

        # An invoice starts on a page with its number and an item table. A page with items or
        # totals but no number carries on the invoice before it. Anything else (statement
        # summaries, blank pages) isn't an invoice, and ends the one before it.
        invoices: dict[str, list] = {}
        current, skipped = None, 0
        for page in pages:
            if page["number"] and page["items"]:
                current = page["number"]
            elif not (current and not page["number"] and (page["items"] or page["totals"])):
                current = None
                skipped += 1
                continue
            invoices.setdefault(current, []).append(page)
        if not invoices:
            raise PdfInvoiceError("Couldn't find an invoice in this PDF (no \"Invoice #\" with items). Is it a statement?")
        orders, problems = [], []
        for number, group in invoices.items():
            try:
                orders.append(_invoice(group))
            except PdfInvoiceError as error:
                problems.append(str(error))
        return orders, problems, skipped
