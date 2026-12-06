import os, asyncio, sqlite3, json, hmac, hashlib, time, secrets
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit, urlunsplit, urlencode
from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo
from aiohttp import web
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.filters import CommandStart
TOKEN=os.environ.get('BOT_TOKEN',''); URL=os.environ.get('WEBAPP_URL','').rstrip('/'); ADMINS={int(x) for x in os.environ.get('ADMIN_IDS','').replace(',', ' ').split()}; ROOT=Path(__file__).parent; DATA=Path(os.environ.get('DATA_DIR',str(ROOT/'data'))); DATA.mkdir(parents=True,exist_ok=True)
db=sqlite3.connect(DATA/'alpha.sqlite'); db.row_factory=sqlite3.Row
db.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT); CREATE TABLE IF NOT EXISTS lessons(id INTEGER PRIMARY KEY,student INTEGER,title TEXT,file TEXT,filename TEXT,topic TEXT); CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,lesson INTEGER,task TEXT,answer TEXT,correct INTEGER);''')
db.executescript("""CREATE TABLE IF NOT EXISTS schedule(id INTEGER PRIMARY KEY,student INTEGER,title TEXT,topic TEXT,start TEXT,duration INTEGER, status TEXT DEFAULT 'planned',lesson INTEGER); CREATE TABLE IF NOT EXISTS drafts(lesson INTEGER,task TEXT,answer TEXT,PRIMARY KEY(lesson,task));""")
for table, col, typ in [('schedule','rate','INTEGER DEFAULT 0'),('schedule','series','TEXT'),('schedule','course',"TEXT DEFAULT 'ege'"),('lessons','course',"TEXT DEFAULT 'ege'")]:
 if col not in [r[1] for r in db.execute(f'PRAGMA table_info({table})')]: db.execute(f'ALTER TABLE {table} ADD COLUMN {col} {typ}')
db.executescript("""CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY,student INTEGER,amount INTEGER,day TEXT,note TEXT); CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid INTEGER,expires INTEGER); CREATE TABLE IF NOT EXISTS login_codes(token TEXT PRIMARY KEY,uid INTEGER,expires INTEGER); CREATE TABLE IF NOT EXISTS plans(student INTEGER,course TEXT,topic TEXT,done INTEGER,PRIMARY KEY(student,course,topic));""")
db.commit()
BUILD='0.3'
BANK=json.loads((ROOT/'bank.json').read_text()); dp=Dispatcher(); bot=None

def rows(sql,*args): return [dict(r) for r in db.execute(sql,args)]
def write(sql,*args): c=db.execute(sql,args);db.commit();return c.lastrowid

def auth(r):
 session=r.cookies.get('session',''); hit=rows('SELECT uid FROM sessions WHERE token=? AND expires>?',hashlib.sha256(session.encode()).hexdigest(),int(time.time())) if session else []
 if hit:return hit[0]['uid']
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
 await m.answer('Открывай учебный кабинет. Твой ID: '+str(m.from_user.id),reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть кабинет',web_app=WebAppInfo(url=version_url()))]]))

def version_url():
 p=urlsplit(URL); q=dict(parse_qsl(p.query));q['v']=BUILD;return urlunsplit((p.scheme,p.netloc,p.path or '/',urlencode(q),''))

@dp.message(F.text == '/web')
async def browser_login(m:Message):
 if m.chat.type!='private':return
 write('INSERT OR REPLACE INTO users VALUES (?,?)',m.from_user.id,m.from_user.full_name)
 code=secrets.token_urlsafe(32);write('INSERT INTO login_codes VALUES (?,?,?)',hashlib.sha256(code.encode()).hexdigest(),m.from_user.id,int(time.time())+300)
 p=urlsplit(URL);link=urlunsplit((p.scheme,p.netloc,'/login',urlencode({'code':code}),''));await m.answer('Одноразовый вход на сайт (5 минут). Не пересылай ссылку.',reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Войти в браузере',url=link)]]))

async def login(r):
 key=hashlib.sha256(r.query.get('code','').encode()).hexdigest();hit=rows('SELECT uid FROM login_codes WHERE token=? AND expires>?',key,int(time.time()))
 if not hit:raise web.HTTPUnauthorized(text='Запроси новую ссылку командой /web')
 write('DELETE FROM login_codes WHERE token=?',key);token=secrets.token_urlsafe(32);write('INSERT INTO sessions VALUES (?,?,?)',hashlib.sha256(token.encode()).hexdigest(),hit[0]['uid'],int(time.time())+86400*7)
 response=web.HTTPFound('/?v='+BUILD);response.set_cookie('session',token,httponly=True,secure=True,samesite='Strict',max_age=86400*7);response.headers['Referrer-Policy']='no-referrer';response.headers['Cache-Control']='no-store';return response

async def logout(r):
 write('DELETE FROM sessions WHERE token=?',hashlib.sha256(r.cookies.get('session','').encode()).hexdigest());response=web.json_response({'ok':True});response.del_cookie('session');return response

async def finance(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();s=int(d['student']);amount=int(d['amount']);day=date.fromisoformat(d['day']).isoformat()
 if amount<=0 or not rows('SELECT id FROM users WHERE id=?',s):raise web.HTTPBadRequest(text='Проверь сумму и ученика')
 write('INSERT INTO payments(student,amount,day,note) VALUES(?,?,?,?)',s,amount,day,str(d.get('note',''))[:300]);return web.json_response({'ok':True})

async def plan(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();s=int(d['student']);course=d['course'];topic=str(d['topic']).strip()
 if course not in ('ege','python') or not topic or not rows('SELECT id FROM users WHERE id=?',s):raise web.HTTPBadRequest()
 write('INSERT OR REPLACE INTO plans VALUES(?,?,?,?)',s,course,topic,int(bool(d['done'])));return web.json_response({'ok':True})

async def state(r):
 u=auth(r); s=student(r,u); ls=rows('SELECT id,title,filename,topic,student FROM lessons WHERE student=? ORDER BY id DESC',s)
 for l in ls:
  l['drafts']={x['task']:x['answer'] for x in rows('SELECT task,answer FROM drafts WHERE lesson=?',l['id'])}; l['tasks']=[{'id':k,'image':v.get('image')} for k,v in BANK.get(l['topic'],{}).items()]; l['attempts']=rows('SELECT task,answer,correct FROM attempts WHERE lesson=? ORDER BY id',l['id'])
 return web.json_response({'admin':u in ADMINS,'me':u,'students':rows('SELECT * FROM users ORDER BY name') if u in ADMINS else [],'topics':list(BANK),'payments':rows('SELECT * FROM payments ORDER BY day DESC') if u in ADMINS else [],'plans':rows('SELECT * FROM plans') if u in ADMINS else rows('SELECT * FROM plans WHERE student=?',s),'lessons':ls,'schedule':rows('SELECT * FROM schedule ORDER BY start') if u in ADMINS else rows('SELECT * FROM schedule WHERE student=? ORDER BY start',s)})

async def upload(r):
 u=auth(r)
 if u not in ADMINS:raise web.HTTPForbidden()
 form=await r.post(); sid=int(form.get('schedule') or 0); s=int(form['student']); topic=str(form['topic']); f=form['pdf']; title=str(form['title']).strip()
 if not rows('SELECT id FROM users WHERE id=?',s) or (topic not in BANK and topic!='') or not title:raise web.HTTPBadRequest(text='Проверь поля')
 if sid and not rows("SELECT id FROM schedule WHERE id=? AND student=? AND status='planned' AND (course!='python' OR ?='')",sid,s,topic):raise web.HTTPBadRequest(text='Занятие уже закрыто или не найдено')
 content=f.file.read();
 if not content.startswith(b'%PDF-') or len(content)>19*1024*1024:raise web.HTTPBadRequest(text='PDF до 19 МБ')
 from aiogram.types import BufferedInputFile
 sent=await bot.send_document(s,BufferedInputFile(content,filename=f.filename),caption='Конспект: '+title[:200]); lid=write('INSERT INTO lessons(student,title,file,filename,topic) VALUES(?,?,?,?,?)',s,title,sent.document.file_id,f.filename,topic)
 if sid:
  write("UPDATE schedule SET status='completed',lesson=? WHERE id=?",lid,sid)
  x=rows('SELECT course,title FROM schedule WHERE id=?',sid)[0];write('UPDATE lessons SET course=? WHERE id=?',x['course'],lid);write('INSERT OR REPLACE INTO plans VALUES(?,?,?,1)',s,x['course'],title)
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
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();sid=int(d.get('id') or 0);old=rows('SELECT * FROM schedule WHERE id=?',sid) if sid else []
 if sid and not old:raise web.HTTPNotFound()
 if d.get('cancel') or d.get('complete'):
  if not old or old[0]['status']!='planned':raise web.HTTPBadRequest(text='Занятие закрыто')
  write('UPDATE schedule SET status=? WHERE id=?','cancelled' if d.get('cancel') else 'completed',sid);return web.json_response({'ok':True})
 try:
  start=datetime.fromisoformat(d['start']);duration=int(d['duration']);st=int(d['student']);title=str(d['title']).strip();topic=d.get('topic','');rate=int(d.get('rate',0));course=d.get('course','ege');end=date.fromisoformat(d.get('end') or start.date().isoformat());scope=d.get('scope','one')
  if start.tzinfo or not 1<=duration<=480 or not 0<=rate<=1000000 or not title or topic not in ['',*BANK] or course not in ('ege','python') or (course=='python' and topic) or not rows('SELECT id FROM users WHERE id=?',st) or not 0<=(end-start.date()).days<=370:raise ValueError()
 except Exception:raise web.HTTPBadRequest(text='Проверь поля расписания')
 if old and old[0]['status']!='planned':raise web.HTTPBadRequest(text='Занятие закрыто')
 series=old[0]['series'] if old else secrets.token_hex(12);targets=old
 if old and series and scope=='future' and (st!=old[0]['student'] or course!=old[0]['course']):raise web.HTTPBadRequest(text='Нельзя менять ученика или курс всей серии')
 if old and series and scope=='future':targets=rows("SELECT * FROM schedule WHERE series=? AND start>=? AND status='planned' ORDER BY start",series,old[0]['start'])
 if old: dates=[(x['id'],start+(datetime.fromisoformat(x['start'])-datetime.fromisoformat(old[0]['start'])),x) for x in targets]
 else: dates=[(0,start+timedelta(weeks=i),None) for i in range((end-start.date()).days//7+1)]
 excluded={x[0] for x in dates}; existing=[(datetime.fromisoformat(x['start']),x['duration']) for x in rows("SELECT * FROM schedule WHERE status!='cancelled'") if x['id'] not in excluded]
 for _,dt,_ in dates:
  if any(dt<a+timedelta(minutes=m) and dt+timedelta(minutes=duration)>a for a,m in existing):raise web.HTTPConflict(text='Пересечение занятий: '+dt.isoformat())
  existing.append((dt,duration))
 with db:
  for ident,dt,x in dates:
   # Future series changes preserve individually planned topics after the selected lesson.
   t,bank=(x['title'],x['topic']) if x and ident!=sid else (title,topic)
   if ident:db.execute('UPDATE schedule SET student=?,title=?,topic=?,start=?,duration=?,rate=?,course=? WHERE id=?',(st,t,bank,dt.isoformat(timespec='minutes'),duration,rate,course,ident))
   else:db.execute('INSERT INTO schedule(student,title,topic,start,duration,rate,course,series) VALUES(?,?,?,?,?,?,?,?)',(st,t,bank,dt.isoformat(timespec='minutes'),duration,rate,course,series))
 return web.json_response({'ok':True})

async def resend(r):
 u=auth(r); s=student(r,u); d=await r.json(); ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(d['lesson']),s)
 if not ls:raise web.HTTPForbidden()
 await bot.send_document(s,ls[0]['file']);return web.json_response({'ok':True})

async def index(r):return web.FileResponse(ROOT/'index.html',headers={'Cache-Control':'no-store'})
async def main():
 global bot
 if not TOKEN or not URL or not ADMINS:raise RuntimeError('Set BOT_TOKEN, WEBAPP_URL, ADMIN_IDS')
 bot=Bot(TOKEN); app=web.Application(client_max_size=20*1024**2);app.add_routes([web.get('/',index),web.get('/login',login),web.post('/api/logout',logout),web.post('/api/finance',finance),web.post('/api/plan',plan),web.get('/api/state',state),web.post('/api/upload',upload),web.post('/api/answer',answer),web.post('/api/resend',resend),web.post('/api/draft',draft),web.post('/api/schedule',schedule),web.static('/static',ROOT/'static')]);runner=web.AppRunner(app);await runner.setup();await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','3000'))).start()
 try:await dp.start_polling(bot)
 finally:await runner.cleanup();await bot.session.close()
if __name__=='__main__':asyncio.run(main())
