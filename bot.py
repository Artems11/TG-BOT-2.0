import os, asyncio, logging
from aiohttp import web, ClientSession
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
    runner = web.AppRunner(app, access_log=logging.getLogger("aiohttp.access"))
    await runner.setup()
    try:
        port = int(os.getenv('PORT', '8000'))
        await web.TCPSite(runner, '0.0.0.0', port).start()
        logging.info('HTTP server listening on 0.0.0.0:%s', port)
        async with ClientSession() as session:
            async with session.get(f'http://127.0.0.1:{port}/health') as response:
                logging.info('Local health check: HTTP %s %s', response.status, await response.text())
        await dp.start_polling(bot)
    finally:
        await runner.cleanup()
        await bot.session.close()

if __name__ == '__main__':
    asyncio.run(main())
