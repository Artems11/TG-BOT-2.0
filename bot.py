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
db.executescript("""CREATE TABLE IF NOT EXISTS schedule(id INTEGER PRIMARY KEY,student INTEGER,title TEXT,topic TEXT,start TEXT,duration INTEGER, status TEXT DEFAULT 'planned',lesson INTEGER); CREATE TABLE IF NOT EXISTS drafts(lesson INTEGER,task TEXT,answer TEXT,PRIMARY KEY(lesson,task));""")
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
  l['drafts']={x['task']:x['answer'] for x in rows('SELECT task,answer FROM drafts WHERE lesson=?',l['id'])}; l['tasks']=[{'id':k,'image':v.get('image')} for k,v in BANK.get(l['topic'],{}).items()]; l['attempts']=rows('SELECT task,answer,correct FROM attempts WHERE lesson=? ORDER BY id',l['id'])
 return web.json_response({'admin':u in ADMINS,'me':u,'students':rows('SELECT * FROM users ORDER BY name') if u in ADMINS else [],'topics':list(BANK),'lessons':ls,'schedule':rows('SELECT * FROM schedule ORDER BY start') if u in ADMINS else rows('SELECT * FROM schedule WHERE student=? ORDER BY start',s)})

async def upload(r):
 u=auth(r)
 if u not in ADMINS:raise web.HTTPForbidden()
 form=await r.post(); sid=int(form.get('schedule') or 0); s=int(form['student']); topic=str(form['topic']); f=form['pdf']; title=str(form['title']).strip()
 if not rows('SELECT id FROM users WHERE id=?',s) or topic not in BANK or not title:raise web.HTTPBadRequest(text='Проверь поля')
 if sid and not rows("SELECT id FROM schedule WHERE id=? AND student=? AND status='planned'",sid,s):raise web.HTTPBadRequest(text='Занятие уже закрыто или не найдено')
 content=f.file.read();
 if not content.startswith(b'%PDF-') or len(content)>19*1024*1024:raise web.HTTPBadRequest(text='PDF до 19 МБ')
 from aiogram.types import BufferedInputFile
 sent=await bot.send_document(s,BufferedInputFile(content,filename=f.filename),caption='Конспект: '+title[:200]); lid=write('INSERT INTO lessons(student,title,file,filename,topic) VALUES(?,?,?,?,?)',s,title,sent.document.file_id,f.filename,topic)
 if sid:write("UPDATE schedule SET status='completed',lesson=? WHERE id=?",lid,sid)
 return web.json_response({'ok':True})

async def answer(r):
 u=auth(r); s=student(r,u); d=await r.json(); ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(d['lesson']),s)
 if not ls:raise web.HTTPForbidden()
 k=str(d['task']); v=BANK.get(ls[0]['topic'],{}).get(k); a=str(d['answer']).strip()
 if not v or not a or len(a)>4000:raise web.HTTPBadRequest()
 if rows('SELECT id FROM attempts WHERE lesson=? AND task=? AND correct=1',ls[0]['id'],k):return web.json_response({'correct':True,'locked':True})
 norm=lambda x:' '.join(x.casefold().split()); correct=int(norm(a)==norm(v['answer']));write('INSERT INTO attempts(lesson,task,answer,correct) VALUES(?,?,?,?)',ls[0]['id'],k,a,correct);return web.json_response({'correct':bool(correct)})

async def draft(r):
 u=auth(r);s=student(r,u);d=await r.json();lid=int(d['lesson']);k=str(d['task']);ls=rows('SELECT topic FROM lessons WHERE id=? AND student=?',lid,s)
 if not ls or k not in BANK.get(ls[0]['topic'],{}):raise web.HTTPForbidden()
 if not rows('SELECT id FROM attempts WHERE lesson=? AND task=? AND correct=1',lid,k):write('INSERT OR REPLACE INTO drafts VALUES(?,?,?)',lid,k,str(d['answer'])[:4000])
 return web.json_response({'ok':True})

async def schedule(r):
 from datetime import datetime,timedelta
 u=auth(r)
 if u not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();sid=int(d.get('id') or 0)
 if d.get('cancel'):
  write("UPDATE schedule SET status='cancelled' WHERE id=? AND status='planned'",sid);return web.json_response({'ok':True})
 try:
  start=datetime.fromisoformat(d['start']);duration=int(d['duration']);st=int(d['student']);title=str(d['title']).strip();topic=d['topic'];repeat=int(d.get('repeat',1))
  if start.tzinfo or not 1<=duration<=480 or not 1<=repeat<=52 or not title or topic not in BANK or not rows('SELECT id FROM users WHERE id=?',st):raise ValueError()
 except Exception:raise web.HTTPBadRequest(text='Проверь поля расписания')
 if sid and not rows("SELECT id FROM schedule WHERE id=? AND status='planned'",sid):raise web.HTTPBadRequest(text='Занятие закрыто')
 dates=[start+timedelta(weeks=i) for i in range(1 if sid else repeat)]
 for dt in dates:
  for x in rows("SELECT * FROM schedule WHERE status='planned' AND id!=?",sid):
   a=datetime.fromisoformat(x['start']);b=a+timedelta(minutes=x['duration'])
   if dt<b and dt+timedelta(minutes=duration)>a:raise web.HTTPConflict(text='Пересечение занятий: '+x['start'])
 for dt in dates:
  if sid:write('UPDATE schedule SET student=?,title=?,topic=?,start=?,duration=? WHERE id=?',st,title,topic,dt.isoformat(timespec='minutes'),duration,sid)
  else:write('INSERT INTO schedule(student,title,topic,start,duration) VALUES(?,?,?,?,?)',st,title,topic,dt.isoformat(timespec='minutes'),duration)
 return web.json_response({'ok':True})

async def resend(r):
 u=auth(r); s=student(r,u); d=await r.json(); ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(d['lesson']),s)
 if not ls:raise web.HTTPForbidden()
 await bot.send_document(s,ls[0]['file']);return web.json_response({'ok':True})

async def index(r):return web.FileResponse(ROOT/'index.html',headers={'Cache-Control':'no-store'})
async def main():
 global bot
 if not TOKEN or not URL or not ADMINS:raise RuntimeError('Set BOT_TOKEN, WEBAPP_URL, ADMIN_IDS')
 bot=Bot(TOKEN); app=web.Application(client_max_size=20*1024**2);app.add_routes([web.get('/',index),web.get('/api/state',state),web.post('/api/upload',upload),web.post('/api/answer',answer),web.post('/api/resend',resend),web.post('/api/draft',draft),web.post('/api/schedule',schedule),web.static('/static',ROOT/'static')]);runner=web.AppRunner(app);await runner.setup();await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','3000'))).start()
 try:await dp.start_polling(bot)
 finally:await runner.cleanup();await bot.session.close()
if __name__=='__main__':asyncio.run(main())
