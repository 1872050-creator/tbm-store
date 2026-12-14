import os
import re
import io
import time
import base64
import asyncio
import logging
import requests
from PIL import Image
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://tbm-store.onrender.com").strip()


def load_supabase_credentials():
    url = ""
    key = ""
    for k in ("SB_URL", "SUPABASE_URL", "NEXT_PUBLIC_SUPABASE_URL", "VITE_SUPABASE_URL"):
        val = os.environ.get(k, "").strip()
        if val.startswith("http"):
            url = val.rstrip("/")
            break
    for k in ("SB_KEY", "SUPABASE_KEY", "SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_ANON_KEY", "NEXT_PUBLIC_SUPABASE_ANON_KEY"):
        val = os.environ.get(k, "").strip()
        if len(val) > 20:
            key = val
            break

    # Если в переменных Render не заданы — автоматически читаем из index.html рядом с bot.py
    if not url or not key:
        html_text = ""
        for path in ("index.html", os.path.join(os.path.dirname(__file__), "index.html")):
            if os.path.exists(path):
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        html_text = f.read()
                    break
                except Exception as e:
                    logging.error(f"Error reading {path}: {e}")
        if html_text:
            if not url:
                m_url = re.search(r"https://[a-z0-9-]+\.supabase\.co", html_text, re.IGNORECASE)
                if m_url:
                    url = m_url.group(0).rstrip("/")
            if not key:
                m_key = re.search(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", html_text)
                if m_key:
                    key = m_key.group(0)
    return url, key


SB_URL, SB_KEY = load_supabase_credentials()
logging.info(f"Supabase configured: url={bool(SB_URL)}, key={bool(SB_KEY)}")

ADMIN_IDS_RAW = os.environ.get("ADMIN_IDS", "").strip()
ADMIN_IDS = set()
for part in re.split(r"[,\s]+", ADMIN_IDS_RAW):
    if part.isdigit():
        ADMIN_IDS.add(int(part))


def is_admin(uid: int) -> bool:
    if not ADMIN_IDS:
        return True
    return uid in ADMIN_IDS


def sb_headers(prefer: str = "return=representation"):
    return {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


class AddProduct(StatesGroup):
    photo = State()
    title = State()
    brand = State()
    category = State()
    price = State()
    size = State()
    measurements = State()
    quality = State()
    condition = State()
    desc = State()


def main_kb(uid: int) -> ReplyKeyboardMarkup:
    rows = []
    if WEBAPP_URL.startswith("https://"):
        rows.append([KeyboardButton(text="🛍 Открыть TBM STORE", web_app=WebAppInfo(url=WEBAPP_URL))])
    if is_admin(uid):
        rows.append([KeyboardButton(text="➕ Добавить шмотку")])
        rows.append([KeyboardButton(text="📦 Товары / Отметить SOLD"), KeyboardButton(text="🆔 Мой ID")])
    else:
        rows.append([KeyboardButton(text="🆔 Мой ID")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def cancel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Отмена")]], resize_keyboard=True)


def categories_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Одежда"), KeyboardButton(text="Обувь")],
            [KeyboardButton(text="Рюкзаки"), KeyboardButton(text="Сумки")],
            [KeyboardButton(text="Аксессуары"), KeyboardButton(text="Головные уборы")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )


def quality_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Люкс 1:1 ✅"), KeyboardButton(text="Оригинал 100%")],
            [KeyboardButton(text="Топ качество"), KeyboardButton(text="Винтаж")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )


def condition_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Новое с бирками"), KeyboardButton(text="Новое (без бирок)")],
            [KeyboardButton(text="Отличное (9.5/10)"), KeyboardButton(text="Хорошее (8.5/10)")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )


def compress_image_bytes(raw_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes))
    if img.mode in ("RGBA", "P", "LA"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        bg.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    max_side = 900
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=78, optimize=True)
    return out.getvalue()


def upload_photo_permanent(jpg_bytes: bytes) -> str:
    # Сначала пробуем Supabase Storage (если есть публичный бакет)
    filename = f"item_{int(time.time() * 1000)}.jpg"
    for bucket in ("products", "images", "photos", "tbm"):
        try:
            upload_url = f"{SB_URL}/storage/v1/object/{bucket}/{filename}"
            headers = {
                "apikey": SB_KEY,
                "Authorization": f"Bearer {SB_KEY}",
                "Content-Type": "image/jpeg",
                "x-upsert": "true",
            }
            r = requests.post(upload_url, headers=headers, data=jpg_bytes, timeout=10)
            if r.status_code in (200, 201):
                pub_url = f"{SB_URL}/storage/v1/object/public/{bucket}/{filename}"
                chk = requests.head(pub_url, timeout=5)
                if chk.status_code == 200:
                    return pub_url
        except Exception:
            pass

    # Гарантированный резерв: постоянный Base64 Data URL прямо в БД (никогда не протухает)
    b64 = base64.b64encode(jpg_bytes).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if is_admin(uid):
        await message.answer(
            "👋 <b>Панель управления TBM STORE</b>\n\nВыберите действие на клавиатуре ниже:",
            parse_mode="HTML",
            reply_markup=main_kb(uid),
        )
    else:
        await message.answer(
            "👋 Добро пожаловать в <b>TBM STORE</b>!\nНажмите кнопку ниже, чтобы открыть каталог.",
            parse_mode="HTML",
            reply_markup=main_kb(uid),
        )


@dp.message(F.text.lower().contains("мой id") | Command("id"))
async def cmd_my_id(message: Message):
    await message.answer(
        f"🆔 Ваш Telegram ID: <code>{message.from_user.id}</code>",
        parse_mode="HTML",
        reply_markup=main_kb(message.from_user.id),
    )


@dp.message(F.text == "❌ Отмена")
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_kb(message.from_user.id))


@dp.message(F.text.lower().contains("добавить") | Command("add"))
async def start_add(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid):
        await message.answer(f"⛔ Нет доступа. Ваш ID: <code>{uid}</code>", parse_mode="HTML")
        return
    if not SB_URL or not SB_KEY:
        await message.answer("❌ Не найдены настройки базы Supabase (SB_URL / SB_KEY).")
        return
    await state.clear()
    await state.set_state(AddProduct.photo)
    await message.answer(
        "📸 <b>Шаг 1 из 10:</b> Отправьте <b>фотографию</b> товара:",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddProduct.photo, F.photo)
async def step_photo(message: Message, state: FSMContext):
    photo = message.photo[-1]
    file_info = await bot.get_file(photo.file_id)
    buf = io.BytesIO()
    await bot.download_file(file_info.file_path, buf)
    jpg_bytes = await asyncio.to_thread(compress_image_bytes, buf.getvalue())
    await state.update_data(jpg_bytes=jpg_bytes)
    await state.set_state(AddProduct.title)
    await message.answer("🏷 <b>Шаг 2 из 10:</b> Введите <b>название товара</b> (например: Худи Supreme Box Logo):", parse_mode="HTML")


@dp.message(AddProduct.photo)
async def step_photo_invalid(message: Message):
    await message.answer("Пожалуйста, отправьте именно <b>фотографию</b> (не файл и не текст).", parse_mode="HTML")


@dp.message(AddProduct.title)
async def step_title(message: Message, state: FSMContext):
    if not message.text:
        return
    await state.update_data(title=message.text.strip())
    await state.set_state(AddProduct.brand)
    await message.answer("✨ <b>Шаг 3 из 10:</b> Введите <b>бренд</b> (например: Supreme, Nike, Bape):", parse_mode="HTML")


@dp.message(AddProduct.brand)
async def step_brand(message: Message, state: FSMContext):
    if not message.text:
        return
    await state.update_data(brand=message.text.strip())
    await state.set_state(AddProduct.category)
    await message.answer(
        "📂 <b>Шаг 4 из 10:</b> Выберите <b>категорию</b> кнопкой или напишите свою:",
        parse_mode="HTML",
        reply_markup=categories_kb(),
    )


@dp.message(AddProduct.category)
async def step_category(message: Message, state: FSMContext):
    if not message.text:
        return
    await state.update_data(category=message.text.strip())
    await state.set_state(AddProduct.price)
    await message.answer(
        "💰 <b>Шаг 5 из 10:</b> Введите <b>цену в BYN</b> (только число, например: 185):",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddProduct.price)
async def step_price(message: Message, state: FSMContext):
    if not message.text:
        return
    digits = re.sub(r"[^0-9.]", "", message.text.replace(",", "."))
    if not digits:
        await message.answer("Введите цену числом, например: <code>185</code>", parse_mode="HTML")
        return
    price_val = int(float(digits)) if float(digits).is_integer() else float(digits)
    await state.update_data(price=price_val)
    await state.set_state(AddProduct.size)
    await message.answer("📏 <b>Шаг 6 из 10:</b> Введите <b>размер</b> (например: L, XL, 42 или One Size):", parse_mode="HTML")


@dp.message(AddProduct.size)
async def step_size(message: Message, state: FSMContext):
    if not message.text:
        return
    await state.update_data(size=message.text.strip())
    await state.set_state(AddProduct.measurements)
    await message.answer(
        "📐 <b>Шаг 7 из 10:</b> Введите <b>замеры</b> (или отправьте <code>-</code>, если без замеров):",
        parse_mode="HTML",
    )


@dp.message(AddProduct.measurements)
async def step_measurements(message: Message, state: FSMContext):
    if not message.text:
        return
    val = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(measurements=val)
    await state.set_state(AddProduct.quality)
    await message.answer(
        "💎 <b>Шаг 8 из 10:</b> Выберите <b>качество</b> кнопкой или напишите свой вариант:",
        parse_mode="HTML",
        reply_markup=quality_kb(),
    )


@dp.message(AddProduct.quality)
async def step_quality(message: Message, state: FSMContext):
    if not message.text:
        return
    await state.update_data(quality=message.text.strip())
    await state.set_state(AddProduct.condition)
    await message.answer(
        "🔎 <b>Шаг 9 из 10:</b> Выберите <b>состояние</b> кнопкой или напишите свой вариант:",
        parse_mode="HTML",
        reply_markup=condition_kb(),
    )


@dp.message(AddProduct.condition)
async def step_condition(message: Message, state: FSMContext):
    if not message.text:
        return
    await state.update_data(condition=message.text.strip())
    await state.set_state(AddProduct.desc)
    await message.answer(
        "📝 <b>Шаг 10 из 10:</b> Напишите <b>описание товара</b> (или отправьте <code>-</code> без описания):",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddProduct.desc)
async def step_desc(message: Message, state: FSMContext):
    if not message.text:
        return
    uid = message.from_user.id
    desc_val = "" if message.text.strip() == "-" else message.text.strip()
    data = await state.get_data()
    await state.clear()

    wait_msg = await message.answer("⏳ <b>Сохраняю товар на витрину...</b>", parse_mode="HTML", reply_markup=main_kb(uid))

    def save_to_supabase():
        img_url = upload_photo_permanent(data["jpg_bytes"])
        payload = {
            "title": data["title"],
            "brand": data["brand"],
            "category": data["category"],
            "price": data["price"],
            "size": data["size"],
            "measurements": data["measurements"],
            "quality": data["quality"],
            "condition": data["condition"],
            "desc": desc_val,
            "img": img_url,
            "status": "avail",
            "is_new": True,
        }
        r = requests.post(f"{SB_URL}/rest/v1/products", headers=sb_headers(), json=payload, timeout=15)
        if r.status_code not in (200, 201):
            # Если в таблице нет какой-то из новых колонок — пробуем без неё, чтобы товар точно добавился
            for opt_col in ("is_new", "measurements", "desc", "condition", "quality", "category"):
                if opt_col in r.text and opt_col in payload:
                    payload.pop(opt_col, None)
                    r = requests.post(f"{SB_URL}/rest/v1/products", headers=sb_headers(), json=payload, timeout=15)
                    if r.status_code in (200, 201):
                        break
        return r

    try:
        resp = await asyncio.to_thread(save_to_supabase)
        if resp.status_code in (200, 201):
            await wait_msg.edit_text(
                f"✅ <b>Товар добавлен на витрину!</b>\n\n"
                f"• <b>{data['title']}</b> ({data['brand']})\n"
                f"• Категория: {data['category']}\n"
                f"• Цена: <b>{data['price']} BYN</b> | Размер: {data['size']}\n"
                f"• Качество: {data['quality']} | Состояние: {data['condition']}",
                parse_mode="HTML",
            )
        else:
            await wait_msg.edit_text(f"❌ Ошибка сохранения в базу ({resp.status_code}):\n<code>{resp.text[:300]}</code>", parse_mode="HTML")
    except Exception as e:
        await wait_msg.edit_text(f"❌ Ошибка при сохранении: {e}")


@dp.message(F.text.lower().contains("товары") | F.text.lower().contains("sold"))
async def list_products(message: Message):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    if not SB_URL or not SB_KEY:
        await message.answer("❌ Не найдены настройки базы Supabase (SB_URL / SB_KEY).")
        return

    def fetch_items():
        return requests.get(
            f"{SB_URL}/rest/v1/products?select=id,title,brand,price,status&order=id.desc&limit=25",
            headers=sb_headers(),
            timeout=12,
        )

    try:
        r = await asyncio.to_thread(fetch_items)
        if r.status_code != 200:
            await message.answer(f"❌ Ошибка загрузки списка ({r.status_code}): {r.text[:250]}")
            return
        items = r.json()
        if not items:
            await message.answer("📭 В каталоге пока нет товаров.", reply_markup=main_kb(uid))
            return

        await message.answer(f"📦 <b>Последние товары ({len(items)} шт.):</b>", parse_mode="HTML")
        for it in items:
            pid = it["id"]
            st = it.get("status", "avail")
            st_badge = "✅ В наличии" if st == "avail" else "🔴 SOLD"
            toggle_text = "🔴 В SOLD" if st == "avail" else "✅ В наличие"
            toggle_to = "sold" if st == "avail" else "avail"

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text=toggle_text, callback_data=f"st:{pid}:{toggle_to}"),
                        InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del:{pid}"),
                    ]
                ]
            )
            await message.answer(
                f"<b>{it.get('title', 'Без названия')}</b> ({it.get('brand', '')})\n"
                f"Цена: <b>{it.get('price', 0)} BYN</b> | {st_badge}",
                parse_mode="HTML",
                reply_markup=kb,
            )
    except Exception as e:
        await message.answer(f"❌ Ошибка загрузки списка: {e}")


@dp.callback_query(F.data.startswith("st:"))
async def cb_toggle_status(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, pid, new_st = call.data.split(":")

    def patch_st():
        return requests.patch(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
            json={"status": new_st},
            timeout=10,
        )

    r = await asyncio.to_thread(patch_st)
    if r.status_code in (200, 204):
        st_badge = "✅ В наличии" if new_st == "avail" else "🔴 SOLD"
        toggle_text = "🔴 В SOLD" if new_st == "avail" else "✅ В наличие"
        toggle_to = "sold" if new_st == "avail" else "avail"
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=toggle_text, callback_data=f"st:{pid}:{toggle_to}"),
                    InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del:{pid}"),
                ]
            ]
        )
        base_txt = call.message.html_text.split("|")[0].strip()
        await call.message.edit_text(f"{base_txt} | {st_badge}", parse_mode="HTML", reply_markup=kb)
        await call.answer("Статус обновлён!")
    else:
        await call.answer(f"Ошибка: {r.status_code}", show_alert=True)


@dp.callback_query(F.data.startswith("del:"))
async def cb_delete_item(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    pid = call.data.split(":")[1]

    def del_item():
        return requests.delete(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
            timeout=10,
        )

    r = await asyncio.to_thread(del_item)
    if r.status_code in (200, 204):
        await call.message.edit_text("🗑 <i>Товар удалён из каталога.</i>", parse_mode="HTML")
        await call.answer("Удалено")
    else:
        await call.answer(f"Ошибка: {r.status_code}", show_alert=True)


async def handle_web(request):
    if os.path.exists("index.html"):
        return web.FileResponse("index.html")
    return web.Response(text="TBM STORE OK", status=200)


async def main():
    app = web.Application()
    app.router.add_get("/", handle_web)
    app.router.add_get("/index.html", handle_web)
    app.router.add_route("HEAD", "/", handle_web)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
