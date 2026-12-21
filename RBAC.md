read access: access the page;
write: adjust/edit the content.
hidden: can not see the existence of the page.

# What is implemented

Each account has one role, and one access level for each page. Admins set both on the **Accounts** page (`/admin`).

## Access levels

| Level (stored as) | On the Accounts page | What the person can do |
|---|---|---|
| `hidden` | Hidden | The page is not in their menu. Opening its address shows the same "not available" page as an address that doesn't exist. |
| `read` | View | Opens the page and sees its data. No edit buttons or fields, and the server refuses changes. |
| `write` | Edit | Sees and changes everything on the page. |

## Pages

| Page | What it covers |
|---|---|
| Invoices | Invoice list, paid invoices, import log, scraping, CSV import, memos, due dates, payments |
| Tasks | My to-do, task board, personal boards |
| Work tracking | Not built yet. The access setting is saved now, and `/tracking` and `/api/tracking` are already protected. |

## Roles

| Role | What it adds |
|---|---|
| Admin | Edits every page and manages accounts. Page settings don't limit an admin. |
| Leader | Assigns, unassigns, completes and deletes anyone's tasks. Needs Edit on Tasks. |
| Member | Only what the page settings allow. |

## Set up the first admin

The first admin is made from the command line, because only an admin can open the Accounts page:

```powershell
# A new account (asks for a password, 8+ characters)
.\.venv\Scripts\python.exe manage_users.py add <username> "<Name>" admin

# Or make an existing account an admin
.\.venv\Scripts\python.exe manage_users.py role <username> admin
```

Then sign in and open **Accounts** in the menu.

## What an admin can do on the Accounts page

- Add an account. New accounts start as a Member with View on every page.
- Change a person's role and their access to each page. Changes save right away.
- Reset a password. This signs the person out everywhere.
- Deactivate or activate an account. A deactivated person can't sign in. Accounts are not deleted, so their past tasks keep their name.

## Rules

- Accounts made before this feature keep Edit on every page until an admin changes them.
- Admins can't remove their own admin role or deactivate themselves, and the last active admin can't be removed.
- Tasks can only be assigned to active people who have Edit on Tasks.
- Someone without Tasks lands on Invoices after signing in. Someone with no pages sees the "not available" page.
- A change to someone's access stops their edits immediately. On the live site, a page they could already see may stay visible for up to 1 minute.

## How it works in the code

- `app/main.py`: `PAGE_PATHS` lists which addresses belong to which page. `require_login` checks every request: looking needs `read`, anything else needs `write`. An address that isn't listed is for admins only.
- `app/accounts.py`: roles, levels, account changes and sign-in.
- `app/store.py`: adds the columns `active`, `access_invoices`, `access_tasks` and `access_tracking` to the `users` table. This happens by itself the first time the new code connects to the database.
- `frontend/admin.html`: the Accounts page. `frontend/static/sidebar.js` builds the menu from the person's access.
- Admin API: `GET` and `POST /api/admin/users`, `PATCH /api/admin/users/{id}`, `PUT /api/admin/users/{id}/password`.

## When you build work tracking

1. Put its page under `/tracking` and its API under `/api/tracking`. They are protected already.
2. In `sidebar.js`, replace the "Soon" label with a link.
3. In `main.py`, add `"tracking": "/tracking"` to `HOME_PAGES`, so people who only have that page land on it.
4. Hide its edit buttons when `user.access.tracking` is not `"write"`.
