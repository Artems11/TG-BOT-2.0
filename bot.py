import os, asyncio, logging
from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.filters import CommandStart
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from pathlib import Path

async def main():
    logging.basicConfig(level=logging.INFO)
    bot = Bot(os.environ['BOT_TOKEN'])
    url = os.environ['WEBAPP_URL'].rstrip('/')
    if not url.startswith('https://'):
        raise ValueError('WEBAPP_URL must use HTTPS')
    dp = Dispatcher()
    @dp.message(CommandStart())
    async def start(message: Message):
        await message.answer('Тестовый кабинет преподавателя', reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть кабинет', web_app=WebAppInfo(url=url))]]))
    app = web.Application()
    async def index(request):
        return web.FileResponse(Path(__file__).with_name('index.html'))
    async def health(request):
        return web.json_response({'ok': True})
    app.router.add_get('/', index)
    app.router.add_get('/health', health)
    runner = web.AppRunner(app)
    await runner.setup()
    try:
        await web.TCPSite(runner, '0.0.0.0', int(os.getenv('PORT','8000'))).start()
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()

if __name__ == '__main__':
    asyncio.run(main())
