import os, asyncio, sqlite3, json, hmac, hashlib, time, secrets
from pathlib import Path
from urllib.parse import parse_qsl
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.filters import CommandStart
TOKEN=os.environ.get('BOT_TOKEN',''); URL=os.environ.get('WEBAPP_URL','').rstrip('/'); ADMINS={int(x) for x in os.environ.get('ADMIN_IDS','').replace(',', ' ').split()}; ROOT=Path(__file__).parent; DATA=Path(os.environ.get('DATA_DIR',str(ROOT/'data'))); DATA.mkdir(parents=True,exist_ok=True)
db=sqlite3.connect(DATA/'alpha.sqlite'); db.row_factory=sqlite3.Row
db.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT); CREATE TABLE IF NOT EXISTS lessons(id INTEGER PRIMARY KEY,student INTEGER,title TEXT,file TEXT,filename TEXT,topic TEXT); CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,lesson INTEGER,task TEXT,answer TEXT,correct INTEGER);''')
BANK=json.loads((ROOT/'bank.json').read_text()); dp=Dispatcher(); bot=None

def rows(sql,*args): return [dict(r) for r in db.execute(sql,args)]
def write(sql,*args): c=db.execute(sql,args);db.commit();return c.lastrowid

def auth(r):
 raw=r.headers.get('X-Telegram-Init-Data',''); d=dict(parse_qsl(raw,keep_blank_values=True)); sig=d.pop('hash',''); key=hmac.new(b'WebAppData',TOKEN.encode(),hashlib.sha256).digest(); expected=hmac.new(key,'\n'.join(f'{k}={v}' for k,v in sorted(d.items())).encode(),hashlib.sha256).hexdigest()
 try:
  if not hmac.compare_digest(sig,expected) or abs(time.time()-int(d['auth_date']))>86400: raise ValueError()
  return int(json.loads(d['user'])['id'])
 except Exception: raise web.HTTPUnauthorized(text='Открой приложение через Telegram')

def student(r,u):
 if u not in ADMINS:return u
 try:return int(r.query.get('student',u))
 except ValueError:raise web.HTTPBadRequest()

@dp.message(CommandStart())
async def start(m:Message):
 write('INSERT OR REPLACE INTO users VALUES (?,?)',m.from_user.id,m.from_user.full_name)
 await m.answer('Открывай учебный кабинет. Твой ID: '+str(m.from_user.id),reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть кабинет',web_app=WebAppInfo(url=URL))]]))

async def state(r):
 u=auth(r); s=student(r,u); ls=rows('SELECT id,title,filename,topic,student FROM lessons WHERE student=? ORDER BY id DESC',s)
 for l in ls:
  l['tasks']=[{'id':k,'image':v.get('image')} for k,v in BANK.get(l['topic'],{}).items()]; l['attempts']=rows('SELECT task,answer,correct FROM attempts WHERE lesson=? ORDER BY id',l['id'])
 return web.json_response({'admin':u in ADMINS,'me':u,'students':rows('SELECT * FROM users ORDER BY name') if u in ADMINS else [],'topics':list(BANK),'lessons':ls})

async def upload(r):
 u=auth(r)
 if u not in ADMINS:raise web.HTTPForbidden()
 form=await r.post(); s=int(form['student']); topic=str(form['topic']); f=form['pdf']; title=str(form['title']).strip()
 if not rows('SELECT id FROM users WHERE id=?',s) or topic not in BANK or not title:raise web.HTTPBadRequest(text='Проверь поля')
 content=f.file.read();
 if not content.startswith(b'%PDF-') or len(content)>19*1024*1024:raise web.HTTPBadRequest(text='PDF до 19 МБ')
 from aiogram.types import BufferedInputFile
 sent=await bot.send_document(s,BufferedInputFile(content,filename=f.filename),caption='Конспект: '+title[:200]); write('INSERT INTO lessons(student,title,file,filename,topic) VALUES(?,?,?,?,?)',s,title,sent.document.file_id,f.filename,topic)
 return web.json_response({'ok':True})

async def answer(r):
 u=auth(r); s=student(r,u); d=await r.json(); ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(d['lesson']),s)
 if not ls:raise web.HTTPForbidden()
 k=str(d['task']); v=BANK.get(ls[0]['topic'],{}).get(k); a=str(d['answer']).strip()
 if not v or not a or len(a)>4000:raise web.HTTPBadRequest()
 norm=lambda x:' '.join(x.casefold().split()); correct=int(norm(a)==norm(v['answer']));write('INSERT INTO attempts(lesson,task,answer,correct) VALUES(?,?,?,?)',ls[0]['id'],k,a,correct);return web.json_response({'correct':bool(correct)})

async def resend(r):
 u=auth(r); s=student(r,u); d=await r.json(); ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(d['lesson']),s)
 if not ls:raise web.HTTPForbidden()
 await bot.send_document(s,ls[0]['file']);return web.json_response({'ok':True})

async def index(r):return web.FileResponse(ROOT/'index.html')
async def main():
 global bot
 if not TOKEN or not URL or not ADMINS:raise RuntimeError('Set BOT_TOKEN, WEBAPP_URL, ADMIN_IDS')
 bot=Bot(TOKEN); app=web.Application(client_max_size=20*1024**2);app.add_routes([web.get('/',index),web.get('/api/state',state),web.post('/api/upload',upload),web.post('/api/answer',answer),web.post('/api/resend',resend),web.static('/static',ROOT/'static')]);runner=web.AppRunner(app);await runner.setup();await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','3000'))).start()
 try:await dp.start_polling(bot)
 finally:await runner.cleanup();await bot.session.close()
if __name__=='__main__':asyncio.run(main())
