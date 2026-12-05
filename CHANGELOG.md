# Changelog

## 0.9.0
- **Claude as an AI option.** Choose Google Gemini or Anthropic Claude in Settings. Each keeps its own key, main model and backups.
- **Complete data for large company files:**
  - 12 more transaction types: deposits, credit card credits, item receipts, inventory adjustments, transfers, credit card bill payments, sales tax payments, statement charges, credit card refunds, estimates, sales orders, purchase orders;
  - employees, classes and other names;
  - the whole **General Ledger**, read month by month, so every posting line (including paycheques) is stored;
  - A/R and A/P aging, P&L by class and by job, inventory stock status, sales tax liability;
  - monthly P&L for up to 20 active years.
- **Answers use all of it.** A new lookup searches and totals the complete General Ledger. Searches now return totals over every match plus a page of rows that the AI can page through.
- Requests that a QuickBooks edition doesn't support are remembered and skipped quietly instead of being reported on every sync. Unknown deletion types are dropped and retried automatically.

## 0.8.0
- **Chat history.** Saved per company. Reopen and continue chats from the sidebar, or delete one chat or all of them.
- **Automatic sync**, including the option to sync while QuickBooks is closed. A warning appears when a scheduled sync is late, and the installer can start the Web Connector at sign-in.
- Clearer connection errors that name the file the app asked QuickBooks to open.

## 0.7.0
- **One web app** with a sidebar: Ask, Sync status, Data and exports, Settings. One company picker serves every view.
- A new Data and exports view with date and type filters.

## 0.6.1
- **All-time profit fix.** Each sync fetches QuickBooks' all-transactions P&L and checks that the years found add up to it, searching other decades when they don't (for example, payroll dated far from the other transactions).

## 0.6.0
- **Setup and settings in the browser.** Paste the API key, list and test models, choose a main model and backups. No more editing `.env`.
- Sync schedule, company picker, and a Windows installer with Start-menu entry and auto-start.
- Requests only answered on `localhost` and only from the app's own pages.

## 0.5.0
- Jobs, sales reps and sales tax codes; CSV exports; charts drawn from verified lookup results.

## 0.4.0
- Items, and a library of QuickBooks' own reports (inventory, sales, purchases, balances, trial balance).
- A find-names lookup.

## 0.3.0
- Transactions with their lines (10 types); monthly Profit & Loss, Balance Sheet and Expenses by Vendor from QuickBooks' own reports.

## 0.2.0
- Chart of accounts, customers and vendors with paging and incremental sync.
- AI chat (Gemini) over the synced data.

## 0.1.0
- Web Connector connection; host and company information; the read-only request guard.
