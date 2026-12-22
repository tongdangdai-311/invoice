"""Parse F.W. Webb invoice exports and store them in MySQL."""
import csv
import io
import os
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import unquote, urlparse

import pymysql
from dotenv import load_dotenv
from pymysql.constants import CLIENT
from pymysql.cursors import DictCursor

# Kept outside OneDrive: this folder holds downloaded invoices and the browser
# profile with portal login cookies.
DATA_DIR = Path(
    os.environ.get("INVOICE_DATA_DIR")
    or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "InvoiceManagement"
)
# Real environment variables (set on the server) win, then app/.env, then the AppData copy.
load_dotenv(Path(__file__).parent / ".env")
load_dotenv(DATA_DIR / ".env")

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS orders (
        order_id    VARCHAR(64) PRIMARY KEY,
        invoice_id  VARCHAR(64),
        job_name    VARCHAR(255) NOT NULL DEFAULT '',
        memo        TEXT NOT NULL,
        total_cents BIGINT NOT NULL,
        imported_at DATETIME NOT NULL,
        purchased_on DATE NULL,
        due_on DATE NULL,
        paid_on DATE NULL,
        paid_card CHAR(4) NULL,
        paid_by VARCHAR(100) NULL,
        picked_up_by VARCHAR(100) NULL,
        draft TINYINT(1) NOT NULL DEFAULT 0,
        batch_id BIGINT NULL,
        vendor VARCHAR(64) NOT NULL DEFAULT 'F.W. Webb',
        tax_cents BIGINT NOT NULL DEFAULT 0,
        INDEX idx_invoice_id (invoice_id)
    ) CHARACTER SET utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS users (
        id            BIGINT AUTO_INCREMENT PRIMARY KEY,
        username      VARCHAR(64) NOT NULL UNIQUE,
        display_name  VARCHAR(100) NOT NULL,
        role          VARCHAR(16) NOT NULL,
        password_hash VARCHAR(255) NOT NULL,
        created_at    DATETIME NOT NULL,
        active        TINYINT(1) NOT NULL DEFAULT 1,
        access_invoices VARCHAR(8) NOT NULL DEFAULT 'write',
        access_tasks    VARCHAR(8) NOT NULL DEFAULT 'write',
        access_tracking VARCHAR(8) NOT NULL DEFAULT 'write'
    ) CHARACTER SET utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        id          BIGINT AUTO_INCREMENT PRIMARY KEY,
        title       VARCHAR(200) NOT NULL,
        notes       TEXT NOT NULL,
        created_by  BIGINT NOT NULL,
        created_at  DATETIME NOT NULL,
        owner_id    BIGINT NULL,
        assigned_by BIGINT NULL,
        done_at     DATETIME NULL,
        INDEX idx_owner (owner_id),
        FOREIGN KEY (created_by) REFERENCES users(id),
        FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE SET NULL,
        FOREIGN KEY (assigned_by) REFERENCES users(id) ON DELETE SET NULL
    ) CHARACTER SET utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS import_batches (
        id            BIGINT AUTO_INCREMENT PRIMARY KEY,
        created_at    DATETIME NOT NULL,
        added_by      VARCHAR(100) NOT NULL DEFAULT '',
        source        VARCHAR(16) NOT NULL,
        invoice_count INT NOT NULL,
        total_cents   BIGINT NOT NULL,
        undone_at     DATETIME NULL,
        undone_by     VARCHAR(100) NULL,
        vendor        VARCHAR(64) NOT NULL DEFAULT 'F.W. Webb'
    ) CHARACTER SET utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS items (
        id          BIGINT AUTO_INCREMENT PRIMARY KEY,
        order_id    VARCHAR(64) NOT NULL,
        product     VARCHAR(255) NOT NULL,
        description TEXT NOT NULL,
        qty         VARCHAR(32) NOT NULL,
        unit_price  VARCHAR(32) NOT NULL,
        uom         VARCHAR(32) NOT NULL,
        ext_cents   BIGINT NOT NULL,
        FOREIGN KEY (order_id) REFERENCES orders(order_id) ON DELETE CASCADE
    ) CHARACTER SET utf8mb4
    """,
)

_schema_ready = False

# Columns added after the first release; older databases get them on startup.
ADDED_COLUMNS = {
    "purchased_on": "DATE NULL",
    "due_on": "DATE NULL",
    "paid_on": "DATE NULL",
    "paid_card": "CHAR(4) NULL",
    "paid_by": "VARCHAR(100) NULL",
    "picked_up_by": "VARCHAR(100) NULL",
    # 1 = scraped but not reviewed yet: shown only in the draft list until you Add it.
    "draft": "TINYINT(1) NOT NULL DEFAULT 0",
    # The import log entry (import_batches.id) that added this order; Undo removes by it.
    "batch_id": "BIGINT NULL",
    # Who sent the invoice. Everything before this was from F.W. Webb.
    "vendor": "VARCHAR(64) NOT NULL DEFAULT 'F.W. Webb'",
    # Tax printed on the invoice (PDF imports). total_cents already includes it.
    "tax_cents": "BIGINT NOT NULL DEFAULT 0",
}
ADDED_BATCH_COLUMNS = {"vendor": "VARCHAR(64) NOT NULL DEFAULT 'F.W. Webb'"}
# Accounts made before access control keep what they could do: edit everything.
ADDED_USER_COLUMNS = {
    "active": "TINYINT(1) NOT NULL DEFAULT 1",
    "access_invoices": "VARCHAR(8) NOT NULL DEFAULT 'write'",
    "access_tasks": "VARCHAR(8) NOT NULL DEFAULT 'write'",
    "access_tracking": "VARCHAR(8) NOT NULL DEFAULT 'write'",
}

# The suppliers, in the order the invoice page shows them. F.W. Webb comes from its own portal
# (scrape or CSV); the others use Billtrust and are uploaded as PDFs (app/pdf_invoices.py).
VENDORS = ("F.W. Webb", "Plumbers' Supply", "Portland Group", "Ferguson")
DEFAULT_VENDOR = VENDORS[0]
# Invoices typed in by hand (often ones that came by email) can be from any other vendor too.
VENDOR_MAX = 64


def vendor_names() -> list[str]:
    """The four main vendors, then every other vendor that has an invoice, A to Z."""
    with _cursor() as cursor:
        cursor.execute("SELECT DISTINCT vendor FROM orders")
        others = {row["vendor"] for row in cursor.fetchall()} - set(VENDORS)
    return [*VENDORS, *sorted(others, key=str.lower)]


def canonical_vendor(name: str) -> str:
    """A typed vendor name, matched to one already used regardless of capitals and spacing
    ("ferguson" -> "Ferguson"), so the same vendor isn't split in two. '' if blank."""
    name = " ".join((name or "").split())[:VENDOR_MAX]
    if not name:
        return ""
    return next((known for known in vendor_names() if known.lower() == name.lower()), name)


def due_date_for(purchased_on: date | None) -> date | None:
    """Invoices are due on the last day of the month after the purchase:
    bought Nov 11 -> due Dec 31; bought Jan 31 -> due Feb 28 (or 29)."""
    if purchased_on is None:
        return None
    first_of_next = (purchased_on.replace(day=1) + timedelta(days=32)).replace(day=1)
    return (first_of_next + timedelta(days=32)).replace(day=1) - timedelta(days=1)


# The trades Claude picks from. A memo ends with ": <job type>", e.g. "PVC drain piping: Plumbing".
JOB_TYPES = ("Plumbing", "HVAC")

# The regular jobs, for the Job slicer. A job name belongs to the first group with any of
# its keywords in it (any capitals); everything else is "Other". Edit freely as names settle.
JOB_GROUPS = (
    ("Harvard Standish", ("STANDISH", "114 HARVARD")),   # 114 Harvard St is part of it.
    ("Honan Apt", ("HONAN", "HONAM")),                    # "HONAM" is a typo seen on invoices.
    ("40-42 Ashford", ("ASHFORD",)),
    ("273 Highland", ("HIGHLAND",)),
)
OTHER_JOB = "Other"


def job_group_of(job_name: str) -> str:
    """'HARVARD STANDISH - PLUMBING MATERIALS' -> 'Harvard Standish'; unknown -> 'Other'."""
    name = (job_name or "").upper()
    return next((group for group, keywords in JOB_GROUPS if any(k in name for k in keywords)), OTHER_JOB)


def job_type_of(memo: str) -> str:
    """Everything after the last ':' in the memo, trimmed; '' when there is no ':'.
    'PVC drain piping: Plumbing' -> 'Plumbing'. Known types get their usual spelling
    ('hvac' -> 'HVAC'); anything else typed after the ':' is kept as written."""
    _, colon, after = (memo or "").rpartition(":")
    job_type = after.strip() if colon else ""
    return next((t for t in JOB_TYPES if t.lower() == job_type.lower()), job_type)


def person_from_job_name(job_name: str, po: str = "") -> str:
    """Who placed or picked up the order, when the portal's free-text "Job Name" box clearly holds a
    name: one short word of letters ("VU") that isn't part of the PO/job text.
    Anything unsure - blank, ".", site names like "HONAN APT ...", "273 HIGHLAND
    STREET" - gives '' so the field stays empty for a person to fill in."""
    word = (job_name or "").strip()
    if not re.fullmatch(r"[A-Za-z]{2,12}", word):
        return ""
    if re.search(rf"\b{re.escape(word)}\b", po or "", re.IGNORECASE):
        return ""  # e.g. Job Name "HONAN" on a "HONAN BUILDING B" order is the job, not a person.
    return word.upper() if len(word) <= 3 else word.title()


class DatabaseNotConfigured(RuntimeError):
    """DATABASE_URL is missing."""


@contextmanager
def _cursor():
    """Yield a cursor in one transaction: commit on success, roll back on error."""
    global _schema_ready
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise DatabaseNotConfigured("DATABASE_URL is not set")
    parsed = urlparse(url)
    conn = pymysql.connect(
        host=parsed.hostname,
        port=parsed.port or 3306,
        user=unquote(parsed.username or ""),
        password=unquote(parsed.password or ""),
        database=parsed.path.lstrip("/"),
        charset="utf8mb4",
        cursorclass=DictCursor,
        # Encrypted, matching the URI's ssl-mode=REQUIRED (certificate not verified).
        ssl={"check_hostname": False},
        connect_timeout=15,
        # Make rowcount mean "rows matched", so re-saving an unchanged memo isn't a miss.
        client_flag=CLIENT.FOUND_ROWS,
    )
    try:
        with conn.cursor() as cursor:
            if not _schema_ready:
                for statement in SCHEMA:
                    cursor.execute(statement)
                # Databases created before these columns existed need them added.
                for table, columns in (("orders", ADDED_COLUMNS), ("users", ADDED_USER_COLUMNS), ("import_batches", ADDED_BATCH_COLUMNS)):
                    for column, definition in columns.items():
                        cursor.execute(f"SHOW COLUMNS FROM {table} LIKE %s", (column,))
                        if not cursor.fetchone():
                            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                _schema_ready = True
            yield cursor
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _decode(raw: bytes) -> str:
    if raw[:2] == b"PK":  # Excel .xlsx files are zip archives.
        raise ValueError("This is an Excel file. Save it as CSV and import that instead.")
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _to_cents(value: str) -> int:
    text = re.sub(r"[$,\s]", "", value)
    if not text:
        return 0
    negative = text.startswith("(") and text.endswith(")")
    try:
        amount = Decimal(text.strip("()"))
    except InvalidOperation:
        raise ValueError(f"Could not read price {value!r}") from None
    cents = int((amount * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return -cents if negative else cents


def parse_csv(raw: bytes) -> list[dict]:
    """Turn an exported file into one dict per order, with its line items."""
    text = _decode(raw)
    first_line = text.split("\n", 1)[0]
    delimiter = max("\t,;", key=first_line.count)  # Portal uses tabs; Excel may re-save differently.
    reader = csv.DictReader(io.StringIO(text), delimiter=delimiter)
    reader.fieldnames = [(name or "").strip().lower() for name in reader.fieldnames or []]

    missing = {"order #", "ext. price"} - set(reader.fieldnames)
    if missing:
        raise ValueError(f"Not an invoice export, missing columns: {sorted(missing)}")

    orders: dict[str, dict] = {}
    for row in reader:
        get = lambda col: (row.get(col) or "").strip()
        order_id = get("order #")
        if not order_id:
            continue
        order = orders.setdefault(
            order_id,
            {"order_id": order_id, "job_name": "", "picked_up_by": "", "total_cents": 0, "items": []},
        )
        # The portal puts the job in "PO"; "Jobname" is usually blank and can
        # hold a contact name instead, so it is only a fallback.
        order["job_name"] = order["job_name"] or get("po") or get("jobname")
        order["picked_up_by"] = order["picked_up_by"] or person_from_job_name(get("jobname"), get("po"))
        ext_cents = _to_cents(get("ext. price"))
        order["total_cents"] += ext_cents
        order["items"].append(
            {
                "product": get("product"),
                "description": get("product description"),
                "qty": get("qty"),
                "unit_price": get("prices"),
                "uom": get("per/uom"),
                "ext_cents": ext_cents,
            }
        )
    if not orders:
        raise ValueError("The file has no invoice lines")
    return list(orders.values())


def save_orders(
    orders: list[dict], invoice_id: str | None = None, purchased_on: date | None = None,
    picked_up_by: str = "", draft: bool = False, vendor: str = DEFAULT_VENDOR,
) -> list[str]:
    """Insert or refresh orders. A memo the user already wrote is never overwritten,
    and a known purchase date is kept when a CSV import has none. A missing due date
    is filled in from the purchase date (see due_date_for); one already set
    (including one typed in by hand) is kept. Picked up by works the same way: filled
    in when known, never overwriting a name already there. With draft=True new orders
    wait in the draft list; an order that's already there keeps its draft/added state.
    An order can also carry its own purchased_on, due_on (printed on PDF invoices) and tax_cents.
    Refuses an order number that already belongs to another vendor, rather than mixing them.
    Returns the ids of the orders that were new (not refreshed), for the import log."""
    if not vendor or len(vendor) > VENDOR_MAX:
        raise ValueError("Enter the vendor's name.")
    now = datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)
    new_ids = []
    with _cursor() as cursor:
        for order in orders:
            cursor.execute("SELECT vendor FROM orders WHERE order_id = %s", (order["order_id"],))
            existing = cursor.fetchone()
            if existing is None:
                new_ids.append(order["order_id"])
            elif existing["vendor"] != vendor:
                raise ValueError(
                    f"Order {order['order_id']} is already saved as a {existing['vendor']} invoice, "
                    f"so it wasn't added as {vendor}.")
            order_purchased = order.get("purchased_on") or purchased_on
            order_due = order.get("due_on") or due_date_for(order_purchased)
            cursor.execute(
                """
                INSERT INTO orders
                    (order_id, invoice_id, job_name, memo, total_cents, imported_at,
                     purchased_on, due_on, picked_up_by, draft, vendor, tax_cents)
                VALUES (%s, %s, %s, '', %s, %s, %s, %s, NULLIF(%s, ''), %s, %s, %s) AS new
                ON DUPLICATE KEY UPDATE
                    invoice_id = COALESCE(new.invoice_id, orders.invoice_id),
                    job_name = new.job_name,
                    total_cents = new.total_cents,
                    tax_cents = new.tax_cents,
                    purchased_on = COALESCE(new.purchased_on, orders.purchased_on),
                    due_on = COALESCE(orders.due_on, new.due_on),
                    picked_up_by = COALESCE(orders.picked_up_by, new.picked_up_by)
                """,  # imported_at is left alone: it records when the order was first added.
                (
                    order["order_id"], invoice_id, order["job_name"],
                    order["total_cents"], now, order_purchased, order_due,
                    picked_up_by or order.get("picked_up_by", ""), int(draft),
                    vendor, order.get("tax_cents", 0),
                ),
            )
            cursor.execute("DELETE FROM items WHERE order_id = %s", (order["order_id"],))
            cursor.executemany(
                """
                INSERT INTO items (order_id, product, description, qty, unit_price, uom, ext_cents)
                VALUES (%(order_id)s, %(product)s, %(description)s, %(qty)s,
                        %(unit_price)s, %(uom)s, %(ext_cents)s)
                """,
                [{**item, "order_id": order["order_id"]} for item in order["items"]],
            )
    return new_ids


def known_invoice_ids() -> set[str]:
    """Invoices already added or waiting in the draft list (so they aren't downloaded again).
    One removed from the draft list is gone, so the next scrape offers it again."""
    with _cursor() as cursor:
        cursor.execute("SELECT invoice_id FROM orders WHERE invoice_id IS NOT NULL")
        return {row["invoice_id"] for row in cursor.fetchall()}


def list_orders(paid: bool = False, draft: bool = False) -> list[dict]:
    """Unpaid orders, newest first; paid ones, most recently paid first; or drafts
    (scraped, waiting for review). Drafts never appear in the other two lists."""
    if draft:
        where, order_by = "draft = 1", "imported_at DESC, order_id DESC"
    elif paid:
        where, order_by = "draft = 0 AND paid_on IS NOT NULL", "paid_on DESC, order_id DESC"
    else:
        where, order_by = "draft = 0 AND paid_on IS NULL", "imported_at DESC, order_id DESC"
    with _cursor() as cursor:
        cursor.execute(f"SELECT * FROM orders WHERE {where} ORDER BY {order_by}")
        orders = {
            row["order_id"]: {**row, "job_type": job_type_of(row["memo"]),
                              "job_group": job_group_of(row["job_name"]), "items": []}
            for row in cursor.fetchall()
        }
        cursor.execute(
            f"SELECT items.* FROM items JOIN orders USING (order_id) WHERE {where} ORDER BY items.id"
        )
        for row in cursor.fetchall():
            orders[row["order_id"]]["items"].append(row)
    return list(orders.values())


def get_order(order_id: str) -> dict | None:
    with _cursor() as cursor:
        cursor.execute("SELECT * FROM orders WHERE order_id = %s", (order_id,))
        order = cursor.fetchone()
        if order is None:
            return None
        cursor.execute("SELECT * FROM items WHERE order_id = %s ORDER BY id", (order_id,))
        return {**order, "job_type": job_type_of(order["memo"]),
                "job_group": job_group_of(order["job_name"]), "items": cursor.fetchall()}


def set_due_date(order_id: str, due_on: date | None) -> bool:
    """Typed in by hand for now; imports and scrapes never change it."""
    with _cursor() as cursor:
        return cursor.execute("UPDATE orders SET due_on = %s WHERE order_id = %s", (due_on, order_id)) > 0


def mark_paid(order_id: str, paid_on: date, card: str, paid_by: str) -> bool:
    """Record a payment. Scrapes and imports never change these fields."""
    with _cursor() as cursor:
        return cursor.execute(
            "UPDATE orders SET paid_on = %s, paid_card = %s, paid_by = %s WHERE order_id = %s",
            (paid_on, card, paid_by, order_id),
        ) > 0


def mark_unpaid(order_id: str) -> bool:
    """Undo mark_paid, sending the order back to the invoice list."""
    with _cursor() as cursor:
        return cursor.execute(
            "UPDATE orders SET paid_on = NULL, paid_card = NULL, paid_by = NULL WHERE order_id = %s",
            (order_id,),
        ) > 0


def remove_draft(order_id: str) -> bool:
    """Delete one draft order (its items go too). Added orders can't be removed here."""
    with _cursor() as cursor:
        return cursor.execute("DELETE FROM orders WHERE order_id = %s AND draft = 1", (order_id,)) > 0


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


def _new_batch(cursor, added_by: str, source: str, order_ids: list[str], vendor: str = DEFAULT_VENDOR) -> int | None:
    """Write an import log entry for these orders and tag them with it."""
    if not order_ids:
        return None
    marks = ", ".join(["%s"] * len(order_ids))
    cursor.execute(f"SELECT COALESCE(SUM(total_cents), 0) AS total FROM orders WHERE order_id IN ({marks})", order_ids)
    total = cursor.fetchone()["total"]
    cursor.execute(
        "INSERT INTO import_batches (created_at, added_by, source, invoice_count, total_cents, vendor) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (_utc_now(), added_by, source, len(order_ids), total, vendor),
    )
    batch_id = cursor.lastrowid
    cursor.execute(f"UPDATE orders SET batch_id = %s WHERE order_id IN ({marks})", [batch_id, *order_ids])
    return batch_id


def add_drafts(added_by: str) -> int:
    """Move every draft into the invoice list, as one import log entry."""
    with _cursor() as cursor:
        cursor.execute("SELECT order_id FROM orders WHERE draft = 1")
        order_ids = [row["order_id"] for row in cursor.fetchall()]
        _new_batch(cursor, added_by, "scrape", order_ids)
        cursor.execute("UPDATE orders SET draft = 0 WHERE draft = 1")
        return len(order_ids)


def log_csv_import(order_ids: list[str], added_by: str) -> None:
    """A CSV import goes straight into the list; log the orders it added (not ones it refreshed)."""
    with _cursor() as cursor:
        _new_batch(cursor, added_by, "csv", order_ids)


def log_pdf_import(order_ids: list[str], added_by: str, vendor: str) -> None:
    """Uploaded PDFs go straight into the list too, logged under their vendor."""
    with _cursor() as cursor:
        _new_batch(cursor, added_by, "pdf", order_ids, vendor)


def add_typed_order(order: dict, vendor: str, memo: str, added_by: str) -> None:
    """Save an invoice someone typed in by hand, as its own import log entry ("Typed in").
    Refuses an order number that is already saved, so a typed invoice never overwrites one."""
    if get_order(order["order_id"]) is not None:
        raise ValueError(f"Order {order['order_id']} is already in the list.")
    new_ids = save_orders([order], vendor=vendor)
    with _cursor() as cursor:
        cursor.execute("UPDATE orders SET memo = %s WHERE order_id = %s", (memo, order["order_id"]))
        _new_batch(cursor, added_by, "typed", new_ids, vendor)


def list_batches() -> list[dict]:
    """Import log, newest first, with how many of each batch are still there / paid now."""
    with _cursor() as cursor:
        cursor.execute(
            """
            SELECT b.*, COUNT(o.order_id) AS still_there,
                   COALESCE(SUM(o.paid_on IS NOT NULL), 0) AS paid_now
            FROM import_batches b LEFT JOIN orders o ON o.batch_id = b.id
            GROUP BY b.id ORDER BY b.created_at DESC, b.id DESC
            """
        )
        # SUM() comes back as a Decimal, which would reach the page as the string "0".
        return [{**row, "still_there": int(row["still_there"]), "paid_now": int(row["paid_now"])}
                for row in cursor.fetchall()]


def batch_orders(batch_id: int) -> list[dict]:
    """The invoices one import added that are still here (Undo deletes them)."""
    with _cursor() as cursor:
        cursor.execute(
            "SELECT order_id, invoice_id, job_name, total_cents, purchased_on, due_on, paid_on "
            "FROM orders WHERE batch_id = %s ORDER BY purchased_on DESC, order_id DESC",
            (batch_id,),
        )
        return cursor.fetchall()


def undo_batch(batch_id: int, undone_by: str) -> int | None:
    """Remove every invoice an import added (paid ones too). None if already undone/unknown."""
    with _cursor() as cursor:
        cursor.execute("SELECT undone_at FROM import_batches WHERE id = %s", (batch_id,))
        row = cursor.fetchone()
        if row is None or row["undone_at"] is not None:
            return None
        removed = cursor.execute("DELETE FROM orders WHERE batch_id = %s", (batch_id,))
        cursor.execute(
            "UPDATE import_batches SET undone_at = %s, undone_by = %s WHERE id = %s",
            (_utc_now(), undone_by, batch_id),
        )
        return removed


def discard_drafts() -> int:
    """Throw away every draft."""
    with _cursor() as cursor:
        return cursor.execute("DELETE FROM orders WHERE draft = 1")


def set_picked_up_by(order_id: str, name: str) -> bool:
    """Typed in on the page; '' clears it."""
    with _cursor() as cursor:
        return cursor.execute(
            "UPDATE orders SET picked_up_by = NULLIF(%s, '') WHERE order_id = %s", (name, order_id)
        ) > 0


def fix_invoice_date(invoice_id: str, invoice_date: date) -> int:
    """Set an invoice's orders' purchase date to its Invoice Date (older scrapes saved the
    Order Date). The due date moves with it only if it was the automatic one; a due date
    typed in by hand is kept. Returns how many orders changed."""
    changed = 0
    with _cursor() as cursor:
        cursor.execute(
            "SELECT order_id, purchased_on, due_on FROM orders WHERE invoice_id = %s", (invoice_id,)
        )
        for row in cursor.fetchall():
            if row["purchased_on"] == invoice_date:
                continue
            automatic = row["due_on"] is None or row["due_on"] == due_date_for(row["purchased_on"])
            due_on = due_date_for(invoice_date) if automatic else row["due_on"]
            cursor.execute(
                "UPDATE orders SET purchased_on = %s, due_on = %s WHERE order_id = %s",
                (invoice_date, due_on, row["order_id"]),
            )
            changed += 1
    return changed


def fill_picked_up_by(invoice_id: str, name: str) -> int:
    """Add a name to an invoice's orders that have none yet (for invoices saved before)."""
    with _cursor() as cursor:
        return cursor.execute(
            "UPDATE orders SET picked_up_by = %s WHERE invoice_id = %s AND picked_up_by IS NULL",
            (name, invoice_id),
        )


def set_memo(order_id: str, memo: str) -> bool:
    with _cursor() as cursor:
        return cursor.execute("UPDATE orders SET memo = %s WHERE order_id = %s", (memo, order_id)) > 0
