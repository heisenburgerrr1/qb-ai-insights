# QB AI Insights

Ask questions about your QuickBooks Desktop company file in plain English, from your browser.

> "What was our profit last year?" · "Show payroll by employee for 2040" · "Which invoices are overdue?" · "Chart revenue and expenses by month"

QB AI Insights copies your QuickBooks data **read-only** through the QuickBooks Web Connector into a local database on your PC. When you ask a question, Python looks up and calculates the figures from that copy, and an AI (Google Gemini or Anthropic Claude, your choice) explains them. Every answer shows the exact data it was built from.

Built and tested for **QuickBooks Desktop Enterprise 2024 (Canada)**.

![Asking a question: the answer, a table and a chart built from the synced data](docs/images/chat.png)

## What it does

- **Answers accounting questions** about profit and loss, the balance sheet, expenses by vendor, sales by customer, item or rep, inventory, overdue invoices and bills, aging, payroll, jobs, sales tax and possible duplicates.
- **Uses all of your data**, not a sample. That means every list, every transaction type QuickBooks lets apps read, the complete General Ledger (every posting line, including paycheques) and QuickBooks' own reports. Totals always cover every matching record.
- **Shows its working.** Each answer has a *Data used* section with the lookups and figures behind it. Charts can only show numbers that came from those lookups.
- **Never changes QuickBooks.** Only read requests can be sent; the code blocks everything else.
- **Draws charts and exports CSV files** that open in Excel.
- **Remembers conversations** per company, and handles several company files.
- **Runs entirely on your PC.** It only answers on `localhost`, and other websites can't reach it.

| Sync status | Settings |
|---|---|
| ![Sync status page](docs/images/sync-status.png) | ![Settings page with AI provider and model choice](docs/images/settings.png) |

*Screenshots use simulated demo data.*

## Quick start

**You need, on one Windows PC:**

- QuickBooks Desktop Enterprise 2024 with a company file
- the QuickBooks Web Connector, free from Intuit
- [Python 3.10 or newer](https://www.python.org/downloads/) (tick *Add python.exe to PATH* when installing)
- an API key for [Google Gemini](https://aistudio.google.com/app/apikey) or [Anthropic Claude](https://platform.claude.com/)

```powershell
git clone https://github.com/heisenburgerrr1/qb-ai-insights.git
cd qb-ai-insights
.\setup.bat    # once: creates .venv, installs packages, creates your private settings file
.\run.bat      # starts the app and opens http://localhost:8765
```

The browser opens a short setup:

1. **AI model.** Choose Gemini or Claude, paste your API key, click *Check key and list models*, test the models and pick one (plus backups if you like).
2. **Connect QuickBooks.** Open your company file in QuickBooks. Download the `.qwc` file from the setup page, add it in the Web Connector, approve the prompt in QuickBooks, type the password shown on the page, then click **Update Selected**.

When the sync finishes, start asking under **Ask**. Keep `run.bat` open while it syncs.

Prefer an installer with a Start-menu entry and auto-start? See [Building the installer](docs/USER-GUIDE.md#building-the-windows-installer).

## How it works

```
QuickBooks Desktop ⇄ Web Connector ──read-only requests──▶ QB AI Insights ──▶ local database (SQLite)
                                                                │
                                   your browser ◀───────────────┤
                                                                │
                                   AI (Gemini or Claude) ◀──────┘  only sees the results of fixed,
                                                                    read-only lookups
```

The AI never sees the database or QuickBooks. It picks from a fixed set of read-only lookups; Python runs them, does all the maths with exact decimals, and hands back the results for the AI to explain. Details are in [How it works](docs/HOW-IT-WORKS.md).

## Documentation

| Document | What's in it |
|---|---|
| [User guide](docs/USER-GUIDE.md) | Setup in detail, everyday use, AI keys and privacy, more company files, automatic sync, the Windows installer |
| [How it works](docs/HOW-IT-WORKS.md) | What gets synced and how, read-only and security protections, how answers are built, project layout, settings file |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | Web Connector errors, QuickBooks error codes, AI errors |
| [Changelog](CHANGELOG.md) | What changed in each version |

## Privacy and security

- Your QuickBooks data stays on your PC in `data/app.db`. API keys and the Web Connector password live in `.env`. Both are excluded from Git by `.gitignore`; never commit them.
- Questions and lookup results are sent to the AI provider you choose. With a free Gemini key, Google may use that data to improve its products, so use the free tier for sample data only. For real client data, use a paid key and check the provider's terms.
- QuickBooks text (customer names, memos) is treated as untrusted. It is shown as plain text, and the AI is told never to follow instructions found inside it.

## Running the tests

```powershell
.\run_tests.bat
```

There are 154 automated tests. They run against a simulated QuickBooks Web Connector and simulated AI services, so they need neither QuickBooks nor an API key.

## Status

This is a working prototype. It has been tested on the Enterprise Hockey School sample company, and the tests cover the logic against simulated data. Planned next: an OpenAI option, cash-flow forecasting, and a multi-user server version with sign-in and per-client access.
