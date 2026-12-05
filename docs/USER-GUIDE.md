# User guide

- [Before you start](#before-you-start)
- [Installing](#installing)
- [First-time setup](#first-time-setup)
- [Everyday use](#everyday-use)
- [AI providers, keys and privacy](#ai-providers-keys-and-privacy)
- [More than one company file](#more-than-one-company-file)
- [Automatic sync](#automatic-sync)
- [Updating to a new version](#updating-to-a-new-version)
- [Building the Windows installer](#building-the-windows-installer)

## Before you start

Everything runs on one Windows PC.

| You need | Notes |
|---|---|
| Windows 10/11, 64-bit, Intel or AMD | QuickBooks Desktop 2024 doesn't run on ARM PCs. |
| QuickBooks Desktop Enterprise 2024 (Canada) | Kept up to date (*Help → Update QuickBooks Desktop*). Other 2024 editions may work but aren't tested. |
| A company file | Try a sample file first (*No Company Open → Open a sample file*). |
| QuickBooks Web Connector | Free from Intuit's Web Connector page; pick the version for QuickBooks Desktop 2024. |
| Python 3.10 or newer | Not needed if you use the installer. From python.org; tick *Add python.exe to PATH*. |
| An AI API key | Google Gemini ([AI Studio](https://aistudio.google.com/app/apikey)) or Anthropic Claude ([Claude Console](https://platform.claude.com/)). See [AI providers](#ai-providers-keys-and-privacy). |

## Installing

There are two ways to install.

**From the project folder** (simplest for testing):

```powershell
git clone https://github.com/heisenburgerrr1/qb-ai-insights.git
cd qb-ai-insights
.\setup.bat
.\run.bat
```

- `setup.bat` runs once. It creates a Python environment in `.venv`, installs the packages, and creates your private settings file `.env` with a random Web Connector password.
- `run.bat` starts the app and opens your browser. Keep its window open while you use the app.

**With the Windows installer** (for everyday use): you get a Start-menu entry, the app can start when you sign in, and there's no console window. You build the installer once yourself; see [Building the Windows installer](#building-the-windows-installer).

## First-time setup

The first time the app starts, the browser opens a setup page.

**Step 1: AI model**
1. Choose **Google Gemini** or **Anthropic Claude**.
2. Paste your API key and click **Check key and list models**. The app asks the provider which models your key can use.
3. Click **Test all shown**. Each model gets a one-word request, and you see how long it took or why it failed (busy, quota, not available to your key).
4. Pick one **Main** model. Optionally tick up to four **Backup** models, which are tried in order when the main one is busy.
5. Click **Next**. This saves your choice.

**Step 2: Connect QuickBooks**
1. Open QuickBooks normally (not "Run as administrator") and open your company file as **Admin**, in single-user mode the first time.
2. In QuickBooks, go to *Edit → Preferences → Integrated Applications → Company Preferences* and make sure *Don't allow any applications to access this company file* is **unticked**.
3. On the setup page, choose **Automatic sync** if you want it (see [Automatic sync](#automatic-sync)), then click **Download the Web Connector file**.
4. Open the **Web Connector** from the Start menu, click **Add an Application** and choose the downloaded `.qwc` file.
5. QuickBooks asks for permission. Choose **Yes, whenever this QuickBooks company file is open**, and leave the personal-data box unticked.
6. On the setup page click **Show** next to the password. Type it into the Web Connector's **Password** box, press **Enter** and click **Yes** to save it.
7. Tick the row and click **Update Selected**. The box on the setup page turns green when the sync has finished.

The first sync reads everything, which takes a few minutes for a sample file and longer for a large real file. After that, syncs only fetch what changed.

**Step 3: Finish** takes you to the chat.

## Everyday use

The app is one page with a sidebar:

- **Ask**: the AI chat.
  - Type a question or click an example.
  - Open **Data used** under an answer to see every lookup and figure it used.
  - Ask for a chart ("chart revenue by month") or a download ("export all invoices from 2040").
  - **Recent chats** in the sidebar reopens earlier conversations, and you can keep asking in them.
- **Sync status**: what has been synced and when.
  - The company details, record counts for every list and transaction type, and the General Ledger coverage.
  - Any problems in the latest sync, and the recent Web Connector sessions.
  - **Re-read everything on the next sync** forces a complete fresh copy.
- **Data and exports**: CSV downloads that open in Excel.
  - Records (transactions, lines, customers, vendors, items, accounts, the full General Ledger and more), with date and type filters.
  - Every stored QuickBooks report.
- **Settings**: everything from the setup, plus:
  - turning chat history on or off, and deleting it;
  - turning raw QuickBooks responses on or off;
  - the locations of your settings and data;
  - a **Stop** button.

**Keeping the data fresh:** answers are only as current as the last sync. Click **Update Selected** in the Web Connector, or set up [automatic sync](#automatic-sync). The bottom of the sidebar shows when the last sync ran.

**Good questions to try:**
- What is the total all-time profit of the company?
- Show revenue, expenses and profit by month for 2040.
- Compare the last two months and explain what changed.
- What are our expenses by vendor this year?
- Show payroll by employee.
- What went through the chequing account in March?
- Show the A/R aging. Which invoices are overdue?
- Are there any possible duplicate bills?
- What is the inventory value of hockey sticks?
- Show the balance sheet as at the latest date.

## AI providers, keys and privacy

You can switch provider at any time in **Settings → AI provider**. Each provider keeps its own key and models, so switching back loses nothing. Keys are stored only in `.env` on your PC. Pages show just the last four characters, and no page or API ever returns the full key.

| | Google Gemini | Anthropic Claude |
|---|---|---|
| Get a key | [Google AI Studio](https://aistudio.google.com/app/apikey) → *Get API key* | [Claude Console](https://platform.claude.com/) → API keys |
| Cost | Free tier available; paid with billing enabled | Billed per use (separate from a Claude.ai subscription) |
| Suggested models | A Flash model as main, another Flash as backup | A Sonnet model as main, a Haiku model as backup |

**What is sent to the AI:** your question, the conversation so far, and the results of the lookups it runs (figures, names, dates). The whole database is never sent, and nothing is sent to QuickBooks.

**Privacy:** with a free Gemini key (no billing), Google may use what is sent to improve its products. That's fine for the sample company. For real client data, use a paid key from a Google Cloud project with billing turned on, or a Claude key, and check the provider's terms first. Also turn off *Keep raw QuickBooks responses* in Settings.

## More than one company file

1. In QuickBooks, open the other company file (as Admin, in single-user mode).
2. Go to **Settings → Connect QuickBooks → Add another company file**, type a short name (e.g. "Client B") and download its `.qwc`.
3. In the Web Connector, click **Add an Application**, choose that file, approve the QuickBooks prompt and type the same password.
4. Tick only the row for the file that is open, then click **Update Selected**.

Each file is stored separately. Once two or more are synced, a **company picker** appears at the top of the sidebar, and the chat, sync status and exports all use the chosen company.

## Automatic sync

Three things make syncs happen on their own:

1. **A schedule.** Choose *Automatic sync* (every 15, 30, 60 or 120 minutes) in Settings *before* downloading the `.qwc` file. For a row already in the Web Connector, tick **Auto-Run** and type the minutes in **Every-Min** instead.
2. **The Web Connector running.** It does the scheduling, so it must stay open (minimised is fine). The installer can start it at sign-in. Without the installer, put a shortcut to it in your Startup folder (press Win+R and type `shell:startup`).
3. **Optional: syncing while QuickBooks is closed.** Tick *Sync even when QuickBooks is closed* in Settings. The Web Connector then opens the company file in the background by itself. This needs a one-time setting in QuickBooks, as Admin:
   - Go to *Edit → Preferences → Integrated Applications → Company Preferences*, select **QB AI Insights** and click **Properties**.
   - Tick **Allow access for this application even when QuickBooks isn't running**.
   - The QuickBooks Admin user must have a password.
   - It can't sync while QuickBooks has a *different* file open or a login window waiting.
   - Sample company files always show a start-up message, so this usually only works with real company files.

If no sync succeeds for three scheduled intervals, the sidebar shows **Automatic sync is late**.

## Updating to a new version

From Git:

```powershell
git pull
.\run.bat
```

From a zip: close `run.bat`, unzip over your folder (Replace), and start `run.bat`. Your settings, data and chat history are kept, because they live in `.env` and `data/`, which updates don't touch. After an update that adds new data, click **Update Selected** once.

## Building the Windows installer

Build it once per version, on any Windows PC:

1. Install **Inno Setup 6** from [jrsoftware.org](https://jrsoftware.org/isdl.php) (free).
2. Double-click `build_installer.bat`. It builds the program with PyInstaller into `dist\QB AI Insights\`, then makes the installer `dist\QB-AI-Insights-Setup-<version>.exe`.
3. Copy that `.exe` to any Windows PC and run it. It installs without an administrator prompt and adds a Start-menu entry. You can also tick options to start the app (and the Web Connector) when you sign in.

The installed app keeps its settings, data and logs in `%LOCALAPPDATA%\QB AI Insights`, and they are kept if you uninstall. It has no console window: use **Settings → Stop QB AI Insights** to stop it, and the Start-menu entry to start it again.

The installer isn't code-signed, so Windows SmartScreen may warn you. Click *More info → Run anyway*, but only for an installer you built yourself.

The installed app is a separate copy with its own password and IDs. On a PC that used `run.bat` before, remove the old row in the Web Connector and add the new `.qwc`.
