# Telegram Publisher + Freemium File-Store Bot

This project combines an admin publishing wizard, force-subscribe verification for free files, and Safaricom Daraja STK Push payments for paid files. Paid files are delivered only after a successful callback with `ResultCode == 0`.

## Files

- `bot.py`: aiogram 3 router, admin `/newpost` wizard, deep-link delivery, subscription gate, and payment input.
- `database.py`: PostgreSQL/Neon storage when `DATABASE_URL` is present, with local SQLite fallback.
- `mpesa.py`: Daraja OAuth token caching, phone normalization, password creation, and STK Push.
- `main.py`: FastAPI `/health`, `/mpesa/callback`, and concurrent Telegram polling.
- `keyboards.py`: inline keyboards.
- `render.yaml`: Render service definition.

## Run locally

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill in .env
python main.py
```

The local server listens on `http://127.0.0.1:8000`. For a temporary public callback URL:

```bash
ngrok http 8000
```

Set `CALLBACK_BASE_URL` to the HTTPS ngrok URL without a trailing slash, then restart the bot. Daraja will call `${CALLBACK_BASE_URL}/mpesa/callback`.

## Telegram setup

1. Create a bot with `@BotFather`, copy the token, and set `BOT_TOKEN` and `BOT_USERNAME`.
2. Create a public channel and set `PUBLIC_CHANNEL_ID` and `PUBLIC_CHANNEL_URL`. Add the bot as an administrator with permission to post and inspect members.
3. Create a private storage channel, add the bot as an administrator with permission to post, and set `STORAGE_CHANNEL_ID`. The bot copies uploaded files there and later copies them to buyers, so files are not stored on the Render filesystem.
4. Set `ADMIN_IDS` to a comma-separated list of Telegram numeric user IDs allowed to run `/newpost`.
5. Start the bot, send `/newpost` privately, and complete the wizard: file, preview or `/skip`, description, `FREE`/`PAID`, price if paid, and item code or `/autocode`.

## Daraja configuration

For Safaricom sandbox, set `MPESA_ENV=sandbox`, use the sandbox consumer key and secret, shortcode, passkey, and a publicly reachable HTTPS `CALLBACK_BASE_URL`. For production, set `MPESA_ENV=live` and replace all sandbox credentials with the live Daraja credentials. Never commit credentials or the `.env` file.

The STK Push uses the PayBill online transaction type and sends the user's normalized Kenyan number as `PartyA` and `PhoneNumber`. The callback handler is idempotent: a transaction is marked paid only once, preventing duplicate file delivery on repeated callbacks.

## Neon + Render deployment

1. Create a GitHub repository, then from this directory run:

   ```bash
   git init
   git add .
   git commit -m "Initial Telegram publisher bot"
   git branch -M main
   git remote add origin https://github.com/YOUR_USER/YOUR_REPO.git
   git push -u origin main
   ```

2. Create a free PostgreSQL project on Neon. Copy its pooled or direct connection string and ensure it begins with `postgresql://` (the code also accepts `postgres://`).
3. In Render, choose **New → Blueprint**, connect the GitHub repository, and apply `render.yaml`. Alternatively create a free Web Service manually with build command `pip install -r requirements.txt` and start command `uvicorn main:app --host 0.0.0.0 --port $PORT`.
4. In Render environment variables, set every `sync: false` value. Initially use `MPESA_ENV=sandbox`. Set `CALLBACK_BASE_URL` to the service URL, for example `https://telegram-publisher-bot.onrender.com`, with no trailing slash. Set `DATABASE_URL` to the Neon connection string.
5. Deploy and open `https://YOUR-SERVICE.onrender.com/health`. It must return `{"status":"ok"}`. Then configure the Daraja callback base URL to the same service URL through the environment variable and redeploy if needed.
6. After sandbox testing, replace the M-Pesa credentials and set `MPESA_ENV=live`. Do not use sandbox credentials in production.
7. Create an UptimeRobot HTTP monitor for `https://YOUR-SERVICE.onrender.com/health`, method GET, with a five-minute interval. This can reduce sleeping on free hosting, but it is not a contractual guarantee of 24/7 availability and does not replace a paid always-on service for critical sales.

## Important operational notes

Render's ephemeral filesystem is intentionally not used for user files. The database is persistent because production uses Neon/PostgreSQL. Local SQLite is only a development fallback. Telegram polling is used, so do not run two production instances with the same bot token at the same time. If the service restarts during a payment, Daraja's callback finds the pending transaction in Neon and can still deliver the file.
