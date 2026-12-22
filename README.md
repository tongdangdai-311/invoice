# Invoice Management

Collects supplier invoices for the construction company in one place: who bought what, for which job, what is due when, and what has been paid. It also has a shared task board.

Live site: https://invoice-roan-kappa.vercel.app

## Features

### Supplier invoices (`/fw-webb`)
- **Four vendors on one page**, each with its own card:
  - **F.W. Webb**: **Scrape invoices** (signs in to the portal and downloads new invoices) or **Import CSV**.
  - **Plumbers' Supply, Portland Group, Ferguson** (all on Billtrust): **Upload PDF**, one file or many at once. Scraping these is not built yet.
- **Add an invoice by hand**, mainly for invoices that come by email: **+ Add invoice** at the top works for any vendor, typed by name. A vendor that isn't one of the four gets its own chip in the Vendor slicer. The **+** on each vendor card opens the same form with that vendor filled in. Type the invoice number, job, picked up by, dates, memo, item lines and tax. Each line's amount fills in from qty × unit price, and the total is the lines plus tax. A typed invoice can't reuse a number that's already saved, and it shows in the Import log as "Typed in", so it can be undone.
- **PDF reading** (`app/pdf_invoices.py`): finds the invoice number, job (PO / job name), who ordered, invoice date, due date, items, tax and total. It reads both Plumbers' Supply layouts and Ferguson's, and it handles a combined Billtrust download by skipping the statement and blank pages. An invoice is saved only if its items, tax and total add up. Otherwise it is listed with the reason.
- **Due dates**: taken from the invoice when printed, from terms like "NET 10TH PROX" (the 10th of the next month), or else the end of the month after the purchase.
- **Review before adding**: scraped F.W. Webb invoices wait in a draft list until someone clicks Add.
- **Slicers**: filter by Vendor, Month, Job and Job type. The bar chart shows spend per invoice month.
- **Per invoice**: memo (✦ suggests one with Claude), job type, picked up by, due date, and Mark paid (card's last 4 digits, who paid, date).
- **Paid invoices** (`/fw-webb/paid`) and an **Import log** (`/fw-webb/log`), where any import can be undone.

### Tasks
- **My to-do** (`/`) and a shared **Task board** (`/tasks`): anyone adds tasks and takes them. Leaders and admins assign them.

### Accounts and access (`/admin`)
- Roles: **admin**, **leader**, **member**.
- Each person gets **Hidden**, **View** or **Edit** on each page: Invoices, Tasks, and Work tracking (coming soon).
- Admins add people, change access, reset passwords and deactivate accounts on the Accounts page. See [RBAC.md](RBAC.md) for the rules.

## Run it on your computer

One-time setup (PowerShell, in this folder):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-local.txt
.\.venv\Scripts\python.exe -m playwright install chromium
```

Settings go in `%LOCALAPPDATA%\InvoiceManagement\.env` (or `app/.env`):

| Setting | What it's for |
|---|---|
| `DATABASE_URL` | The MySQL database, e.g. `mysql://user:password@host:port/dbname` |
| `SESSION_SECRET` | Signs the sign-in cookie (`APP_PASSWORD` also works) |
| `ANTHROPIC_API_KEY` | Optional: the ✦ memo suggestions |

Start the app, then open http://127.0.0.1:8000:

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app
```

Make the first admin account (it asks for a password):

```powershell
.\.venv\Scripts\python.exe manage_users.py add <username> "<Name>" admin
```

## Deploying (Vercel)

- Pushing to `main` deploys automatically.
- Vercel installs `requirements.txt` only. It leaves out Playwright because of the size limit, so **scraping works only on your own computer**. PDF uploads, CSV imports and everything else work on the live site.
- Keep the Vercel **Build Command** empty: installing a browser there makes the deploy fail.
- Vercel limits one upload to about 4.5 MB. Upload very large PDFs in smaller batches, or use the local app.

## Files

| Path | What it is |
|---|---|
| `app/main.py` | Web server: pages, API and the access checks |
| `app/store.py` | Database tables, CSV import and invoice storage |
| `app/pdf_invoices.py` | Reads Billtrust invoice PDFs |
| `app/scraper.py` | F.W. Webb scraper (Playwright, local only) |
| `app/accounts.py`, `app/tasks.py` | Accounts, sign-in and the task board |
| `app/memo_ai.py` | Memo suggestions with Claude |
| `frontend/` | The pages (plain HTML) |
| `manage_users.py` | Create accounts and admins from the command line |

Real invoices and saved portal pages go in `docs/` or `sample/`. Both are ignored by git, so they never end up on GitHub.
