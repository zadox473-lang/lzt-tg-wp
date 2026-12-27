# Revulet Digital Store & LZT Market API Edition (4th Package)

## 1. Architecture & Target Parity (`@ToxicStoreApp` Layout + Official LZT Market API)

- **Clean `@ToxicStoreApp` User Experience (Zero Extra Bloat):**
  - Left-corner `/` menu commands: `/start`, `/balance`, `/recharge`, `/refer`, `/redeem`, `/cancel` (plus `/admin` scoped to `ADMIN_IDS`).
  - Dashboard 3×2 inline grid: `Store`, `Add Funds`, `Profile`, `Orders History`, `Support`, `Updates` (+ `Admin Panel` for owners).
  - Deposit flow (UPI QR 1 only): `Add Funds` / `/recharge` directly shows QR 1 → tap `I Have Paid` → enter amount (INR) → upload payment screenshot (photo or image file, optional caption/UTR) → confirm preview → admin receives screenshot with `Approve` / `Reject` buttons.
- **Store Hub (3 Services: `Market` · `Any OTP` · `Manual`):**
  - **Market (LZT Market Telegram):** High-risk notice gate → live multi-country catalog (`GET https://prod-api.lzt.market/telegram`) with `Filters`, `Search`, `Verify Live Status`, confirmation card, atomic debit + `POST /{id}/fast-buy`, encrypted credential delivery, `Get Login Code`, and `Reset Authorizations`.
  - **Any OTP (Live OTP):** Tiger-SMS live country grid, confirmation before pay, 5s OTP watcher, auto-refund on expiry.
  - **Manual (Admin-Added Numbers · Manual OTP):** Admin adds numbers/accounts via Admin Panel → `Manual Stock` (4-field quick or 8-field full format). Buying locks stock, creates a `PENDING` order, gives the buyer a `Contact Admin for OTP` button, and notifies admins with `Send OTP`, `Message Buyer`, `Mark Done`, and `Refund`.
- **Edit-in-Place Single Card & Cached Images:** Swaps `store_banner` and `qr1` using cached Telegram `file_id`s (or a directly uploaded QR 1 photo `file_id`) without deleting active cards or re-downloading images.
- **Admin Control Panel (`/admin`):** Clean 9-row panel matching all active features — `Pending Orders` (Any OTP & Manual OTP actions), `Pending Deposits` (with proof viewer & history), `Users`, `Lookup User`, `Order Lookup`, `Recent Orders`, `Any OTP Svcs` (with provider balance & cache clear), `Manual Stock`, `Add Manual #` (guided sub-panel: pick any service or custom app → country → price → 1 or bulk numbers), `Market (LZT)` diagnostics, `Rates & Margin`, `Broadcast`, `Stats & Report` (3-service breakdown + daily report), `Force Join`, `Settings` (QR 1, banners, limits, media cache, safety logs), `GitHub Backup`, `Admins`, and `Maintenance`.

## 2. Quick Start

```bash
cd revulet_lzt_market_bot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # Fill BOT_TOKEN, ADMIN_IDS, LZT_MARKET_TOKEN, SMS_API_KEY
python bot.py
```
