import os
import io
import time
import asyncio
import logging
import aiohttp
from aiohttp import web
from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import CommandStart, Command
from aiogram.types import (
    Message,
    CallbackQuery,
    ReplyKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardRemove,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    WebAppInfo,
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
SB_URL = (os.getenv("SUPABASE_URL") or os.getenv("SB_URL") or "https://uziaeicbdpethfjxmxme.supabase.co").strip().rstrip("/")
SB_KEY = (os.getenv("SUPABASE_KEY") or os.getenv("SB_KEY") or "sb_publishable__tg-LmeDiYCNy-wrvPNaXw_HyJn2Bj5").strip()
WEBAPP_URL = (os.getenv("WEBAPP_URL") or "https://tbm-store.onrender.com").strip()
STORAGE_BUCKET = os.getenv("SUPABASE_BUCKET", "products").strip()

raw_admins = os.getenv("ADMIN_IDS", "").strip()
ADMIN_IDS = set()
if raw_admins:
    for x in raw_admins.split(","):
        x = x.strip()
        if x.isdigit():
            ADMIN_IDS.add(int(x))


def is_admin(user_id: int) -> bool:
    if not ADMIN_IDS:
        return True
    return user_id in ADMIN_IDS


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


def main_kb(user_id: int) -> ReplyKeyboardMarkup:
    rows = [
        [KeyboardButton(text="🛍 Открыть TBM STORE", web_app=WebAppInfo(url=WEBAPP_URL))],
    ]
    if is_admin(user_id):
        rows.append([
            KeyboardButton(text="➕ Добавить товар"),
            KeyboardButton(text="📋 Управление товарами"),
        ])
        rows.append([KeyboardButton(text="🆔 Мой Telegram ID")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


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
            [KeyboardButton(text="Люкс 1:1"), KeyboardButton(text="Оригинал")],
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


def skip_kb() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="-")],
            [KeyboardButton(text="❌ Отмена")],
        ],
        resize_keyboard=True,
    )


def sb_headers(extra: dict | None = None) -> dict:
    h = {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
    }
    if extra:
        h.update(extra)
    return h


async def upload_photo_to_supabase(bot: Bot, file_id: str) -> str:
    tg_file = await bot.get_file(file_id)
    buf = io.BytesIO()
    await bot.download_file(tg_file.file_path, destination=buf)
    img_bytes = buf.getvalue()

    filename = f"item_{int(time.time() * 1000)}.jpg"
    upload_url = f"{SB_URL}/storage/v1/object/{STORAGE_BUCKET}/{filename}"

    headers = {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "image/jpeg",
        "x-upsert": "true",
    }

    async with aiohttp.ClientSession() as session:
        async with session.post(upload_url, data=img_bytes, headers=headers) as resp:
            if resp.status in (200, 201):
                return f"{SB_URL}/storage/v1/object/public/{STORAGE_BUCKET}/{filename}"
            err_text = await resp.text()
            logging.warning(f"Supabase storage upload returned {resp.status}: {err_text}")

    # Fallback: прямая ссылка Telegram, если бакет в Storage не создан
    return f"https://api.telegram.org/file/bot{BOT_TOKEN}/{tg_file.file_path}"


router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Добро пожаловать в <b>TBM STORE</b>!\nНажмите кнопку ниже, чтобы открыть витрину.",
        parse_mode="HTML",
        reply_markup=main_kb(message.from_user.id),
    )


@router.message(F.text == "🆔 Мой Telegram ID")
async def cmd_my_id(message: Message):
    await message.answer(f"Ваш Telegram ID: <code>{message.from_user.id}</code>", parse_mode="HTML")


@router.message(F.text == "❌ Отмена")
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_kb(message.from_user.id))


@router.message(F.text == "➕ Добавить товар")
async def start_add(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        return
    await state.clear()
    await state.set_state(AddProduct.photo)
    await message.answer("<b>Шаг 1/10.</b> Отправьте фото товара:", parse_mode="HTML", reply_markup=cancel_kb())


@router.message(AddProduct.photo, F.photo)
async def step_photo(message: Message, state: FSMContext):
    photo_id = message.photo[-1].file_id
    await state.update_data(photo_id=photo_id)
    await state.set_state(AddProduct.title)
    await message.answer("<b>Шаг 2/10.</b> Введите название товара:", parse_mode="HTML", reply_markup=cancel_kb())


@router.message(AddProduct.photo)
async def step_photo_invalid(message: Message):
    await message.answer("Пожалуйста, отправьте именно фотографию товара.")


@router.message(AddProduct.title, F.text)
async def step_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddProduct.brand)
    await message.answer("<b>Шаг 3/10.</b> Введите бренд (например, Nike, Maison Margiela, Supreme):", parse_mode="HTML", reply_markup=cancel_kb())


@router.message(AddProduct.brand, F.text)
async def step_brand(message: Message, state: FSMContext):
    await state.update_data(brand=message.text.strip())
    await state.set_state(AddProduct.category)
    await message.answer(
        "<b>Шаг 4/10.</b> Выберите категорию товара (или напишите свою):",
        parse_mode="HTML",
        reply_markup=category_kb(),
    )


@router.message(AddProduct.category, F.text)
async def step_category(message: Message, state: FSMContext):
    await state.update_data(category=message.text.strip())
    await state.set_state(AddProduct.price)
    await message.answer("<b>Шаг 5/10.</b> Введите цену в BYN (только число, например: 150):", parse_mode="HTML", reply_markup=cancel_kb())


@router.message(AddProduct.price, F.text)
async def step_price(message: Message, state: FSMContext):
    raw = message.text.strip().replace("BYN", "").replace("byn", "").replace(",", ".").strip()
    try:
        price_val = float(raw)
        if price_val.is_integer():
            price_val = int(price_val)
    except ValueError:
        await message.answer("Введите цену числом (например: 150).")
        return
    await state.update_data(price=price_val)
    await state.set_state(AddProduct.size)
    await message.answer("<b>Шаг 6/10.</b> Введите размер (например: L, 42, 40-43, OS):", parse_mode="HTML", reply_markup=cancel_kb())


@router.message(AddProduct.size, F.text)
async def step_size(message: Message, state: FSMContext):
    await state.update_data(size=message.text.strip())
    await state.set_state(AddProduct.measurements)
    await message.answer("<b>Шаг 7/10.</b> Введите замеры (или нажмите «-» чтобы пропустить):", parse_mode="HTML", reply_markup=skip_kb())


@router.message(AddProduct.measurements, F.text)
async def step_measurements(message: Message, state: FSMContext):
    val = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(measurements=val)
    await state.set_state(AddProduct.quality)
    await message.answer(
        "<b>Шаг 8/10.</b> Выберите качество товара (или напишите свой вариант):",
        parse_mode="HTML",
        reply_markup=quality_kb(),
    )


@router.message(AddProduct.quality, F.text)
async def step_quality(message: Message, state: FSMContext):
    await state.update_data(quality=message.text.strip())
    await state.set_state(AddProduct.condition)
    await message.answer(
        "<b>Шаг 9/10.</b> Выберите состояние товара (или напишите свой вариант):",
        parse_mode="HTML",
        reply_markup=condition_kb(),
    )


@router.message(AddProduct.condition, F.text)
async def step_condition(message: Message, state: FSMContext):
    await state.update_data(condition=message.text.strip())
    await state.set_state(AddProduct.desc)
    await message.answer(
        "<b>Шаг 10/10.</b> Введите описание товара (или нажмите «-» чтобы оставить пустым):",
        parse_mode="HTML",
        reply_markup=skip_kb(),
    )


@router.message(AddProduct.desc, F.text)
async def step_desc_finish(message: Message, state: FSMContext, bot: Bot):
    desc_val = "" if message.text.strip() == "-" else message.text.strip()
    data = await state.get_data()

    wait_msg = await message.answer("⏳ Загружаю фото и сохраняю товар в каталог...", reply_markup=ReplyKeyboardRemove())

    try:
        img_url = await upload_photo_to_supabase(bot, data["photo_id"])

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
            "status": "available",
            "is_new": True,
            "images": [img_url],
        }

        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{SB_URL}/rest/v1/products",
                json=payload,
                headers=sb_headers({"Prefer": "return=representation"}),
            ) as resp:
                resp_text = await resp.text()
                if resp.status not in (200, 201):
                    await wait_msg.delete()
                    await message.answer(
                        f"❌ Ошибка сохранения в Supabase ({resp.status}):\n<code>{resp_text}</code>",
                        parse_mode="HTML",
                        reply_markup=main_kb(message.from_user.id),
                    )
                    await state.clear()
                    return

        await wait_msg.delete()
        await state.clear()
        await message.answer(
            f"✅ <b>Товар добавлен на витрину!</b>\n\n"
            f"• <b>Название:</b> {data['title']}\n"
            f"• <b>Бренд:</b> {data['brand']}\n"
            f"• <b>Категория:</b> {data['category']}\n"
            f"• <b>Цена:</b> {data['price']} BYN\n"
            f"• <b>Размер:</b> {data['size']}\n"
            f"• <b>Качество:</b> {data['quality']}\n"
            f"• <b>Состояние:</b> {data['condition']}",
            parse_mode="HTML",
            reply_markup=main_kb(message.from_user.id),
        )
    except Exception as e:
        await wait_msg.delete()
        await state.clear()
        await message.answer(
            f"❌ Произошла ошибка: <code>{e}</code>",
            parse_mode="HTML",
            reply_markup=main_kb(message.from_user.id),
        )


@router.message(F.text == "📋 Управление товарами")
async def manage_products(message: Message):
    if not is_admin(message.from_user.id):
        return

    async with aiohttp.ClientSession() as session:
        async with session.get(
            f"{SB_URL}/rest/v1/products?select=*&order=id.desc&limit=20",
            headers=sb_headers(),
        ) as resp:
            if resp.status != 200:
                err = await resp.text()
                await message.answer(f"Ошибка загрузки товаров: {err}")
                return
            items = await resp.json()

    if not items:
        await message.answer("Каталог пока пуст.")
        return

    await message.answer("<b>Последние товары в каталоге:</b>", parse_mode="HTML")
    for p in items:
        pid = p["id"]
        status = p.get("status", "available")
        status_label = "🟢 В наличии" if status == "available" else "🔴 SOLD"
        cat = p.get("category") or "Одежда"

        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="🔴 В SOLD" if status == "available" else "🟢 Вернуть в наличие",
                        callback_data=f"toggle_status:{pid}:{status}",
                    ),
                    InlineKeyboardButton(
                        text="🗑 Удалить",
                        callback_data=f"del_prod:{pid}",
                    ),
                ]
            ]
        )
        await message.answer(
            f"<b>{p.get('title', 'Без названия')}</b> ({p.get('brand', '')})\n"
            f"Категория: {cat} | Размер: {p.get('size', '')} | {p.get('price', 0)} BYN\n"
            f"Статус: {status_label}",
            parse_mode="HTML",
            reply_markup=kb,
        )


@router.callback_query(F.data.startswith("toggle_status:"))
async def cb_toggle_status(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return

    _, pid, cur_status = call.data.split(":")
    new_status = "sold" if cur_status == "available" else "available"

    async with aiohttp.ClientSession() as session:
        async with session.patch(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            json={"status": new_status},
            headers=sb_headers(),
        ) as resp:
            if resp.status not in (200, 204):
                await call.answer("Ошибка обновления", show_alert=True)
                return

    status_label = "🟢 В наличии" if new_status == "available" else "🔴 SOLD"
    new_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔴 В SOLD" if new_status == "available" else "🟢 Вернуть в наличие",
                    callback_data=f"toggle_status:{pid}:{new_status}",
                ),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del_prod:{pid}"),
            ]
        ]
    )
    lines = call.message.text.split("\n")
    lines[-1] = f"Статус: {status_label}"
    await call.message.edit_text("\n".join(lines), reply_markup=new_kb)
    await call.answer("Статус обновлён!")


@router.callback_query(F.data.startswith("del_prod:"))
async def cb_del_prod(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return

    pid = call.data.split(":")[1]
    async with aiohttp.ClientSession() as session:
        async with session.delete(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
        ) as resp:
            if resp.status not in (200, 204):
                await call.answer("Ошибка удаления", show_alert=True)
                return

    await call.message.edit_text("🗑 Товар удалён из каталога.")
    await call.answer("Удалено")


async def handle_index(request):
    if os.path.exists("index.html"):
        return web.FileResponse("index.html")
    return web.Response(text="TBM STORE is running")


async def handle_static(request):
    rel = request.match_info.get("path", "")
    full = os.path.join("images", rel)
    if os.path.isfile(full):
        return web.FileResponse(full)
    return web.Response(status=404)


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_index)
    app.router.add_get("/index.html", handle_index)
    app.router.add_get("/images/{path:.*}", handle_static)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")


async def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is not set")
    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_router(router)

    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
