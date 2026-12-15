# Connect Daftarji to real WhatsApp (Meta WhatsApp Cloud API)

The simulator works without any of this. Do these steps only when you want the owner to talk to Daftarji from a real phone. Plan on 20–30 minutes, plus a wait for Meta to approve the reminder template.

## 1. Create the Meta app

1. Go to https://developers.facebook.com → **My Apps → Create app**. Choose the **Business** type, then add the **WhatsApp** product.
2. Open **WhatsApp → API Setup**. Meta gives you a free **test phone number** along with:
   - the **Phone number ID** → `WHATSAPP_PHONE_NUMBER_ID`
   - a **temporary access token**, which expires after 24 hours → `WHATSAPP_TOKEN`
3. Under **To**, add the phones that may receive messages (the test number allows up to 5):
   - the shop owner's phone (for example Majd's)
   - one more phone to play "the customer" in the demo
4. Open **App settings → Basic → App secret** and copy it → `WHATSAPP_APP_SECRET`.

## 2. Fill in `.env`

Never paste these values into chat or commit them to git.

```
WHATSAPP_TOKEN=...
WHATSAPP_PHONE_NUMBER_ID=...
WHATSAPP_APP_SECRET=...
WHATSAPP_VERIFY_TOKEN=pick-any-long-random-text
WHATSAPP_OWNER_PHONES=yasmine=9627XXXXXXXX
WHATSAPP_TEST_CUSTOMER_PHONE=9627YYYYYYYY
```

- `WHATSAPP_OWNER_PHONES` links each shop to its owner's number, written in international format without "+".
- Only those numbers can command the agent. Messages from any other number are ignored.
- `WHATSAPP_TEST_CUSTOMER_PHONE` receives **every** customer reminder. The synthetic customers have invented numbers that might belong to real people, so Daftarji never messages them. If you leave this setting empty, reminders appear only in the simulator.

## 3. Make the webhook reachable

Meta must be able to reach your laptop over HTTPS. Use a tunnel:

```bash
.venv/bin/python -m daftarji.cli serve
cloudflared tunnel --url http://localhost:8000   # or: ngrok http 8000
```

Then go to **WhatsApp → Configuration → Webhook → Edit**:

- **Callback URL:** `https://<your-tunnel>/webhook`
- **Verify token:** the same value as `WHATSAPP_VERIFY_TOKEN`
- Click **Verify and save**, then **subscribe** to the `messages` field.

## 4. Create the reminder template

WhatsApp only allows a business to start a conversation with a customer using a template that Meta has approved. Go to **WhatsApp Manager → Message templates → Create**:

- **Name:** `daftarji_reminder`
- **Category:** Utility
- **Language:** Arabic (`ar`)
- **Body:**

```
مرحبا {{1}}، معك دفترجي من {{2}}. حابّين نذكّرك بلطف إنه على الحساب {{3}} د.أ من تاريخ {{4}}. إذا حوّلت عالكليك ابعتلنا صورة التحويل ونصلّح الحساب. يعطيك العافية
```

Daftarji fills in the variables with the customer's name, the shop, the amount and the date. The owner still approves every single reminder before it is sent.

## 5. Try it

From the owner's phone, send a message to the test number, for example «سكّرلي حساب تشرين». The approval cards arrive as WhatsApp messages with buttons. To send a bank statement, attach the CSV, Excel or PDF file from the bank's app as a document. Daftarji downloads it from Meta, reads it, and replies with the matches. Only the registered owner number can do this, and Daftarji only downloads from Meta's own servers. The same conversation also shows in the simulator at http://127.0.0.1:8000, and its header says «واتساب متصل».

## Rules to know

| Rule | What it means for Daftarji |
|---|---|
| **24-hour window** | Daftarji can only send normal messages to the owner within 24 hours of the owner's last message. The Saturday weekly review is sent by the business, so outside that window it would need its own template. For the demo, have the owner send any message first. |
| **Buttons** | At most 3 buttons per message, each title up to 20 characters. Daftarji already keeps to this. |
| **Token expiry** | The temporary token stops working after 24 hours. For longer use, create a System User token in Business Settings. |
| **Prices** | Messages the owner sends and Daftarji's replies inside the 24-hour window count as free service messages (1,000 a month). Reminder templates sent to customers are paid utility messages, at Meta's rate for the "Rest of Middle East" market. |
