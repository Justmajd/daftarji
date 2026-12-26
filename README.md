# دفترجي (Daftarji)

A smart agent for small shops in Jordan. It matches CliQ transfers to the debts in the shop's notebook, explains every match, and drafts polite reminders. **Nothing is written and nothing is sent until the owner approves it, and the agent never moves money.**

RoboCraft 2.0.0 · Track 3: Finance and Microfinance · all data is 100% synthetic.

## Run it (5 minutes)

Needs Python 3.11 or newer and nothing else. No API key is needed: without one, Daftarji uses its built-in offline planner.

```bash
cd daftarji
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m daftarji.cli generate       # 3 fictional shops, 6 months, statements in CSV / XLSX / PDF
.venv/bin/python -m daftarji.cli prepare-demo   # June–October already reconciled; November is the live month
.venv/bin/python -m daftarji.cli serve          # open http://127.0.0.1:8000
```

The simulator opens in your browser. The owner does not have to type: one-tap buttons send the statement, close the month, show who is late, draft reminders and make the report. A statement file can also be dragged onto the chat. The panel on the right shows what is owed, who is late and how many cards wait for a tap. On the left is the owner's WhatsApp chat with Daftarji. On the right are the customers' phones, which only receive what the owner approved.

**Try this case first:** pick «بقالة الياسمين», send `سكّرلي حساب تشرين وذكّر اللي صارلهم أكثر من شهر`, press «✅ اعتمد الكل», then «✅ أرسل» on one reminder and watch it reach the customer's phone on the left. This is the case shown in the video.

Other messages to try:

- `سكّرلي حساب تشرين وذكّر اللي صارلهم أكثر من شهر`
- `مين لسّا عليه من الشهر الماضي؟`
- `سجّل على <name> ليرتين وبريزة`
- `قديش على <name>؟`
- `هل حوّل <name>؟`
- `<name> دفع ليرتين كاش` (a cash payment; waits for approval like everything else)
- `قديش بعت امبارح؟` (what is in the notebook and the statement; counter cash sales are not recorded, and it says so)

On the website each browser gets its own copy of the notebook, so visitors never change each other's numbers (`DAFTARJI_PER_VISITOR=0` shares one). Idle copies are dropped after a few hours. The Google Sheet, when connected, is shared: each balances tab shows whoever approved last.

## Put it online (Render)

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/Justmajd/daftarji)

The repo has a `render.yaml` Blueprint. On Render choose **New → Blueprint**, pick this repo, and paste a DeepSeek key when asked (or leave it empty to use the offline planner). Every start restores a fresh demo from `data/demo_ledger.json.gz` in under a second (after changing the data, refresh it with `python -m daftarji.cli build-demo`). On a public site, model calls are capped at 200 per hour (`DAFTARJI_LLM_PER_HOUR`); past that, the offline planner answers. Messages longer than 500 characters are cut. The free plan sleeps when idle, so the first visit can take about a minute.

## Sending a bank statement

Daftarji has no live link to the bank. It knows about a transfer only once it has read the statement. The owner downloads the statement from the bank's app (CSV, Excel or PDF) and sends it:

- in the simulator, with the **📎** button next to the message box;
- on real WhatsApp, as a document attached to the chat with Daftarji.

Daftarji reads the file, stores the new transfers, and replies with how many rows it read, how many were new, and any gap in the running balance. It then sends approval cards for the matches. Sending the same statement twice adds nothing. Reading a statement changes no debt: every match still waits for «اعتمد».

To try it: reset the demo, then send `data/shops/qalam/statements/2026-11.pdf` (or the CSV/XLSX of the other shops) with 📎. Files are kept in `data/uploads/<shop>/`. Only CSV, XLSX, XLS and PDF are accepted, up to 10 MB. A photo of a statement is not read; Daftarji asks for the file instead.

The **⏰ مراجعة أسبوعية تلقائية** button runs the agent with no chat at all. It shows the agent still works when you take away the chat window.

## DeepSeek

The agent works without a key, using a built-in offline planner. To use DeepSeek V4.1 Flash instead:

```bash
cp .env.example .env   # then put your key in .env — never in the code or in chat
```

The model plans the steps and calls the tools. It never does arithmetic: amounts like «ليرتين وبريزة» are converted by plain code, in integer fils.

## Checks

```bash
.venv/bin/python -m pytest -q          # 67 tests: formats, dialect, approval gate, matching, agent loop, WhatsApp, Google Sheets, report, uploads
.venv/bin/python -m daftarji.cli eval  # matching accuracy month by month against the ground truth
```

Results on the synthetic data, per shop:

| Measure | Result |
|---|---|
| High-confidence matches (score 85+) correct | 99–100% (target ≥ 95%) |
| Medium matches correct | ~79% (the owner is asked about these one by one) |
| All 3 statement formats read | 0 amount errors; duplicates removed; missing rows detected from the running balance |

## Submission documents

- Technical description (2 pages): [docs/technical_description.html](docs/technical_description.html), PDF built by `docs/build_pdfs.sh`
- Data source statement: [docs/data_statement.html](docs/data_statement.html)
- Demo video: recorded from the real running site by `scripts/record_demo.py` (needs `pip install playwright`), with Arabic cards and captions from `scripts/video/`

## Layout

| Path | What it does |
|---|---|
| `daftarji/data_gen/` | Synthetic shops and statements, plus the ground truth |
| `daftarji/ingest/` | Reads CSV/XLSX/PDF, detects columns, normalizes digits and dates, removes duplicates, finds gaps |
| `daftarji/matching/` | Confidence score (amount 40, name 25, alias history 20, timing 7, uniqueness 8) with written reasons |
| `daftarji/ledger/` | SQLite ledger and the approval gate, with audit log and undo. No action type moves money |
| `daftarji/agent/` | Planner (DeepSeek, or offline) and the tools it calls |
| `daftarji/channels/` | Channel interface, the WhatsApp-style simulator, and the WhatsApp Cloud API adapter and webhook |
| `daftarji/reports/` | Monthly Arabic PDF report |

## Monthly PDF report

- From the chat: `ابعتلي تقرير تشرين`, or press «📄 ابعت التقرير» after closing a month.
- From the command line: `.venv/bin/python -m daftarji.reports.monthly yasmine 2026-11`.

The report is in Arabic, right to left. It shows the outstanding balance, the month's collections (CliQ and cash), new debts, the largest overdue customers, and the payments Daftarji linked. Making a report changes nothing in the ledger.

## Google Sheets (the ledger, outside the chat)

Every action the owner approves is written to a real Google Sheet: a row in «السجل» (time, shop, action, customer, amount, request number) and each shop's balances in «أرصدة - <shop>». This is where anyone can check, outside the chat, what Daftarji actually did. The sheet is a mirror: the SQLite ledger stays the source of truth, and if Google is down approvals still go through and the rows are written on the next step. Setup: [docs/GOOGLE_SHEETS_SETUP.md](docs/GOOGLE_SHEETS_SETUP.md). When it is on, the simulator header shows a «📊 جوجل شيت» link.

## Real WhatsApp

Follow [docs/WHATSAPP_SETUP.md](docs/WHATSAPP_SETUP.md), then put the WhatsApp settings in `.env`. After that:

- The owner can talk to Daftarji from their phone.
- Approval cards arrive as WhatsApp buttons.
- Reports arrive as PDF documents.
- The owner can send a bank statement file, and Daftarji reads and matches it.
- Customer reminders go out through an approved template, and only to your test phone.

## Not built yet

- No live bank connection: transfers come from statement files the owner sends (open-banking access is not available to small shops yet).
- The reminder template must be approved by Meta before real customer messages can go out; until then they go only to the test phone.
- Tested with synthetic data only; no real shop has used it yet.
