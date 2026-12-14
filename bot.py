import os
import re
import json
import base64
import asyncio
import logging
from io import BytesIO

import aiohttp
from aiohttp import web
from PIL import Image

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# 1. Читаем переменные окружения + автоизвлечение из index.html
BOT_TOKEN = (os.getenv("BOT_TOKEN") or "").strip()

SB_URL = (
    os.getenv("SB_URL")
    or os.getenv("SUPABASE_URL")
    or os.getenv("NEXT_PUBLIC_SUPABASE_URL")
    or ""
).strip().rstrip("/")

SB_KEY = (
    os.getenv("SB_KEY")
    or os.getenv("SUPABASE_KEY")
    or os.getenv("SUPABASE_ANON_KEY")
    or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    or os.getenv("NEXT_PUBLIC_SUPABASE_ANON_KEY")
    or ""
).strip()

HTML_IMG_COL = ""

if os.path.exists("index.html"):
    try:
        with open("index.html", "r", encoding="utf-8", errors="ignore") as f:
            html_content = f.read()
        if not SB_URL:
            m_url = re.search(r"https://[a-zA-Z0-9\-]+\.supabase\.co", html_content)
            if m_url:
                SB_URL = m_url.group(0).rstrip("/")
        if not SB_KEY:
            m_key = re.search(r"eyJ[a-zA-Z0-9_\-]+\.[a-zA-Z0-9_\-]+\.[a-zA-Z0-9_\-]+", html_content)
            if m_key:
                SB_KEY = m_key.group(0)
        # Ищем, как в index.html читается колонка фото из строки базы (r.photo / r.image / r.img / r.pic и т.д.)
        m_img = re.search(r"\bimg\s*:\s*r\.([a-zA-Z0-9_]+)", html_content)
        if m_img:
            HTML_IMG_COL = m_img.group(1)
    except Exception as e:
        logging.error(f"Error reading index.html: {e}")

ADMIN_RAW = (os.getenv("ADMIN_IDS") or os.getenv("ADMIN_ID") or "").strip()
ADMIN_IDS = set()
for part in re.split(r"[,\s]+", ADMIN_RAW):
    if part.isdigit():
        ADMIN_IDS.add(int(part))

def is_admin(user_id: int) -> bool:
    if not ADMIN_IDS:
        return True
    return user_id in ADMIN_IDS

def sb_headers(prefer: str = "return=representation") -> dict:
    return {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
        "Prefer": prefer,
    }

class AddItem(StatesGroup):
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

def main_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="➕ Добавить шмотку")],
            [KeyboardButton(text="📦 Товары / Отметить SOLD"), KeyboardButton(text="🆔 Мой ID")],
        ],
        resize_keyboard=True,
    )

def cancel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Отмена")]],
        resize_keyboard=True,
    )

def category_kb() -> ReplyKeyboardMarkup:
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
            [KeyboardButton(text="Люкс 1:1 ✅"), KeyboardButton(text="Оригинал 💎")],
            [KeyboardButton(text="Топ качество"), KeyboardButton(text="Винтаж")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )

def condition_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Новое с бирками"), KeyboardButton(text="Новое (без бирок)")],
            [KeyboardButton(text="Отличное (9.5/10)"), KeyboardButton(text="Хорошее (8/10)")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )

def compress_to_base64(raw_bytes: bytes) -> str:
    img = Image.open(BytesIO(raw_bytes))
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")
    img.thumbnail((900, 900))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=78, optimize=True)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"

async def detect_products_schema(session: aiohttp.ClientSession) -> set:
    """Получает реальный список колонок таблицы products из OpenAPI схемы Supabase или из существующей строки."""
    cols = set()
    # 1. Пробуем OpenAPI схему PostgREST (работает даже если таблица пустая)
    try:
        async with session.get(
            f"{SB_URL}/rest/v1/",
            headers={
                "apikey": SB_KEY,
                "Authorization": f"Bearer {SB_KEY}",
                "Accept": "application/openapi+json",
            },
            timeout=aiohttp.ClientTimeout(total=10),
        ) as resp:
            if resp.status == 200:
                spec = await resp.json()
                props = (
                    spec.get("definitions", {})
                    .get("products", {})
                    .get("properties", {})
                )
                if not props:
                    props = (
                        spec.get("components", {})
                        .get("schemas", {})
                        .get("products", {})
                        .get("properties", {})
                    )
                if props:
                    cols.update(props.keys())
    except Exception as e:
        logging.warning(f"OpenAPI schema check failed: {e}")

    # 2. Если OpenAPI не отдал, пробуем взять ключи из 1 существующей строки
    if not cols:
        try:
            async with session.get(
                f"{SB_URL}/rest/v1/products?select=*&limit=1",
                headers=sb_headers(),
                timeout=aiohttp.ClientTimeout(total=10),
            ) as resp:
                if resp.status == 200:
                    rows = await resp.json()
                    if rows and isinstance(rows, list) and isinstance(rows[0], dict):
                        cols.update(rows[0].keys())
        except Exception as e:
            logging.warning(f"Row sample check failed: {e}")

    return cols

router = Router()

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if not is_admin(uid):
        await message.answer(
            f"👋 Добро пожаловать в <b>TBM STORE</b>!\n"
            f"Ваш Telegram ID: <code>{uid}</code>\n"
            f"Для доступа к добавлению товаров передайте этот ID администратору.",
            parse_mode="HTML",
        )
        return
    await message.answer(
        "👋 <b>Админ-панель TBM STORE</b>\n\n"
        "Выберите действие на клавиатуре ниже:",
        parse_mode="HTML",
        reply_markup=main_kb(),
    )

@router.message(F.text == "🆔 Мой ID")
async def cmd_my_id(message: Message):
    await message.answer(
        f"Ваш цифровой Telegram ID: <code>{message.from_user.id}</code>",
        parse_mode="HTML",
        reply_markup=main_kb(),
    )

@router.message(F.text == "❌ Отмена")
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_kb())

async def start_add_flow(message: Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid):
        await message.answer(f"⛔ Нет прав. Ваш ID: <code>{uid}</code>", parse_mode="HTML")
        return
    await state.clear()
    await state.set_state(AddItem.photo)
    await message.answer(
        "📸 <b>Шаг 1/10:</b> Отправьте фотографию товара:",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )

@router.message(Command("add"))
async def add_command_handler(message: Message, state: FSMContext):
    await start_add_flow(message, state)

@router.message(F.text.lower().contains("добавить"))
async def add_text_handler(message: Message, state: FSMContext):
    await start_add_flow(message, state)

@router.message(AddItem.photo, F.photo)
async def step_photo(message: Message, state: FSMContext, bot: Bot):
    wait_msg = await message.answer("⏳ Обрабатываю фото...")
    try:
        photo = message.photo[-1]
        file_info = await bot.get_file(photo.file_id)
        file_bytes_io = await bot.download_file(file_info.file_path)
        raw_bytes = file_bytes_io.read()
        data_url = await asyncio.to_thread(compress_to_base64, raw_bytes)
        await state.update_data(img=data_url)
        await state.set_state(AddItem.title)
        await wait_msg.edit_text(
            "✅ Фото готово!\n\n"
            "✍️ <b>Шаг 2/10:</b> Введите название товара (например: <i>Худи Balenciaga Tape</i>):",
            parse_mode="HTML",
        )
    except Exception as e:
        logging.error(f"Photo error: {e}")
        await wait_msg.edit_text(f"❌ Не удалось обработать фото: {e}\nПопробуйте отправить фото ещё раз:")

@router.message(AddItem.photo)
async def step_photo_invalid(message: Message):
    await message.answer("⚠️ Пожалуйста, отправьте именно <b>фотографию</b> (картинку).", parse_mode="HTML")

@router.message(AddItem.title, F.text)
async def step_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddItem.brand)
    await message.answer(
        "🏷 <b>Шаг 3/10:</b> Введите бренд (например: <i>Maison Margiela</i>, <i>Nike</i>, <i>Bape</i>):",
        parse_mode="HTML",
    )

@router.message(AddItem.brand, F.text)
async def step_brand(message: Message, state: FSMContext):
    await state.update_data(brand=message.text.strip())
    await state.set_state(AddItem.category)
    await message.answer(
        "📂 <b>Шаг 4/10:</b> Выберите категорию кнопкой ниже или напишите свою:",
        parse_mode="HTML",
        reply_markup=category_kb(),
    )

@router.message(AddItem.category, F.text)
async def step_category(message: Message, state: FSMContext):
    await state.update_data(category=message.text.strip())
    await state.set_state(AddItem.price)
    await message.answer(
        "💰 <b>Шаг 5/10:</b> Введите цену в BYN (только число, например: <code>185</code>):",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )

@router.message(AddItem.price, F.text)
async def step_price(message: Message, state: FSMContext):
    digits = re.sub(r"[^\d.]", "", message.text.replace(",", "."))
    if not digits:
        await message.answer("⚠️ Введите цену числом, например: <code>190</code>", parse_mode="HTML")
        return
    price_val = int(float(digits)) if float(digits).is_integer() else float(digits)
    await state.update_data(price=price_val)
    await state.set_state(AddItem.size)
    await message.answer(
        "📏 <b>Шаг 6/10:</b> Введите размер (например: <i>M</i>, <i>L</i>, <i>42 EU</i> или <i>One Size</i>):",
        parse_mode="HTML",
    )

@router.message(AddItem.size, F.text)
async def step_size(message: Message, state: FSMContext):
    await state.update_data(size=message.text.strip())
    await state.set_state(AddItem.measurements)
    await message.answer(
        "📐 <b>Шаг 7/10:</b> Введите замеры (или отправьте <code>-</code>, если замеры не нужны):",
        parse_mode="HTML",
    )

@router.message(AddItem.measurements, F.text)
async def step_measurements(message: Message, state: FSMContext):
    txt = message.text.strip()
    await state.update_data(measurements="" if txt == "-" else txt)
    await state.set_state(AddItem.quality)
    await message.answer(
        "💎 <b>Шаг 8/10:</b> Выберите качество кнопкой ниже или напишите свой вариант:",
        parse_mode="HTML",
        reply_markup=quality_kb(),
    )

@router.message(AddItem.quality, F.text)
async def step_quality(message: Message, state: FSMContext):
    await state.update_data(quality=message.text.strip())
    await state.set_state(AddItem.condition)
    await message.answer(
        "✨ <b>Шаг 9/10:</b> Выберите состояние кнопкой ниже или напишите свой вариант:",
        parse_mode="HTML",
        reply_markup=condition_kb(),
    )

@router.message(AddItem.condition, F.text)
async def step_condition(message: Message, state: FSMContext):
    await state.update_data(condition=message.text.strip())
    await state.set_state(AddItem.desc)
    await message.answer(
        "📝 <b>Шаг 10/10:</b> Введите описание товара (или отправьте <code>-</code>, чтобы пропустить):",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )

@router.message(AddItem.desc, F.text)
async def step_desc(message: Message, state: FSMContext):
    txt = message.text.strip()
    desc_val = "" if txt == "-" else txt
    data = await state.get_data()
    await state.clear()

    if not SB_URL or not SB_KEY:
        await message.answer(
            "❌ Ошибка конфигурации: не найдены адрес или ключ Supabase.",
            reply_markup=main_kb(),
        )
        return

    wait_msg = await message.answer("⏳ Публикую товар на витрину...")
    try:
        async with aiohttp.ClientSession() as session:
            real_cols = await detect_products_schema(session)
            logging.info(f"Detected products columns: {real_cols}, HTML_IMG_COL={HTML_IMG_COL}")

            # Определяем точное имя колонки для фото
            img_candidates = []
            if HTML_IMG_COL:
                img_candidates.append(HTML_IMG_COL)
            for c in ["photo", "image", "img", "photo_url", "image_url", "pic", "picture", "url", "src"]:
                if c not in img_candidates:
                    img_candidates.append(c)

            chosen_img_col = None
            if real_cols:
                for c in img_candidates:
                    if c in real_cols:
                        chosen_img_col = c
                        break
            if not chosen_img_col:
                chosen_img_col = HTML_IMG_COL or "photo"

            payload = {
                "title": data.get("title", "Товар"),
                "brand": data.get("brand", ""),
                "category": data.get("category", "Одежда"),
                "price": data.get("price", 0),
                "size": data.get("size", ""),
                "measurements": data.get("measurements", ""),
                "quality": data.get("quality", "Люкс 1:1 ✅"),
                "condition": data.get("condition", "Новое с бирками"),
                "desc": desc_val,
                "status": "avail",
                "is_new": True,
                chosen_img_col: data.get("img", ""),
            }

            # Если схема известна, оставляем только реально существующие в таблице колонки
            if real_cols:
                payload = {k: v for k, v in payload.items() if k in real_cols}

            # Цикл авто-исправления на случай если PostgREST пожалуется на конкретную колонку
            last_status = 0
            last_text = ""
            for attempt in range(8):
                async with session.post(
                    f"{SB_URL}/rest/v1/products",
                    headers=sb_headers(),
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=20),
                ) as resp:
                    last_status = resp.status
                    last_text = await resp.text()
                    if resp.status in (200, 201):
                        await wait_msg.delete()
                        await message.answer(
                            f"✅ <b>Товар успешно добавлен на витрину!</b>\n\n"
                            f"• <b>Название:</b> {data.get('title', '')}\n"
                            f"• <b>Бренд:</b> {data.get('brand', '')}\n"
                            f"• <b>Категория:</b> {data.get('category', '')}\n"
                            f"• <b>Цена:</b> {data.get('price', 0)} BYN\n"
                            f"• <b>Качество:</b> {data.get('quality', '')}\n"
                            f"• <b>Состояние:</b> {data.get('condition', '')}",
                            parse_mode="HTML",
                            reply_markup=main_kb(),
                        )
                        return

                    # Если PostgREST вернул PGRST204 ("Could not find the 'xyz' column")
                    m_bad_col = re.search(r"Could not find the '([^']+)' column", last_text)
                    if resp.status == 400 and m_bad_col:
                        bad_col = m_bad_col.group(1)
                        logging.warning(f"Column '{bad_col}' not found in DB, adjusting payload...")
                        val = payload.pop(bad_col, None)
                        # Если отвалилась колонка картинки, пробуем следующую из кандидатов
                        if bad_col in img_candidates and val is not None:
                            next_cols = [c for c in img_candidates if c != bad_col and c not in payload]
                            if next_cols:
                                payload[next_cols[0]] = val
                        continue
                    break

            await wait_msg.edit_text(
                f"❌ Ошибка сохранения в базу ({last_status}):\n<code>{last_text[:400]}</code>",
                parse_mode="HTML",
            )
            await message.answer("Вернулись в меню:", reply_markup=main_kb())
    except Exception as e:
        await wait_msg.edit_text(f"❌ Ошибка сети при сохранении: {e}")
        await message.answer("Вернулись в меню:", reply_markup=main_kb())

@router.message(F.text.contains("Товары"))
async def list_products(message: Message):
    uid = message.from_user.id
    if not is_admin(uid):
        await message.answer(f"⛔ Нет прав. Ваш ID: <code>{uid}</code>", parse_mode="HTML")
        return

    if not SB_URL or not SB_KEY:
        await message.answer("❌ Не найден адрес базы Supabase.")
        return

    try:
        url = f"{SB_URL}/rest/v1/products?select=id,title,brand,price,status&order=id.desc&limit=25"
        async with aiohttp.ClientSession() as session:
            async with session.get(
                url,
                headers=sb_headers(),
                timeout=aiohttp.ClientTimeout(total=15),
            ) as resp:
                if resp.status != 200:
                    err = await resp.text()
                    await message.answer(f"❌ Ошибка загрузки списка ({resp.status}): {err[:300]}")
                    return
                items = await resp.json()
    except Exception as e:
        await message.answer(f"❌ Ошибка загрузки списка: {e}")
        return

    if not items:
        await message.answer("📭 В каталоге пока нет товаров.", reply_markup=main_kb())
        return

    await message.answer(f"📦 <b>Последние товары в каталоге ({len(items)} шт.):</b>", parse_mode="HTML")
    for p in items:
        pid = p.get("id")
        st = p.get("status", "avail")
        st_label = "🟢 В наличии" if st == "avail" else "🔴 SOLD"
        toggle_btn = (
            InlineKeyboardButton(text="🔴 Отметить SOLD", callback_data=f"sold_{pid}")
            if st == "avail"
            else InlineKeyboardButton(text="🟢 Вернуть в наличие", callback_data=f"avail_{pid}")
        )
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [toggle_btn, InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del_{pid}")]
            ]
        )
        await message.answer(
            f"<b>{p.get('title', 'Без названия')}</b> ({p.get('brand', '')})\n"
            f"Цена: <b>{p.get('price', 0)} BYN</b> • {st_label}",
            parse_mode="HTML",
            reply_markup=kb,
        )

@router.callback_query(F.data.startswith(("sold_", "avail_", "del_")))
async def handle_item_action(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет прав", show_alert=True)
        return

    action, pid = call.data.split("_", 1)
    try:
        async with aiohttp.ClientSession() as session:
            if action == "del":
                async with session.delete(
                    f"{SB_URL}/rest/v1/products?id=eq.{pid}",
                    headers=sb_headers("return=minimal"),
                ) as resp:
                    if resp.status in (200, 204):
                        await call.message.edit_text("🗑 Товар удалён из каталога.")
                        await call.answer("Удалено")
                    else:
                        await call.answer(f"Ошибка удаления: {resp.status}", show_alert=True)
            else:
                new_status = "sold" if action == "sold" else "avail"
                async with session.patch(
                    f"{SB_URL}/rest/v1/products?id=eq.{pid}",
                    headers=sb_headers("return=minimal"),
                    json={"status": new_status},
                ) as resp:
                    if resp.status in (200, 204):
                        label = "🔴 SOLD" if new_status == "sold" else "🟢 В наличии"
                        await call.message.edit_text(f"✅ Статус обновлён: <b>{label}</b>", parse_mode="HTML")
                        await call.answer("Статус обновлён")
                    else:
                        await call.answer(f"Ошибка обновления: {resp.status}", show_alert=True)
    except Exception as e:
        await call.answer(f"Ошибка: {e}", show_alert=True)

async def web_index(request: web.Request):
    if os.path.exists("index.html"):
        return web.FileResponse("index.html")
    return web.Response(text="TBM STORE is running", content_type="text/plain")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", web_index)
    app.router.add_get("/index.html", web_index)
    app.router.add_route("HEAD", "/", web_index)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")

async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set!")
    logging.info(f"Supabase URL detected: {SB_URL or 'EMPTY'}, HTML_IMG_COL: {HTML_IMG_COL or 'NONE'}")
    await start_web_server()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
