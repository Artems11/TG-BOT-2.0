import os, asyncio, sqlite3, json, hmac, hashlib, time, secrets
from contextlib import closing
from pathlib import Path
from aiohttp.helpers import content_disposition_header
from urllib.parse import parse_qsl, urlsplit, urlunsplit, urlencode
from datetime import datetime, timedelta, date, timezone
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
for table,col,typ in [("users","test","INTEGER DEFAULT 0"),("lessons","deadline","TEXT"),("lessons","localfile","TEXT"),("schedule","note","TEXT") ]:
 if col not in [r[1] for r in db.execute(f'PRAGMA table_info({table})')]: db.execute(f'ALTER TABLE {table} ADD COLUMN {col} {typ}')
db.executescript("CREATE TABLE IF NOT EXISTS invites(token TEXT PRIMARY KEY,student INTEGER); CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);")
if 'recurring' not in [r[1] for r in db.execute('PRAGMA table_info(schedule)')]:
 db.execute("ALTER TABLE schedule ADD COLUMN recurring INTEGER NOT NULL DEFAULT 0")
 db.execute("UPDATE schedule SET recurring=1 WHERE series IN (SELECT series FROM schedule WHERE series IS NOT NULL GROUP BY series HAVING COUNT(*)>1)")
db.execute("""CREATE TABLE IF NOT EXISTS homework_files(
 lesson INTEGER NOT NULL, kind TEXT NOT NULL, filename TEXT NOT NULL, content BLOB NOT NULL,
 PRIMARY KEY(lesson,kind))""")
db.execute("CREATE TABLE IF NOT EXISTS user_timezones(uid INTEGER PRIMARY KEY, zone TEXT NOT NULL)")
for table,column,definition in (
 ('schedule','rescheduled_from','TEXT'),
 ('schedule','lesson_topic',"TEXT NOT NULL DEFAULT ''"),
 ('lessons','lesson_topic',"TEXT NOT NULL DEFAULT ''"),
 ('lessons','has_homework','INTEGER NOT NULL DEFAULT 1'),
):
 if column not in [row[1] for row in db.execute(f'PRAGMA table_info({table})')]:
  db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
db.commit()
BUILD='0.4.6'
MSK=ZoneInfo('Europe/Moscow')
MAX_HOMEWORK_FILE=10*1024**2
MSK_OFFSETS=[0,*range(60,661,60),*range(-60,-901,-60)]
BANK=json.loads((ROOT/'bank.json').read_text())
GAME_NUMBERS=(19,20,21)
GAME_TOPICS=tuple(f'№ {number}' for number in GAME_NUMBERS)
GAME_COMBINED='№ 19–21'
game_variants=sorted({variant for topic in GAME_TOPICS for variant in BANK[topic]},key=int)
BANK[GAME_COMBINED]={
 f'{number}_{variant}':BANK[topic][variant]
 for variant in game_variants
 for number,topic in zip(GAME_NUMBERS,GAME_TOPICS)
 if variant in BANK[topic]
}
ASSIGNABLE_TOPICS=[
 GAME_COMBINED if topic==GAME_TOPICS[0] else topic
 for topic in BANK if topic not in (*GAME_TOPICS[1:],GAME_COMBINED)
]
HOMEWORK_DATA=ROOT/'homework_data'
HOMEWORK_MATERIALS={task['material'] for tasks in BANK.values() for task in tasks.values() if task.get('material')}
dp=Dispatcher(); bot=None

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

def time_zone(uid):
 saved=rows('SELECT zone FROM user_timezones WHERE uid=?',uid)
 if not saved:return MSK
 value=saved[0]['zone']
 if value.startswith('MSK:'):
  return timezone(timedelta(minutes=int(value[4:])+180))
 return ZoneInfo(value)

def local_time(value,zone):
 return datetime.fromisoformat(value).replace(tzinfo=MSK).astimezone(zone).replace(tzinfo=None)

def moscow_time(value,zone):
 aware=value.replace(tzinfo=zone)
 if aware.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)!=value:
  raise web.HTTPBadRequest(text='Это местное время пропущено при переводе часов. Выберите другое время.')
 return aware.astimezone(MSK).replace(tzinfo=None)

async def change_timezone(r):
 uid=auth(r);data=await r.json();offset=data.get('offset')
 if type(offset) is not int or not -900<=offset<=660 or offset%15:raise web.HTTPBadRequest(text='Выберите часовой пояс из списка')
 target=student(r,uid) if r.query.get('preview')=='1' else uid
 if target!=uid and not rows('SELECT id FROM users WHERE id=? AND test=1',target):raise web.HTTPForbidden()
 write('INSERT OR REPLACE INTO user_timezones VALUES(?,?)',target,f'MSK:{offset}')
 return web.json_response({'ok':True})

@dp.message(CommandStart())
async def start(m:Message):
 parts=(m.text or '').split(maxsplit=1)
 if len(parts)>1 and parts[1].startswith('join_') and m.chat.type=='private':
  hit=rows('SELECT student FROM invites WHERE token=?',parts[1][5:]);uid=m.from_user.id
  if not hit or uid in ADMINS or rows('SELECT id FROM users WHERE id=?',uid):await m.answer('Ссылка недействительна или аккаунт уже зарегистрирован.');return
  old=hit[0]['student']
  with db:
   for table in ('schedule','lessons','payments','plans'):db.execute(f'UPDATE {table} SET student=? WHERE student=?',(uid,old))
   db.execute('UPDATE user_timezones SET uid=? WHERE uid=?',(uid,old))
   db.execute('UPDATE users SET id=? WHERE id=?',(uid,old));db.execute('DELETE FROM invites WHERE student=?',(old,))
 write('INSERT INTO users(id,name) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name',m.from_user.id,m.from_user.full_name)
 await m.answer('Открывай учебный кабинет. Твой ID: '+str(m.from_user.id),reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть кабинет',web_app=WebAppInfo(url=version_url()))]]))

def version_url():
 p=urlsplit(URL); q=dict(parse_qsl(p.query));q['v']=BUILD;return urlunsplit((p.scheme,p.netloc,p.path or '/',urlencode(q),''))

@dp.message(F.text == '/web')
async def browser_login(m:Message):
 if m.chat.type!='private':return
 write('INSERT INTO users(id,name) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name',m.from_user.id,m.from_user.full_name)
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
 write('INSERT OR REPLACE INTO plans VALUES(?,?,?,?)',s,course,topic,int(bool(d.get('done',False))));return web.json_response({'ok':True})

async def state(r):
 u=auth(r); s=student(r,u); ls=rows('SELECT id,title,filename,topic,student,deadline,course,lesson_topic,has_homework FROM lessons WHERE student=? ORDER BY id DESC',s)
 for l in ls:
  l['files']={x['kind']:x['filename'] for x in rows('SELECT kind,filename FROM homework_files WHERE lesson=?',l['id'])}; l['drafts']={x['task']:x['answer'] for x in rows('SELECT task,answer FROM drafts WHERE lesson=?',l['id'])}; l['tasks']=[{'id':k,'image':v.get('image'),'prompt':v.get('prompt'),'material':v.get('material'),'multiline':'\n' in v['answer']} for k,v in BANK.get(l['topic'],{}).items()]; l['attempts']=rows('SELECT task,answer,correct FROM attempts WHERE lesson=? ORDER BY id',l['id'])
  if l['topic']==GAME_COMBINED:
   for item in l['tasks']:
    variant=int(item['id'].split('_')[1])
    item['variant']=variant
    item['questions_image']=f'/static/homework/19-21_{variant}-questions.webp'

 schedule_rows=rows('SELECT * FROM schedule ORDER BY start') if u in ADMINS and not r.query.get('student') else rows('SELECT id,student,title,topic,start,duration,status,lesson,course,lesson_topic,rescheduled_from FROM schedule WHERE student=? ORDER BY start',s)
 zone=time_zone(s if r.query.get('preview')=='1' else u)
 if zone!=MSK:
  for lesson in ls:
   if lesson['deadline']:lesson['deadline']=local_time(lesson['deadline'],zone).isoformat(timespec='minutes')
  for slot in schedule_rows:
   slot['instant']=datetime.fromisoformat(slot['start']).replace(tzinfo=MSK).isoformat()
   slot['start']=local_time(slot['start'],zone).isoformat(timespec='minutes')
   if slot['rescheduled_from']:slot['rescheduled_from']=local_time(slot['rescheduled_from'],zone).isoformat(timespec='minutes')
 offset=int(datetime.now(zone).utcoffset().total_seconds()//60)-180
 return web.json_response({'admin':u in ADMINS,'admin_ids':sorted(ADMINS) if u in ADMINS else [],'me':u,'students':rows('SELECT * FROM users ORDER BY name') if u in ADMINS else [],'topics':ASSIGNABLE_TOPICS,'catalog':{topic:list(BANK[topic]) for topic in ASSIGNABLE_TOPICS},'payments':rows('SELECT * FROM payments ORDER BY day DESC') if u in ADMINS else [],'plans':rows('SELECT * FROM plans') if u in ADMINS else rows('SELECT * FROM plans WHERE student=?',s),'lessons':ls,'schedule':schedule_rows,'timezone_offset':offset,'timezone_offsets':MSK_OFFSETS if offset in MSK_OFFSETS else [offset,*MSK_OFFSETS], 'year_end':year_end()})

upload_lock=asyncio.Lock()
async def upload(r):
 async with upload_lock:return await upload_inner(r)
async def upload_inner(r):
 u=auth(r)
 if u not in ADMINS:raise web.HTTPForbidden()
 form=await r.post(); sid=int(form.get('schedule') or 0); s=int(form['student']); topic=str(form.get('topic','')); f=form.get('pdf'); title=str(form['title']).strip()
 has_homework=form.get('has_homework','1')=='1'
 topic=topic if has_homework else ''
 lesson_topic=str(form.get('lesson_topic',''))
 if not rows('SELECT id FROM users WHERE id=?',s) or topic not in ('',*BANK) or lesson_topic not in ('',*BANK) or not title:raise web.HTTPBadRequest(text='Проверь поля')
 if sid and not rows("SELECT id FROM schedule WHERE id=? AND student=? AND status IN ('planned','rescheduled') AND (course!='python' OR ?='')",sid,s,topic):raise web.HTTPBadRequest(text='Занятие уже закрыто или не найдено')
 content=f.file.read() if getattr(f,'file',None) else b''
 attachment=read_homework_file(form.get('attachment')) if has_homework else None
 if content and (not content.startswith(b'%PDF-') or len(content)>19*1024*1024):raise web.HTTPBadRequest(text='PDF до 19 МБ')
 deadline=(form.get('deadline') or (datetime.now(MSK)+timedelta(days=7)).replace(tzinfo=None).isoformat(timespec='minutes')) if has_homework else None
 try:
  if has_homework and form.get('deadline'):
   local_deadline=datetime.fromisoformat(deadline)
   if local_deadline.tzinfo:raise ValueError()
   deadline=moscow_time(local_deadline,time_zone(u)).isoformat(timespec='minutes')
 except ValueError:raise web.HTTPBadRequest(text='Неверный дедлайн')
 filename=f.filename if content else ''; localfile=''; fileid=''
 if content:
  localfile=secrets.token_hex(24)+'.pdf'; (DATA/localfile).write_bytes(content)
  if s>0 and not rows('SELECT test FROM users WHERE id=? AND test=1',s):
   from aiogram.types import BufferedInputFile
   sent=await bot.send_document(s,BufferedInputFile(content,filename=filename),caption='Конспект: '+title[:200]);fileid=sent.document.file_id
 with db:
  lid=db.execute('INSERT INTO lessons(student,title,file,filename,topic,deadline,localfile,course,lesson_topic,has_homework) VALUES(?,?,?,?,?,?,?,?,?,?)',(s,title,fileid,filename,topic,deadline,localfile,rows('SELECT course FROM schedule WHERE id=?',sid)[0]['course'] if sid else 'ege',lesson_topic,int(has_homework))).lastrowid
  if attachment:db.execute('INSERT INTO homework_files VALUES (?,?,?,?)',(lid,'assignment',*attachment))
  if sid:db.execute("UPDATE schedule SET status='completed',lesson=?,title=?,topic=?,note=?,lesson_topic=? WHERE id=?",(lid,title,topic,str(form.get('note','')),lesson_topic,sid))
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
 async with upload_lock:return await schedule_inner(r)

async def schedule_inner(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 zone=time_zone(uid)
 d=await r.json();sid=int(d.get('id') or 0);old=rows('SELECT * FROM schedule WHERE id=?',sid) if sid else []
 if sid and not old:raise web.HTTPNotFound()
 if d.get('reschedule'):
  if not old or old[0]['status'] not in ('planned','rescheduled'):raise web.HTTPBadRequest(text='Занятие закрыто')
  slot=old[0]
  try:
   wall=datetime.fromisoformat(d['start'])
   if wall.tzinfo:raise ValueError()
   start=moscow_time(wall,zone).isoformat(timespec='minutes')
  except (ValueError,KeyError,TypeError):
   raise web.HTTPBadRequest(text='Укажите новую дату и время')
  if start==slot['start']:raise web.HTTPBadRequest(text='Выберите другое время')
  existing=[item for item in weekly_conflicts(slot['student']) if item['id']!=sid]
  ensure_free(datetime.fromisoformat(start),slot['duration'],existing)
  write("UPDATE schedule SET start=?,status='rescheduled',rescheduled_from=COALESCE(rescheduled_from,start) WHERE id=?",start,sid)
  return web.json_response({'ok':True})
 if d.get('cancel') or d.get('complete') or d.get('missed'):
  if not old or old[0]['status'] not in ('planned','rescheduled'):raise web.HTTPBadRequest(text='Занятие закрыто')
  write('UPDATE schedule SET status=? WHERE id=?','cancelled' if d.get('cancel') else 'missed' if d.get('missed') else 'completed',sid);return web.json_response({'ok':True})
 try:
  start=datetime.fromisoformat(d['start']);duration=int(d['duration']);st=int(d['student']);title=str(d['title']).strip();topic=d.get('topic','');rate=int(d.get('rate',0));course=d.get('course','ege');end=date.fromisoformat(d.get('end') or start.date().isoformat());scope=d.get('scope','one');lesson_topic=str(d.get('lesson_topic',old[0]['lesson_topic'] if old else ''))
  if start.tzinfo or not 1<=duration<=480 or not 0<=rate<=1000000 or not title or lesson_topic not in ('',*BANK) or topic not in ['',*BANK] or course not in ('ege','python') or (course=='python' and topic) or not rows('SELECT id FROM users WHERE id=?',st) or not 0<=(end-start.date()).days<=370:raise ValueError()
 except Exception:raise web.HTTPBadRequest(text='Проверь поля расписания')
 if old and old[0]['status'] not in ('planned','rescheduled'):raise web.HTTPBadRequest(text='Занятие закрыто')
 series=old[0]['series'] if old else secrets.token_hex(12);targets=old
 if old and series and scope=='future' and (st!=old[0]['student'] or course!=old[0]['course']):raise web.HTTPBadRequest(text='Нельзя менять ученика или курс всей серии')
 if old and series and scope=='future' and old[0]['status']=='planned':
  targets=rows("SELECT * FROM schedule WHERE series=? AND start>=? AND status='planned' ORDER BY start",series,old[0]['start'])
 if old:
  old_wall=local_time(old[0]['start'],zone)
  offset=start-old_wall
  dates=[(x['id'],moscow_time(local_time(x['start'],zone)+offset,zone) if offset else datetime.fromisoformat(x['start']),x) for x in targets]
 else:
  dates=[(0,moscow_time(start+timedelta(weeks=i),zone),None) for i in range((end-start.date()).days//7+1)]
 excluded={x[0] for x in dates}; existing=[(datetime.fromisoformat(x['start']),x['duration']) for x in rows("SELECT * FROM schedule WHERE status NOT IN ('cancelled','missed')") if x['id'] not in excluded]
 for _,dt,_ in dates:
  if any(dt<a+timedelta(minutes=m) and dt+timedelta(minutes=duration)>a for a,m in existing):raise web.HTTPConflict(text='Пересечение занятий: '+dt.isoformat())
  existing.append((dt,duration))
 with db:
  for ident,dt,x in dates:
   # Future series changes preserve individually planned topics after the selected lesson.
   t,bank=(x['title'],x['topic']) if x and ident!=sid else (title,topic)
   teaching_topic=x['lesson_topic'] if x and ident!=sid else lesson_topic
   if ident:db.execute('UPDATE schedule SET student=?,title=?,topic=?,start=?,duration=?,rate=?,course=?,lesson_topic=? WHERE id=?',(st,t,bank,dt.isoformat(timespec='minutes'),duration,rate,course,teaching_topic,ident))
   else:db.execute('INSERT INTO schedule(student,title,topic,start,duration,rate,course,series,recurring,lesson_topic) VALUES(?,?,?,?,?,?,?,?,?,?)',(st,t,bank,dt.isoformat(timespec='minutes'),duration,rate,course,series,int(bool(d.get('end'))),teaching_topic))
 return web.json_response({'ok':True})

async def resend(r):
 u=auth(r); s=student(r,u); d=await r.json(); ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(d['lesson']),s)
 if not ls:raise web.HTTPForbidden()
 if not ls[0]['file'] or rows('SELECT id FROM users WHERE id=? AND test=1',s):raise web.HTTPBadRequest(text='Используй открытие PDF в кабинете')
 await bot.send_document(s,ls[0]['file']);return web.json_response({'ok':True})

def year_end():
 x=rows("SELECT value FROM settings WHERE key='year_end'");now=datetime.now(MSK).date();return x[0]['value'] if x else date(now.year+(now.month>=9),6,30).isoformat()
async def settings(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();end=date.fromisoformat(d['end']);write("INSERT OR REPLACE INTO settings VALUES('year_end',?)",end.isoformat());return web.json_response({'ok':True})
async def create_student(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();n=str(d['name']).strip();test=int(bool(d.get('test',True)))
 if not n:raise web.HTTPBadRequest()
 ident=-secrets.randbelow(10**12)-1;write('INSERT INTO users(id,name,test) VALUES(?,?,?)',ident,n,test)
 return web.json_response({'ok':True,'id':ident})
async def invite(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();st=int(d['student'])
 if st>=0 or not rows('SELECT id FROM users WHERE id=? AND test=0',st):raise web.HTTPBadRequest()
 token=secrets.token_urlsafe(24);write('DELETE FROM invites WHERE student=?',st);write('INSERT INTO invites VALUES(?,?)',token,st);me=await bot.get_me();return web.json_response({'url':'https://t.me/'+me.username+'?start=join_'+token})
async def weekly(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 zone=time_zone(uid)
 d=await r.json()
 try:
  st=int(d['student']);duration=int(d['duration']);rate=int(d['rate']);course=d['course']
  slots=[(int(slot['day']),datetime.strptime(slot['time'],'%H:%M').time()) for slot in d['slots']]
  if not slots or len(slots)>7 or any(not 0<=day<=6 for day,_ in slots) or len({day for day,_ in slots})!=len(slots):raise ValueError()
  if not rows('SELECT id FROM users WHERE id=?',st) or not 1<=duration<=480 or not 0<=rate<=1000000 or course not in ('ege','python'):raise ValueError()
 except (KeyError,ValueError,TypeError):
  raise web.HTTPBadRequest(text='Проверьте дни, время и стоимость')
 end=date.fromisoformat(year_end());now=datetime.now(zone).replace(tzinfo=None);today=now.date()
 if not 0<=(end-today).days<=370:raise web.HTTPBadRequest(text='Укажите дату окончания учебного года в настройках')
 existing=weekly_conflicts(st);new=[]
 for day,clock in slots:
  dt=datetime.combine(today+timedelta(days=(day-today.weekday())%7),clock);series=secrets.token_hex(12)
  if dt<now:dt+=timedelta(days=7)
  while dt.date()<=end:
   stored=moscow_time(dt,zone)
   ensure_free(stored,duration,existing+new)
   new.append(dict(start=stored.isoformat(timespec='minutes'),duration=duration,series=series));dt+=timedelta(days=7)
 if not new:raise web.HTTPBadRequest(text='До конца учебного года нет занятий в выбранные дни')
 with db:
  db.executemany('INSERT INTO schedule(student,title,topic,start,duration,rate,course,series,recurring) VALUES(?,?,?,?,?,?,?,?,1)',[(st,'Тема не задана','',x['start'],duration,rate,course,x['series']) for x in new])
 return web.json_response({'ok':True})
def weekly_conflicts(student_id):
 return rows("""SELECT schedule.* FROM schedule JOIN users ON users.id=schedule.student
 WHERE status NOT IN ('cancelled','missed') AND users.test=(SELECT test FROM users WHERE id=?)""",student_id)

def ensure_free(start,duration,existing):
 end=start+timedelta(minutes=duration)
 for slot in existing:
  other=datetime.fromisoformat(slot['start'])
  if start<other+timedelta(minutes=slot['duration']) and end>other:
   raise web.HTTPConflict(text='Пересечение занятий: '+start.isoformat(timespec='minutes'))

async def weekly_series(r):
 async with upload_lock:return await weekly_series_inner(r)

async def weekly_series_inner(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 zone=time_zone(uid)
 d=await r.json()
 now=datetime.now(MSK).replace(tzinfo=None,second=0,microsecond=0)
 targets=rows("""SELECT * FROM schedule WHERE series=? AND recurring=1
 AND status IN ('planned','rescheduled') AND start>=? ORDER BY start""",str(d.get('series','')),now.isoformat(timespec='minutes'))
 if not targets:raise web.HTTPNotFound(text='Будущих занятий в этой серии нет')
 if d.get('action')=='delete':
  with db:
   db.executemany('DELETE FROM schedule WHERE id=?',[(slot['id'],) for slot in targets])
  return web.json_response({'ok':True})
 if d.get('action')!='edit':raise web.HTTPBadRequest()
 targets=[slot for slot in targets if slot['status']=='planned']
 if not targets:raise web.HTTPNotFound(text='В серии остались только перенесённые уроки. Измените их в журнале.')
 try:
  day=int(d['day']);clock=datetime.strptime(d['time'],'%H:%M').time()
  duration=int(d['duration']);rate=int(d['rate'])
  if not 0<=day<=6 or not 1<=duration<=480 or not 0<=rate<=1000000:raise ValueError()
 except (KeyError,TypeError,ValueError):
  raise web.HTTPBadRequest(text='Проверьте день, время и стоимость')
 first=local_time(targets[0]['start'],zone)
 new_first=datetime.combine(first.date()+timedelta(days=day-first.weekday()),clock)
 if new_first<datetime.now(zone).replace(tzinfo=None,second=0,microsecond=0):new_first+=timedelta(weeks=1)
 offset=new_first-first
 excluded={slot['id'] for slot in targets}
 existing=[slot for slot in weekly_conflicts(targets[0]['student']) if slot['id'] not in excluded]
 updates=[]
 end=date.fromisoformat(year_end())
 for slot in targets:
  wall=local_time(slot['start'],zone)+offset
  if wall.date()>end:
   raise web.HTTPBadRequest(text='Новое время переносит часть занятий за конец учебного года')
  start=moscow_time(wall,zone) if offset else datetime.fromisoformat(slot['start'])
  ensure_free(start,duration,existing)
  start_text=start.isoformat(timespec='minutes')
  updates.append((start_text,duration,rate,slot['id']))
  existing.append({'start':start_text,'duration':duration})
 with db:
  db.executemany('UPDATE schedule SET start=?,duration=?,rate=? WHERE id=?',updates)
 return web.json_response({'ok':True})

def read_homework_file(field):
 if not getattr(field,'filename',None):return None
 filename=field.filename.replace('\\','/').rsplit('/',1)[-1]
 filename=''.join(c for c in filename if c.isprintable()).strip()[:180]
 if not filename or filename in ('.','..'):raise web.HTTPBadRequest(text='У файла должно быть имя')
 content=field.file.read(MAX_HOMEWORK_FILE+1)
 if len(content)>MAX_HOMEWORK_FILE:raise web.HTTPBadRequest(text='Файл должен быть не больше 10 МБ')
 return filename,content

async def submit_homework_file(r):
 uid=auth(r);st=student(r,uid)
 form=await r.post()
 try:lid=int(form.get('lesson',''))
 except ValueError:raise web.HTTPBadRequest(text='Выберите домашнее задание')
 lessons=rows('SELECT topic FROM lessons WHERE id=? AND student=?',lid,st)
 if not lessons:raise web.HTTPNotFound()
 task=str(form.get('task',''))
 if task not in BANK.get(lessons[0]['topic'],{}):raise web.HTTPBadRequest(text='Выберите номер задания')
 attachment=read_homework_file(form.get('attachment'))
 if not attachment:raise web.HTTPBadRequest(text='Выберите файл')
 write('INSERT OR REPLACE INTO homework_files VALUES (?,?,?,?)',lid,'submission:'+task,*attachment)
 return web.json_response({'ok':True})

async def homework_material(r):
 filename=r.match_info['filename']
 if filename not in HOMEWORK_MATERIALS:raise web.HTTPNotFound()
 return web.FileResponse(HOMEWORK_DATA/filename,headers={
  'Content-Type':'application/octet-stream',
  'Content-Disposition':content_disposition_header('attachment',filename=filename,quote_fields=False),
  'Access-Control-Allow-Origin':'https://web.telegram.org',
  'X-Content-Type-Options':'nosniff',
 })

async def download_homework_file(r):
 uid=auth(r);st=student(r,uid)
 try:lid=int(r.query.get('lesson',''))
 except ValueError:raise web.HTTPBadRequest()
 matches=rows("""SELECT hf.filename,hf.content FROM homework_files hf
 JOIN lessons l ON l.id=hf.lesson WHERE l.id=? AND hf.kind=? AND l.student=?""",lid,r.query.get('kind'),st)
 if not matches:raise web.HTTPNotFound(text='Файл не найден')
 item=matches[0]
 return web.Response(body=item['content'],content_type='application/octet-stream',
  headers={'Content-Disposition':content_disposition_header('attachment',filename=item['filename']),
           'X-Content-Type-Options':'nosniff','Cache-Control':'private, no-store'})

async def unschedule_student(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 try:st=int(data['student'])
 except (KeyError,ValueError,TypeError):raise web.HTTPBadRequest()
 if not rows('SELECT id FROM users WHERE id=?',st):raise web.HTTPNotFound()
 async with upload_lock:
  with db:
   removed=db.execute("DELETE FROM schedule WHERE student=? AND status IN ('planned','rescheduled') AND lesson IS NULL",(st,)).rowcount
 return web.json_response({'ok':True,'removed':removed})

async def reset_students(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json()
 if d.get('confirm')!='УДАЛИТЬ УЧЕНИКОВ':raise web.HTTPBadRequest(text='Введите УДАЛИТЬ УЧЕНИКОВ')
 where='NOT IN ('+','.join('?' for _ in ADMINS)+')'
 ids=tuple(ADMINS)
 async with upload_lock:
  return purge_student_records(where,ids)

def purge_student_records(where,ids):
 if not rows(f'SELECT id FROM users WHERE id {where}',*ids) and not any(
  rows(f'SELECT 1 FROM {table} LIMIT 1') for table in ('schedule','lessons','payments','plans','invites')
 ):return web.json_response({'ok':True})
 # Save an isolated database snapshot before deleting records. PDF files stay on disk.
 backups=DATA/'backups'
 backups.mkdir(mode=0o700,exist_ok=True)
 backup=backups/('before-student-reset-'+secrets.token_hex(12)+'.sqlite')
 backup.touch(mode=0o600,exist_ok=False)
 with closing(sqlite3.connect(backup)) as copy:
  db.backup(copy)
 with db:
  for table in ('attempts','drafts','homework_files','schedule','lessons','payments','plans','invites'):
   db.execute(f'DELETE FROM {table}')
  for table in ('sessions','login_codes'):
   db.execute(f'DELETE FROM {table} WHERE uid {where}',ids)
  db.execute(f'DELETE FROM user_timezones WHERE uid {where}',ids)
  db.execute(f'DELETE FROM users WHERE id {where}',ids)
 return web.json_response({'ok':True})

async def replace_pdf(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 form=await r.post()
 try:lesson_id=int(form.get('lesson',''))
 except ValueError:raise web.HTTPBadRequest()
 async with upload_lock:
  if not rows('SELECT id FROM lessons WHERE id=?',lesson_id):raise web.HTTPNotFound()
  field=form.get('pdf')
  content=field.file.read(19*1024**2+1) if getattr(field,'file',None) else b''
  if not content.startswith(b'%PDF-') or len(content)>19*1024**2:
   raise web.HTTPBadRequest(text='Выберите PDF до 19 МБ')
  filename=Path(field.filename.replace('\\','/')).name
  filename=''.join(c for c in filename if c.isprintable()).strip()[:180] or 'Презентация.pdf'
  storage=secrets.token_hex(24)+'.pdf'
  (DATA/storage).write_bytes(content)
  try:
   write("UPDATE lessons SET localfile=?,filename=?,file='' WHERE id=?",storage,filename,lesson_id)
  except sqlite3.Error:
   (DATA/storage).unlink(missing_ok=True)
   raise
 return web.json_response({'ok':True})

async def pdf(r):
 u=auth(r);st=student(r,u);ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(r.query['lesson']),st)
 if not ls:raise web.HTTPForbidden()
 l=ls[0]
 filename=l['filename'] or l['title']+'.pdf'
 headers={'Cache-Control':'private, no-store',
          'Content-Disposition':content_disposition_header('attachment',filename=filename)}
 if l['localfile'] and (DATA/l['localfile']).is_file():return web.FileResponse(DATA/l['localfile'],headers={**headers,'Content-Type':'application/pdf'})
 if not l['file']:raise web.HTTPNotFound()
 import io
 buf=io.BytesIO();await bot.download(l['file'],destination=buf);return web.Response(body=buf.getvalue(),content_type='application/pdf',headers=headers)
async def index(r):return web.FileResponse(ROOT/'index.html',headers={'Cache-Control':'no-store'})
def create_app():
 app=web.Application(client_max_size=30*1024**2)
 app.add_routes([web.get('/',index),web.get('/login',login),web.post('/api/logout',logout),web.post('/api/finance',finance),web.post('/api/plan',plan),web.get('/api/state',state),web.post('/api/settings',settings),web.post('/api/timezone',change_timezone),web.post('/api/create_student',create_student),web.post('/api/weekly',weekly),web.post('/api/weekly_series',weekly_series),web.post('/api/homework_file',submit_homework_file),web.get('/api/homework_file',download_homework_file),web.get('/homework-material/{filename}',homework_material),web.post('/api/reset_students',reset_students),web.post('/api/unschedule_student',unschedule_student),web.post('/api/invite',invite),web.get('/api/pdf',pdf),web.post('/api/replace_pdf',replace_pdf),web.post('/api/upload',upload),web.post('/api/answer',answer),web.post('/api/resend',resend),web.post('/api/draft',draft),web.post('/api/schedule',schedule),web.static('/static',ROOT/'static')])
 return app

async def main():
 global bot
 if not TOKEN or not URL or not ADMINS:raise RuntimeError('Set BOT_TOKEN, WEBAPP_URL, ADMIN_IDS')
 bot=Bot(TOKEN);runner=web.AppRunner(create_app());await runner.setup();await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','3000'))).start()
 try:await dp.start_polling(bot)
 finally:await runner.cleanup();await bot.session.close()
if __name__=='__main__':asyncio.run(main())
