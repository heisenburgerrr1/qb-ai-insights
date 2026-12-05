# QB AI Insights

A read-only AI insights and chat prototype for **QuickBooks Desktop Enterprise 2024 (Canada)**,
built around the **QuickBooks Web Connector (QBWC)**.

Ask questions about your QuickBooks company file in plain English in the browser ("what was our
profit last year?", "payroll by employee", "which invoices are overdue?"). The app copies the data
read-only through the Web Connector into a local database, Python does all the maths, and an AI
(Google Gemini or Anthropic Claude) only explains the results. It never changes anything in QuickBooks.

## Quick start (fresh clone)

You need, on one Windows PC: QuickBooks Desktop Enterprise 2024 with a company file, the QuickBooks
Web Connector, Python 3.10+ ([python.org](https://www.python.org/downloads/), tick *Add python.exe to
PATH*), and a Gemini or Claude API key.

```powershell
git clone https://github.com/<your-username>/qb-ai-insights.git
cd qb-ai-insights
.\setup.bat     # once: creates .venv, installs packages, creates the private .env settings file
.\run.bat       # starts the app and opens http://localhost:8765 in your browser
```

The browser opens a setup page with two steps:
1. **AI model:** choose Gemini or Claude, paste your API key, list and test models, pick one.
2. **Connect QuickBooks:** download the `.qwc` file, add it in the Web Connector, type the password
   shown on the page, click *Update Selected*.

Then ask questions under **Ask**. Keep `run.bat` open while syncing. Everything else (settings, CSV
exports, sync status, the Windows installer, troubleshooting) is described below.

**Never commit** `.env` (API keys and password), `data/` (the copied company data), `logs/` or
`*.qwc` files. `.gitignore` already excludes them.

## Run the tests

```powershell
.\run_tests.bat    # 153 automated tests against a simulated QuickBooks and simulated AI services
```

| Milestone | Status |
|---|---|
| 1. Web Connector connectivity (host + company info) | Done, tested on the Enterprise Hockey School sample |
| 2. Chart of accounts, customers, vendors with incremental sync | Done, tested (64 / 38 / 31 records) |
| AI chat (Gemini) over the synced data | Done, tested with gemini-3.5-flash-lite |
| 3. Transactions with lines + monthly Profit & Loss, Balance Sheet, Expenses by Vendor | Done |
| 4. Items + library of QuickBooks reports (inventory, sales, purchases, balances, trial balance) | Done |
| v0.5 Jobs, sales reps, tax codes, CSV exports, charts | Done |
| **v0.6 Ease of use:** setup wizard and settings page in the browser (paste API key, pick and test models), sync schedule, company picker, Windows installer with auto-start | This version |

## Start here (v0.9)

**New in v0.9**
* **Claude as an AI option.** Settings → AI provider → *Anthropic Claude*, paste a Claude API key
  (from the Claude Console, billed per use, separate from a Claude.ai subscription), *Check key and
  list models*, test, pick a main model and backups, *Save and use Anthropic Claude*. Gemini's key and
  models stay saved, so you can switch back at any time.
* **Complete data for large real company files.**
  * Every transaction type QuickBooks lets apps read: the original 10 plus deposits, credit card
    credits, item receipts, inventory adjustments, transfers, credit card bill payments, sales tax
    payments, statement charges, credit card refunds, and estimates / sales orders / purchase orders
    (the last three are not posted to the books and are marked so).
  * Employees, classes and other names.
  * **The whole General Ledger**, read one month per request for every month of every year with
    activity, so every posting line in the file is stored, including paycheques (which have no
    transaction query for apps) and anything else. Later syncs re-read only months with new or
    changed transactions plus the newest two months, and everything again every 30 days or after
    *Re-read everything*.
  * More QuickBooks reports: A/R and A/P aging, P&L by class and by job, inventory stock status,
    sales tax liability; monthly P&L for up to 20 active years.
  * Every page of every list is read (QuickBooks hands records over in pages; the app keeps asking
    until the last page).
* **Answers use all of it.** A new lookup searches and totals the complete General Ledger (any
  account, name, memo, type, date range; grouped by account, name, month, year or type). Lookups
  return totals and counts over *every* matching record, plus one page of rows that the AI can page
  through; the AI is told never to add up a page itself.
* The first sync of a large file can take a long time (minutes to hours, mostly the General
  Ledger); later syncs are much shorter. Each new part is optional: if your QuickBooks edition rejects
  one, it is listed under *Problems in the latest sync* and the rest still syncs. A request QuickBooks
  says it does not support at all (for example the sales tax payment query in the Canadian edition)
  is remembered and skipped quietly from then on; Sync status lists these as *not available in this
  QuickBooks edition*. *Re-read everything* tries them once more.

**Updating from v0.8:** close `run.bat`, unzip over your folder (Replace), start `run.bat`, then
**Update Selected** once (this first sync reads the new data).

**New in v0.8**
* **Chat history.** Every question and answer is saved on this computer, per company. *Recent
  chats* in the sidebar reopens a conversation (with its charts, download buttons and *Data used*)
  and you can carry on asking in it. *New chat* starts fresh; *Delete this chat* removes one;
  Settings has *Delete all chat history* and a switch to stop saving.
* **Automatic sync, even with QuickBooks closed** (see *Automatic sync* below), a warning in the
  sidebar when a scheduled sync is late, and an installer option that starts the Web Connector at
  sign-in.

**Updating from v0.7:** close `run.bat`, unzip over your folder (Replace), start `run.bat`.

**v0.7: one web app.** Everything is now one page at <http://localhost:8765> with a sidebar:
**Ask** (the AI chat), **Sync status**, **Data and exports** (CSV downloads with date and type
filters, and every stored QuickBooks report), and **Settings**. The company picker sits at the top
of the sidebar and applies to all of them; the bottom of the sidebar shows when the last sync ran
and which AI model is in use, and updates by itself. The old addresses (`/chat`, `/settings`) still
work. First run opens the setup steps inside the same app.

**Updating from v0.5 on the same PC:** close `run.bat`, unzip over your folder (Replace), start
`run.bat`. No `setup.bat` needed. Your browser opens by itself. Because you already have a key, it
goes straight to the chat; **Settings** in the sidebar is where you change the
key, the models and the sync schedule from now on. You do not need to re-add the Web Connector entry.

**New PC, quickest way (installer):** run `QB-AI-Insights-Setup-0.9.0.exe` (see *Building the
installer* below), then follow the setup page that opens in the browser:

1. **AI model:** paste the Gemini API key, click *Check key & list models*, *Test all shown*,
   pick a main model and one or two backups, Next.
2. **Connect QuickBooks:** choose the automatic-sync interval, *Download the Web Connector file*,
   add it in the Web Connector, type the password shown on the page, *Update Selected*.
   The box on the page turns green when the sync finishes.
3. **Finish** opens the chat.

**New PC without the installer:** install Python 3.10+, run `setup.bat` once, then `run.bat`. The
same setup page opens.

Nothing needs to be typed into `.env` any more; the pages write it for you.

**v0.6.1 fix – all-time profit:** every sync now also fetches QuickBooks' own *All Transactions*
Profit & Loss and checks the years it found against it. If something is missing (for example
payroll dated decades away from the other transactions, as in the Enterprise Hockey School sample),
it searches 1980–2099 decade by decade until the years add up. Questions like "total all-time
profit" use that report directly. After updating, run one sync (**Update Selected**) before asking.

---

## How the pieces fit

```
 QuickBooks Desktop <-> Web Connector --SOAP--> this service (/qbwc) --> SQLite (data/app.db)
                                                                              |
                         web app: Ask, Status, Data, Settings <---------------+
                                                         |
                                                 AI provider (Gemini) <- only sees results of
                                                                         the read-only tools below
```

* The browser never talks to QuickBooks. QBWC pulls read-only queries from this service, runs them
  in QuickBooks and posts the answers back. They are stored in SQLite.
* The AI never talks to QuickBooks either. It can only call a fixed list of read-only functions
  that read the SQLite copy. All maths happens in Python with exact decimals; the AI explains it.

## One sync session (Milestone 2)

`HostQuery → CompanyQuery → AccountQuery → CustomerQuery (pages of 100) → VendorQuery (pages of 100)
→ 10 transaction queries (pages of 50) → deleted transactions (incremental runs) → Profit & Loss per month`

* **Paging:** customer and vendor lists use qbXML iterators (`iterator="Start"`, then `"Continue"`),
  so large lists are fetched in pages of 100.
* **No duplicates:** every record is stored by its QuickBooks `ListID`; re-syncing updates it.
* **Incremental:** after a list syncs successfully, its newest `TimeModified` is saved. The next
  session sends `FromModifiedDate` and only fetches records changed since then. If a list fails
  half-way, its bookmark is not moved, so nothing is skipped.
* **Inactive records** are included (`ActiveStatus=All`), so a record made inactive is updated too.
* **Force a full re-read:** "Re-read everything on the next sync" button under Sync status.
* **Deleted list records** (a customer deleted in QuickBooks) are removed on a full re-read;
  incremental runs don't detect list deletions yet.

## Read-only protection

1. Every qbXML document is checked by `assert_read_only()` (`app/qbwc/requests.py`) just before it
   is sent: only allowlisted request types ending in `QueryRq` pass. Add/Mod/Del/Void are blocked.
2. No code builds a write request, and the AI cannot produce qbXML or SQL.
3. AI tools (`app/ai/tools.py`) validate every argument (type, range, allowed values); unknown tools
   or arguments are rejected.
4. Text from QuickBooks (names, descriptions) is treated as untrusted: it is trimmed, shown in the
   browser without HTML, and the AI is instructed never to follow instructions inside it.
5. The server listens on loopback only (127.0.0.1 / ::1).

Note on the `.qwc` setting `IsReadOnly`: with `true`, the Web Connector could not store its FileID
in the company file and failed with QBWC1039 ("Unable to add FileID"). It is therefore `false`
(the default from `setup.bat`), and read-only behaviour is enforced by points 1–3 above.

---

## Milestone 3: transactions and Profit & Loss

**Transactions synced** (with their lines): invoices, sales receipts, credit memos, customer
payments, bills, vendor credits, cheques, credit card charges, bill payments (cheque) and journal
entries. Each type is paged (50 per request), stored by `TxnID`, and synced incrementally with
`ModifiedDateRangeFilter`. Not yet: deposits, credit card credits, inventory adjustments.

**Deletions:** on incremental runs a `TxnDeletedQuery` removes transactions deleted in QuickBooks
since the last sync. A full re-read also removes anything no longer in QuickBooks (lists too).

**Profit & Loss:** revenue, expense and profit figures come from QuickBooks' own *Profit & Loss
Standard* report. Each sync first asks for one yearly report for each of the last 10 years
(counted back from the later of today and the latest transaction) to find every year with
activity, including activity from types this app doesn't sync, such as paycheques. It then
requests one report per month for those years (newest 60 months at most), refreshed every sync
because back-dated entries can change past months. Rebuilding a P&L from
raw transactions would miss things QuickBooks calculates itself (inventory cost of goods sold,
tax treatment), so the app uses QuickBooks' report as the source and does the period sums,
comparisons and percentages in Python. Net income is recalculated from the account lines and
checked against QuickBooks' own "Net Income" line (`matches_quickbooks` in the data shown).

**Balance Sheet:** QuickBooks' own *Balance Sheet Standard* report, as of the later of today
and the latest transaction (so it covers everything), plus 31 December of each year with
activity. It includes Net Income and Retained Earnings, which are calculated by QuickBooks
and are not account balances, and it is in home currency.

**Expenses by vendor:** the chat counts only lines posted to expense, cost of goods sold and other
expense accounts, before sales tax, the same definition as QuickBooks' *Expenses by Vendor*
reports. Each sync also fetches QuickBooks' *Expenses by Vendor Summary* per active year, so
"all time" and whole-year answers are checked vendor by vendor (`matches_quickbooks`). A separate
"total paid" lookup (tax, equipment, inventory and loan payments included) remains for cash-out
questions.

**If one part fails:** transaction types and reports are optional steps. If QuickBooks rejects one
(for example an element the Canadian edition doesn't support), it is skipped, recorded under
**Problems in the latest sync** under Sync status, its bookmark is not moved, and the rest of the
sync continues. The run shows as **partial**. Send those lines to the developer.

**New chat questions:** revenue/expenses/profit by month, "compare the last two months",
top vendors by spending, sales by customer, overdue invoices or bills with aging, possible
duplicate bills/invoices/payments (flagged for review, never called errors or fraud), finding a
transaction and showing its lines.

**Sample company dates:** sample files often have transactions dated away from today. The chat is
told the actual first/last transaction dates and interprets "last month" relative to the data.

## Milestone 4: items and QuickBooks' own reports

* **Items** (inventory, service, non-inventory, other charge, ...) are synced with quantity on
  hand, average cost, prices and the accounts they use. The chat can search them.
* **Report library**: each sync stores these QuickBooks reports with all their columns:
  Inventory Valuation (as of latest date), Customer and Vendor Balance Summary (as of latest
  date), Trial Balance (all time), and Sales by Item, Sales by Customer, Income by Customer,
  Purchases by Item and Purchases by Vendor (all time and each of the last 5 active years).
  One general chat lookup reads any of them and can return a single section with its total,
  e.g. the "Hockey Sticks" group of the Inventory Valuation.
* If QuickBooks rejects one report, only that report is skipped and listed under *Problems in
  the latest sync*.
* Vendor expenses now also classify purchases recorded with items (using each item's account).
* **Sales reps** are synced (initials and names), with the rep on each invoice, sales receipt and
  credit memo, plus QuickBooks' Sales by Rep Summary. Existing transactions get their rep filled in
  from stored data automatically when the new version starts.
* A **find names** lookup searches customers, vendors, items, accounts, sales reps and payees at
  once, so the chat can tell what kind of thing a name is before answering.
* The chat must say "this app hasn't synced that" rather than claim something doesn't exist, and
  must not write out plans or suggest names no lookup returned.

## Jobs, tax data, exports and charts

* **Jobs** (sub-customers) now carry status, type, start / projected end / end dates and
  description. A jobs lookup shows them with open balance and sales.
* **Tax data**: sales tax codes (with their sales and purchase tax items), and tax rate and agency
  on sales tax items. The tax lookup combines these with the amounts before tax per tax code on
  sales and purchases, tax on sales documents, and the GST/HST/PST/QST payable balances. It is a
  review summary, not a tax return.
* **CSV exports** (open in Excel): transactions, transaction lines, customers, jobs, vendors,
  items, accounts, sales reps, tax codes, and every stored QuickBooks report. Links are on the
  **Data and exports** view; the chat can also give a download button ("export all invoices from 2040").
  Transactions can be filtered by type and dates: `/export/transactions.csv?type=Invoice&from=2040-01-01&to=2040-12-31`.
* **Charts**: ask for a chart or graph and the chat draws a line, bar or horizontal bar chart under
  the answer, with a "Download as image (PNG)" button. Charts are drawn locally (no internet
  library). Every number in a chart must have been returned by a lookup in the same question;
  the app rejects anything else, so a chart cannot show made-up figures.
* Older databases are upgraded automatically: new job and tax columns are filled from data
  already stored.

## Connecting another company file

1. In QuickBooks open the other company file (as Admin, single-user mode).
2. **Settings → Connect QuickBooks → Add another company file**: type a short name (e.g.
   "Client B") and download its `.qwc`. It has its own FileID, so the Web Connector lists it as a
   separate row. (`.\make_qwc.bat "Client B"` does the same from the command line.)
3. Web Connector → Add an Application → that file → approve the QuickBooks prompt → type the same
   password.
4. Tick only the row for the file that is open and click **Update Selected**.

Each file's data is stored separately. Once two or more files are synced, a **company picker**
appears at the top of the sidebar; the chat, sync status, lookups and CSV exports all use the chosen
company. Switching company in the chat starts a fresh conversation.

## AI key and models (Settings page)

1. Get a key at <https://aistudio.google.com/app/apikey>.
2. Settings → paste it → **Check key & list models**. The app asks Google which models this key may
   use (Flash models are shown by default; untick the box to see all).
3. **Test** sends a one-word request to a model and shows how long it took, or why it failed
   (busy, quota, not available to this key).
4. Pick one **main** model and up to 4 **backups**, then **Save**. It applies from the next question;
   no restart.

The key is written only to the settings file on this PC. Pages show just its last 4 characters, and
no page or API returns it. Leave the box empty to keep the saved key; **Remove saved key** deletes it.

**Data privacy:** with a free (no-billing) key, Google may use what is sent to improve its products.
Fine for the sample company; for real client data use a key from a Google Cloud project with
billing enabled, and turn off *Keep raw QuickBooks responses* in Settings.

## Automatic sync

Three things make syncing happen without anyone clicking **Update Selected**:

1. **A schedule.** Settings → *Automatic sync* (Off / 15 / 30 / 60 / 120 minutes) is written into
   `.qwc` files downloaded afterwards (`<Scheduler><RunEveryNMinutes>`). For a row already in the Web
   Connector, tick **Auto-Run** and type the minutes in **Every-Min** instead.
2. **The Web Connector running.** It does the scheduling, so it must be open (it can sit minimised).
   The installer can start it at sign-in; without the installer, put a shortcut to it in the
   Startup folder (Win+R, `shell:startup`).
3. **Optional: sync even when QuickBooks is closed.** Settings → tick *Sync even when QuickBooks is
   closed*. The app then tells the Web Connector which company file to open, and it opens it in the
   background. One-time QuickBooks setup, as Admin in single-user mode: Edit → Preferences →
   Integrated Applications → Company Preferences → *QB AI Insights* → Properties → tick **Allow access
   for this application even when QuickBooks isn't running**, then OK. The QuickBooks Admin user must have
   a password. It can't sync while QuickBooks has a *different* company file open.

How the app knows which file to open: each Web Connector row logs in with its own name (the main
`.qwc` uses `qbwc_user`; files from *Add another company file* use `qbwc_user-<name>`, same
password), and the app remembers which file each login synced. A login that has synced more than one
file (for example extra `.qwc` files made before v0.8, which shared `qbwc_user`) is not used while
QuickBooks is closed; Settings points this out. Download a fresh `.qwc` for each extra company and
remove the old row.

If no successful sync happens for three scheduled intervals, the sidebar shows **Automatic sync is
late**: usually the Web Connector is closed, QuickBooks has another file open, or a QuickBooks login
or message window is waiting.

## Building the installer (once per version, on Windows)

1. Install **Inno Setup 6** from <https://jrsoftware.org/isdl.php> (free).
2. Double-click `build_installer.bat`. It makes a separate `.venv-build`, builds the program with
   PyInstaller (`dist\QB AI Insights\QB AI Insights.exe`) and then the installer
   `dist\QB-AI-Insights-Setup-0.9.0.exe`.
3. Copy that one `.exe` to any Windows PC. It installs without an administrator prompt (into the
   user's programs folder), adds a Start-menu entry and, if ticked, starts the app at sign-in
   without opening the browser, so scheduled syncs can run.

The installed app keeps its settings, data and logs in `%LOCALAPPDATA%\QB AI Insights` (kept on
uninstall). It has no console window: use **Settings → Stop QB AI Insights** to stop it; the
Start-menu entry starts it again (or just opens the browser if it is already running).
Note: the installed app is a fresh install with its own Web Connector password and FileID, so on a
PC that used `run.bat` before, remove the old Web Connector row and add the new `.qwc`.

---

## Prerequisites (Windows)

| Item | Notes |
|---|---|
| Windows 11 64-bit on an x86 (Intel/AMD) PC | Intuit's requirement for QuickBooks Desktop 2024. |
| QuickBooks Enterprise 2024 Canada | Updated through Help → Update QuickBooks Desktop. |
| A sample company file | "No Company Open" window → Open a sample file. |
| QuickBooks Web Connector | Version for QuickBooks Desktop 2024 from Intuit's Web Connector page. Open it from the Start menu. |
| Python 3.10+ from python.org | Tick "Add python.exe to PATH" when installing. |

## First-time setup from the folder (without the installer)

1. Unzip to a simple folder, e.g. `C:\qb-ai-insights`.
2. Double-click `setup.bat` (creates `.venv` and the settings file with a random Web Connector password).
3. Double-click `run.bat` and leave it open. The browser opens the setup page; follow its steps.
4. QuickBooks: if the Web Connector can't connect, check Edit → Preferences → Integrated
   Applications → Company Preferences: "Don't allow any applications…" must be unticked.

---

## Troubleshooting

Logs: `logs\app.log` (this service) and `C:\ProgramData\Intuit\QBWebConnector\log\QWCLog.txt`.

| Symptom | Fix |
|---|---|
| QBWC1039 "Unable to add FileID" | Make sure the `.qwc` has `<IsReadOnly>false</IsReadOnly>`, remove the app under Integrated Applications, re-add it. |
| "Invalid password for username" | Settings → Connect QuickBooks → **Show** the password, type it into the Web Connector's Password box, press Enter, click Yes. |
| QBWC can't reach the service | The app isn't running (start `run.bat` or the Start-menu entry), or the port changed. Check <http://localhost:8765/qbwc>. |
| Browser shows "This app only answers on localhost" | Open it as `http://localhost:8765`, not by the PC's name or IP address. This blocks other websites from reading your data. |
| A button says "Blocked: request did not come from this app's pages" | Something other than this app's own pages tried to change a setting. Reload the page from `http://localhost:8765`. |
| `0x80040408` Could not start QuickBooks | QuickBooks not open; or, when syncing with QuickBooks closed: a QuickBooks process still running in the background (end QBW.exe in Task Manager), QuickBooks and the Web Connector at different permission levels (one "as administrator"), or a start-up message nobody can click (sample company files always show one). Sync status names the file the app asked for. |
| `0x8004041D` / `0x80040420` | Access was set to prompt or denied: Edit → Preferences → Integrated Applications → Company Preferences → app → Properties. |
| `0x80040400` parse error / unsupported version | Set `QBXML_VERSION=12.0` in `.env`, restart `run.bat`. |
| A list fails with `statusCode=…` | The message is in the Error column under Sync status and `logs\app.log`. Send it to the developer. |
| Run shows **partial** | One transaction type or the P&L report was skipped. The exact QuickBooks message is under "Problems in the latest sync". Everything else synced. |
| P&L shows `matches_quickbooks: false` | The report had rows the app couldn't place in a section. Send the month and a screenshot of that month's P&L in QuickBooks. |
| Chat's P&L total differs from a QuickBooks report for the same dates | Run a sync (the P&L months are refreshed each sync), then ask "which months does the P&L cover?". `.\dump_pl.bat 2040-06` shows exactly what was stored for a month. |
| Chat says no data for "last month" | Sample files have their own dates. Ask "what dates does the data cover?" or name the month, e.g. "profit for 2027-03". |
| Chat: "No AI key yet" | Settings → paste the key → Check key & list models → pick a model → Save. |
| Chat: model not found (404) | Settings → Check key & list models → pick a model from the list → Save. |
| Chat: "high demand" (503) or very slow | Google-side overload. Settings → Test the models, choose a quicker main model and tick one or two backups. |
| Chat: quota / rate limit (429) | Free tier limit reached; wait, or check limits in AI Studio. Some new keys need a billing method before they work. |

## Tests

`run_tests.bat` runs 153 automated tests: the Web Connector conversation (with **simulated**
QuickBooks responses), paging, incremental sync, deletions, skipped-step handling, P&L report
parsing, the read-only guard, the AI tools' maths and validation, the Gemini tool-calling
loop with a **mocked** Gemini API, and (new in v0.6) the settings file, the settings API (key never
returned, model list/test, live reload), localhost/same-origin protection, `.qwc` downloads and the
company picker. They check the code's
logic; the real proof is a successful sync from your QuickBooks and a real Gemini answer.

## Project layout

```
app/
  __main__.py        starts on localhost only; single instance; opens the browser (--no-browser)
  main.py            routes: /qbwc, /, /chat, /setup, /settings, /api/..., /export/..., /download/qwc
  config.py          reads .env (project folder, or %LOCALAPPDATA%\QB AI Insights when installed)
  setup_core.py      creates/updates .env safely, writes .qwc files
  db.py              SQLite schema and helpers (data/app.db)
  qbwc/              Web Connector: soap.py, service.py, sync_tasks.py, requests.py (guard), parsers.py
  ai/                tools.py (read-only tools), gemini.py (provider), chat.py (prompt + loop), base.py
  web/app.html       the whole web app: ask, sync status, data and exports, settings, setup
packaging/           PyInstaller recipe, Inno Setup script (used by build_installer.bat)
scripts/setup_env.py used by setup.bat
tests/               automated tests (simulated QBWC, mocked AI)
```

## Settings file (`.env`)

Written by the setup and settings pages; listed here for reference only.

| Key | Meaning |
|---|---|
| `QBWC_USERNAME` / `QBWC_PASSWORD` | Web Connector credentials. |
| `QBAI_PORT` | Local port (default 8765). After changing it, restart the app, download the `.qwc` again and re-add it. |
| `QBXML_VERSION` | qbXML version requested (default 13.0; your QuickBooks supports up to 18.0). |
| `SAVE_RAW_XML` | Keep raw QuickBooks responses in SQLite. Fine for sample data; `false` for client data. |
| `QBWC_OWNER_ID` / `QBWC_FILE_ID` | GUIDs in the `.qwc`. Don't change once added to the Web Connector. |
| `QWC_IS_READONLY` | Optional; leave unset/false (see the QBWC1039 note above). |
| `GEMINI_API_KEY` | Your key from Google AI Studio. |
| `GEMINI_MODEL` | Main model (chosen in Settings). |
| `GEMINI_FALLBACK_MODELS` | Backup models (chosen in Settings), tried if the main one is busy or too slow. |
| `AI_MAX_TOOL_ROUNDS` | Max lookups the AI may chain per question (default 10). |
| `QBWC_SYNC_EVERY_MINUTES` | Automatic sync interval written into new `.qwc` files (0 = off). |
| `SETUP_DONE` | `true` once the setup wizard is finished. |
| `QBWC_SYNC_WHEN_CLOSED` | `true` = tell the Web Connector which company file to open (sync while QuickBooks is closed). |
| `CHAT_HISTORY` | `false` = don't save conversations. |
| `AI_PROVIDER` | `gemini` or `claude` (chosen in Settings). |
| `ANTHROPIC_API_KEY` / `CLAUDE_MODEL` / `CLAUDE_FALLBACK_MODELS` | Claude key and models (chosen in Settings). |
| `QBAI_HOME` (environment variable) | Optional: use another folder for settings, data and logs. |
#   q b - a i - i n s i g h t s  
 