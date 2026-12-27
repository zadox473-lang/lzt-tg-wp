# Revulet Digital Store Bot

Telegram marketplace bot for account store, live OTP, and manual stock delivery.

## Setup
python3 -m venv myenv
source myenv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill BOT_TOKEN, ADMIN_IDS, LZT_MARKET_TOKEN
python bot.py
