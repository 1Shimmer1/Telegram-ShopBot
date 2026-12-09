# Telegram-ShopBot

A lightweight Telegram shop bot built with Python (`aiogram 3`) for selling virtual numbers and Telegram accounts.

This is my second project, made for personal use (built ~50/50 with AI). Sharing it open-source — feel free to grab, customize, and use it however you like. Clean and simple code without heavy databases or unnecessary complexity.

### Features
- **Country Catalog:** Highlighted hot deals (`SALE`) + a direct DM button to contact the admin for unlisted countries.
- **Account Tiers:** Choose between budget **Random** accounts or warmed-up **Aged & No Spamblock** accounts.
- **Custom Quantities & Wholesale:** Manual quantity input with an automatic **10% bulk discount** applied to orders of 5+ accounts.
- **Multiple Payment Options:** Crypto (**USDT BEP-20** and **TON (Gram)** with automatic exchange rate conversion), bank card, or internal bonus balance.
- **Digital PNG Receipts & History:** Auto-generated receipt images (`Pillow`) sent upon deal completion, plus an **Order History** tab in the user menu.
- **Custom Admin Invoices (`/make <user_id>`):** Manually create and send custom bundle invoices to any user (including unlisted countries with custom pricing and automatic bulk discounts).
- **Operator Chat Bridge:** Live relay chat inside the bot so the operator can hand over phone numbers and login codes directly, followed by automated review collection.
- **Referral System:** 10% bonus cashback on referral purchases with local JSON storage (`shop_data.json`).

### Quick Start

1. **Install dependencies:**
   ```bash
   pip install aiogram Pillow

2.Create a config.py file next to EnShopbot.py and add your credentials:
BOT_TOKEN = "your_bot_token"
ADMIN_ID = 123456789
CRYPTO_ADDRESS = "your_usdt_bep20_address"
TON_ADDRESS = "your_ton_address"
CARD_NUMBER = "your_card_number"

3.Add payment images (crypto_qr.jpg, ton_qr.jpg, tbank.png) to the project folder and run:
python EnShopbot.py
