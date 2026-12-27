# KANHAIYA PRO LIKE BOT v5 (Region-Wise JSON + Vercel Webhook)

## Server-Wise Account Files (GitHub Auto-Load)
Create separate JSON files for each Free Fire server right inside your GitHub repository:
- `accounts.ind.json` — India (`IND`)
- `accounts.bd.json` — Bangladesh (`BD`)
- `accounts.br.json` — Brazil (`BR`)
- `accounts.sg.json` — Singapore (`SG`)
- Any other server works automatically: `accounts.pk.json`, `accounts.id.json`, `accounts.vn.json`, `accounts.me.json`, etc. (both `accounts.<reg>.json` and `account.<reg>.json` are supported!)
- `accounts.json` — Fallback default file.

Format inside each file:
```json
[
  {"uid": "1234567890", "password": "YOUR_PASSWORD_1"},
  {"uid": "9876543210", "password": "YOUR_PASSWORD_2"}
]
```

## Usage
- `/like TARGET_UID IND` — Picks an account from `accounts.ind.json` automatically
- `/like TARGET_UID BD` — Picks an account from `accounts.bd.json` automatically
- `/bulk TARGET_UID IND` — Sends bulk likes using `accounts.ind.json`
- `/bulk TARGET_UID BD` — Sends bulk likes using `accounts.bd.json`
- `/autolike TARGET_UID IND` — Sets daily auto-like using `accounts.ind.json`
- `/accounts` — Shows how many accounts are loaded per server file
- `/setkey NEW_KEY` (or `🔑 Set API Key` button) — Updates API Key directly in the bot (no code edit needed)

## Vercel Setup
1. Upload all files to a **Private** GitHub repo.
2. Import into Vercel and set Environment Variables:
   - `BOT_TOKEN`
   - `UPSTASH_REDIS_REST_URL`
   - `UPSTASH_REDIS_REST_TOKEN`
   - *(Optional)* `OWNER_ID`, `API_BASE_URL`, `API_KEY`
3. Open `https://YOUR-BOT-DOMAIN.vercel.app/health` to verify `region_files` counts.
4. Open `https://YOUR-BOT-DOMAIN.vercel.app/set_webhook` once in your browser.
5. Send `/start` on Telegram — first user automatically becomes Admin/Owner!
