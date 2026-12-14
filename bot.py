import os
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
    Message, CallbackQuery, WebAppInfo,
    ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardMarkup, InlineKeyboardButton
)
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
WEBAPP_URL = os.getenv("WEBAPP_URL", "https://tbm-store.onrender.com").strip()

# Поддерживаем любые варианты названий переменных Supabase на Render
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
    or ""
).strip()

SB_BUCKET = os.getenv("SB_BUCKET", "products").strip()

raw_admins = os.getenv("ADMIN_IDS", "").strip()
ADMIN_IDS = set()
for part in raw_admins.replace(";", ",").replace(" ", ",").split(","):
    if part.strip().isdigit():
        ADMIN_IDS.add(int(part.strip()))


def is_admin(user_id: int) -> bool:
    if not ADMIN_IDS:
        return True
    return user_id in ADMIN_IDS


def check_sb_config() -> str:
    if not SB_URL or not SB_URL.startswith("http"):
        return "Не задан корректный URL базы Supabase (проверьте переменную SB_URL или SUPABASE_URL в настройках Render)."
    if not SB_KEY:
        return "Не задан ключ базы Supabase (проверьте переменную SB_KEY или SUPABASE_KEY в настройках Render)."
    return ""


def sb_headers(extra=None):
    h = {
        "apikey": SB_KEY,
        "Authorization": f"Bearer {SB_KEY}",
        "Content-Type": "application/json",
    }
    if extra:
        h.update(extra)
    return h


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


def main_kb(user_id: int):
    rows = [
        [KeyboardButton(text="🛍 Открыть магазин TBM STORE", web_app=WebAppInfo(url=WEBAPP_URL))]
    ]
    if is_admin(user_id):
        rows.append([KeyboardButton(text="➕ Добавить шмотку")])
        rows.append([KeyboardButton(text="📦 Товары / Отметить SOLD")])
    rows.append([KeyboardButton(text="🆔 Мой ID")])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True)


def cancel_kb():
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ Отмена")]],
        resize_keyboard=True
    )


def category_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Одежда"), KeyboardButton(text="Обувь")],
            [KeyboardButton(text="Рюкзаки"), KeyboardButton(text="Сумки")],
            [KeyboardButton(text="Аксессуары"), KeyboardButton(text="Головные уборы")],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True
    )


def quality_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Люкс 1:1 ✅"), KeyboardButton(text="Оригинал 100%")],
            [KeyboardButton(text="Топ качество"), KeyboardButton(text="Винтаж")],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True
    )


def condition_kb():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="Новое с бирками"), KeyboardButton(text="Новое (без бирок)")],
            [KeyboardButton(text="Отличное (9.5/10)"), KeyboardButton(text="Хорошее (8/10)")],
            [KeyboardButton(text="❌ Отмена")]
        ],
        resize_keyboard=True
    )


def compress_image(raw_bytes: bytes) -> bytes:
    img = Image.open(io.BytesIO(raw_bytes))
    if img.mode in ("RGBA", "P", "LA"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        bg.paste(img, mask=img.split()[-1] if "A" in img.mode else None)
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")

    max_side = 1080
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

    out = io.BytesIO()
    img.save(out, format="JPEG", quality=82, optimize=True)
    return out.getvalue()


def upload_photo_to_supabase(jpg_bytes: bytes) -> str:
    filename = f"item_{int(time.time() * 1000)}.jpg"
    storage_url = f"{SB_URL}/storage/v1/object/{SB_BUCKET}/{filename}"
    try:
        r = requests.post(
            storage_url,
            headers={
                "apikey": SB_KEY,
                "Authorization": f"Bearer {SB_KEY}",
                "Content-Type": "image/jpeg",
                "x-upsert": "true"
            },
            data=jpg_bytes,
            timeout=15
        )
        if r.status_code in (200, 201):
            return f"{SB_URL}/storage/v1/object/public/{SB_BUCKET}/{filename}"
    except Exception as e:
        logging.warning(f"Storage upload fallback to base64: {e}")

    b64 = base64.b64encode(jpg_bytes).decode("utf-8")
    return f"data:image/jpeg;base64,{b64}"


bot = Bot(token=BOT_TOKEN)
dp = Dispatcher(storage=MemoryStorage())


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Добро пожаловать в **TBM STORE**!\n"
        "Нажмите кнопку ниже, чтобы открыть каталог.",
        reply_markup=main_kb(message.from_user.id),
        parse_mode="Markdown"
    )


@dp.message(F.text.lower().contains("отмена"))
@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Действие отменено.", reply_markup=main_kb(message.from_user.id))


@dp.message(F.text.lower().contains("мой id"))
@dp.message(Command("id"))
async def cmd_id(message: Message):
    await message.answer(
        f"Ваш Telegram ID: `{message.from_user.id}`",
        parse_mode="Markdown",
        reply_markup=main_kb(message.from_user.id)
    )


@dp.message(F.text.lower().contains("добавить"))
@dp.message(Command("add"))
async def start_add(message: Message, state: FSMContext):
    if not is_admin(message.from_user.id):
        await message.answer(
            f"⛔ Нет доступа к админ-панели.\nВаш ID: `{message.from_user.id}`",
            parse_mode="Markdown"
        )
        return
    err = check_sb_config()
    if err:
        await message.answer(f"❌ {err}")
        return

    await state.clear()
    await state.set_state(AddProduct.photo)
    await message.answer(
        "📸 **Шаг 1/10:** Отправьте **фото** товара (как картинку, не файлом):",
        reply_markup=cancel_kb(),
        parse_mode="Markdown"
    )


@dp.message(AddProduct.photo, F.photo)
async def step_photo(message: Message, state: FSMContext):
    await state.update_data(photo_file_id=message.photo[-1].file_id)
    await state.set_state(AddProduct.title)
    await message.answer("🏷 **Шаг 2/10:** Введите **название товара** (например: *Поло Bape by Central Cee*):", parse_mode="Markdown")


@dp.message(AddProduct.photo)
async def step_photo_invalid(message: Message):
    await message.answer("⚠️ Пожалуйста, отправьте именно **фотографию** товара.", parse_mode="Markdown")


@dp.message(AddProduct.title)
async def step_title(message: Message, state: FSMContext):
    await state.update_data(title=message.text.strip())
    await state.set_state(AddProduct.brand)
    await message.answer("™️ **Шаг 3/10:** Введите **бренд** (например: *Bape*, *Maison Margiela*, *Nike*):", parse_mode="Markdown")


@dp.message(AddProduct.brand)
async def step_brand(message: Message, state: FSMContext):
    await state.update_data(brand=message.text.strip())
    await state.set_state(AddProduct.category)
    await message.answer(
        "📂 **Шаг 4/10:** Выберите **категорию** кнопкой ниже или напишите свою:",
        reply_markup=category_kb(),
        parse_mode="Markdown"
    )


@dp.message(AddProduct.category)
async def step_category(message: Message, state: FSMContext):
    await state.update_data(category=message.text.strip())
    await state.set_state(AddProduct.price)
    await message.answer("💰 **Шаг 5/10:** Введите **цену в BYN** (только число, например: `95`):", reply_markup=cancel_kb(), parse_mode="Markdown")


@dp.message(AddProduct.price)
async def step_price(message: Message, state: FSMContext):
    digits = "".join(ch for ch in message.text if ch.isdigit())
    if not digits:
        await message.answer("⚠️ Введите цену числом (например: `120`).", parse_mode="Markdown")
        return
    await state.update_data(price=int(digits))
    await state.set_state(AddProduct.size)
    await message.answer("📏 **Шаг 6/10:** Введите **размер** (например: `M`, `L`, `42 EUR` или `-`):", parse_mode="Markdown")


@dp.message(AddProduct.size)
async def step_size(message: Message, state: FSMContext):
    await state.update_data(size=message.text.strip())
    await state.set_state(AddProduct.measurements)
    await message.answer("📐 **Шаг 7/10:** Введите **замеры** (например: `Длина 72, грудь 56` или `-`):", parse_mode="Markdown")


@dp.message(AddProduct.measurements)
async def step_measurements(message: Message, state: FSMContext):
    val = "" if message.text.strip() == "-" else message.text.strip()
    await state.update_data(measurements=val)
    await state.set_state(AddProduct.quality)
    await message.answer(
        "✨ **Шаг 8/10:** Выберите **качество** кнопкой или напишите свой вариант:",
        reply_markup=quality_kb(),
        parse_mode="Markdown"
    )


@dp.message(AddProduct.quality)
async def step_quality(message: Message, state: FSMContext):
    await state.update_data(quality=message.text.strip())
    await state.set_state(AddProduct.condition)
    await message.answer(
        "🆕 **Шаг 9/10:** Выберите **состояние** кнопкой или напишите свой вариант:",
        reply_markup=condition_kb(),
        parse_mode="Markdown"
    )


@dp.message(AddProduct.condition)
async def step_condition(message: Message, state: FSMContext):
    await state.update_data(condition=message.text.strip())
    await state.set_state(AddProduct.desc)
    await message.answer(
        "📝 **Шаг 10/10:** Введите **описание товара** (или отправьте `-`, если без описания):",
        reply_markup=cancel_kb(),
        parse_mode="Markdown"
    )


@dp.message(AddProduct.desc)
async def step_desc(message: Message, state: FSMContext):
    desc_val = "" if message.text.strip() == "-" else message.text.strip()
    data = await state.get_data()
    await state.clear()

    wait_msg = await message.answer("⏳ Загружаю фото и публикую товар на витрину...")

    try:
        tg_file = await bot.get_file(data["photo_file_id"])
        buf = io.BytesIO()
        await bot.download_file(tg_file.file_path, buf)
        jpg_bytes = compress_image(buf.getvalue())
        img_url = await asyncio.to_thread(upload_photo_to_supabase, jpg_bytes)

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
            "status": "available",
            "is_new": True
        }

        def post_item():
            return requests.post(
                f"{SB_URL}/rest/v1/products",
                headers=sb_headers({"Prefer": "return=representation"}),
                json=payload,
                timeout=20
            )

        res = await asyncio.to_thread(post_item)
        if res.status_code in (200, 201):
            await wait_msg.delete()
            await message.answer(
                f"✅ **Товар успешно опубликован!**\n\n"
                f"🏷 {data['title']} ({data['brand']})\n"
                f"📂 Категория: {data['category']}\n"
                f"💰 Цена: {data['price']} BYN\n"
                f"✨ Качество: {data['quality']} | {data['condition']}",
                reply_markup=main_kb(message.from_user.id),
                parse_mode="Markdown"
            )
        else:
            await wait_msg.edit_text(f"❌ Ошибка базы ({res.status_code}):\n{res.text[:350]}")
            await message.answer("Выберите действие:", reply_markup=main_kb(message.from_user.id))
    except Exception as e:
        await wait_msg.edit_text(f"❌ Сбой при публикации: {e}")
        await message.answer("Выберите действие:", reply_markup=main_kb(message.from_user.id))


@dp.message(F.text.lower().contains("товары"))
@dp.message(F.text.lower().contains("sold"))
async def list_products(message: Message):
    if not is_admin(message.from_user.id):
        return
    err = check_sb_config()
    if err:
        await message.answer(f"❌ {err}")
        return

    try:
        def fetch_items():
            return requests.get(
                f"{SB_URL}/rest/v1/products?select=id,title,brand,price,status&order=id.desc&limit=25",
                headers=sb_headers(),
                timeout=15
            )

        res = await asyncio.to_thread(fetch_items)
        if res.status_code != 200:
            await message.answer(f"❌ Ошибка загрузки списка ({res.status_code}):\n{res.text[:300]}")
            return

        items = res.json()
        if not items:
            await message.answer("📭 В каталоге пока нет товаров.", reply_markup=main_kb(message.from_user.id))
            return

        await message.answer("📋 **Последние 25 товаров в каталоге:**", parse_mode="Markdown")
        for it in items:
            st = "🔴 SOLD" if it.get("status") == "sold" else "🟢 В наличии"
            toggle_text = "✅ Вернуть в наличие" if it.get("status") == "sold" else "🔴 Отметить SOLD"
            toggle_target = "available" if it.get("status") == "sold" else "sold"
            kb = InlineKeyboardMarkup(inline_keyboard=[[
                InlineKeyboardButton(text=toggle_text, callback_data=f"st_{it['id']}_{toggle_target}"),
                InlineKeyboardButton(text="🗑 Удалить", callback_data=f"del_{it['id']}")
            ]])
            await message.answer(
                f"**{it.get('title')}** ({it.get('brand')}) — {it.get('price')} BYN\nСтатус: {st}",
                reply_markup=kb,
                parse_mode="Markdown"
            )
    except Exception as e:
        await message.answer(f"❌ Ошибка загрузки списка: {e}")


@dp.callback_query(F.data.startswith("st_"))
async def cb_toggle_status(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    _, pid, new_st = call.data.split("_", 2)

    def patch_item():
        return requests.patch(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
            json={"status": new_st},
            timeout=15
        )

    res = await asyncio.to_thread(patch_item)
    if res.status_code in (200, 204):
        st_label = "🔴 SOLD" if new_st == "sold" else "🟢 В наличии"
        await call.answer(f"Статус обновлён: {st_label}")
        await call.message.edit_text(f"Товар #{pid} — статус изменён на **{st_label}**", parse_mode="Markdown")
    else:
        await call.answer("Ошибка обновления", show_alert=True)


@dp.callback_query(F.data.startswith("del_"))
async def cb_delete_item(call: CallbackQuery):
    if not is_admin(call.from_user.id):
        await call.answer("Нет доступа", show_alert=True)
        return
    pid = call.data.split("_", 1)[1]

    def del_item():
        return requests.delete(
            f"{SB_URL}/rest/v1/products?id=eq.{pid}",
            headers=sb_headers(),
            timeout=15
        )

    res = await asyncio.to_thread(del_item)
    if res.status_code in (200, 204):
        await call.answer("Товар удалён")
        await call.message.edit_text(f"🗑 Товар #{pid} удалён из каталога.")
    else:
        await call.answer("Ошибка удаления", show_alert=True)


async def handle_health(request):
    if os.path.exists("index.html"):
        return web.FileResponse("index.html")
    return web.Response(text="TBM STORE OK")


async def main():
    app = web.Application()
    app.router.add_get("/", handle_health)
    app.router.add_route("HEAD", "/", handle_health)

    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()

    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
