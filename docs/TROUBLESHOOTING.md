# Troubleshooting

**Where to look first**
- **Sync status** in the app shows *Problems in the latest sync*, with the exact QuickBooks message for anything that was skipped.
- `logs\app.log` is the app's own log.
- `C:\ProgramData\Intuit\QBWebConnector\log\QWCLog.txt` is the Web Connector's log.

## Setup and connection

| Symptom | Fix |
|---|---|
| `python` or `.\setup.bat` "is not recognized" | Install Python from python.org with *Add python.exe to PATH* ticked, then open a new PowerShell window. In PowerShell, run scripts as `.\setup.bat` (with the `.\`). |
| Web Connector: QBWC1039 "Unable to add FileID" | The `.qwc` must contain `<IsReadOnly>false</IsReadOnly>` (the app's downloads do). Remove the app under QuickBooks' *Integrated Applications* and add the `.qwc` again. |
| Web Connector: "Invalid password for username" | Settings → Connect QuickBooks → **Show** the password. Type it into the Web Connector's Password box, press Enter, click Yes. |
| Web Connector can't reach the app | The app isn't running (start `run.bat` or the Start-menu entry), or the port changed. Check that `http://localhost:8765/qbwc` opens in the browser. |
| No permission prompt appears in QuickBooks | Open the company file as Admin in single-user mode. In *Edit → Preferences → Integrated Applications → Company Preferences*, untick *Don't allow any applications to access this company file*. |
| Browser shows "This app only answers on localhost" | Open the app as `http://localhost:8765`, not by the PC's name or IP address. This is deliberate: it stops other websites from reading your data. |
| A button says "Blocked: request did not come from this app's pages" | Something other than the app's own pages tried to change a setting. Reload the page from `http://localhost:8765`. |

## QuickBooks error codes

| Code / message | Meaning and fix |
|---|---|
| `0x80040408` Could not start QuickBooks | QuickBooks isn't open with the company file. When syncing with QuickBooks closed, it's usually one of three things: a QuickBooks process still running in the background (end `QBW.exe` in Task Manager), QuickBooks and the Web Connector running at different permission levels (one "as administrator"), or a start-up message nobody can click (sample company files always show one). Sync status names the file the app asked for. |
| `0x8004041D` / `0x80040420` | Access is set to prompt or is denied. In QuickBooks, go to *Edit → Preferences → Integrated Applications → Company Preferences*, select the app and click *Properties*. |
| `0x80040400` parse error / unsupported version | Set `QBXML_VERSION=12.0` in `.env` and restart the app. |
| `statusCode=1030` "not supported by this implementation" | This QuickBooks edition doesn't offer that request. The app remembers it and skips it from then on, and Sync status lists it as *not available in this QuickBooks edition*. |
| `statusCode=3110` "enumerated value … is unknown or invalid" | A value that isn't valid at this qbXML version. For the deleted-transactions check the app drops that value and retries automatically. Anywhere else, send the message to the developer. |
| Any other `statusCode=…` | The message is under *Problems in the latest sync* and in `logs\app.log`. Send it to the developer. |

## Sync results

| Symptom | Fix |
|---|---|
| A run shows **partial** | One optional part was skipped; everything else synced. The exact QuickBooks message is under *Problems in the latest sync*. |
| The first sync of a large file takes very long | Expected: it reads the whole General Ledger month by month. Later syncs only re-read what changed. Keep `run.bat` and the Web Connector open. |
| *Automatic sync is late* in the sidebar | The Web Connector is closed, QuickBooks has another file open, or a QuickBooks login or message window is waiting. See the [user guide](USER-GUIDE.md#automatic-sync). |

## Answers

| Symptom | Fix |
|---|---|
| A P&L total differs from QuickBooks' report for the same dates | Run a sync first: P&L months are refreshed every sync. Then ask "which months does the P&L cover?". `.\dump_pl.bat 2040-06` shows exactly what was stored for a month. Open **Data used** under the answer to see the figures it used. |
| `matches_quickbooks: false` in Data used | The report had rows the app couldn't place in a section. Send the month and a screenshot of that month's P&L in QuickBooks. |
| "No data" for "last month" | Sample files have their own dates. Ask "what dates does the data cover?" or name the month, e.g. "profit for March 2040". |
| The answer says something isn't synced | Check Sync status: it may be listed as not available in your edition. The General Ledger usually still covers it. Ask with account or name words, e.g. "show ledger lines for the payroll account". |

## AI errors

| Symptom | Fix |
|---|---|
| "No AI key yet" | Settings → choose the provider → paste the key → Check key and list models → pick a model → Save. |
| Model not found (404) | Settings → Check key and list models → pick a model from the list → Save. |
| "Busy" / "high demand" (503 or 529), or very slow | The provider is overloaded. In Settings, test the models, choose a quicker main model and tick one or two backups. |
| Quota or rate limit (429) | You've hit the limit for your key. Wait a minute, or check your limits in Google AI Studio or the Claude Console. Some new Gemini keys need a billing method before they work. |
| "Did not accept this API key" | Copy the key again from the provider's site. Make sure it's the right kind: a Gemini key for Gemini, a Claude Console key for Claude. |
