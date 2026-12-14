import os
import json
import asyncio
import logging
import urllib.request
import urllib.error
from datetime import datetime
from aiohttp import web

from aiogram import Bot, Dispatcher, F, Router
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
SB_URL = os.getenv("SB_URL", "https://uziaeicbdpethfjxmxme.supabase.co").strip().rstrip("/")
SB_KEY = os.getenv("SB_KEY", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://tbm-store.onrender.com").strip()
ADMIN_IDS_RAW = os.getenv("ADMIN_IDS", "").strip()

ADMIN_IDS = set()
if ADMIN_IDS_RAW:
    for x in ADMIN_IDS_RAW.replace(";", ",").split(","):
        x = x.strip()
        if x.isdigit():
            ADMIN_IDS.add(int(x))

def is_admin(user_id: int) -> bool:
    if not ADMIN_IDS:
        return True
    return user_id in ADMIN_IDS

router = Router()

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
    rows = []
    if WEBAPP_URL.startswith("https://"):
        rows.append([KeyboardButton(text="🛍 Открыть TBM STORE", web_app=WebAppInfo(url=WEBAPP_URL))])
    rows.append([KeyboardButton(text="➕ Добавить шмотку")])
    rows.append([KeyboardButton(text="📦 Товары / Отметить SOLD"), KeyboardButton(text="🆔 Мой ID")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)

def cancel_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="❌ Отмена")]], resize_keyboard=True)

def category_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Одежда"), KeyboardButton(text="Обувь")],
            [KeyboardButton(text="Рюкзаки"), KeyboardButton(text="Сумки")],
            [KeyboardButton(text="Аксессуары"), KeyboardButton(text="Головные уборы")],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True
    )

def quality_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Люкс 1:1"), KeyboardButton(text="Оригинал")],
            [KeyboardButton(text="Топ качество"), KeyboardButton(text="Винтаж")],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True
    )

def condition_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Новое с бирками"), KeyboardButton(text="Новое (без бирок)")],
            [KeyboardButton(text="Отличное (9.5/10)"), KeyboardButton(text="Хорошее (8/10)")],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True
    )

def sb_request(method: str, path: str, payload=None, extra_headers=None):
    url = f"{SB_URL}{path}"
    headers = {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }
    if extra_headers:
        headers.update(extra_headers)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8")
        return json.loads(raw) if raw else []

def upload_photo_to_supabase(file_bytes: bytes, filename: str) -> str:
    bucket = os.getenv("SB_BUCKET", "products").strip()
    url = f"{SB_URL}/storage/v1/object/{bucket}/{filename}"
    headers = {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "image/jpeg",
        "x-upsert": "true"
    }
    req = urllib.request.Request(url, data=file_bytes, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=25) as resp:
        resp.read()
    return f"{SB_URL}/storage/v1/object/public/{bucket}/{filename}"

@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    if not is_admin(message.from_user.id):
        kb = None
        if WEBAPP_URL.startswith("https://"):
            kb = ReplyKeyboardMarkup(
                keyboard=[[KeyboardButton(text="🛍 Открыть TBM STORE", web_app=WebAppInfo(url=WEBAPP_URL))]],
                resize_keyboard=True
            )
        await message.answer("Добро пожаловать в TBM STORE! Нажмите кнопку ниже, чтобы открыть каталог.", reply_markup=kb)
        return
    await message.answer("👋 Привет! Панель управления TBM STORE готова к работе.", reply_markup=main_kb())

@router.message(F.text.in_({"❌ Отмена", "Отмена"}))
@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_kb())

@router.message(F.text.contains("Мой ID"))
@router.message(Command("id"))
async def cmd_my_id(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")

@router.message(F.text.func(lambda t: bool(t) and ("добавить" in t.lower() or t.strip() == "/add")))
async def start_add_item(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer(f"⛔ Нет прав доступа. Ваш ID: {message.from_user.id}")
        return
    await state.clear()
    await state.set_state(AddItem.photo)
    await message.answer("1/10. Отправь фото вещи:", reply_markup=cancel_kb())

@router.message(AddItem.photo, F.photo)
async def step_photo(message: Message, state: FSMContext, bot: Bot):
    photo = message.photo[-1]
    file_info = await bot.get_file(photo.file_id)
    downloaded = await bot.download_file(file_info.file_path)
    img_bytes = downloaded.read()
    fname = f"item_{int(datetime.now().timestamp())}_{message.from_user.id}.jpg"
    try:
        img_url = await asyncio.to_thread(upload_photo_to_supabase, img_bytes, fname)
    except Exception as e:
        logging.error(f"Storage upload error: {e}")
        img_url = photo.file_id
    await state.update_data(images=[img_url])
    await state.set_state(AddItem.title)
    await message.answer("2/10. Введи название вещи (например: Кроссовки Puma La France):", reply_markup=cancel_kb())

@router.message(AddItem.photo)
async def step_photo_invalid(message: Message):
    await message.answer("Пожалуйста, отправь именно фотографию вещи (не файлом).")

@router.message(AddItem.title, F.text)
async def step_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddItem.brand)
    await message.answer("3/10. Введи бренд (например: Puma, Nike, Maison Margiela):", reply_markup=cancel_kb())

@router.message(AddItem.brand, F.text)
async def step_brand(message: Message, state: FSMContext):
    await state.update_data(brand=message.text.strip())
    await state.set_state(AddItem.category)
    await message.answer("4/10. Выбери категорию кнопкой или напиши свою:", reply_markup=category_kb())

@router.message(AddItem.category, F.text)
async def step_category(message: Message, state: FSMContext):
    await state.update_data(category=message.text.strip())
    await state.set_state(AddItem.price)
    await message.answer("5/10. Введи цену в BYN (только число, например: 150):", reply_markup=cancel_kb())

@router.message(AddItem.price, F.text)
async def step_price(message: Message, state: FSMContext):
    digits = "".join(ch for ch in message.text if ch.isdigit())
    if not digits:
        await message.answer("Введи цену цифрами, например: 150")
        return
    await state.update_data(price=int(digits))
    await state.set_state(AddItem.size)
    await message.answer("6/10. Введи размер (например: L, 40-43, One Size):", reply_markup=cancel_kb())

@router.message(AddItem.size, F.text)
async def step_size(message: Message, state: FSMContext):
    await state.update_data(size=message.text.strip())
    await state.set_state(AddItem.measurements)
    await message.answer("7/10. Введи замеры (например: Длина 70, грудь 58) или отправь «-»:", reply_markup=cancel_kb())

@router.message(AddItem.measurements, F.text)
async def step_measurements(message: Message, state: FSMContext):
    val = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(measurements=val)
    await state.set_state(AddItem.quality)
    await message.answer("8/10. Выбери качество кнопкой или напиши свой вариант:", reply_markup=quality_kb())

@router.message(AddItem.quality, F.text)
async def step_quality(message: Message, state: FSMContext):
    await state.update_data(quality=message.text.strip())
    await state.set_state(AddItem.condition)
    await message.answer("9/10. Выбери состояние кнопкой или напиши свой вариант:", reply_markup=condition_kb())

@router.message(AddItem.condition, F.text)
async def step_condition(message: Message, state: FSMContext):
    await state.update_data(condition=message.text.strip())
    await state.set_state(AddItem.desc)
    await message.answer("10/10. Введи описание товара (или отправь «-», если без описания):", reply_markup=cancel_kb())

@router.message(AddItem.desc, F.text)
async def step_desc(message: Message, state: FSMContext):
    desc_val = "" if message.text.strip() == "-" else message.text.strip()
    data = await state.get_data()
    payload = {
        "title": data.get("title", "Без названия"),
        "brand": data.get("brand", "TBM"),
        "category": data.get("category", "Одежда"),
        "price": data.get("price", 0),
        "size": data.get("size", "L"),
        "measurements": data.get("measurements", ""),
        "quality": data.get("quality", "Люкс 1:1"),
        "condition": data.get("condition", "Новое с бирками"),
        "desc": desc_val,
        "status": "available",
        "is_new": True,
        "images": data.get("images", [])
    }
    try:
        await asyncio.to_thread(sb_request, "POST", "/rest/v1/products", payload)
        await state.clear()
        await message.answer(
            f"✅ Готово! Вещь «{payload['title']}» ({payload['price']} BYN, категория: {payload['category']}) опубликована в магазине с плашкой NEW.",
            reply_markup=main_kb()
        )
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="ignore")
        await state.clear()
        await message.answer(f"❌ Ошибка базы данных ({e.code}): {err_body}", reply_markup=main_kb())
    except Exception as e:
        await state.clear()
        await message.answer(f"❌ Ошибка при сохранении: {e}", reply_markup=main_kb())

@router.message(F.text.func(lambda t: bool(t) and ("товары" in t.lower() or "sold" in t.lower())))
async def list_items(message: Message):
    if not is_admin(message.from_user.id):
        return
    try:
        rows = await asyncio.to_thread(sb_request, "GET", "/rest/v1/products?select=id,title,price,status,category&order=id.desc&limit=25")
    except Exception as e:
        await message.answer(f"Ошибка загрузки списка: {e}")
        return
    if not rows:
        await message.answer("В каталоге пока нет товаров.", reply_markup=main_kb())
        return
    for r in rows:
        st_label = "🟢 В наличии" if r.get("status") == "available" else "🔴 SOLD"
        toggle_text = "Перевести в SOLD" if r.get("status") == "available" else "Вернуть в наличие"
        new_status = "sold" if r.get("status") == "available" else "available"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text=toggle_text, callback_data=f"st:{r['id']}:{new_status}"),
            InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del:{r['id']}")
        ]])
        await message.answer(
            f"<b>{r.get('title')}</b> ({r.get('category', 'Одежда')}) — {r.get('price')} BYN\nСтатус: {st_label}",
            parse_mode="HTML",
            reply_markup=kb
        )

@router.callback_query(F.data.startswith("st:"))
async def cb_toggle_status(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, item_id, new_status = call.data.split(":")
    try:
        await asyncio.to_thread(sb_request, "PATCH", f"/rest/v1/products?id=eq.{item_id}", {"status": new_status, "is_new": False})
        st_label = "🟢 В наличии" if new_status == "available" else "🔴 SOLD"
        await call.message.edit_text(f"Статус обновлён: {st_label}")
        await call.answer("Готово!")
    except Exception as e:
        await call.answer(f"Ошибка: {e}", show_alert=True)

@router.callback_query(F.data.startswith("del:"))
async def cb_delete_item(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, item_id = call.data.split(":")
    try:
        await asyncio.to_thread(sb_request, "DELETE", f"/rest/v1/products?id=eq.{item_id}")
        await call.message.edit_text("🗑 Товар удалён из каталога.")
        await call.answer("Удалено")
    except Exception as e:
        await call.answer(f"Ошибка: {e}", show_alert=True)

async def handle_health(request):
    return web.Response(text="TBM STORE Bot OK")

async def handle_index(request):
    if os.path.exists("index.html"):
        return web.FileResponse("index.html")
    return web.Response(text="TBM STORE Online")

async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/health", handle_health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")

async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set")
    await start_web_server()
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
