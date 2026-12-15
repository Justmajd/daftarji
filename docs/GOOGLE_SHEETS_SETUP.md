# Google Sheets setup (about 10 minutes)

Daftarji writes every action the owner approves to a Google Sheet:

- **«السجل»**: one row per approved (or undone) action: time, shop, what happened, customer, amount, request number.
- **«أرصدة - <shop>»**: every customer's current balance, rewritten after each change.

The ledger (SQLite) stays the source of truth. If Google is down, approvals still go through and the rows are written on the next step.

## 1. Create a service account

1. Go to <https://console.cloud.google.com/> and create a project (for example `daftarji`).
2. **APIs & Services → Library**: search **Google Sheets API** and press **Enable**.
3. **APIs & Services → Credentials → Create credentials → Service account**. Give it a name (`daftarji`) and finish; no roles are needed.
4. Open the service account → **Keys → Add key → Create new key → JSON**. A file downloads.
5. Move it into the project as `secrets/google-service-account.json`. The `secrets/` folder is ignored by git: **never commit this file.**

## 2. Create the sheet

1. Create a new Google Sheet (for example «دفترجي – سجل الدفتر»).
2. Press **Share** and add the service account's email (it looks like `daftarji@<project>.iam.gserviceaccount.com`, and is also in the JSON file as `client_email`) as **Editor**.
3. Copy the sheet ID from its URL: `https://docs.google.com/spreadsheets/d/<THIS PART>/edit`.

## 3. Fill in `.env`

```
GOOGLE_SHEET_ID=<the ID>
GOOGLE_SERVICE_ACCOUNT_FILE=secrets/google-service-account.json
```

## 4. Try it

```bash
.venv/bin/python -m daftarji.cli sync-sheet
```

The sheet gets a balances tab for each shop. Then start the server, close a month, and press «✅ اعتمد الكل». Daftarji replies «📊 سجّلت … حركة على جوجل شيت» with the link, and the rows appear in «السجل».

## On Render (the live site)

The key file must not go in the repo. Render keeps it as a **Secret File** instead:

1. Render → your `daftarji` service → **Environment** → **Secret Files** → **Add Secret File**.
   File name: `google-service-account.json`. Contents: paste the whole JSON file. Save.
2. In the same page, add two environment variables:
   - `GOOGLE_SHEET_ID` = the sheet ID
   - `GOOGLE_SERVICE_ACCOUNT_FILE` = `/etc/secrets/google-service-account.json`
3. Save and let it redeploy. On start, Daftarji writes every shop's balances to the sheet, and the site header shows «📊 جوجل شيت».

## For the judges

To let judges check the sheet without editing it, share it as **Anyone with the link → Viewer** and put the link in the README. The sheet only ever contains synthetic data.
