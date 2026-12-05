# How it works

- [The pieces](#the-pieces)
- [What gets synced](#what-gets-synced)
- [How a sync runs](#how-a-sync-runs)
- [How a question is answered](#how-a-question-is-answered)
- [Read-only and security protections](#read-only-and-security-protections)
- [Project layout](#project-layout)
- [Settings file](#settings-file-env)
- [Tests](#tests)

## The pieces

```
QuickBooks Desktop ⇄ Web Connector ──SOAP──▶ this app (/qbwc) ──▶ SQLite (data/app.db)
                                                    │
                    web app (Ask, Sync status, ◀────┤
                    Data and exports, Settings)     │
                                                    │
                    AI (Gemini or Claude) ◀─────────┘  sees only the results of read-only lookups
```

- **The QuickBooks Web Connector** is Intuit's bridge for apps that talk to QuickBooks Desktop. During a sync it repeatedly asks this app "what do you want next?", runs that request inside QuickBooks, and posts the answer back. The app only ever hands it read (query) requests.
- **This app** is a Python web server (FastAPI) that listens on `localhost:8765` only. It answers the Web Connector at `/qbwc`, stores what QuickBooks returns in SQLite, and serves the web app.
- **The AI** never talks to QuickBooks or the database. It gets a fixed list of read-only lookups to choose from; Python runs them and returns the results.

## What gets synced

| What | Details |
|---|---|
| Company | Company and host information (name, file, edition, version, country). |
| Lists | Accounts, customers and jobs (with job status, type and dates), vendors, items (with quantity on hand, cost, prices and accounts), sales reps, sales tax codes, employees, classes, other names. |
| Transactions, with their lines | Invoices, sales receipts, credit memos, customer payments, bills, vendor credits, cheques, credit card charges and credits, bill payments (cheque and credit card), journal entries, deposits, item receipts, inventory adjustments, transfers, sales tax payments, statement charges, credit card refunds. Estimates, sales orders and purchase orders are synced too, and marked as not posted to the books. |
| General Ledger | QuickBooks' General Ledger report, one month per request, for every month of every year with activity. This is every posting line in the file, including paycheques, which have no transaction query for apps. |
| QuickBooks reports | Profit & Loss (all time, plus every month of every active year up to 20 years), Balance Sheet (latest date and each active year-end), Expenses by Vendor, Inventory Valuation, Customer and Vendor Balance Summary, Trial Balance, A/R and A/P Aging, P&L by Class and by Job, Inventory Stock Status, Sales Tax Liability, and Sales and Purchases by Item, Customer, Vendor and Rep (all time and the last 5 active years). |

Not synced: budgets, time tracking, attachments, and payroll item detail beyond what the General Ledger shows.

**Why QuickBooks' own reports:** revenue, profit and balance-sheet figures come from QuickBooks' reports rather than being rebuilt from transactions. QuickBooks itself calculates things like inventory cost of goods sold, tax treatment, net income and retained earnings. The app does period sums, comparisons and percentages in Python on top of those reports, and checks its own totals against QuickBooks' (`matches_quickbooks` in *Data used*).

**Finding every year with activity:** sample files often have data spread over odd dates; payroll in the Hockey School sample is decades away from the other transactions. Each sync therefore:
1. fetches the all-time P&L;
2. checks the last 10 years one by one;
3. if those years don't add up to the all-time report, searches 1980 to 2099 decade by decade until they do.

## How a sync runs

- **Paging.** Large lists and transaction types are fetched in pages, 100 records per page for lists and 50 for transactions (which carry their lines). The app keeps asking until the last page.
- **No duplicates.** Records are stored by their QuickBooks ID (`ListID` / `TxnID`), so syncing again updates them.
- **Incremental syncs.** After a list or transaction type syncs successfully, its newest modification time is saved. The next sync only asks for records changed since then. If a step fails half-way, its bookmark isn't moved, so nothing is skipped.
- **Deletions.** On incremental syncs the app asks QuickBooks which transactions were deleted and removes them. A full re-read (*Re-read everything on the next sync*) also removes deleted list records.
- **General Ledger refresh.** The first sync reads every month. Later syncs re-read only:
  - months containing new or changed transactions;
  - the two newest months;
  - everything, every 30 days or after *Re-read everything*.
- **When QuickBooks refuses something.** Each part beyond the core lists is optional.
  - If QuickBooks rejects one, it's skipped and listed under *Problems in the latest sync*, the run is marked *partial*, and everything else still syncs.
  - If QuickBooks says a request isn't supported at all (for example the sales tax payment query in the Canadian edition), the app remembers that and skips it quietly from then on. *Re-read everything* tries such requests once more.
- **qbXML version.** The app uses qbXML 13.0, which QuickBooks Desktop 2024 supports. `QBXML_VERSION` in `.env` can change it.

## How a question is answered

1. Your question, the conversation so far and a system prompt go to the AI provider. The prompt describes the data coverage and the rules below.
2. The AI chooses one or more of 27 read-only lookups. The main ones:
   - the P&L for any months, or for all time;
   - comparing periods;
   - the balance sheet;
   - expenses by vendor;
   - sales by customer or rep;
   - open invoices and bills;
   - possible duplicates;
   - searching transactions;
   - searching and totalling the General Ledger;
   - any stored QuickBooks report;
   - items, jobs, the tax summary, finding names;
   - making a chart or an export link.
3. Python validates the arguments, runs the lookup on SQLite with exact decimal arithmetic, and returns the result.
4. The AI may run more lookups (up to 10 rounds), then writes the answer.

Rules that keep answers honest:
- **Totals cover every record.** Lookups return totals and counts over every match, plus one page of rows. The AI is told to use those totals and never add up a page of rows itself.
- **No invented numbers.** The AI may only use figures that a lookup returned in the same question.
- **No invented charts.** Every value in a chart must appear in a lookup result; the app rejects anything else.
- **No guessing about missing data.** If something isn't synced, the AI says so instead of claiming it doesn't exist.
- **No mixing currencies.** Different currencies are never added together.

**Providers.** Google Gemini and Anthropic Claude are built in (`app/ai/gemini.py`, `app/ai/claude.py`). Both use the provider's tool-calling API. If the main model is busy or slow, the backup models are tried in order.

## Read-only and security protections

1. **Allowlist.** Every request to QuickBooks is checked just before it's sent (`assert_read_only()` in `app/qbwc/requests.py`). Only allowlisted request types ending in `QueryRq` pass; add, modify, delete and void requests are blocked.
2. **The AI can't write anything.** No code builds a write request, and the AI can't produce qbXML or SQL. It can only call fixed lookups whose arguments are validated (type, range, allowed values).
3. **Localhost only.** The server listens on `127.0.0.1` / `::1`. Requests with any other host name are refused (this blocks DNS-rebinding attacks).
4. **Same-origin.** Requests that change something must come from the app's own pages, so other websites open in your browser can't trigger actions.
5. **Keys stay on the PC.** API keys and the Web Connector password are only in `.env`. Pages show the last four characters of a key, and no page or API returns the full key.
6. **Untrusted text.** QuickBooks text (names, memos) is shown as plain text, never as HTML. The AI is told to treat it as data and never follow instructions found in it.

About `IsReadOnly` in the `.qwc` file: with `true`, the Web Connector couldn't store its FileID in the company file and failed with QBWC1039. It is therefore `false`, and read-only behaviour is enforced by points 1 and 2.

## Project layout

```
app/
  __main__.py        starts the server on localhost; single instance; opens the browser
  main.py            web routes: /qbwc, the web app, /api/..., /export/..., /download/qwc
  config.py          reads settings from .env
  setup_core.py      creates and updates .env safely, writes .qwc files
  db.py              SQLite schema and data access
  exports.py         CSV exports
  qbwc/              Web Connector: service.py (protocol), sync_tasks.py (what to fetch),
                     requests.py (request builders + read-only guard), parsers.py
  ai/                tools.py (the read-only lookups), chat.py (prompt and loop),
                     gemini.py and claude.py (providers), base.py
  web/app.html       the web app (one page)
packaging/           PyInstaller recipe and Inno Setup script for the Windows installer
scripts/             helpers used by the .bat files
tests/               automated tests with a simulated Web Connector and simulated AI services
```

## Settings file (`.env`)

The setup and Settings pages write this file; you shouldn't need to edit it. It's listed here for reference.

| Key | Meaning |
|---|---|
| `QBWC_USERNAME` / `QBWC_PASSWORD` | Web Connector login. |
| `QBWC_OWNER_ID` / `QBWC_FILE_ID` | IDs inside the `.qwc` file. Don't change them once the file is in the Web Connector. |
| `QBAI_PORT` | Local port, default 8765. After changing it, download the `.qwc` again and re-add it. |
| `QBXML_VERSION` | qbXML version, default 13.0. |
| `SAVE_RAW_XML` | Keep raw QuickBooks responses for troubleshooting. Set to `false` for client data. |
| `AI_PROVIDER` | `gemini` or `claude`. |
| `GEMINI_API_KEY` / `GEMINI_MODEL` / `GEMINI_FALLBACK_MODELS` | Gemini key, main model and backups. |
| `ANTHROPIC_API_KEY` / `CLAUDE_MODEL` / `CLAUDE_FALLBACK_MODELS` | Claude key, main model and backups. |
| `AI_MAX_TOOL_ROUNDS` | How many rounds of lookups the AI may run per question (default 10). |
| `QBWC_SYNC_EVERY_MINUTES` | Automatic sync interval written into new `.qwc` files (0 = off). |
| `QBWC_SYNC_WHEN_CLOSED` | `true` = tell the Web Connector which company file to open, so it can sync while QuickBooks is closed. |
| `CHAT_HISTORY` | `false` = don't save conversations. |
| `SETUP_DONE` | `true` once the setup is finished. |
| `QBAI_HOME` (environment variable) | Optional: keep settings, data and logs in another folder. |

## Tests

`run_tests.bat` runs 154 automated tests with pytest, covering:
- the Web Connector conversation, against a simulated QuickBooks;
- paging, incremental sync and deletions;
- skipped and unsupported requests;
- report parsing and the General Ledger;
- the read-only guard;
- the lookups' maths and validation;
- both AI providers' tool-calling loops, against simulated APIs;
- the settings and setup pages, the localhost and same-origin protections;
- chat history and the company picker.

The tests prove the logic. The real proof is a successful sync from your QuickBooks and answers that match QuickBooks' own reports.
