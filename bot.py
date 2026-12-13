import os, asyncio, uuid, aiohttp

from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, CallbackQuery, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
SB_URL = "https://uziaeicbdpethfjxmxme.supabase.co"
SB_KEY = os.environ.get("SB_KEY", "")

ADMINS = [8608531032,5139010148]

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
HEADERS = {"apikey": SB_KEY, "Authorization": f"Bearer {SB_KEY}"}



class AddItem(StatesGroup):
    photo = State()
    title = State()
    brand = State()
    price = State()
    size = State()
    measurements = State()

menu_kb = ReplyKeyboardMarkup(keyboard=[
    [KeyboardButton(text="➕ Добавить шмотку")],
    [KeyboardButton(text="📦 Товары / Отметить SOLD")]
], resize_keyboard=True)

@dp.message(Command("start"))
async def cmd_start(m: Message):
    if m.from_user.id not in ADMINS:
        return await m.answer("Это магазин TBM STORE. Нажми кнопку «Магазин» внизу, чтобы открыть витрину.")
    await m.answer("Админ-панель TBM STORE готова. Выбери действие:", reply_markup=menu_kb)

@dp.message(F.text == "➕ Добавить шмотку")
async def start_add(m: Message, state: FSMContext):
    if m.from_user.id not in ADMINS: return
    await state.set_state(AddItem.photo)
    await m.answer("1/6. Отправь фотографию вещи:")

@dp.message(AddItem.photo, F.photo)
async def get_photo(m: Message, state: FSMContext):
    file = await bot.get_file(m.photo[-1].file_id)
    bio = await bot.download_file(file.file_path)
    fname = f"{uuid.uuid4().hex}.jpg"
    async with aiohttp.ClientSession() as s:
        async with s.post(f"{SB_URL}/storage/v1/object/items/{fname}", headers={**HEADERS, "Content-Type": "image/jpeg"}, data=bio.read()) as r:
            if r.status not in (200, 201):
                return await m.answer("Ошибка загрузки фото в Supabase. Проверь SB_KEY.")
    await state.update_data(image=f"{SB_URL}/storage/v1/object/public/items/{fname}")
    await state.set_state(AddItem.title)
    await m.answer("2/6. Введи название вещи (например: Zip Hoodie Vintage):")

@dp.message(AddItem.title)
async def get_title(m: Message, state: FSMContext):
    await state.update_data(title=m.text.strip())
    await state.set_state(AddItem.brand)
    await m.answer("3/6. Введи бренд (например: Supreme, Bape, Chrome Hearts):")

@dp.message(AddItem.brand)
async def get_brand(m: Message, state: FSMContext):
    await state.update_data(brand=m.text.strip())
    await state.set_state(AddItem.price)
    await m.answer("4/6. Введи цену в BYN (только число, например: 180):")

@dp.message(AddItem.price)
async def get_price(m: Message, state: FSMContext):
    if not m.text.strip().isdigit():
        return await m.answer("Введи только цифры, например: 180")
    await state.update_data(price=int(m.text.strip()))
    await state.set_state(AddItem.size)
    await m.answer("5/6. Введи размер (S, M, L, XL):")

@dp.message(AddItem.size)
async def get_size(m: Message, state: FSMContext):
    await state.update_data(size=m.text.strip().upper())
    await state.set_state(AddItem.measurements)
    await m.answer("6/6. Введи замеры (например: Длина 70, грудь 58) или отправь «-»:")

@dp.message(AddItem.measurements)
async def finish_add(m: Message, state: FSMContext):
    data = await state.get_data()
    meas = "" if m.text.strip() == "-" else m.text.strip()
    payload = {
        "title": data["title"], "brand": data["brand"], "price": data["price"],
        "size": data["size"], "measurements": meas, "status": "available",
        "is_new": True, "images": [data["image"]]
    }
    async with aiohttp.ClientSession() as s:
        async with s.post(f"{SB_URL}/rest/v1/products", headers={**HEADERS, "Content-Type": "application/json"}, json=payload) as r:
            if r.status not in (200, 201):
                err = await r.text()
                return await m.answer(f"❌ Ошибка базы ({r.status}): {err[:250]}", reply_markup=menu_kb)
    await state.clear()
    await m.answer(f"✅ Готово! Вещь «{data['title']}» ({data['price']} BYN) опубликована в магазине с плашкой NEW.", reply_markup=menu_kb)


@dp.message(F.text == "📦 Товары / Отметить SOLD")
async def list_items(m: Message):
    if m.from_user.id not in ADMINS: return
    async with aiohttp.ClientSession() as s:
        async with s.get(f"{SB_URL}/rest/v1/products?status=eq.available&order=id.desc", headers=HEADERS) as r:
            items = await r.json()
    if not items:
        return await m.answer("В базе пока нет активных товаров.")
    for it in items[:15]:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔴 Отметить SOLD", callback_data=f"sold_{it['id']}")]])
        await m.answer(f"• {it['brand']} — {it['title']} ({it['price']} BYN)", reply_markup=kb)

@dp.callback_query(F.data.startswith("sold_"))
async def mark_sold(c: CallbackQuery):
    if c.from_user.id not in ADMINS: return
    pid = c.data.split("_")[1]
    async with aiohttp.ClientSession() as s:
        await s.patch(f"{SB_URL}/rest/v1/products?id=eq.{pid}", headers={**HEADERS, "Content-Type": "application/json"}, json={"status": "sold", "is_new": False})
    await c.message.edit_text(c.message.text + "\n\n✅ Перенесено в Архив (SOLD)")

from aiohttp import web

async def main():
    app = web.Application()
    app.router.add_get("/", lambda r: web.Response(text="TBM Bot is running"))
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(os.environ.get("PORT", 10000))).start()
    me = await bot.get_me()
    print(f"✅ Бот @{me.username} успешно запущен!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())


