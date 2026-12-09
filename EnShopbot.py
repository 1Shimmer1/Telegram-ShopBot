import asyncio
from datetime import datetime
from io import BytesIO
import json
import logging
import os
import re
from urllib.parse import quote

from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BufferedInputFile,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
)
from PIL import Image, ImageDraw, ImageFont

# Settings
from config import ADMIN_ID, BOT_TOKEN, CARD_NUMBER, CRYPTO_ADDRESS

try:
    from config import TON_ADDRESS
except ImportError:
    TON_ADDRESS = "UQD6Fh8GAqma3xwJ1UUKS0rrQv5Rwtfgm0Hp2vYk-rNgB9q6"

ADMIN_USERNAME = "unabx"

TON_USD_PRICE = 0.9      # 1 TON price in USD (1 TON = 0.9 USD)
WHOLESALE_MIN_QTY = 5    # Wholesale threshold (5+ accounts)
WHOLESALE_DISCOUNT = 10  # 10% discount per account on wholesale orders
AGED_MARKUP = 0.50       # Extra price in USD for aged & no-spamblock accounts

REVIEWS_CHANNEL_URL = "https://t.me/Otzovi_Shpesi"
REFERRAL_PERCENT = 10  # Referral cashback %

CRYPTO_QR_PATH = "crypto_qr.jpg"
TON_QR_PATH = "ton_qr.jpg"
TBANK_IMG_PATH = "tbank.png"
DB_FILE = "shop_data.json"

COUNTRIES = {
    "ng": {"name": "🔥 Nigeria [SALE]", "price": 1.25},
    "bd": {"name": "🔥 Bangladesh [SALE]", "price": 1.35},
    "us": {"name": "🔥 USA [SALE]", "price": 1.65},
    "ca": {"name": "🔥 Canada [SALE]", "price": 1.55},
    "in": {"name": "🇮🇳 India", "price": 1.25},
    "ph": {"name": "🇵🇭 Philippines", "price": 1.20},
    "id": {"name": "🇮🇩 Indonesia", "price": 1.30},
    "et": {"name": "🇪🇹 Ethiopia", "price": 1.10},
}

COUNTRY_ALIASES = {
    "ng": ["nigeria", "ng"],
    "bd": ["bangladesh", "bd"],
    "us": ["usa", "united states", "america", "us"],
    "ca": ["canada", "ca"],
    "in": ["india", "in"],
    "ph": ["philippines", "ph"],
    "id": ["indonesia", "id"],
    "et": ["ethiopia", "et"],
}

AGED_KEYWORDS = ["aged", "good", "clean", "no spam", "nospam", "warm"]

ACC_TYPES = {
    "rand": {"label": "🎲 Random (budget)", "short": "Random", "markup": 0.0},
    "aged": {"label": "🛡 Aged & No Spamblock", "short": "Aged + No SB", "markup": AGED_MARKUP},
}


logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


active_chats = {}
buyer_to_admin = {}
pending_orders = {}
custom_invoices = {}
order_counter = 100
invoice_counter = 500


class OrderStates(StatesGroup):
    waiting_for_quantity = State()
    waiting_for_review = State()
    waiting_for_make_items = State()


# Database

def load_db() -> dict:
    if os.path.exists(DB_FILE):
        with open(DB_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"users": {}}


def save_db(data: dict):
    with open(DB_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


db = load_db()


def get_user(user_id: int) -> dict:
    uid = str(user_id)
    if uid not in db["users"]:
        db["users"][uid] = {
            "balance": 0.0,
            "orders": 0,
            "referrer_id": None,
            "referrals": [],
            "earned_from_refs": 0.0,
            "history": [],
        }
        save_db(db)
    elif "history" not in db["users"][uid]:
        db["users"][uid]["history"] = []
        save_db(db)
    return db["users"][uid]


def get_base_unit_price(country_code: str, acc_type: str) -> float:
    return round(COUNTRIES[country_code]["price"] + ACC_TYPES[acc_type]["markup"], 2)


def calculate_order_price(
    unit_price: float, qty: int, force_wholesale: bool | None = None
) -> tuple[float, float, bool]:
    """Returns (total_usd, discounted_unit_usd, is_wholesale)."""
    is_wholesale = force_wholesale if force_wholesale is not None else (qty >= WHOLESALE_MIN_QTY)
    if is_wholesale:
        discounted_unit = round(unit_price * (1 - WHOLESALE_DISCOUNT / 100), 2)
        total_price = round(discounted_unit * qty, 2)
        return total_price, discounted_unit, True
    return round(unit_price * qty, 2), round(unit_price, 2), False


def calculate_ton_amount(total_usd: float) -> float:
    """Converts USD to TON using TON_USD_PRICE (1 TON = 0.9 USD)."""
    return round(total_usd / TON_USD_PRICE, 2)


def parse_custom_order(raw_text: str) -> tuple[list[dict], list[str]]:
    """
    Parses standard countries ('2 usa and 3 bangladesh aged') and custom countries with manual price:
    '2 germany (2.5)', '3 brazil - $1.80 good', '1 poland = 2.2'.
    """
    chunks = re.split(r"[\n,;+]+|\s+and\s+", raw_text.strip(), flags=re.IGNORECASE)
    parsed_items = []
    errors = []

    for chunk in chunks:
        part = chunk.strip()
        if not part:
            continue

        part_lower = part.lower()

        qty_match = re.match(r"^(\d+)\s*(?:acc\w*|pcs\.?)?\s*(.+)$", part, flags=re.IGNORECASE)
        if not qty_match:
            errors.append(f"«{part}» (specify quantity at the beginning, e.g. 2 Germany (2.5))")
            continue

        qty = int(qty_match.group(1))
        rest_text = qty_match.group(2).strip()
        if qty <= 0:
            errors.append(f"«{part}» (quantity must be greater than 0)")
            continue

        is_aged = any(kw in part_lower for kw in AGED_KEYWORDS)
        acc_type = "aged" if is_aged else "rand"

        manual_price = None
        price_match = re.search(
            r"(?:\(\s*\$?\s*(\d+(?:\.\d+)?)\s*(?:usd|\$)?\s*\)|[-=:]\s*\$?\s*(\d+(?:\.\d+)?)\s*(?:usd|\$)?|\$\s*(\d+(?:\.\d+)?)|\b(\d+(?:\.\d+)?)\s*(?:usd|\$))",
            rest_text,
            flags=re.IGNORECASE,
        )
        if price_match:
            manual_price = float(next(g for g in price_match.groups() if g is not None))

        found_code = None
        for code, aliases in COUNTRY_ALIASES.items():
            if any(re.search(rf"\b{re.escape(alias)}\b", part_lower) for alias in aliases):
                found_code = code
                break

        if found_code:
            base_unit = manual_price if manual_price is not None else get_base_unit_price(found_code, acc_type)
            parsed_items.append({
                "code": found_code,
                "country": COUNTRIES[found_code]["name"],
                "acc_type": acc_type,
                "acc_type_short": ACC_TYPES[acc_type]["short"],
                "qty": qty,
                "base_unit": round(base_unit, 2),
            })
        else:
            if manual_price is None:
                errors.append(
                    f"«{part}» (country not in catalog — specify unit price in USD, e.g. {qty} {rest_text} (2.5))"
                )
                continue

            clean_name = re.sub(
                r"(?:\(\s*\$?\s*\d+(?:\.\d+)?\s*(?:usd|\$)?\s*\)|[-=:]\s*\$?\s*\d+(?:\.\d+)?\s*(?:usd|\$)?|\$\s*\d+(?:\.\d+)?|\b\d+(?:\.\d+)?\s*(?:usd|\$))",
                "",
                rest_text,
                flags=re.IGNORECASE,
            )
            for kw in AGED_KEYWORDS + ["random", "budget", "accounts", "account"]:
                clean_name = re.sub(rf"\b{kw}\w*", "", clean_name, flags=re.IGNORECASE)
            clean_name = re.sub(r"\s+", " ", clean_name).strip(" -.,()")

            if not clean_name:
                errors.append(f"«{part}» (could not parse country name)")
                continue

            country_title = f"🌍 {clean_name[:1].upper() + clean_name[1:]}"
            parsed_items.append({
                "code": "custom",
                "country": country_title,
                "acc_type": acc_type,
                "acc_type_short": ACC_TYPES[acc_type]["short"],
                "qty": qty,
                "base_unit": round(manual_price, 2),
            })

    return parsed_items, errors


def build_custom_invoice(target_user_id: int, items: list[dict]) -> dict:
    total_qty = sum(item["qty"] for item in items)
    is_wholesale = total_qty >= WHOLESALE_MIN_QTY

    total_price = 0.0
    detailed_items = []
    summary_parts = []

    for item in items:
        item_total, final_unit, _ = calculate_order_price(item["base_unit"], item["qty"], force_wholesale=is_wholesale)
        total_price = round(total_price + item_total, 2)
        detailed_items.append({
            **item,
            "final_unit": final_unit,
            "item_total": item_total,
        })
        summary_parts.append(f"{item['country']} ({item['acc_type_short']}) x{item['qty']}")

    return {
        "target_user_id": target_user_id,
        "items": detailed_items,
        "total_qty": total_qty,
        "total_price": total_price,
        "is_wholesale": is_wholesale,
        "country_summary": " + ".join(summary_parts),
        "acc_type_summary": "Bundle Order" if len(detailed_items) > 1 else detailed_items[0]["acc_type_short"],
    }


# Receipt Generator (Pillow)

def _load_font(size: int, bold: bool = False):
    candidates = (
        ["arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]
        if bold
        else ["arial.ttf", "segoeui.ttf", "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _strip_emojis(text: str) -> str:
    cleaned = re.sub(r"[^\w\s\[\]\(\)\-\+\.,:/$%@#]", "", text)
    return re.sub(r"\s+", " ", cleaned).strip()


def generate_receipt_image(order_id: int, order: dict, date_str: str) -> BytesIO:
    width, height = 760, 860
    bg_color = (16, 19, 26)
    card_color = (25, 30, 41)
    border_color = (48, 56, 75)
    accent_color = (56, 189, 248)
    green_color = (34, 197, 94)
    text_main = (243, 244, 246)
    text_muted = (156, 163, 175)

    img = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(img)

    margin = 36
    draw.rounded_rectangle(
        [margin, margin, width - margin, height - margin],
        radius=26,
        fill=card_color,
        outline=border_color,
        width=2,
    )

    font_brand = _load_font(34, bold=True)
    font_sub = _load_font(20, bold=False)
    font_badge = _load_font(20, bold=True)
    font_label = _load_font(22, bold=False)
    font_val = _load_font(22, bold=True)
    font_total_lbl = _load_font(26, bold=True)
    font_total_val = _load_font(34, bold=True)

    draw.text((70, 68), "SHIMMER SHOP", fill=accent_color, font=font_brand)
    draw.text((70, 112), "Digital Purchase Receipt", fill=text_muted, font=font_sub)

    badge_x1, badge_y1, badge_x2, badge_y2 = 565, 72, 690, 118
    draw.rounded_rectangle([badge_x1, badge_y1, badge_x2, badge_y2], radius=12, fill=(20, 65, 42), outline=green_color, width=2)
    draw.text((598, 83), "PAID", fill=green_color, font=font_badge)

    y = 158
    for x in range(70, width - 70, 16):
        draw.line([(x, y), (x + 8, y)], fill=border_color, width=2)

    country_clean = _strip_emojis(order.get("country", "N/A"))
    if len(country_clean) > 28:
        country_clean = country_clean[:25] + "..."
    acc_type_clean = _strip_emojis(order.get("acc_type", "Standard"))
    pay_clean = _strip_emojis(order.get("pay_info", ""))
    buyer_clean = _strip_emojis(order.get("buyer_name", "Customer"))[:26]
    is_wholesale = order.get("is_wholesale", False)
    opt_text = f"Yes (-{WHOLESALE_DISCOUNT}%)" if is_wholesale else "No (retail)"

    rows = [
        ("Receipt ID:", f"#{order_id}"),
        ("Date & Time:", date_str),
        ("Customer:", buyer_clean),
        ("Item / Country:", country_clean),
        ("Category:", acc_type_clean),
        ("Quantity:", f"{order.get('qty', 1)} pcs"),
        ("Wholesale Discount:", opt_text),
        ("Payment Method:", pay_clean[:30]),
    ]

    y = 192
    for label, val in rows:
        draw.text((70, y), label, fill=text_muted, font=font_label)
        bbox = draw.textbbox((0, 0), val, font=font_val)
        val_w = bbox[2] - bbox[0]
        val_color = green_color if (label == "Wholesale Discount:" and is_wholesale) else text_main
        draw.text((width - 70 - val_w, y), val, fill=val_color, font=font_val)
        y += 54

    y += 14
    for x in range(70, width - 70, 16):
        draw.line([(x, y), (x + 8, y)], fill=border_color, width=2)

    y += 32
    draw.text((70, y + 6), "TOTAL PAID:", fill=text_main, font=font_total_lbl)
    total_str = f"${order.get('price', 0):.2f} USD"
    bbox = draw.textbbox((0, 0), total_str, font=font_total_val)
    total_w = bbox[2] - bbox[0]
    draw.text((width - 70 - total_w, y), total_str, fill=accent_color, font=font_total_val)

    draw.text((70, height - 92), "Thank you for your purchase! Support: @" + ADMIN_USERNAME, fill=text_muted, font=font_sub)

    buf = BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


# Keyboards

def get_main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🛒 Buy Accounts")],
            [KeyboardButton(text="👤 Profile"), KeyboardButton(text="📜 Order History")],
            [KeyboardButton(text="🤝 Referral"), KeyboardButton(text="⭐ Reviews")],
            [KeyboardButton(text="📋 Rules"), KeyboardButton(text="🆘 Support")],
        ],
        resize_keyboard=True,
    )


def get_countries_kb() -> InlineKeyboardMarkup:
    buttons = []
    row = []
    for code, data in COUNTRIES.items():
        btn_text = f"{data['name']} — from ${data['price']:.2f}"
        row.append(InlineKeyboardButton(text=btn_text, callback_data=f"country_{code}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)

    prefill_text = quote("Hello! Do you have {Your Country} in stock? Could you let me know the prices?")
    other_url = f"https://t.me/{ADMIN_USERNAME}?text={prefill_text}"
    buttons.append([InlineKeyboardButton(text="🌍 Other Countries (DM Admin)", url=other_url)])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_acc_type_kb(country_code: str) -> InlineKeyboardMarkup:
    base_price = COUNTRIES[country_code]["price"]
    aged_price = round(base_price + ACC_TYPES["aged"]["markup"], 2)
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"🛡 Aged & No SB — ${aged_price:.2f}/pc",
                    callback_data=f"type_{country_code}_aged",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"🎲 Random (budget) — ${base_price:.2f}/pc",
                    callback_data=f"type_{country_code}_rand",
                )
            ],
            [InlineKeyboardButton(text="⬅️ Back to Countries", callback_data="back_to_countries")],
        ]
    )


def get_payment_method_kb(
    country_code: str, acc_type: str, qty: int, user_balance: float, total_price: float
) -> InlineKeyboardMarkup:
    buttons = []

    if user_balance >= total_price:
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"🎁 Pay with Bonus Balance (${user_balance:.2f})",
                    callback_data=f"pay_bonus_{country_code}_{acc_type}_{qty}",
                )
            ]
        )
    buttons.extend([
        [
            InlineKeyboardButton(
                text="💎 Crypto (USDT / TON (Gram))",
                callback_data=f"crypto_menu_{country_code}_{acc_type}_{qty}",
            )
        ],
        [
            InlineKeyboardButton(
                text="💳 Bank Card",
                callback_data=f"pay_card_{country_code}_{acc_type}_{qty}",
            )
        ],
        [
            InlineKeyboardButton(
                text="⬅️ Change Quantity",
                callback_data=f"type_{country_code}_{acc_type}",
            )
        ],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_custom_payment_method_kb(inv_id: int, user_balance: float, total_price: float) -> InlineKeyboardMarkup:
    buttons = []
    if user_balance >= total_price:
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"🎁 Pay with Bonus Balance (${user_balance:.2f})",
                    callback_data=f"cpay_bonus_{inv_id}",
                )
            ]
        )
    buttons.extend([
        [InlineKeyboardButton(text="💎 Crypto (USDT / TON (Gram))", callback_data=f"ccrypto_{inv_id}")],
        [InlineKeyboardButton(text="💳 Bank Card", callback_data=f"cpay_card_{inv_id}")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_crypto_network_kb(country_code: str, acc_type: str, qty: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💵 USDT (BEP-20)", callback_data=f"pay_usdt_{country_code}_{acc_type}_{qty}")],
            [InlineKeyboardButton(text="💎 TON (Gram)", callback_data=f"pay_ton_{country_code}_{acc_type}_{qty}")],
            [InlineKeyboardButton(text="⬅️ Back to Payment Methods", callback_data=f"qty_{country_code}_{acc_type}_{qty}")],
        ]
    )


def get_custom_crypto_network_kb(inv_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💵 USDT (BEP-20)", callback_data=f"cpay_usdt_{inv_id}")],
            [InlineKeyboardButton(text="💎 TON (Gram)", callback_data=f"cpay_ton_{inv_id}")],
            [InlineKeyboardButton(text="⬅️ Back to Payment Methods", callback_data=f"cback_{inv_id}")],
        ]
    )


def get_confirm_pay_kb(country_code: str, acc_type: str, qty: int, method: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ I Have Paid", callback_data=f"paid_{method}_{country_code}_{acc_type}_{qty}")],
            [InlineKeyboardButton(text="❌ Cancel", callback_data="back_to_countries")],
        ]
    )


def get_custom_confirm_pay_kb(inv_id: int, method: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✅ I Have Paid", callback_data=f"cpaid_{method}_{inv_id}")],
            [InlineKeyboardButton(text="⬅️ Back to Payment Methods", callback_data=f"cback_{inv_id}")],
        ]
    )


# Admin /make command

@dp.message(Command("make"))
async def cmd_make_order(message: types.Message, command: CommandObject, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return

    args = command.args.strip() if command.args else ""
    if not args.isdigit():
        await message.answer(
            "⚠️ Please specify the buyer's numeric Telegram ID after the command.\n"
            "Example: <code>/make 123456789</code>",
            parse_mode="HTML",
        )
        return

    target_user_id = int(args)
    await state.set_state(OrderStates.waiting_for_make_items)
    await state.update_data(target_user_id=target_user_id)

    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Cancel Invoice", callback_data="cancel_make")]]
    )

    await message.answer(
        f"🛠 <b>Creating a Custom Invoice for User</b> <code>{target_user_id}</code>\n\n"
        "✍️ Enter the list of accounts to bill the user for:\n"
        "• Catalog countries automatically use their catalog price (defaults to «Random»; add «aged» or «good» for Aged + No SB).\n"
        "• <b>If a country is not in the catalog</b> — specify its unit price in USD in parentheses or after a dash.\n\n"
        "📌 <b>Examples:</b>\n"
        "• <code>2 usa and 3 bangladesh</code>\n"
        "• <code>2 Germany (2.5) and 3 Bangladesh aged</code>\n"
        "• <code>5 Brazil - $1.80 good</code>\n\n"
        f"🔥 <i>If total quantity reaches {WHOLESALE_MIN_QTY}+ pcs, a {WHOLESALE_DISCOUNT}% wholesale discount applies to the entire order!</i>",
        reply_markup=cancel_kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "cancel_make")
async def cancel_make_order(callback: types.CallbackQuery, state: FSMContext):
    if callback.from_user.id != ADMIN_ID:
        return
    await state.clear()
    await callback.message.edit_text("❌ Custom invoice creation canceled.")


@dp.message(OrderStates.waiting_for_make_items)
async def process_make_items(message: types.Message, state: FSMContext):
    if message.from_user.id != ADMIN_ID:
        return

    raw_text = message.text or ""
    parsed_items, errors = parse_custom_order(raw_text)

    if errors or not parsed_items:
        err_list = "\n".join(f"• {e}" for e in errors) if errors else "• Empty list"
        await message.answer(
            f"⚠️ <b>Could not parse part of the list:</b>\n{err_list}\n\n"
            "Valid examples:\n"
            "• <code>2 usa and 3 bangladesh</code>\n"
            "• <code>2 Germany (2.5) and 3 Poland - $2.10 aged</code>",
            parse_mode="HTML",
        )
        return

    data = await state.get_data()
    target_user_id = data["target_user_id"]
    await state.clear()

    global invoice_counter
    invoice_counter += 1
    inv_id = invoice_counter

    invoice = build_custom_invoice(target_user_id, parsed_items)
    custom_invoices[inv_id] = invoice

    buyer_data = get_user(target_user_id)

    items_lines = []
    for idx, it in enumerate(invoice["items"], 1):
        items_lines.append(
            f"{idx}. <b>{it['country']}</b> — <i>{it['acc_type_short']}</i> • <b>{it['qty']} pcs</b> "
            f"(${it['final_unit']:.2f}/pc = ${it['item_total']:.2f})"
        )
    items_block = "\n".join(items_lines)

    opt_note = (
        f"\n🔥 <b>{WHOLESALE_DISCOUNT}% wholesale discount applied!</b> (Total qty: {invoice['total_qty']} pcs)"
        if invoice["is_wholesale"]
        else f"\n📦 Total accounts: <b>{invoice['total_qty']} pcs</b>"
    )
    balance_note = (
        f"\n🎁 Your bonus balance: <b>${buyer_data['balance']:.2f}</b>"
        if buyer_data["balance"] > 0
        else ""
    )

    buyer_text = (
        f"📩 <b>You received a custom order invoice (Invoice #{inv_id}):</b>\n\n"
        f"{items_block}\n"
        f"{opt_note}\n"
        f"💰 <b>Total Due: ${invoice['total_price']:.2f}</b>{balance_note}\n\n"
        "Choose your preferred payment method below 👇"
    )

    try:
        await bot.send_message(
            target_user_id,
            buyer_text,
            reply_markup=get_custom_payment_method_kb(inv_id, buyer_data["balance"], invoice["total_price"]),
            parse_mode="HTML",
        )
        await message.answer(
            f"✅ <b>Invoice #{inv_id} sent to user</b> <code>{target_user_id}</code>!\n\n"
            f"{items_block}\n"
            f"{opt_note}\n"
            f"💰 Total: <b>${invoice['total_price']:.2f}</b>",
            parse_mode="HTML",
        )
    except Exception as e:
        custom_invoices.pop(inv_id, None)
        await message.answer(
            f"❌ <b>Failed to message user</b> <code>{target_user_id}</code>.\n"
            f"Reason: user hasn't started the bot or blocked it.\n<code>{e}</code>",
            parse_mode="HTML",
        )


# Custom Invoice Callbacks

@dp.callback_query(F.data.startswith("cback_"))
async def custom_back_to_methods(callback: types.CallbackQuery):
    inv_id = int(callback.data.split("_")[1])
    invoice = custom_invoices.get(inv_id)
    if not invoice:
        await callback.answer("❌ This invoice has expired.", show_alert=True)
        return

    buyer_data = get_user(callback.from_user.id)
    items_lines = [
        f"{idx}. <b>{it['country']}</b> — <i>{it['acc_type_short']}</i> • <b>{it['qty']} pcs</b> (${it['item_total']:.2f})"
        for idx, it in enumerate(invoice["items"], 1)
    ]
    opt_note = f"\n🔥 <b>{WHOLESALE_DISCOUNT}% wholesale discount</b>" if invoice["is_wholesale"] else ""

    await callback.message.edit_text(
        f"📩 <b>Custom Order (Invoice #{inv_id}):</b>\n\n"
        + "\n".join(items_lines)
        + f"\n{opt_note}\n💰 <b>Total Due: ${invoice['total_price']:.2f}</b>\n\n"
        "Choose a payment method:",
        reply_markup=get_custom_payment_method_kb(inv_id, buyer_data["balance"], invoice["total_price"]),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("ccrypto_"))
async def custom_crypto_menu(callback: types.CallbackQuery):
    inv_id = int(callback.data.split("_")[1])
    invoice = custom_invoices.get(inv_id)
    if not invoice:
        await callback.answer("❌ This invoice has expired.", show_alert=True)
        return

    await callback.message.edit_text(
        f"💎 <b>Crypto Payment (Invoice #{inv_id})</b>\n\n"
        f"📦 Total items: <b>{invoice['total_qty']} pcs</b>\n"
        f"💰 Amount: <b>${invoice['total_price']:.2f}</b>\n\n"
        "Select a coin / network:",
        reply_markup=get_custom_crypto_network_kb(inv_id),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("cpay_"))
async def custom_pay_method(callback: types.CallbackQuery):
    global order_counter
    _, method, inv_id_str = callback.data.split("_")
    inv_id = int(inv_id_str)
    invoice = custom_invoices.get(inv_id)
    if not invoice:
        await callback.answer("❌ This invoice has expired.", show_alert=True)
        return

    user = callback.from_user
    total_price = invoice["total_price"]

    if method == "bonus":
        user_data = get_user(user.id)
        if user_data["balance"] < total_price:
            await callback.answer("❌ Insufficient bonus balance!", show_alert=True)
            return

        custom_invoices.pop(inv_id, None)
        user_data["balance"] = round(user_data["balance"] - total_price, 2)
        save_db(db)

        order_counter += 1
        order_id = order_counter
        opt_tag = " [BULK -10%]" if invoice["is_wholesale"] else ""
        pay_info = f"Bonus (${total_price:.2f}){opt_tag}"

        pending_orders[order_id] = {
            "buyer_id": user.id,
            "buyer_name": user.full_name,
            "buyer_username": f"@{user.username}" if user.username else "no username",
            "country": invoice["country_summary"],
            "acc_type": invoice["acc_type_summary"],
            "qty": invoice["total_qty"],
            "price": total_price,
            "is_wholesale": invoice["is_wholesale"],
            "is_bonus": True,
            "pay_info": pay_info,
        }

        await callback.message.delete()
        await callback.message.answer(
            f"✅ <b>Bonus payment successful!</b> (${total_price:.2f} deducted for {invoice['total_qty']} pcs)\n\n"
            "⏳ <b>Your order is being processed. Please wait for an operator to connect!</b> 🔄",
            parse_mode="HTML",
        )

        admin_kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="💬 Connect to Buyer", callback_data=f"connect_{order_id}")],
                [InlineKeyboardButton(text="❌ Cancel & Refund Bonus", callback_data=f"reject_{order_id}")],
            ]
        )
        await bot.send_message(
            ADMIN_ID,
            f"🚨 <b>NEW ORDER #{order_id} (INVOICE #{inv_id} • BONUS)</b>\n\n"
            f"👤 Buyer: {user.full_name} ({pending_orders[order_id]['buyer_username']})\n"
            f"🆔 ID: <code>{user.id}</code>\n"
            f"📦 Items: <b>{invoice['country_summary']}</b> ({invoice['total_qty']} pcs total)\n"
            f"💳 Payment: <b>{pay_info}</b>",
            reply_markup=admin_kb,
            parse_mode="HTML",
        )
        return

    await callback.message.delete()

    if method == "usdt":
        caption = (
            f"💵 <b>Crypto Payment (USDT BEP-20) — Invoice #{inv_id}</b>\n\n"
            f"📦 Items: <b>{invoice['country_summary']}</b>\n"
            f"💰 Amount to send: <code>{total_price:.2f}</code> <b>USDT</b>\n"
            f"🌐 Network: <b>BNB Smart Chain (BEP-20)</b>\n\n"
            f"📋 Wallet address (tap to copy):\n"
            f"<code>{CRYPTO_ADDRESS}</code>\n\n"
            "⚠️ <i>After sending the payment, click «I Have Paid» below.</i>"
        )
        await callback.message.answer_photo(
            photo=FSInputFile(CRYPTO_QR_PATH),
            caption=caption,
            reply_markup=get_custom_confirm_pay_kb(inv_id, "usdt"),
            parse_mode="HTML",
        )

    elif method == "ton":
        ton_amount = calculate_ton_amount(total_price)
        caption = (
            f"💎 <b>Crypto Payment (TON (Gram)) — Invoice #{inv_id}</b>\n\n"
            f"📦 Items: <b>{invoice['country_summary']}</b>\n"
            f"💰 Amount to send: <code>{ton_amount}</code> <b>TON</b> (≈ ${total_price:.2f} | rate 1 TON = ${TON_USD_PRICE})\n"
            f"🌐 Network: <b>The Open Network (TON)</b>\n\n"
            f"📋 Wallet address (tap to copy):\n"
            f"<code>{TON_ADDRESS}</code>\n\n"
            "⚠️ <i>After sending the payment, click «I Have Paid» below.</i>"
        )
        await callback.message.answer_photo(
            photo=FSInputFile(TON_QR_PATH),
            caption=caption,
            reply_markup=get_custom_confirm_pay_kb(inv_id, "ton"),
            parse_mode="HTML",
        )

    elif method == "card":
        caption = (
            f"💳 <b>Bank Card Payment — Invoice #{inv_id}</b>\n\n"
            f"📦 Items: <b>{invoice['country_summary']}</b>\n"
            f"💰 Amount to transfer: <code>${total_price:.2f}</code> <b>USD</b>\n\n"
            f"🏦 Recipient Bank: <b>T-Bank</b>\n"
            f"🔢 Card Number (tap to copy):\n"
            f"<code>{CARD_NUMBER}</code>\n\n"
            "⚠️ <i>After transferring, click «I Have Paid» below.</i>"
        )
        await callback.message.answer_photo(
            photo=FSInputFile(TBANK_IMG_PATH),
            caption=caption,
            reply_markup=get_custom_confirm_pay_kb(inv_id, "card"),
            parse_mode="HTML",
        )


@dp.callback_query(F.data.startswith("cpaid_"))
async def custom_confirm_payment(callback: types.CallbackQuery):
    global order_counter
    _, method, inv_id_str = callback.data.split("_")
    inv_id = int(inv_id_str)
    invoice = custom_invoices.pop(inv_id, None)
    if not invoice:
        await callback.answer("❌ This invoice has already been paid or expired.", show_alert=True)
        return

    user = callback.from_user
    total_price = invoice["total_price"]

    order_counter += 1
    order_id = order_counter

    if method == "usdt":
        pay_info = f"USDT BEP-20 ({total_price:.2f} USDT)"
    elif method == "ton":
        ton_amount = calculate_ton_amount(total_price)
        pay_info = f"TON (Gram) ({ton_amount} TON)"
    else:
        pay_info = f"Bank Card (${total_price:.2f})"

    pending_orders[order_id] = {
        "buyer_id": user.id,
        "buyer_name": user.full_name,
        "buyer_username": f"@{user.username}" if user.username else "no username",
        "country": invoice["country_summary"],
        "acc_type": invoice["acc_type_summary"],
        "qty": invoice["total_qty"],
        "price": total_price,
        "is_wholesale": invoice["is_wholesale"],
        "is_bonus": False,
        "pay_info": pay_info,
    }

    await callback.message.delete()
    await callback.message.answer(
        "⏳ <b>Your payment is being verified. Please wait for an operator to connect!</b> 🔄\n\n"
        "<i>Once confirmed, an operator will message you right here to deliver your accounts.</i>",
        parse_mode="HTML",
    )

    opt_tag = " [BULK -10%]" if invoice["is_wholesale"] else ""
    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💬 Connect to Buyer", callback_data=f"connect_{order_id}")],
            [InlineKeyboardButton(text="❌ Reject Payment", callback_data=f"reject_{order_id}")],
        ]
    )
    await bot.send_message(
        ADMIN_ID,
        f"🚨 <b>NEW ORDER #{order_id} (INVOICE #{inv_id})</b>\n\n"
        f"👤 Buyer: {user.full_name} ({pending_orders[order_id]['buyer_username']})\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"📦 Items: <b>{invoice['country_summary']}</b> ({invoice['total_qty']} pcs total){opt_tag}\n"
        f"💳 Payment: <b>{pay_info}</b>",
        reply_markup=admin_kb,
        parse_mode="HTML",
    )


# Main Menu & Navigation

@dp.message(CommandStart())
async def cmd_start(message: types.Message, command: CommandObject, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    is_new_user = str(user_id) not in db["users"]
    user_data = get_user(user_id)

    args = command.args
    if is_new_user and args and args.startswith("ref_"):
        try:
            ref_id = int(args.split("_")[1])
            if ref_id != user_id and str(ref_id) in db["users"]:
                user_data["referrer_id"] = ref_id
                referrer_data = get_user(ref_id)
                if user_id not in referrer_data["referrals"]:
                    referrer_data["referrals"].append(user_id)
                save_db(db)

                try:
                    await bot.send_message(
                        ref_id,
                        f"🎉 <b>A new user registered via your referral link!</b>\n"
                        f"You will earn <b>{REFERRAL_PERCENT}%</b> bonus cashback from every purchase they make.",
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
        except ValueError:
            pass

    await message.answer(
        f"👋 Hello, <b>{message.from_user.first_name}</b>!\n\n"
        "Welcome to the clean Telegram accounts shop.\n"
        "Choose a country from the menu below 👇",
        reply_markup=get_main_menu(),
        parse_mode="HTML",
    )


@dp.message(F.text == "🛒 Buy Accounts")
async def show_countries(message: types.Message, state: FSMContext):
    await state.clear()
    get_user(message.from_user.id)
    await message.answer(
        "🌍 <b>Select an account country:</b>\n"
        "🔥 — <i>top-selling countries at discounted rates</i>\n"
        f"📦 <i>Wholesale {WHOLESALE_MIN_QTY}+ pcs — {WHOLESALE_DISCOUNT}% OFF every account!</i>",
        reply_markup=get_countries_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "back_to_countries")
async def back_to_countries(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await callback.message.delete()
    await callback.message.answer(
        "🌍 <b>Select an account country:</b>\n"
        f"📦 <i>Wholesale {WHOLESALE_MIN_QTY}+ pcs — {WHOLESALE_DISCOUNT}% OFF every account!</i>",
        reply_markup=get_countries_kb(),
        parse_mode="HTML",
    )


@dp.message(F.text == "📜 Order History")
async def purchase_history_btn(message: types.Message, state: FSMContext):
    await state.clear()
    user_data = get_user(message.from_user.id)
    history = user_data.get("history", [])

    if not history:
        await message.answer(
            "📭 <b>You don't have any completed orders yet.</b>\n"
            "Tap «🛒 Buy Accounts» to place your first order!",
            parse_mode="HTML",
        )
        return

    lines = ["📜 <b>Your Order History (last 10):</b>\n"]
    for item in reversed(history[-10:]):
        opt_str = f" (bulk -{WHOLESALE_DISCOUNT}%)" if item.get("is_wholesale") else ""
        lines.append(
            f"🧾 <b>Receipt #{item['order_id']}</b> | <i>{item['date']}</i>\n"
            f"├ Item: <b>{item['country']}</b> ({item['acc_type']}) — <b>{item['qty']} pcs</b>{opt_str}\n"
            f"└ Paid: <b>${item['price']:.2f}</b> • {item['pay_info']}\n"
        )

    await message.answer("\n".join(lines), parse_mode="HTML")


@dp.message(F.text == "🤝 Referral")
async def referral_btn(message: types.Message, state: FSMContext):
    await state.clear()
    user_id = message.from_user.id
    user_data = get_user(user_id)
    bot_info = await bot.get_me()
    ref_link = f"https://t.me/{bot_info.username}?start=ref_{user_id}"

    refs_count = len(user_data["referrals"])
    balance = user_data["balance"]
    total_earned = user_data["earned_from_refs"]

    share_text = quote("Clean Telegram accounts at great prices! Check out this shop:")
    share_url = f"https://t.me/share/url?url={quote(ref_link)}&text={share_text}"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📤 Share Referral Link", url=share_url)]]
    )

    await message.answer(
        f"🤝 <b>Referral Program</b>\n\n"
        f"Invite friends and earn <b>{REFERRAL_PERCENT}%</b> from every purchase they make!\n"
        f"You can use your bonus balance to pay up to <b>100%</b> of any order.\n\n"
        f"🔗 <b>Your personal link:</b>\n<code>{ref_link}</code>\n\n"
        f"👥 Invited friends: <b>{refs_count}</b>\n"
        f"💰 Current bonus balance: <b>${balance:.2f}</b>\n"
        f"📈 Total referral earnings: <b>${total_earned:.2f}</b>",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.message(F.text == "👤 Profile")
async def profile_btn(message: types.Message, state: FSMContext):
    await state.clear()
    user_data = get_user(message.from_user.id)
    await message.answer(
        f"👤 <b>Your Profile:</b>\n\n"
        f"🆔 ID: <code>{message.from_user.id}</code>\n"
        f"🎁 Bonus Balance: <b>${user_data['balance']:.2f}</b>\n"
        f"📦 Accounts Purchased: <b>{user_data['orders']}</b>\n"
        f"🧾 Completed Orders: <b>{len(user_data.get('history', []))}</b>\n"
        f"👥 Invited Friends: <b>{len(user_data['referrals'])}</b>",
        parse_mode="HTML",
    )


@dp.message(F.text == "🆘 Support")
async def support_btn(message: types.Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="👨‍💻 Contact Operator", url=f"https://t.me/{ADMIN_USERNAME}")]]
    )
    await message.answer(
        "For bulk orders, custom countries, or login assistance, message the admin directly:",
        reply_markup=kb,
    )


@dp.message(F.text == "📋 Rules")
async def rules_btn(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "📋 <b>Rules & Warranty:</b>\n\n"
        "1. Accounts are delivered manually via our operator (phone number + login code).\n"
        "2. Warranty is valid at the moment of code delivery and successful login.\n"
        "3. Always use clean proxies/VPN matching the account's country to prevent spamblock or session logouts.\n"
        "4. No refunds once the login code has been handed over.",
        parse_mode="HTML",
    )


@dp.message(F.text == "⭐ Reviews")
async def reviews_btn(message: types.Message, state: FSMContext):
    await state.clear()
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="📢 View Customer Reviews", url=REVIEWS_CHANNEL_URL)]]
    )
    await message.answer("Check out verified reviews from our customers below:", reply_markup=kb)


# Account Type, Quantity & Payment Flow

@dp.callback_query(F.data.startswith("country_"))
async def select_acc_type(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    code = callback.data.split("_")[1]
    country = COUNTRIES[code]

    await callback.message.edit_text(
        f"🏳️ Country: <b>{country['name']}</b>\n\n"
        "Select account tier:\n"
        "• <b>🛡 Aged & No Spamblock</b> — warmed-up accounts ready for immediate use\n"
        "• <b>🎲 Random (budget)</b> — low-cost option without age guarantee",
        reply_markup=get_acc_type_kb(code),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("type_"))
async def ask_quantity(callback: types.CallbackQuery, state: FSMContext):
    _, code, acc_type = callback.data.split("_")
    country = COUNTRIES[code]
    unit_price = get_base_unit_price(code, acc_type)
    wholesale_unit = round(unit_price * (1 - WHOLESALE_DISCOUNT / 100), 2)

    await state.set_state(OrderStates.waiting_for_quantity)
    await state.update_data(country_code=code, acc_type=acc_type)

    back_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="⬅️ Back to Tier Selection", callback_data=f"country_{code}")]]
    )

    await callback.message.edit_text(
        f"🏳️ Country: <b>{country['name']}</b>\n"
        f"📌 Tier: <b>{ACC_TYPES[acc_type]['label']}</b>\n"
        f"💵 Retail Price: <b>${unit_price:.2f}</b> / pc\n"
        f"🔥 <b>Wholesale ({WHOLESALE_MIN_QTY}+ pcs): ${wholesale_unit:.2f} / pc ({WHOLESALE_DISCOUNT}% OFF)</b>\n\n"
        "✍️ <b>Enter the quantity you want to buy</b> (e.g., <code>1</code> or <code>5</code>):",
        reply_markup=back_kb,
        parse_mode="HTML",
    )


@dp.message(OrderStates.waiting_for_quantity)
async def process_quantity_input(message: types.Message, state: FSMContext):
    text = message.text.strip() if message.text else ""
    if not text.isdigit() or int(text) <= 0:
        await message.answer(
            "⚠️ Please enter a valid positive number (e.g., <code>1</code>, <code>3</code>, or <code>5</code>):",
            parse_mode="HTML",
        )
        return

    qty = int(text)
    if qty > 1000:
        await message.answer("⚠️ For orders over 1,000 pcs, please contact support directly.")
        return

    data = await state.get_data()
    code = data["country_code"]
    acc_type = data["acc_type"]
    await state.clear()

    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, final_unit, is_wholesale = calculate_order_price(base_unit, qty)
    user_data = get_user(message.from_user.id)

    discount_note = (
        f"\n🔥 <b>{WHOLESALE_DISCOUNT}% wholesale discount applied!</b> (${final_unit:.2f} / pc)"
        if is_wholesale
        else f"\n💡 <i>Order {WHOLESALE_MIN_QTY}+ pcs to get {WHOLESALE_DISCOUNT}% OFF every account</i>"
    )
    balance_note = (
        f"\n🎁 Your bonus balance: <b>${user_data['balance']:.2f}</b>"
        if user_data["balance"] > 0
        else ""
    )

    await message.answer(
        f"🏳️ Country: <b>{country['name']}</b>\n"
        f"📌 Tier: <b>{ACC_TYPES[acc_type]['label']}</b>\n"
        f"📦 Quantity: <b>{qty} pcs</b>{discount_note}\n"
        f"💰 Total Due: <b>${total_price:.2f}</b>{balance_note}\n\n"
        "Select a payment method:",
        reply_markup=get_payment_method_kb(code, acc_type, qty, user_data["balance"], total_price),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("qty_"))
async def select_payment_method_back(callback: types.CallbackQuery):
    _, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, final_unit, is_wholesale = calculate_order_price(base_unit, qty)
    user_data = get_user(callback.from_user.id)

    discount_note = (
        f"\n🔥 <b>{WHOLESALE_DISCOUNT}% wholesale discount applied!</b> (${final_unit:.2f} / pc)"
        if is_wholesale
        else ""
    )
    balance_note = (
        f"\n🎁 Your bonus balance: <b>${user_data['balance']:.2f}</b>"
        if user_data["balance"] > 0
        else ""
    )

    await callback.message.edit_text(
        f"🏳️ Country: <b>{country['name']}</b>\n"
        f"📌 Tier: <b>{ACC_TYPES[acc_type]['label']}</b>\n"
        f"📦 Quantity: <b>{qty} pcs</b>{discount_note}\n"
        f"💰 Total Due: <b>${total_price:.2f}</b>{balance_note}\n\n"
        "Select a payment method:",
        reply_markup=get_payment_method_kb(code, acc_type, qty, user_data["balance"], total_price),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("crypto_menu_"))
async def select_crypto_network(callback: types.CallbackQuery):
    _, _, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, _, _ = calculate_order_price(base_unit, qty)

    await callback.message.edit_text(
        f"💎 <b>Crypto Payment</b>\n\n"
        f"🏳️ Item: <b>{country['name']}</b> | {ACC_TYPES[acc_type]['short']} ({qty} pcs)\n"
        f"💰 Amount: <b>${total_price:.2f}</b>\n\n"
        "Select a coin / network:",
        reply_markup=get_crypto_network_kb(code, acc_type, qty),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("pay_bonus_"))
async def pay_with_bonus(callback: types.CallbackQuery):
    global order_counter
    _, _, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, _, is_wholesale = calculate_order_price(base_unit, qty)
    user = callback.from_user
    user_data = get_user(user.id)

    if user_data["balance"] < total_price:
        await callback.answer("❌ Insufficient bonus balance!", show_alert=True)
        return

    user_data["balance"] = round(user_data["balance"] - total_price, 2)
    save_db(db)

    order_counter += 1
    order_id = order_counter
    opt_tag = " [BULK -10%]" if is_wholesale else ""
    pay_info = f"Bonus (${total_price:.2f}){opt_tag}"

    pending_orders[order_id] = {
        "buyer_id": user.id,
        "buyer_name": user.full_name,
        "buyer_username": f"@{user.username}" if user.username else "no username",
        "country": country["name"],
        "acc_type": ACC_TYPES[acc_type]["short"],
        "qty": qty,
        "price": total_price,
        "is_wholesale": is_wholesale,
        "is_bonus": True,
        "pay_info": pay_info,
    }

    await callback.message.delete()
    await callback.message.answer(
        f"✅ <b>Bonus payment successful!</b> (${total_price:.2f} deducted for {qty} pcs)\n\n"
        "⏳ <b>Your order is being processed. Please wait for an operator to connect!</b> 🔄\n"
        "<i>An operator will message you directly in this chat with your phone number & login code.</i>",
        parse_mode="HTML",
    )

    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💬 Connect to Buyer", callback_data=f"connect_{order_id}")],
            [InlineKeyboardButton(text="❌ Cancel & Refund Bonus", callback_data=f"reject_{order_id}")],
        ]
    )
    await bot.send_message(
        ADMIN_ID,
        f"🚨 <b>NEW ORDER #{order_id} (BONUS)</b>\n\n"
        f"👤 Buyer: {user.full_name} ({pending_orders[order_id]['buyer_username']})\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"🏳️ Item: <b>{country['name']} ({ACC_TYPES[acc_type]['short']}) — {qty} pcs</b>\n"
        f"💳 Payment: <b>{pay_info}</b>",
        reply_markup=admin_kb,
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("pay_usdt_"))
async def pay_usdt(callback: types.CallbackQuery):
    _, _, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, _, _ = calculate_order_price(base_unit, qty)

    caption = (
        f"💵 <b>Crypto Payment (USDT BEP-20)</b>\n\n"
        f"🏳️ Item: <b>{country['name']}</b> | {ACC_TYPES[acc_type]['short']} ({qty} pcs)\n"
        f"💰 Amount to send: <code>{total_price:.2f}</code> <b>USDT</b>\n"
        f"🌐 Network: <b>BNB Smart Chain (BEP-20)</b>\n\n"
        f"📋 Wallet address (tap to copy):\n"
        f"<code>{CRYPTO_ADDRESS}</code>\n\n"
        "⚠️ <i>After sending the payment, click «I Have Paid» below.</i>"
    )

    await callback.message.delete()
    photo = FSInputFile(CRYPTO_QR_PATH)
    await callback.message.answer_photo(
        photo=photo,
        caption=caption,
        reply_markup=get_confirm_pay_kb(code, acc_type, qty, "usdt"),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("pay_ton_"))
async def pay_ton(callback: types.CallbackQuery):
    _, _, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, _, _ = calculate_order_price(base_unit, qty)
    ton_amount = calculate_ton_amount(total_price)

    caption = (
        f"💎 <b>Crypto Payment (TON (Gram))</b>\n\n"
        f"🏳️ Item: <b>{country['name']}</b> | {ACC_TYPES[acc_type]['short']} ({qty} pcs)\n"
        f"💰 Amount to send: <code>{ton_amount}</code> <b>TON</b> (≈ ${total_price:.2f} | rate 1 TON = ${TON_USD_PRICE})\n"
        f"🌐 Network: <b>The Open Network (TON)</b>\n\n"
        f"📋 Wallet address (tap to copy):\n"
        f"<code>{TON_ADDRESS}</code>\n\n"
        "⚠️ <i>After sending the payment, click «I Have Paid» below.</i>"
    )

    await callback.message.delete()
    photo = FSInputFile(TON_QR_PATH)
    await callback.message.answer_photo(
        photo=photo,
        caption=caption,
        reply_markup=get_confirm_pay_kb(code, acc_type, qty, "ton"),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("pay_card_"))
async def pay_card(callback: types.CallbackQuery):
    _, _, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, _, _ = calculate_order_price(base_unit, qty)

    caption = (
        f"💳 <b>Bank Card Payment</b>\n\n"
        f"🏳️ Item: <b>{country['name']}</b> | {ACC_TYPES[acc_type]['short']} ({qty} pcs)\n"
        f"💰 Amount to transfer: <code>${total_price:.2f}</code> <b>USD</b>\n\n"
        f"🏦 Recipient Bank: <b>T-Bank</b>\n"
        f"🔢 Card Number (tap to copy):\n"
        f"<code>{CARD_NUMBER}</code>\n\n"
        "⚠️ <i>After transferring, click «I Have Paid» below.</i>"
    )

    await callback.message.delete()
    photo = FSInputFile(TBANK_IMG_PATH)
    await callback.message.answer_photo(
        photo=photo,
        caption=caption,
        reply_markup=get_confirm_pay_kb(code, acc_type, qty, "card"),
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("paid_"))
async def confirm_payment(callback: types.CallbackQuery):
    global order_counter
    _, method, code, acc_type, qty_str = callback.data.split("_")
    qty = int(qty_str)
    country = COUNTRIES[code]
    base_unit = get_base_unit_price(code, acc_type)
    total_price, _, is_wholesale = calculate_order_price(base_unit, qty)
    user = callback.from_user

    order_counter += 1
    order_id = order_counter

    if method == "usdt":
        pay_info = f"USDT BEP-20 ({total_price:.2f} USDT)"
    elif method == "ton":
        ton_amount = calculate_ton_amount(total_price)
        pay_info = f"TON (Gram) ({ton_amount} TON)"
    else:
        pay_info = f"Bank Card (${total_price:.2f})"

    pending_orders[order_id] = {
        "buyer_id": user.id,
        "buyer_name": user.full_name,
        "buyer_username": f"@{user.username}" if user.username else "no username",
        "country": country["name"],
        "acc_type": ACC_TYPES[acc_type]["short"],
        "qty": qty,
        "price": total_price,
        "is_wholesale": is_wholesale,
        "is_bonus": False,
        "pay_info": pay_info,
    }

    await callback.message.delete()
    await callback.message.answer(
        "⏳ <b>Your payment is being verified. Please wait for an operator to connect!</b> 🔄\n\n"
        "<i>Once confirmed, an operator will message you right here with your phone number & login code.</i>",
        parse_mode="HTML",
    )

    opt_tag = " [BULK -10%]" if is_wholesale else ""
    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💬 Connect to Buyer", callback_data=f"connect_{order_id}")],
            [InlineKeyboardButton(text="❌ Reject Payment", callback_data=f"reject_{order_id}")],
        ]
    )
    await bot.send_message(
        ADMIN_ID,
        f"🚨 <b>NEW ORDER #{order_id}</b>\n\n"
        f"👤 Buyer: {user.full_name} ({pending_orders[order_id]['buyer_username']})\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"🏳️ Item: <b>{country['name']} ({ACC_TYPES[acc_type]['short']}) — {qty} pcs</b>{opt_tag}\n"
        f"💳 Payment: <b>{pay_info}</b>",
        reply_markup=admin_kb,
        parse_mode="HTML",
    )


# Operator Bridge

@dp.callback_query(F.data.startswith("reject_"))
async def admin_reject_order(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    order_id = int(callback.data.split("_")[1])
    order = pending_orders.pop(order_id, None)
    if order:
        if order.get("is_bonus"):
            buyer_data = get_user(order["buyer_id"])
            buyer_data["balance"] = round(buyer_data["balance"] + order["price"], 2)
            save_db(db)
            msg_text = "❌ <b>Order canceled by admin.</b> Your bonus balance has been refunded."
        else:
            msg_text = "❌ <b>Payment not found.</b>\nIf you are sure you transferred the funds, please contact support."

        await bot.send_message(order["buyer_id"], msg_text, parse_mode="HTML")
        await callback.message.edit_text(callback.message.text + "\n\n❌ <b>ORDER REJECTED</b>", parse_mode="HTML")


@dp.callback_query(F.data.startswith("connect_"))
async def admin_connect_order(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    order_id = int(callback.data.split("_")[1])
    order = pending_orders.get(order_id)
    if not order:
        await callback.answer("Order is already closed or not found.", show_alert=True)
        return

    buyer_id = order["buyer_id"]
    active_chats[ADMIN_ID] = buyer_id
    buyer_to_admin[buyer_id] = ADMIN_ID

    finish_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="✅ Complete Deal", callback_data=f"finish_{order_id}")]]
    )

    await callback.message.edit_text(
        callback.message.text + "\n\n🟢 <b>CONNECTED TO BUYER.</b>\n"
        "Type your messages right here — the bot will forward them to the buyer (send the phone number, then the code).",
        reply_markup=finish_kb,
        parse_mode="HTML",
    )

    await bot.send_message(
        buyer_id,
        "👨‍💻 <b>An operator has joined the chat!</b>\n"
        "You will receive your phone number shortly. Get your Telegram app ready and reply directly here 👇",
        parse_mode="HTML",
    )


@dp.callback_query(F.data.startswith("finish_"))
async def admin_finish_order(callback: types.CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    order_id = int(callback.data.split("_")[1])
    order = pending_orders.pop(order_id, None)

    buyer_id = active_chats.pop(ADMIN_ID, None)
    if buyer_id:
        buyer_to_admin.pop(buyer_id, None)
        buyer_data = get_user(buyer_id)
        now_str = datetime.now().strftime("%d.%m.%Y %H:%M")

        if order:
            buyer_data["orders"] += order.get("qty", 1)
            buyer_data.setdefault("history", []).append({
                "order_id": order_id,
                "date": now_str,
                "country": order["country"],
                "acc_type": order.get("acc_type", "Standard"),
                "qty": order.get("qty", 1),
                "price": order["price"],
                "is_wholesale": order.get("is_wholesale", False),
                "pay_info": order["pay_info"],
            })
        else:
            buyer_data["orders"] += 1

        ref_id = buyer_data.get("referrer_id")
        if ref_id and order and not order.get("is_bonus"):
            reward = round(order["price"] * (REFERRAL_PERCENT / 100), 2)
            ref_data = get_user(ref_id)
            ref_data["balance"] = round(ref_data["balance"] + reward, 2)
            ref_data["earned_from_refs"] = round(ref_data["earned_from_refs"] + reward, 2)

            try:
                await bot.send_message(
                    ref_id,
                    f"💸 <b>Referral Reward!</b>\n\n"
                    f"Your referral completed a purchase. You earned: <b>+${reward:.2f}</b> ({REFERRAL_PERCENT}%)\n"
                    f"🎁 Current bonus balance: <b>${ref_data['balance']:.2f}</b>",
                    parse_mode="HTML",
                )
            except Exception:
                pass

        save_db(db)

        buyer_state = dp.fsm.get_context(bot=bot, chat_id=buyer_id, user_id=buyer_id)
        await buyer_state.set_state(OrderStates.waiting_for_review)

        skip_kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Skip", callback_data="skip_review")]]
        )

        if order:
            receipt_buf = generate_receipt_image(order_id, order, now_str)
            receipt_file = BufferedInputFile(receipt_buf.read(), filename=f"receipt_{order_id}.png")
            opt_caption = f" (Bulk -{WHOLESALE_DISCOUNT}%)" if order.get("is_wholesale") else " (Retail)"

            await bot.send_photo(
                buyer_id,
                photo=receipt_file,
                caption=(
                    f"🧾 <b>Your Receipt for Order #{order_id}</b>\n\n"
                    f"Purchased: <b>{order['country']}</b> ({order.get('acc_type', '')}) — <b>{order['qty']} pcs</b>\n"
                    f"Total Paid: <b>${order['price']:.2f}</b>{opt_caption}\n\n"
                    "✍️ Please leave a few words of feedback about our shop (it will be sent to the admin):"
                ),
                reply_markup=skip_kb,
                parse_mode="HTML",
            )
        else:
            await bot.send_message(
                buyer_id,
                "🎉 <b>Thank you for your purchase! The deal is complete.</b>\n\n"
                "✍️ Please leave a few words of feedback about our shop:",
                reply_markup=skip_kb,
                parse_mode="HTML",
            )

    await callback.message.edit_text(
        callback.message.text.replace("🟢 <b>CONNECTED TO BUYER.</b>", "🏁 <b>DEAL COMPLETED!</b>"),
        parse_mode="HTML",
    )


# Reviews & Chat Relay

@dp.callback_query(F.data == "skip_review")
async def skip_review(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    if callback.message.caption:
        await callback.message.edit_caption(
            caption=callback.message.caption.split("\n\n✍️")[0] + "\n\nThank you for your purchase! See you again 🤝",
            parse_mode="HTML",
        )
    else:
        await callback.message.edit_text("Thank you for your purchase! See you again 🤝")


@dp.message(OrderStates.waiting_for_review)
async def receive_review(message: types.Message, state: FSMContext):
    await state.clear()
    user = message.from_user
    username = f"@{user.username}" if user.username else "no username"

    await bot.send_message(
        ADMIN_ID,
        f"⭐ <b>NEW CUSTOMER REVIEW!</b>\n\n"
        f"👤 From: {user.full_name} ({username} | <code>{user.id}</code>)\n"
        f"💬 Review:\n<i>{message.text}</i>",
        parse_mode="HTML",
    )
    await message.answer("🙏 <b>Thank you for your review!</b> It has been sent to the admin.", parse_mode="HTML")


@dp.message()
async def relay_chat_messages(message: types.Message):
    user_id = message.from_user.id

    if user_id == ADMIN_ID and ADMIN_ID in active_chats:
        buyer_id = active_chats[ADMIN_ID]
        try:
            await bot.send_message(buyer_id, f"👨‍💻 <b>Operator:</b>\n{message.text}", parse_mode="HTML")
        except Exception as e:
            await message.answer(f"⚠️ Failed to deliver message: {e}")
        return

    if user_id in buyer_to_admin:
        admin_id = buyer_to_admin[user_id]
        await bot.send_message(
            admin_id,
            f"👤 <b>Buyer ({message.from_user.first_name}):</b>\n{message.text}",
            parse_mode="HTML",
        )


async def main():
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())