import os
import re
import io
import base64
import asyncio
import logging
from aiohttp import web
import requests
from PIL import Image
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
SB_URL = os.environ.get("SB_URL", "").strip().rstrip("/")
SB_KEY = os.environ.get("SB_KEY", "").strip()
SB_BUCKET = os.environ.get("SB_BUCKET", "products").strip()
WEBAPP_URL = os.environ.get("WEBAPP_URL", "https://tbm-store.onrender.com").strip()
ADMIN_IDS_RAW = os.environ.get("ADMIN_IDS", "").strip()

ADMIN_IDS = set()
for part in re.split(r"[,\s]+", ADMIN_IDS_RAW):
    if part.isdigit():
        ADMIN_IDS.add(int(part))

def is_admin(user_id: int) -> bool:
    if not ADMIN_IDS:
        return True
    return user_id in ADMIN_IDS

def sb_headers(extra=None):
    h = {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
    }
    if extra:
        h.update(extra)
    return h

def process_and_upload_image(raw_bytes: bytes, file_name: str) -> str:
    """
    1. Сжимает фото до 1000px по длинной стороне в оптимизированный JPEG (82%),
       чтобы грузилось мгновенно на любом интернете.
    2. Пытается загрузить в Supabase Storage (публичная постоянная ссылка).
    3. Если бакет в Supabase не создан/закрыт — надёжно сохраняет как data:image/jpeg;base64,
       который 100% открывается в любом браузере и Telegram WebApp и никогда не протухает.
    """
    img = Image.open(io.BytesIO(raw_bytes))
    if img.mode in ("RGBA", "P", "LA"):
        bg = Image.new("RGB", img.size, (245, 245, 245))
        if img.mode == "P":
            img = img.convert("RGBA")
        bg.paste(img, mask=img.split()[-1] if img.mode == "RGBA" else None)
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    max_side = 1000
    w, h = img.size
    if max(w, h) > max_side:
        ratio = max_side / float(max(w, h))
        img = img.resize((int(w * ratio), int(h * ratio)), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=82, optimize=True)
    jpeg_bytes = out.getvalue()

    # Попытка загрузки в Supabase Storage
    if SB_URL and SB_KEY and SB_BUCKET:
        try:
            upload_url = f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{file_name}"
            r = requests.post(
                upload_url,
                headers={
                    "apikey": SB_KEY,
                    "Authorization": f"Bearer {SB_KEY}",
                    "Content-Type": "image/jpeg",
                    "x-upsert": "true",
                },
                data=jpeg_bytes,
                timeout=15,
            )
            if r.status_code in (200, 201):
                public_url = f"{SB_URL}/storage/v1/object/public/{SB_BUCKET}/{file_name}"
                # Проверяем, что бакет реально публичный
                chk = requests.head(public_url, timeout=8)
                if chk.status_code == 200:
                    return public_url
        except Exception as e:
            logging.warning(f"Storage upload fallback to base64: {e}")

    # Железобетонный запасной вариант: компактный Base64 Data URL (~60-110 КБ)
    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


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
            [KeyboardButton(text="Отличное (9.5/10)"), KeyboardButton(text="Хорошее (8/10)")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )

def shop_inline_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🛍 Открыть TBM STORE", web_app=WebAppInfo(url=WEBAPP_URL))]
        ]
    )


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


@dp.message(CommandStart())
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    uid = message.from_user.id
    if is_admin(uid):
        await message.answer(
            "🖤 <b>TBM STORE — Панель управления</b>\n\n"
            "Выбирай действие в меню снизу или открывай витрину:",
            parse_mode="HTML",
            reply_markup=main_kb(),
        )
        await message.answer("Витрина магазина:", reply_markup=shop_inline_kb())
    else:
        await message.answer(
            "🖤 <b>Добро пожаловать в TBM STORE</b>\n\n"
            "Нажми кнопку ниже, чтобы открыть каталог вещей:",
            parse_mode="HTML",
            reply_markup=shop_inline_kb(),
        )


@dp.message(F.text.casefold().contains("мой id") | F.text.casefold().in_({"/id", "id"}))
async def cmd_my_id(message: types.Message):
    await message.answer(
        f"🆔 Твой Telegram ID: <code>{message.from_user.id}</code>",
        parse_mode="HTML",
    )


@dp.message(F.text.casefold().contains("отмена") | F.text.casefold().in_({"/cancel"}))
async def cmd_cancel(message: types.Message, state: FSMContext):
    await state.clear()
    if is_admin(message.from_user.id):
        await message.answer("Действие отменено.", reply_markup=main_kb())
    else:
        await message.answer("Действие отменено.")


# Срабатывает на ЛЮБОЙ вариант кнопки добавления товара, сбрасывая зависшие состояния
@dp.message(
    F.text.casefold().contains("добавить")
    | F.text.casefold().in_({"/add", "добавить шмотку", "➕ добавить шмотку"})
)
async def start_add_item(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid):
        await message.answer(
            f"⛔ Нет доступа к админке.\nТвой ID: <code>{uid}</code> (передай его владельцу для добавления в ADMIN_IDS).",
            parse_mode="HTML",
        )
        return

    await state.clear()
    await state.set_state(AddItem.photo)
    await message.answer(
        "📸 <b>Шаг 1/10. Отправь фото вещи:</b>\n"
        "<i>(Можно отправить как обычное фото или как файл)</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.photo, F.photo | F.document)
async def step_photo(message: types.Message, state: FSMContext):
    if message.photo:
        file_id = message.photo[-1].file_id
    elif message.document and (message.document.mime_type or "").startswith("image/"):
        file_id = message.document.file_id
    else:
        await message.answer("⚠️ Пожалуйста, отправь именно картинку (фотографию).")
        return

    await state.update_data(file_id=file_id)
    await state.set_state(AddItem.title)
    await message.answer(
        "🏷 <b>Шаг 2/10. Введи название товара:</b>\n"
        "<i>Например: Поло Bape by Central Cee</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.photo)
async def step_photo_invalid(message: types.Message):
    await message.answer("📸 Жду именно <b>фотографию</b> вещи (или нажми «❌ Отмена»).", parse_mode="HTML")


@dp.message(AddItem.title, F.text)
async def step_title(message: types.Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddItem.brand)
    await message.answer(
        "💎 <b>Шаг 3/10. Введи бренд:</b>\n"
        "<i>Например: Bape, Maison Margiela, Rick Owens</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.brand, F.text)
async def step_brand(message: types.Message, state: FSMContext):
    await state.update_data(brand=message.text.strip())
    await state.set_state(AddItem.category)
    await message.answer(
        "🗂 <b>Шаг 4/10. Выбери категорию (или напиши свою):</b>",
        parse_mode="HTML",
        reply_markup=category_kb(),
    )


@dp.message(AddItem.category, F.text)
async def step_category(message: types.Message, state: FSMContext):
    await state.update_data(category=message.text.strip())
    await state.set_state(AddItem.price)
    await message.answer(
        "💰 <b>Шаг 5/10. Введи цену в BYN (только число):</b>\n"
        "<i>Например: 95</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.price, F.text)
async def step_price(message: types.Message, state: FSMContext):
    digits = re.sub(r"[^\d.]", "", message.text.strip())
    if not digits:
        await message.answer("⚠️ Введи цену цифрами (например: <code>95</code>).", parse_mode="HTML")
        return
    price_val = int(float(digits)) if float(digits).is_integer() else float(digits)
    await state.update_data(price=price_val)
    await state.set_state(AddItem.size)
    await message.answer(
        "📏 <b>Шаг 6/10. Введи размер:</b>\n"
        "<i>Например: M, L, 42 EU или One Size</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.size, F.text)
async def step_size(message: types.Message, state: FSMContext):
    await state.update_data(size=message.text.strip())
    await state.set_state(AddItem.measurements)
    await message.answer(
        "📐 <b>Шаг 7/10. Введи замеры (или отправь «-»):</b>\n"
        "<i>Например: Длина 72, грудь 56</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.measurements, F.text)
async def step_measurements(message: types.Message, state: FSMContext):
    val = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(measurements=val)
    await state.set_state(AddItem.quality)
    await message.answer(
        "✨ <b>Шаг 8/10. Выбери качество (или напиши свой вариант):</b>",
        parse_mode="HTML",
        reply_markup=quality_kb(),
    )


@dp.message(AddItem.quality, F.text)
async def step_quality(message: types.Message, state: FSMContext):
    await state.update_data(quality=message.text.strip())
    await state.set_state(AddItem.condition)
    await message.answer(
        "🛡 <b>Шаг 9/10. Выбери состояние вещи (или напиши свой вариант):</b>",
        parse_mode="HTML",
        reply_markup=condition_kb(),
    )


@dp.message(AddItem.condition, F.text)
async def step_condition(message: types.Message, state: FSMContext):
    await state.update_data(condition=message.text.strip())
    await state.set_state(AddItem.desc)
    await message.answer(
        "📝 <b>Шаг 10/10. Введи описание товара (или отправь «-»):</b>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )


@dp.message(AddItem.desc, F.text)
async def step_desc(message: types.Message, state: FSMContext):
    desc_val = "" if message.text.strip() == "-" else message.text.strip()
    data = await state.get_data()
    await state.clear()

    wait_msg = await message.answer("⏳ <b>Обрабатываю фото и публикую товар...</b>", parse_mode="HTML")

    try:
        tg_file = await bot.get_file(data["file_id"])
        buf = io.BytesIO()
        await bot.download_file(tg_file.file_path, destination=buf)
        raw_bytes = buf.getvalue()

        fname = f"item_{int(asyncio.get_event_loop().time() * 1000)}.jpg"
        loop = asyncio.get_running_loop()
        img_url = await loop.run_in_executor(None, process_and_upload_image, raw_bytes, fname)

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

        def post_to_supabase():
            return requests.post(
                f"{SB_URL}/rest/v1/products",
                headers=sb_headers({"Prefer": "return=representation"}),
                json=payload,
                timeout=20,
            )

        res = await loop.run_in_executor(None, post_to_supabase)

        if res.status_code in (200, 201):
            await wait_msg.delete()
            await message.answer(
                f"✅ <b>Готово! Товар опубликован на витрине с плашкой NEW:</b>\n\n"
                f"• <b>Название:</b> {data['title']}\n"
                f"• <b>Бренд / Категория:</b> {data['brand']} • {data['category']}\n"
                f"• <b>Цена:</b> {data['price']} BYN ({data['size']})\n"
                f"• <b>Качество:</b> {data['quality']} | <b>Состояние:</b> {data['condition']}",
                parse_mode="HTML",
                reply_markup=main_kb(),
            )
        else:
            await wait_msg.edit_text(
                f"❌ <b>Ошибка базы данных ({res.status_code}):</b>\n<code>{res.text[:400]}</code>",
                parse_mode="HTML",
            )
            await message.answer("Возврат в меню:", reply_markup=main_kb())

    except Exception as e:
        logging.exception("Failed to publish item")
        await wait_msg.edit_text(f"❌ <b>Ошибка при сохранении:</b> <code>{e}</code>", parse_mode="HTML")
        await message.answer("Возврат в меню:", reply_markup=main_kb())


# Управление каталогом (SOLD / В наличии / Удалить)
@dp.message(F.text.casefold().contains("товары") | F.text.casefold().contains("sold"))
async def manage_products(message: types.Message, state: FSMContext):
    uid = message.from_user.id
    if not is_admin(uid):
        return
    await state.clear()

    loop = asyncio.get_running_loop()
    try:
        res = await loop.run_in_executor(
            None,
            lambda: requests.get(
                f"{SB_URL}/rest/v1/products?select=id,title,brand,price,status&order=id.desc&limit=25",
                headers=sb_headers(),
                timeout=15,
            ),
        )
        items = res.json() if res.status_code == 200 else []
    except Exception as e:
        await message.answer(f"❌ Ошибка загрузки списка: {e}", reply_markup=main_kb())
        return

    if not items:
        await message.answer("📭 В каталоге пока нет товаров.", reply_markup=main_kb())
        return

    await message.answer("📦 <b>Последние товары (нажми кнопку под позицией):</b>", parse_mode="HTML", reply_markup=main_kb())
    for p in items:
        pid = p["id"]
        st_label = "🔴 SOLD" if p.get("status") == "sold" else "🟢 В наличии"
        toggle_text = "Вернуть в наличие 🟢" if p.get("status") == "sold" else "Отметить SOLD 🔴"
        toggle_target = "avail" if p.get("status") == "sold" else "sold"

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text=toggle_text, callback_data=f"st:{pid}:{toggle_target}"),
                    InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del:{pid}"),
                ]
            ]
        )
        await message.answer(
            f"<b>{p.get('title', 'Без названия')}</b> ({p.get('brand', '')}) — <b>{p.get('price', 0)} BYN</b>\nСтатус: {st_label}",
            parse_mode="HTML",
            reply_markup=kb,
        )


@dp.callback_query(F.data.startswith("st:"))
async def cb_toggle_status(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, pid, new_st = call.data.split(":")
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(
        None,
        lambda: requests.patch(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
            json={"status": new_st, "is_new": False},
            timeout=15,
        ),
    )
    if res.status_code in (200, 204):
        st_label = "🔴 SOLD" if new_st == "sold" else "🟢 В наличии"
        await call.answer(f"Статус изменён: {st_label}")
        await call.message.edit_text(f"{call.message.text.splitlines()[0]}\nСтатус: {st_label}", parse_mode="HTML")
    else:
        await call.answer(f"Ошибка {res.status_code}", show_alert=True)


@dp.callback_query(F.data.startswith("del:"))
async def cb_delete_item(call: types.CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, pid = call.data.split(":")
    loop = asyncio.get_running_loop()
    res = await loop.run_in_executor(
        None,
        lambda: requests.delete(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
            timeout=15,
        ),
    )
    if res.status_code in (200, 204):
        await call.answer("Товар удалён")
        await call.message.edit_text("🗑 <i>Товар удалён из каталога</i>", parse_mode="HTML")
    else:
        await call.answer(f"Ошибка {res.status_code}", show_alert=True)


# Веб-сервер для раздачи index.html и пингов UptimeRobot (GET + HEAD)
async def handle_index(request: web.Request):
    if os.path.exists("index.html"):
        return web.FileResponse(
            "index.html",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"},
        )
    return web.Response(text="TBM STORE OK", status=200)


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/index.html", handle_index)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")


async def main():
    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    logging.info("TBM STORE polling started...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
