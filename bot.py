import os, asyncio, sqlite3, json, hmac, hashlib, time, secrets, re
from base64 import b64encode, urlsafe_b64encode
from contextlib import closing
from io import BytesIO
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile
from filecmp import cmp as same_file_contents
import logging

import jwt
from pathlib import Path
from aiohttp.helpers import content_disposition_header
from urllib.parse import parse_qsl, urlsplit, urlunsplit, urlencode
from datetime import datetime, timedelta, date, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from homework_pdf import page_layout, render_page
from homework_workbook import split_homework_workbook
from aiohttp import ClientError, ClientSession, ClientTimeout, web
from aiogram import Bot, Dispatcher, F
from aiogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, WebAppInfo
from aiogram.filters import CommandStart
from aiogram.exceptions import TelegramAPIError, TelegramNetworkError, TelegramServerError
TOKEN=os.environ.get('BOT_TOKEN',''); URL=os.environ.get('WEBAPP_URL','').rstrip('/'); ADMINS={int(x) for x in os.environ.get('ADMIN_IDS','').replace(',', ' ').split()}; ROOT=Path(__file__).parent; DATA=Path(os.environ.get('DATA_DIR',str(ROOT/'data'))); DATA.mkdir(parents=True,exist_ok=True)
TELEGRAM_ISSUER='https://oauth.telegram.org'
TELEGRAM_CLIENT_ID=os.getenv('TELEGRAM_CLIENT_ID','').strip()
TELEGRAM_CLIENT_SECRET=os.getenv('TELEGRAM_CLIENT_SECRET','').strip()
TELEGRAM_CALLBACK='/auth/telegram/callback'
LOGIN_FLOW_COOKIE='__Host-telegram_login'
LOGIN_FLOW_TTL=600
TELEGRAM_LOGIN_LOG=logging.getLogger('cabinet.telegram_login')
SESSION_TTL=180*86400
SESSION_REFRESH_INTERVAL=86400
db=sqlite3.connect(DATA/'alpha.sqlite'); db.row_factory=sqlite3.Row
db.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,name TEXT); CREATE TABLE IF NOT EXISTS lessons(id INTEGER PRIMARY KEY,student INTEGER,title TEXT,file TEXT,filename TEXT,topic TEXT); CREATE TABLE IF NOT EXISTS attempts(id INTEGER PRIMARY KEY,lesson INTEGER,task TEXT,answer TEXT,correct INTEGER);''')
db.executescript("""CREATE TABLE IF NOT EXISTS schedule(id INTEGER PRIMARY KEY,student INTEGER,title TEXT,topic TEXT,start TEXT,duration INTEGER, status TEXT DEFAULT 'planned',lesson INTEGER); CREATE TABLE IF NOT EXISTS drafts(lesson INTEGER,task TEXT,answer TEXT,PRIMARY KEY(lesson,task));""")
for table, col, typ in [('schedule','rate','INTEGER DEFAULT 0'),('schedule','series','TEXT'),('schedule','course',"TEXT DEFAULT 'ege'"),('lessons','course',"TEXT DEFAULT 'ege'")]:
 if col not in [r[1] for r in db.execute(f'PRAGMA table_info({table})')]: db.execute(f'ALTER TABLE {table} ADD COLUMN {col} {typ}')
db.executescript("""CREATE TABLE IF NOT EXISTS payments(id INTEGER PRIMARY KEY,student INTEGER,amount INTEGER,day TEXT,note TEXT); CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,uid INTEGER,expires INTEGER); CREATE TABLE IF NOT EXISTS login_codes(token TEXT PRIMARY KEY,uid INTEGER,expires INTEGER); CREATE TABLE IF NOT EXISTS plans(student INTEGER,course TEXT,topic TEXT,done INTEGER,PRIMARY KEY(student,course,topic));""")
if 'samesite' not in {row[1] for row in db.execute('PRAGMA table_info(sessions)')}:
 db.execute("ALTER TABLE sessions ADD COLUMN samesite TEXT NOT NULL DEFAULT 'Strict'")
db.execute('CREATE TABLE IF NOT EXISTS telegram_login_flows(state TEXT PRIMARY KEY,verifier TEXT NOT NULL,expires INTEGER NOT NULL)')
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
db.execute("CREATE TABLE IF NOT EXISTS deleted_student_access(uid INTEGER PRIMARY KEY)")
db.execute("""CREATE TABLE IF NOT EXISTS menu_preferences(
 uid INTEGER NOT NULL, role TEXT NOT NULL, preferences TEXT NOT NULL, PRIMARY KEY(uid,role))""")
db.execute("""CREATE TABLE IF NOT EXISTS homework_reports(
 id INTEGER PRIMARY KEY, lesson INTEGER NOT NULL, task TEXT NOT NULL, description TEXT NOT NULL, created_at TEXT NOT NULL)""")
for table,column,definition in (
 ('schedule','rescheduled_from','TEXT'),
 ('schedule','lesson_topic',"TEXT NOT NULL DEFAULT ''"),
 ('lessons','lesson_topic',"TEXT NOT NULL DEFAULT ''"),
 ('lessons','has_homework','INTEGER NOT NULL DEFAULT 1'),
 ('lessons','task_snapshot','TEXT'),
 ('lessons','issued_at','TEXT'),
 ('lessons','viewed_at','TEXT'),
 ('lessons','submitted_at','TEXT'),
 ('lessons','deadline_days','INTEGER NOT NULL DEFAULT 7'),
 ('lessons','correction_of','INTEGER'),
 ('lessons','homework_filename',"TEXT NOT NULL DEFAULT ''"),
 ('lessons','homework_localfile',"TEXT NOT NULL DEFAULT ''"),
 ('attempts','points','INTEGER'),
 ('users','grade','INTEGER'),
 ('users','default_rate','INTEGER'),
 ('users','name_custom','INTEGER NOT NULL DEFAULT 0'),
 ('users','color',"TEXT NOT NULL DEFAULT '#5c7fce'"),
):
 if column not in [row[1] for row in db.execute(f'PRAGMA table_info({table})')]:
  db.execute(f'ALTER TABLE {table} ADD COLUMN {column} {definition}')
db.execute('CREATE TABLE IF NOT EXISTS homework_templates(topic TEXT PRIMARY KEY,tasks TEXT NOT NULL,filename TEXT NOT NULL,localfile TEXT NOT NULL)')
db.commit()
if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='homework_attachments'").fetchone():
 with db:
  db.execute('BEGIN')
  db.execute("""CREATE TABLE homework_attachments(
   id INTEGER PRIMARY KEY AUTOINCREMENT,lesson INTEGER NOT NULL,kind TEXT NOT NULL,filename TEXT NOT NULL,content BLOB NOT NULL)""")
  db.execute("""INSERT INTO homework_attachments(lesson,kind,filename,content)
   SELECT lesson,kind,filename,content FROM homework_files""")
db.execute('CREATE INDEX IF NOT EXISTS homework_attachments_lesson ON homework_attachments(lesson,kind)')
db.execute('CREATE INDEX IF NOT EXISTS attempts_lesson_task ON attempts(lesson,task,id)')
db.execute('CREATE TABLE IF NOT EXISTS python_submissions(lesson INTEGER PRIMARY KEY, code TEXT NOT NULL)')
db.execute('CREATE UNIQUE INDEX IF NOT EXISTS lesson_correction ON lessons(correction_of) WHERE correction_of IS NOT NULL')
db.execute('CREATE TABLE IF NOT EXISTS python_task_submissions(lesson INTEGER NOT NULL,task TEXT NOT NULL,code TEXT NOT NULL,PRIMARY KEY(lesson,task))')
db.commit()
# Update the version and its release date together.
BUILD, UPDATED_AT = '0.6.6', '2027-01-01'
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
for topic in ('№ 24','№ 26','№ 27'):
 BANK.setdefault(topic,{})
 ASSIGNABLE_TOPICS.append(topic)
ASSIGNABLE_TOPICS.sort(key=lambda topic:int(re.search(r'\d+',topic)[0]))
HOMEWORK_DATA=ROOT/'homework_data'
MOCK_PREFIX='Пробник · '
MOCK_NUMBERS=tuple(map(str,range(1,28)))
MOCK_DURATION=235*60
EGE_SCALE=(0,7,14,20,27,34,40,43,46,48,51,54,56,59,62,64,67,70,72,75,78,80,83,85,88,90,93,95,98,100)
db.execute("""CREATE TABLE IF NOT EXISTS template_materials(
 topic TEXT NOT NULL, task TEXT NOT NULL, filename TEXT NOT NULL, content BLOB NOT NULL)""")
db.execute('CREATE TABLE IF NOT EXISTS mock_materials(pdf TEXT, filename TEXT, content BLOB)')
if 'mock_ends_at' not in {row[1] for row in db.execute('PRAGMA table_info(lessons)')}:
 db.execute('ALTER TABLE lessons ADD COLUMN mock_ends_at INTEGER')
db.commit()

EGE_PREFIX='ЕГЭ · '
PYTHON_PREFIX='Python · '

def custom_topics(prefix):
 return [item['topic'] for item in rows("SELECT topic FROM homework_templates WHERE topic LIKE ? ORDER BY topic",prefix+'%')]

def mock_topics():
 return custom_topics(MOCK_PREFIX)

def ege_topics():
 return (*ASSIGNABLE_TOPICS,*custom_topics(EGE_PREFIX))

def is_python_topic(topic):
 return isinstance(topic,str) and (topic in PYTHON_TOPICS or topic.startswith(PYTHON_PREFIX))

def mock_ready(template):
 answers=json.loads(template['tasks'])
 return set(answers)==set(MOCK_NUMBERS) and all(item['answer'].strip() for item in answers.values())

def homework_topics():
 return (*ege_topics(),*PYTHON_TOPICS,*custom_topics(PYTHON_PREFIX),*mock_topics())

HOMEWORK_MATERIALS={task['material'] for tasks in BANK.values() for task in tasks.values() if task.get('material')}
dp=Dispatcher(); bot=None

def rows(sql,*args): return [dict(r) for r in db.execute(sql,args)]
def write(sql,*args): c=db.execute(sql,args);db.commit();return c.lastrowid

def student_access_removed(uid):
 return uid not in ADMINS and bool(rows('SELECT 1 FROM deleted_student_access WHERE uid=?',uid))

def auth(r):
 session=r.cookies.get('session')
 if session:
  now=int(time.time())
  digest=hashlib.sha256(session.encode()).hexdigest()
  hit=db.execute('SELECT uid,expires,samesite FROM sessions WHERE token=? AND expires>?',(digest,now)).fetchone()
  if hit:
   if hit['expires']<=now+SESSION_TTL-SESSION_REFRESH_INTERVAL:
    r['session_to_refresh']=(session,digest,hit['samesite'])
   return hit['uid']
 raw=r.headers.get('X-Telegram-Init-Data',''); d=dict(parse_qsl(raw,keep_blank_values=True)); sig=d.pop('hash',''); key=hmac.new(b'WebAppData',TOKEN.encode(),hashlib.sha256).digest(); expected=hmac.new(key,'\n'.join(f'{k}={v}' for k,v in sorted(d.items())).encode(),hashlib.sha256).hexdigest()
 try:
  if not hmac.compare_digest(sig,expected) or abs(time.time()-int(d['auth_date']))>86400: raise ValueError()
  uid=int(json.loads(d['user'])['id'])
 except Exception: raise web.HTTPUnauthorized(text='Открой приложение через Telegram')
 if student_access_removed(uid):raise web.HTTPForbidden(text='Доступ закрыт. Попросите преподавателя прислать новое приглашение.')
 return uid

def student(r,u):
 if u not in ADMINS:return u
 try:return int(r.query.get('student',u))
 except ValueError:raise web.HTTPBadRequest()

def time_zone(uid,r=None):
 saved=rows('SELECT zone FROM user_timezones WHERE uid=?',uid)
 if not saved:
  device=r.headers.get('X-Device-Timezone','') if r is not None else ''
  if device and len(device)<=80:
   try:return ZoneInfo(device)
   except (ValueError,ZoneInfoNotFoundError):pass
  return MSK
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
 data=await r.json();uid=auth(r);offset=data.get('offset')
 if offset!='device' and (type(offset) is not int or not -900<=offset<=660 or offset%15):raise web.HTTPBadRequest(text='Выберите часовой пояс из списка')
 target=student(r,uid) if r.query.get('preview')=='1' else uid
 if target!=uid and not rows('SELECT id FROM users WHERE id=? AND test=1',target):raise web.HTTPForbidden()
 if offset=='device':write('DELETE FROM user_timezones WHERE uid=?',target)
 else:write('INSERT OR REPLACE INTO user_timezones VALUES(?,?)',target,f'MSK:{offset}')
 return web.json_response({'ok':True})

MENU_SECTIONS={
 'teacher':('calendar','finance','students','history','bank'),
 'student':('home','mocks','materials','progress'),
}

def saved_menu_preferences(uid):
 return {item['role']:json.loads(item['preferences']) for item in rows(
  'SELECT role,preferences FROM menu_preferences WHERE uid=?',uid)}

async def menu_settings(r):
 if r.method=='GET':return web.json_response(saved_menu_preferences(auth(r)))
 data=await r.json()
 uid=auth(r)
 if not isinstance(data,dict):raise web.HTTPBadRequest(text='Проверьте настройки меню')
 role=data.get('role')
 if role!='student' and (role!='teacher' or uid not in ADMINS):raise web.HTTPForbidden()
 order=data.get('order')
 default=MENU_SECTIONS[role]
 if (not isinstance(order,list) or len(order)!=len(default) or
     not all(isinstance(item,str) for item in order) or set(order)!=set(default) or
     data.get('position') not in ('bottom','top','side','left','right') or data.get('style') not in ('both','icons','text')):
  raise web.HTTPBadRequest(text='Проверьте настройки меню')
 preferences={key:data[key] for key in ('order','position','style')}
 conflict='DO NOTHING' if data.get('migrate') is True else 'DO UPDATE SET preferences=excluded.preferences'
 write('INSERT INTO menu_preferences VALUES (?,?,?) ON CONFLICT(uid,role) '+conflict,
       uid,role,json.dumps(preferences))
 return web.json_response(saved_menu_preferences(uid))

@dp.message(CommandStart())
async def start(m:Message):
 parts=(m.text or '').split(maxsplit=1)
 uid=m.from_user.id
 if len(parts)>1 and parts[1].startswith('join_') and m.chat.type=='private':
  hit=rows('SELECT student FROM invites JOIN users ON users.id=invites.student WHERE token=?',parts[1][5:])
  if not hit or uid in ADMINS or rows('SELECT id FROM users WHERE id=?',uid):await m.answer('Ссылка недействительна или аккаунт уже зарегистрирован.');return
  old=hit[0]['student']
  with db:
   for table in ('schedule','lessons','payments','plans'):db.execute(f'UPDATE {table} SET student=? WHERE student=?',(uid,old))
   db.execute('UPDATE user_timezones SET uid=? WHERE uid=?',(uid,old))
   db.execute('UPDATE menu_preferences SET uid=? WHERE uid=?',(uid,old))
   db.execute('UPDATE users SET id=? WHERE id=?',(uid,old));db.execute('DELETE FROM invites WHERE student=?',(old,))
   db.execute('DELETE FROM deleted_student_access WHERE uid=?',(uid,))
 elif student_access_removed(uid):
  await m.answer('Доступ закрыт. Попросите преподавателя прислать новое приглашение.')
  return
 write('INSERT INTO users(id,name) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name WHERE users.name_custom=0',m.from_user.id,m.from_user.full_name)
 await m.answer('Открывай учебный кабинет. Твой ID: '+str(m.from_user.id),reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть кабинет',web_app=WebAppInfo(url=version_url()))]]))

def version_url():
 p=urlsplit(URL); q=dict(parse_qsl(p.query));q['v']=BUILD;return urlunsplit((p.scheme,p.netloc,p.path or '/',urlencode(q),''))

@dp.message(F.text == '/web')
async def browser_login(m:Message):
 if m.chat.type!='private':return
 if student_access_removed(m.from_user.id):
  await m.answer('Доступ закрыт. Попросите преподавателя прислать новое приглашение.')
  return
 write('INSERT INTO users(id,name) VALUES (?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name WHERE users.name_custom=0',m.from_user.id,m.from_user.full_name)
 code=secrets.token_urlsafe(32);write('INSERT INTO login_codes VALUES (?,?,?)',hashlib.sha256(code.encode()).hexdigest(),m.from_user.id,int(time.time())+300)
 p=urlsplit(URL);link=urlunsplit((p.scheme,p.netloc,'/login',urlencode({'code':code}),''));await m.answer('Одноразовый вход на сайт (5 минут). Не пересылай ссылку.',reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Войти в браузере',url=link)]]))

async def login(r):
 key=hashlib.sha256(r.query.get('code','').encode()).hexdigest();hit=rows('SELECT uid FROM login_codes WHERE token=? AND expires>?',key,int(time.time()))
 if not hit:raise web.HTTPUnauthorized(text='Запроси новую ссылку командой /web')
 write('DELETE FROM login_codes WHERE token=?',key)
 return browser_session(hit[0]['uid'],samesite='Strict')

def browser_session(uid, *, samesite='Lax'):
 token=secrets.token_urlsafe(32)
 expires=int(time.time())+SESSION_TTL
 write('INSERT INTO sessions (token,uid,expires,samesite) VALUES (?,?,?,?)',hashlib.sha256(token.encode()).hexdigest(),uid,expires,samesite)
 response=web.HTTPFound('/?v='+BUILD,headers={'Referrer-Policy':'no-referrer','Cache-Control':'no-store'})
 set_session_cookie(response,token,samesite)
 return response

def set_session_cookie(response,token,samesite):
 response.set_cookie('session',token,httponly=True,secure=True,samesite=samesite,max_age=SESSION_TTL)

@web.middleware
async def renew_browser_session(r,handler):
 response=await handler(r)
 refresh=r.get('session_to_refresh')
 if refresh and 200<=response.status<300 and not response.prepared:
  token,digest,samesite=refresh
  now=int(time.time())
  with db:
   updated=db.execute('UPDATE sessions SET expires=MAX(expires,?) WHERE token=? AND expires>?',
                      (now+SESSION_TTL,digest,now))
  if updated.rowcount:
   set_session_cookie(response,token,samesite)
   response.headers['Cache-Control']='private, no-store'
 return response

def telegram_redirect_uri():
 site=urlsplit(URL)
 if not TELEGRAM_CLIENT_ID.isascii() or not TELEGRAM_CLIENT_ID.isdigit() or not TELEGRAM_CLIENT_SECRET:
  return None
 if site.scheme!='https' or not site.hostname or site.username is not None:
  return None
 return urlunsplit((site.scheme,site.netloc,TELEGRAM_CALLBACK,'',''))

async def telegram_login_start(r):
 redirect_uri=telegram_redirect_uri()
 if not redirect_uri:return telegram_login_error('disabled')
 state=secrets.token_urlsafe(32)
 verifier=secrets.token_urlsafe(48)
 challenge=urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
 now=int(time.time())
 with db:
  db.execute('DELETE FROM telegram_login_flows WHERE expires<=?',(now,))
  db.execute('INSERT INTO telegram_login_flows VALUES (?,?,?)',(state,verifier,now+LOGIN_FLOW_TTL))
 query=urlencode({'client_id':TELEGRAM_CLIENT_ID,'redirect_uri':redirect_uri,'response_type':'code',
                  'scope':'openid profile','state':state,'code_challenge':challenge,'code_challenge_method':'S256'})
 response=web.HTTPFound(TELEGRAM_ISSUER+'/auth?'+query,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})
 response.set_cookie(LOGIN_FLOW_COOKIE,state,secure=True,httponly=True,samesite='Lax',path='/',max_age=LOGIN_FLOW_TTL)
 return response

def telegram_login_error(error):
 return web.HTTPFound('/?login='+error,headers={'Cache-Control':'no-store','Referrer-Policy':'no-referrer'})

def telegram_user_id(id_token,jwks):
 header=jwt.get_unverified_header(id_token)
 signing_key=jwt.PyJWKSet.from_dict(jwks)[header['kid']]
 algorithms={'RS256','ES256','EdDSA','ES256K'}
 if signing_key.algorithm_name not in algorithms:raise ValueError('Unsupported Telegram signing key')
 claims=jwt.decode(id_token,signing_key.key,algorithms=[signing_key.algorithm_name],issuer=TELEGRAM_ISSUER,
                   audience=TELEGRAM_CLIENT_ID,leeway=30,options={'require':['iss','aud','exp','iat','sub','id']})
 uid=claims['id']
 if type(uid) is str and re.fullmatch(r'[1-9][0-9]{0,18}',uid):uid=int(uid)
 # Telegram documents "sub" as a separate subject identifier. Existing profiles use the "id" claim.
 if type(uid) is not int or not 0<uid<2**63:raise ValueError('Invalid Telegram user ID')
 return uid

async def telegram_login_callback(r):
 redirect_uri=telegram_redirect_uri()
 if not redirect_uri:return telegram_login_error('disabled')
 state=r.query.get('state','')
 if not re.fullmatch(r'[A-Za-z0-9_-]{43}',state) or state!=r.cookies.get(LOGIN_FLOW_COOKIE):
  return telegram_login_error('expired')
 with db:
  flow=db.execute('SELECT verifier FROM telegram_login_flows WHERE state=? AND expires>?',(state,int(time.time()))).fetchone()
  db.execute('DELETE FROM telegram_login_flows WHERE state=?',(state,))
 if not flow:return telegram_login_error('expired')
 code=r.query.get('code','')
 if r.query.get('error') or not code:return telegram_login_error('cancelled')
 credentials=f'{TELEGRAM_CLIENT_ID}:{TELEGRAM_CLIENT_SECRET}'.encode('latin1')
 authorization='Basic '+b64encode(credentials).decode('ascii')
 stage='token'
 try:
  async with ClientSession(timeout=ClientTimeout(total=12)) as client:
   async with client.post(TELEGRAM_ISSUER+'/token',allow_redirects=False,
                          headers={'Authorization':authorization},
                          data={'grant_type':'authorization_code','code':code,'redirect_uri':redirect_uri,
                                'client_id':TELEGRAM_CLIENT_ID,'code_verifier':flow['verifier']}) as result:
    result.raise_for_status()
    id_token=(await result.json())['id_token']
   stage='keys'
   async with client.get(TELEGRAM_ISSUER+'/.well-known/jwks.json',allow_redirects=False) as result:
    result.raise_for_status()
    jwks=await result.json()
   stage='signature'
   uid=telegram_user_id(id_token,jwks)
 except (ClientError, asyncio.TimeoutError, jwt.PyJWTError, KeyError, TypeError, ValueError) as error:
  # Exception messages and provider responses may contain credentials or personal data.
  http_status=getattr(error,'status',None)
  TELEGRAM_LOGIN_LOG.warning('Telegram login failed: stage=%s error=%s http_status=%s',
                             stage,type(error).__name__,http_status)
  if stage=='token' and http_status==401:return telegram_login_error('token-auth')
  if isinstance(error,(ClientError,asyncio.TimeoutError)) and not http_status:
   return telegram_login_error('provider-unreachable')
  return telegram_login_error({'token':'token-exchange','keys':'provider-keys','signature':'failed'}[stage])
 if uid not in ADMINS and not rows('SELECT 1 FROM users WHERE id=?',uid):
  return telegram_login_error('unlinked')
 response=browser_session(uid)
 response.set_cookie(LOGIN_FLOW_COOKIE,'',httponly=True,secure=True,samesite='Lax',path='/',max_age=0)
 return response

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

PYTHON_TOPICS={
 'Ввод и вывод данных, переменные':'1',
 'Операции с числами':'2',
 'Условный оператор':'3',
 'Логические операции':'3-5',
 'Методы строк':'4',
 'Циклы':'5',
 'Списки':'6',
}
PDF_WORKERS=asyncio.Lock()

def homework_pdf_path(localfile):
 if not localfile:return None
 if localfile.startswith('python:'):
  slug=localfile.removeprefix('python:')
  if slug not in PYTHON_TOPICS.values():return None
  return ROOT/'python_handouts'/(slug+'.pdf')
 return DATA/localfile

def python_assignment(lesson):
 return lesson['course']=='python' and bool(lesson['has_homework'])

def homework_source(lesson):
 if lesson['homework_localfile']:
  return lesson['homework_localfile'],lesson['homework_filename']
 if lesson['localfile'] and lesson['has_homework']:
  return lesson['localfile'],lesson['filename']
 # Older assignments without any conditions can use the current PDF when its keys match.
 if lesson['has_homework'] and lesson['topic'] in ASSIGNABLE_TOPICS:
  issued=lesson_tasks(lesson)
  template=template_record(lesson['topic'])
  current=json.loads(template['tasks'])
  if issued and not any(task.get('image') for task in issued.values()) and template['localfile']:
   if {id:task['answer'] for id,task in issued.items()}=={id:task['answer'] for id,task in current.items()}:
    return template['localfile'],template['filename']
 return '', ''

async def bank_preview(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 topic=r.query.get('topic','')
 if topic not in homework_topics():raise web.HTTPNotFound()
 template=template_record(topic)
 lesson={'topic':topic,'task_snapshot':template['tasks']}
 return web.json_response({'topic':topic,'filename':template['filename'],'tasks':public_tasks(lesson),
                           'mock_ready':mock_ready(template) if topic.startswith(MOCK_PREFIX) else None,
                           'python':is_python_topic(topic),'python_tasks':await python_prototypes(topic,homework_pdf_path(template['localfile'])) if is_python_topic(topic) else [],'materials':template_material_names(template)})

async def bank_check(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 body=await r.json()
 topic=body.get('topic')
 if topic not in (*ege_topics(),*mock_topics()):raise web.HTTPNotFound()
 task=str(body.get('task',''))
 entry=json.loads(template_record(topic)['tasks']).get(task)
 answer=body.get('answer')
 if not entry or not entry['answer'].strip() or not isinstance(answer,str) or not answer.strip() or len(answer)>4000:
  raise web.HTTPBadRequest(text='Введите ответ')
 number=exam_number(topic,task)
 points=score_answer(number,entry['answer'],answer)
 return web.json_response({'correct':points==(2 if number in (26,27) else 1),'points':points})

def pdf_context(r):
 uid=auth(r)
 if 'topic' in r.query:
  if uid not in ADMINS:raise web.HTTPForbidden()
  topic=r.query['topic']
  if topic not in homework_topics():raise web.HTTPNotFound()
  template=template_record(topic)
  return topic,tuple(json.loads(template['tasks'])),homework_pdf_path(template['localfile']),is_python_topic(topic)
 try:lid=int(r.query['lesson'])
 except (KeyError,ValueError):raise web.HTTPBadRequest()
 lesson=rows('SELECT * FROM lessons WHERE id=? AND student=?',lid,student(r,uid))
 if not lesson:raise web.HTTPNotFound()
 item=lesson[0]
 if uid not in ADMINS and item['topic'].startswith(MOCK_PREFIX) and not item['mock_ends_at']:
  raise web.HTTPForbidden(text='Сначала начните пробник')
 location,_=homework_source(item)
 return item['topic'],tuple(lesson_tasks(item)),homework_pdf_path(location),item['course']=='python'

async def homework_pages(r):
 topic,keys,path,is_python=pdf_context(r)
 if not path or not path.is_file():raise web.HTTPNotFound(text='Условие пока не прикреплено')
 async with PDF_WORKERS:
  try:data=await asyncio.to_thread(page_layout,str(path),pdf_layout_topic(topic,is_python),keys,is_python)
  except (ValueError,RuntimeError) as error:raise web.HTTPBadRequest(text='Не удалось открыть слайды PDF') from error
 return web.json_response(data)

async def homework_page(r):
 _,_,path,_=pdf_context(r)
 if not path or not path.is_file():raise web.HTTPNotFound()
 try:page=int(r.match_info['number'])
 except ValueError:raise web.HTTPNotFound()
 async with PDF_WORKERS:
  try:image=await asyncio.to_thread(render_page,str(path),page)
  except (ValueError,RuntimeError) as error:raise web.HTTPNotFound() from error
 cache='private, no-store' if 'topic' in r.query else 'private, max-age=60'
 return web.Response(body=image,content_type='image/png',headers={'Cache-Control':cache})

async def send_python(r):
 uid=auth(r)
 form=await r.post()
 try:lid=int(form.get('lesson',''))
 except ValueError:raise web.HTTPBadRequest()
 st=student(r,uid)
 lessons=rows('SELECT * FROM lessons WHERE id=? AND student=?',lid,st)
 if not lessons or not python_assignment(lessons[0]):raise web.HTTPNotFound()
 lesson=lessons[0]
 location,_=homework_source(lesson)
 prototypes=await python_prototypes(lesson['topic'],homework_pdf_path(location))
 try:answers=json.loads(form.get('answers','{}'))
 except (ValueError,TypeError):raise web.HTTPBadRequest(text='Некорректный формат ответов')
 tasks=set(prototypes or [''])
 if not isinstance(answers,dict) or answers.keys()-tasks or any(not isinstance(code,str) or len(code)>24000 for code in answers.values()):
  raise web.HTTPBadRequest(text='Проверьте номера заданий и длину кода (до 24 000 символов)')
 attachments={}
 total_size=0
 for field_name,field in form.items():
  if not field_name.startswith('attachment:'):continue
  task=field_name.removeprefix('attachment:')
  if task not in tasks:raise web.HTTPBadRequest(text='Неизвестный номер задания')
  item=read_homework_file(field)
  if not item:continue
  name,content=item
  if Path(name).suffix.lower() not in ('.py','.png','.jpg','.jpeg','.webp','.gif','.heic','.heif'):
   raise web.HTTPBadRequest(text='Приложите скриншот или файл .py')
  files=attachments.setdefault(task,[])
  files.append(item)
  total_size+=len(content)
  if len(files)>10 or total_size>25*1024**2:
   raise web.HTTPBadRequest(text='До 10 файлов на задание, общий объём до 25 МБ')
 with db:
  updated=db.execute("""UPDATE lessons SET submitted_at=? WHERE id=? AND student=? AND course='python'
                        AND has_homework=1 AND submitted_at IS NULL
                        AND NOT EXISTS (SELECT 1 FROM python_submissions WHERE lesson=?)""",
                     (iso_time(moscow_stamp()),lid,st,lid))
  if not updated.rowcount:raise web.HTTPConflict(text='Домашка уже отправлена')
  has_solution=False
  saved={row['task']:row['code'] for row in rows('SELECT task,code FROM python_task_submissions WHERE lesson=?',lid)}
  for task in tasks:
   kind='submission:'+task if task else 'submission'
   code=answers.get(task,saved.get(task,'')).rstrip()
   files=attachments.get(task,[])
   if not code.strip() and not files and not rows('SELECT 1 FROM homework_attachments WHERE lesson=? AND kind=?',lid,kind):
    if task:db.execute('DELETE FROM python_task_submissions WHERE lesson=? AND task=?',(lid,task))
    continue
   has_solution=True
   if task:db.execute('INSERT OR REPLACE INTO python_task_submissions VALUES(?,?,?)',(lid,task,code))
   else:db.execute('INSERT INTO python_submissions(lesson,code) VALUES(?,?)',(lid,code))
   add_submission_files(lid,kind,files)
  if not has_solution:
   raise web.HTTPBadRequest(text='Введите код или прикрепите файл хотя бы к одному заданию')
 return web.json_response({'ok':True})

def template_record(topic):
 entries=rows('SELECT * FROM homework_templates WHERE topic=?',topic)
 if entries:return entries[0]
 if topic in PYTHON_TOPICS:return {'topic':topic,'tasks':'{}','filename':topic+'.pdf','localfile':'python:'+PYTHON_TOPICS[topic]}
 return {'topic':topic,'tasks':json.dumps(BANK.get(topic,{}),ensure_ascii=False),'filename':'','localfile':''}

def lesson_tasks(lesson):
 snapshot=lesson.get('task_snapshot')
 return json.loads(snapshot) if snapshot is not None else BANK.get(lesson['topic'],{})

def exam_number(topic,key):
 label=key if topic==GAME_COMBINED or topic.startswith(MOCK_PREFIX) else topic.removeprefix(EGE_PREFIX).removeprefix('№ ')
 match=re.match(r'\d+',label)
 return int(match.group()) if match else 0

def answer_format(number):
 if number==25:return 'table'
 if number==27:return 'clusters'
 if number in (17,18,20,26):return 'pair'
 return 'text'

def score_answer(number,expected,submitted):
 expected=' '.join(expected.casefold().split())
 submitted=' '.join(submitted.casefold().split())
 if expected==submitted:return 2 if number in (26,27) else 1
 key=expected.split()
 fields=submitted.split()
 if number==26 and len(key)==2 and len(fields)<=2:
  if any(field in key for field in fields):return 1
 if number==27 and len(key)==2 and len(fields)<=2:
  if any(field==expected for field,expected in zip(fields,key)):return 1
 if number==27 and len(key)==4 and len(fields)<=4:
  pairs=[fields[:2],fields[2:]]
  correct=[key[:2],key[2:]]
  if pairs==correct[::-1] or any(pair in correct for pair in pairs):return 1
 return 0

def public_tasks(lesson):
 result=[]
 for key,record in lesson_tasks(lesson).items():
  number=exam_number(lesson['topic'],key)
  item={'id':key,'number':number,'format':answer_format(number),'image':record.get('image'),
        'prompt':record.get('prompt'),'material':record.get('material'),'multiline':'\n' in record['answer']}
  if number==27 and lesson['topic'].startswith(MOCK_PREFIX) and len(record['answer'].split())==2:
   item['format']='pair'
  if number==25:item['rows']=len(record['answer'].split())//2
  if lesson['topic']==GAME_COMBINED:
   item['variant']=int(key.split('_')[1])
   if record.get('image'):item['questions_image']=f"/static/homework/19-21_{item['variant']}-questions.webp"
  result.append(item)
 return result

def pdf_field(field):
 if not getattr(field,'filename',None):return None
 content=field.file.read(19*1024**2+1)
 if not content.startswith(b'%PDF-') or len(content)>19*1024**2:
  raise web.HTTPBadRequest(text='Выберите PDF до 19 МБ')
 filename=Path(field.filename.replace(chr(92),'/')).name
 filename=''.join(c for c in filename if c.isprintable()).strip()[:180] or 'Презентация.pdf'
 return filename,content

def template_material_names(template):
 topic=template['topic']
 names={key:[item['material']] for key,item in json.loads(template['tasks']).items() if item.get('material')}
 if topic.startswith(MOCK_PREFIX):
  for item in rows('SELECT filename FROM mock_materials WHERE pdf=? ORDER BY rowid',template['localfile']):
   filename=mock_material_name(item['filename'])
   task=mock_material_task(filename)
   if task:names.setdefault(task,[]).append(filename)
 replacements={}
 for item in rows('SELECT task,filename FROM template_materials WHERE topic=? ORDER BY rowid',topic):
  replacements.setdefault(item['task'],[]).append(item['filename'])
 return names|replacements

async def get_templates(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 return web.json_response({
  topic:{'filename':template['filename'],'python':is_python_topic(topic),
         'answers':{key:item['answer'] for key,item in json.loads(template['tasks']).items()},
         'materials':template_material_names(template)}
  for topic in homework_topics() for template in [template_record(topic)]
 })

async def bank_material(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 topic,task=r.query.get('topic',''),r.query.get('task','')
 if topic not in homework_topics():raise web.HTTPNotFound()
 template=template_record(topic)
 try:
  index=int(r.query['index'])
  if index<0:raise ValueError()
  filename=template_material_names(template)[task][index]
 except (KeyError,ValueError,IndexError):raise web.HTTPNotFound()
 files=rows('SELECT content FROM template_materials WHERE topic=? AND task=? ORDER BY rowid',topic,task)
 if files:content=files[index]['content']
 elif topic.startswith(MOCK_PREFIX):
  matching=[item['content'] for item in rows('SELECT filename,content FROM mock_materials WHERE pdf=? ORDER BY rowid',template['localfile'])
            if mock_material_task(mock_material_name(item['filename']))==task]
  content=matching[index]
 else:
  if filename not in HOMEWORK_MATERIALS:raise web.HTTPNotFound()
  return web.FileResponse(HOMEWORK_DATA/filename,headers={
   'Content-Disposition':content_disposition_header('attachment',filename=filename),'X-Content-Type-Options':'nosniff'})
 return web.Response(body=content,content_type='application/octet-stream',headers={
  'Content-Disposition':content_disposition_header('attachment',filename=filename),
  'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff'})

def copy_template_materials(lid,template):
 topic=template['topic']
 keys=json.loads(template['tasks'])
 replacements=[item for item in rows(
  'SELECT task,filename,content FROM template_materials WHERE topic=? ORDER BY rowid',topic) if item['task'] in keys]
 replaced={item['task'] for item in replacements}
 files=[('assignment:'+item['task'],item['filename'],item['content']) for item in replacements]
 if topic.startswith(MOCK_PREFIX):
  for item in rows('SELECT filename,content FROM mock_materials WHERE pdf=? ORDER BY rowid',template['localfile']):
   if mock_material_task(mock_material_name(item['filename'])) not in replaced:
    files.append(('assignment',item['filename'],item['content']))
 db.executemany('INSERT INTO homework_attachments(lesson,kind,filename,content) VALUES (?,?,?,?)',
                [(lid,kind,name,content) for kind,name,content in files])

def mock_material_name(name):
 stem,suffix=os.path.splitext(name)
 if not stem.isascii() and not re.search(r'[А-Яа-яЁё]',stem):
  try:decoded=stem.encode('cp437').decode('cp866')
  except UnicodeError:return name
  if re.search(r'[А-Яа-яЁё]{2,}',decoded) and re.fullmatch(r'[А-Яа-яЁё0-9 _().–—-]+',decoded):
   return decoded+suffix
 return name

def mock_material_task(name):
 stem=Path(name).stem
 match=re.match(r'(?:задание\s*|№\s*)?([1-9][0-9]?)(?=$|[ ._()–—-])',stem,re.I)
 if match and match[1] in MOCK_NUMBERS:return match[1]
 if stem.casefold()=='остров сокровищ':return '10'
 return None

def zip_entries(data):
 with ZipFile(BytesIO(data)) as archive:
  for item in archive.infolist():
   if item.is_dir():continue
   with archive.open(item) as source:
    yield item.filename,item.file_size,iter(lambda:source.read(64*1024),b'')

def mock_archive(field, allow_presentation=True):
 if not getattr(field,'filename',None):return None,[]
 limit=25*1024**2
 data=field.file.read(limit+1)
 if len(data)>limit:raise web.HTTPBadRequest(text='Архив пробника должен быть до 25 МБ')
 try:
  pdf=None
  materials=[]
  total=0
  with closing(zip_entries(data)) as entries:
   for index,(path,size,blocks) in enumerate(entries):
    if path.startswith('__MACOSX/'):continue
    name=mock_material_name(Path(path.replace(chr(92),'/')).name)
    if index>=28 or not name or not name.isprintable() or len(name)>180:raise ValueError()
    ext=Path(name).suffix.lower()
    maximum=19*1024**2 if ext=='.pdf' and allow_presentation else MAX_HOMEWORK_FILE
    if size is None or not 0<=size<=maximum or total+size>limit:raise ValueError()
    content=bytearray()
    for block in blocks:
     if len(content)+len(block)>size:raise ValueError()
     content.extend(block)
    if len(content)!=size:raise ValueError()
    total+=size
    if ext=='.pdf' and allow_presentation:
     if pdf or not content.startswith(b'%PDF-'):raise ValueError()
     pdf=(name,bytes(content))
    elif ext in {'.xlsx','.xls','.ods','.csv','.txt','.doc','.docx','.odt','.png','.jpg','.jpeg','.py','.pdf'}:
     materials.append((name,bytes(content)))
    else:raise web.HTTPBadRequest(text=f'ZIP содержит файл неподдерживаемого типа: {name}')
  if not (pdf or materials):raise ValueError()
  return pdf,materials
 except (BadZipFile,RuntimeError,ValueError,NotImplementedError,EOFError,OSError) as error:
  raise web.HTTPBadRequest(text='Загрузите читаемый ZIP с файлами к заданиям, до 25 МБ после распаковки') from error

def archive_tasks(topic, keys, materials):
 result={}
 labels={key if topic==GAME_COMBINED else f'{exam_number(topic,key)}_{key}':key for key in keys}
 for name,content in materials:
  stem=Path(name).stem
  match=re.match(r'(?:задание\s+)?([1-9]\d*_[1-9]\d*)(?=$|[ ._()–—-])',stem,re.I)
  key=labels.get(match[1]) if match else None
  if key is None:
   examples=', '.join(list(labels)[:2])
   raise web.HTTPBadRequest(text=f'Не удалось сопоставить файл «{name}» с заданием. Начните имя с номера, например {examples}.')
  result.setdefault(key,[]).append((name,content))
 return result

async def update_template(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 form=await r.post()
 topic=form.get('topic','')
 kind=form.get('new_kind') or ('mock' if form.get('new_mock')=='1' else '')
 creating=bool(kind)
 if creating:
  title=' '.join(topic.split())
  if not 1<=len(title)<=120:raise web.HTTPBadRequest(text='Укажите название пробника')
  if kind=='mock':topic=MOCK_PREFIX+title
  elif kind=='python':topic=PYTHON_PREFIX+title
  elif kind=='ege':
   number=form.get('exam_number','')
   if number not in MOCK_NUMBERS:raise web.HTTPBadRequest(text='Выберите номер ЕГЭ от 1 до 27')
   topic=f'{EGE_PREFIX}№ {number} · {title}'
  else:raise web.HTTPBadRequest(text='Выберите тип презентации')
 elif topic not in homework_topics():raise web.HTTPBadRequest(text='Выберите тему')
 is_mock=topic.startswith(MOCK_PREFIX)
 is_python=is_python_topic(topic)
 try:
  answers={} if is_python else json.loads(form['answers'])
  if not isinstance(answers,dict) or (not answers and not is_python) or len(answers)>120:raise ValueError()
  if is_mock and set(answers)!=set(MOCK_NUMBERS):raise ValueError()
  for key,answer in answers.items():
   pattern=r'(?:19|20|21)_[1-9]\d?' if topic==GAME_COMBINED else r'[1-9]\d?'
   if not re.fullmatch(pattern,key) or not isinstance(answer,str) or (not is_mock and not answer.strip()) or len(answer)>4000:raise ValueError()
   if is_mock and not answer.strip():continue
   number=exam_number(topic,key)
   tokens=answer.split()
   if number in (17,18,20,26,27,25) and not all(re.fullmatch(r'-?\d+',value) for value in tokens):raise ValueError()
   if number in (17,18,20,26) and len(tokens)!=2:raise ValueError()
   if number==27 and len(tokens) not in ((2,4) if is_mock else (4,)):raise ValueError()
   if number==25 and (not tokens or len(tokens)%2):raise ValueError()
  if topic==GAME_COMBINED:
   groups={}
   for key in answers:
    number,variant=key.split('_')
    groups.setdefault(int(variant),set()).add(number)
   if any(numbers!={'19','20','21'} for numbers in groups.values()):raise ValueError()
   keys=[f'{number}_{variant}' for variant in sorted(groups) for number in GAME_NUMBERS]
  else:keys=sorted(answers,key=int)
 except (KeyError,ValueError,TypeError):
  raise web.HTTPBadRequest(text='Укажите ответы ко всем 27 заданиям в правильном формате' if is_mock else 'Проверьте номера и формат ответов. Для № 19–21 в каждом варианте нужны все три ответа.')
 replacements={}
 for field_name,field in form.items():
  if not field_name.startswith('material:') or not getattr(field,'filename',None):continue
  task=field_name.removeprefix('material:')
  if task not in answers:raise web.HTTPBadRequest(text='Номер файла должен быть в списке заданий')
  replacements.setdefault(task,[]).append(read_homework_file(field))
 workbook_files={}
 workbook=form.get('workbook')
 if getattr(workbook,'filename',None):
  if (topic not in ege_topics() and not (creating and kind=='ege')) or topic==GAME_COMBINED or Path(workbook.filename).suffix.lower()!='.xlsx':
   raise web.HTTPBadRequest(text='Выберите общую книгу XLSX для темы ЕГЭ')
  content=workbook.file.read(25*1024**2+1)
  if len(content)>25*1024**2:raise web.HTTPBadRequest(text='Книга XLSX должна занимать до 25 МБ')
  try:
   files=await asyncio.to_thread(split_homework_workbook,content,exam_number(topic,''),keys)
  except ValueError as error:
   raise web.HTTPBadRequest(text=str(error)) from error
  workbook_files={task:[file] for task,file in files.items()}
 pdf=pdf_field(form.get('pdf'))
 archive_field=form.get('archive')
 has_archive=bool(getattr(archive_field,'filename',None))
 if has_archive and is_python:raise web.HTTPBadRequest(text='Архив с файлами поддерживается для ЕГЭ и пробников')
 archive_pdf,materials=await asyncio.to_thread(mock_archive,archive_field,is_mock) if has_archive else (None,[])
 zip_files=archive_tasks(topic,keys,materials) if has_archive and not is_mock else {}
 replacements=workbook_files|zip_files|replacements
 if sum(len(content) for files in replacements.values() for _,content in files)>25*1024**2:
  raise web.HTTPBadRequest(text='Файлы к номерам должны занимать до 25 МБ')
 pdf=pdf or archive_pdf
 if creating and not pdf:raise web.HTTPBadRequest(text='Прикрепите PDF с условиями в отдельном поле')
 if is_python and not pdf:raise web.HTTPBadRequest(text='Выберите новый PDF')
 async with upload_lock:
  if creating and topic in homework_topics():raise web.HTTPConflict(text='Презентация с таким названием уже есть')
  previous=template_record(topic)
  filename,localfile=previous['filename'],previous['localfile']
  if pdf:
   filename,content=pdf
   localfile=secrets.token_hex(24)+'.pdf'
   (DATA/localfile).write_bytes(content)
   try:
    async with PDF_WORKERS:await asyncio.to_thread(page_layout,str(DATA/localfile),pdf_layout_topic(topic,is_python),tuple(keys),is_python)
   except (ValueError,RuntimeError) as error:
    (DATA/localfile).unlink(missing_ok=True)
    raise web.HTTPBadRequest(text='Выберите читаемый PDF до 180 страниц без пароля') from error
  base=BANK.get(topic,{})
  tasks={key:{**({} if localfile else base.get(key,{})),'answer':answers[key].strip()} for key in keys}
  try:
   with db:
    db.execute('INSERT OR REPLACE INTO homework_templates VALUES(?,?,?,?)',(topic,json.dumps(tasks,ensure_ascii=False),filename,localfile))
    for task,files in replacements.items():
     db.execute('DELETE FROM template_materials WHERE topic=? AND task=?',(topic,task))
     db.executemany('INSERT INTO template_materials VALUES (?,?,?,?)',
                    [(topic,task,name,content) for name,content in files])
    for item in rows('SELECT DISTINCT task FROM template_materials WHERE topic=?',topic):
     if item['task'] not in tasks:db.execute('DELETE FROM template_materials WHERE topic=? AND task=?',(topic,item['task']))
    if is_mock and has_archive:
     db.execute('DELETE FROM mock_materials WHERE pdf=?',(localfile,))
     db.executemany('INSERT INTO mock_materials VALUES(?,?,?)',[(localfile,name,content) for name,content in materials])
    elif is_mock and pdf:
     db.execute('INSERT INTO mock_materials SELECT ?,filename,content FROM mock_materials WHERE pdf=?',(localfile,previous['localfile']))
  except sqlite3.Error:
   if pdf:(DATA/localfile).unlink(missing_ok=True)
   raise
 return web.json_response({'ok':True,'topic':topic})

async def template_pdf(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 template=template_record(r.query.get('topic',''))
 return local_pdf_response(template['localfile'],template['filename'])

def local_pdf_response(localfile,filename):
 path=homework_pdf_path(localfile)
 if not path or not path.is_file():raise web.HTTPNotFound()
 return web.FileResponse(path,headers={
  'Cache-Control':'private, no-store','Content-Type':'application/pdf',
  'Content-Disposition':content_disposition_header('attachment',filename=filename),
 })

def attachment_groups(lid, mock=False):
 groups={}
 for item in rows('SELECT id,kind,filename FROM homework_attachments WHERE lesson=? ORDER BY id',lid):
  file={'id':item['id'],'name':item['filename']}
  if mock and item['kind']=='assignment':
   file['name']=mock_material_name(file['name'])
   file['task']=mock_material_task(file['name'])
  groups.setdefault(item['kind'],[]).append(file)
 return groups

def attempt_summary(lid):
 return {a['task']:{'right':a['right_count'],'wrong':a['wrong_count'],'best':a['best'] or 0}
  for a in rows("""SELECT task,SUM(correct) AS right_count,SUM(1-correct) AS wrong_count,
                       MAX(points) AS best FROM attempts WHERE lesson=? GROUP BY task""",lid)}

async def attempt_history(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 try:
  lid=int(r.query['lesson']);before=int(r.query.get('before',2**63-1))
 except (KeyError,ValueError):raise web.HTTPBadRequest()
 topic=rows('SELECT topic,task_snapshot FROM lessons WHERE id=? AND student=?',lid,student(r,uid))
 task=r.query.get('task','')
 if not topic or task not in lesson_tasks(topic[0]):raise web.HTTPNotFound()
 attempts=rows("""SELECT id,answer,correct,points FROM attempts
                  WHERE lesson=? AND task=? AND id<? ORDER BY id DESC LIMIT 31""",lid,task,before)
 return web.json_response({'attempts':attempts[:30],'next':attempts[29]['id'] if len(attempts)>30 else None})

async def set_student_color(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 try:ident=int(data['student']);color=data['color']
 except (KeyError,ValueError,TypeError):raise web.HTTPBadRequest()
 if not isinstance(color,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',color):raise web.HTTPBadRequest(text='Выберите цвет')
 if ident in ADMINS or not rows('SELECT id FROM users WHERE id=?',ident):raise web.HTTPNotFound()
 write('UPDATE users SET color=? WHERE id=?',color.lower(),ident)
 return web.json_response({'ok':True})

def read_homework_files(form):
 fields=[field for field in form.getall('attachment',[]) if getattr(field,'filename',None)]
 if len(fields)>10:raise web.HTTPBadRequest(text='Можно выбрать до 10 файлов за раз')
 items=[read_homework_file(field) for field in fields]
 if sum(len(content) for _,content in items)>25*1024**2:
  raise web.HTTPBadRequest(text='Общий объём файлов должен быть не больше 25 МБ')
 return items

def moscow_stamp():
 return datetime.now(MSK).replace(tzinfo=None,microsecond=0)

def iso_time(value):
 return value.isoformat(timespec='seconds')

def correction_for(lid):
 return db.execute('SELECT id FROM lessons WHERE correction_of=?', (lid,)).fetchone()

def create_error_review(lesson,wrong):
 if lesson['correction_of'] or not wrong:return None
 existing=correction_for(lesson['id'])
 if existing:return existing['id']
 tasks={key:task for key,task in lesson_tasks(lesson).items() if key in wrong}
 localfile,filename=homework_source(lesson)
 now=moscow_stamp()
 days=lesson['deadline_days']
 cur=db.execute("""INSERT INTO lessons
 (student,title,file,filename,topic,deadline,localfile,course,lesson_topic,has_homework,
  task_snapshot,homework_filename,homework_localfile,issued_at,deadline_days,correction_of)
 VALUES(?,?,'','',?,?,'','ege',?,1,?,?,?,?,?,?)""",
 (lesson['student'],'Работа над ошибками · '+lesson['title'],lesson['topic'],
  iso_time(now+timedelta(days=days)),lesson['lesson_topic'],json.dumps(tasks,ensure_ascii=False),
  filename,localfile,iso_time(now),days,lesson['id']))
 lid=cur.lastrowid
 db.execute("""INSERT INTO homework_attachments(lesson,kind,filename,content)
 SELECT ?,kind,filename,content FROM homework_attachments WHERE lesson=? AND (kind='assignment' OR kind LIKE 'assignment:%')""",(lid,lesson['id']))
 return lid

def close_preexisting_homework():
 candidates=rows("""SELECT * FROM lessons
  WHERE has_homework=1 AND course!='python' AND submitted_at IS NULL
  AND EXISTS(SELECT 1 FROM attempts WHERE lesson=lessons.id)""")
 with db:
  for lesson in candidates:
   tasks=lesson_tasks(lesson)
   attempts=attempt_summary(lesson['id'])
   if tasks and set(tasks)<=set(attempts):
    db.execute('UPDATE lessons SET submitted_at=? WHERE id=?',(iso_time(moscow_stamp()),lesson['id']))

async def open_error_review(r):
 uid=auth(r);data=await r.json()
 try:lid=int(data['lesson'])
 except (ValueError,TypeError,KeyError):raise web.HTTPBadRequest()
 matches=rows('SELECT * FROM lessons WHERE id=? AND student=?',lid,student(r,uid))
 if not matches or not matches[0]['submitted_at'] or matches[0]['correction_of'] or matches[0]['topic'].startswith(MOCK_PREFIX):raise web.HTTPNotFound()
 lesson=matches[0]
 stats=attempt_summary(lid)
 wrong={key for key in lesson_tasks(lesson) if not stats.get(key,{}).get('right')}
 if not wrong:raise web.HTTPNotFound()
 with db:
  result=create_error_review(lesson,wrong)
 return web.json_response({'lesson':result})

async def view_homework(r):
 uid=auth(r);data=await r.json()
 try:lid=int(data['lesson'])
 except (KeyError,ValueError,TypeError):raise web.HTTPBadRequest()
 write("""UPDATE lessons SET viewed_at=? WHERE id=? AND student=? AND has_homework=1
          AND issued_at IS NOT NULL AND viewed_at IS NULL""",iso_time(moscow_stamp()),lid,student(r,uid))
 return web.json_response({'ok':True})

async def report_homework(r):
 uid=auth(r)
 data=await r.json()
 if not isinstance(data,dict):raise web.HTTPBadRequest()
 lid,task,description=data.get('lesson'),data.get('task',''),data.get('description')
 if type(lid) is not int or not isinstance(task,str) or not isinstance(description,str) or not 1<=len(description.strip())<=2000:
  raise web.HTTPBadRequest(text='Опишите ошибку, до 2000 символов')
 st=student(r,uid)
 matches=rows('SELECT * FROM lessons WHERE id=? AND student=? AND has_homework=1',lid,st)
 if not matches:raise web.HTTPNotFound()
 lesson=matches[0]
 if task:
  if lesson['course']=='python':
   source,_=homework_source(lesson)
   tasks=await python_prototypes(lesson['topic'],homework_pdf_path(source))
  else:tasks=lesson_tasks(lesson)
  if task not in tasks:raise web.HTTPBadRequest(text='Задание не найдено')
 with db:
  saved=db.execute("""INSERT INTO homework_reports(lesson,task,description,created_at)
   SELECT id,?,?,? FROM lessons WHERE id=? AND student=?""",
   (task,description.strip(),iso_time(moscow_stamp()),lid,st))
  if not saved.rowcount:raise web.HTTPNotFound()
 return web.json_response({'ok':True})

async def state(r):
 u=auth(r); s=student(r,u); ls=rows('SELECT id,title,filename,topic,student,deadline,course,lesson_topic,has_homework,task_snapshot,homework_filename,homework_localfile,localfile,issued_at,viewed_at,submitted_at,deadline_days,correction_of,mock_ends_at FROM lessons WHERE student=? ORDER BY id DESC',s)
 for l in ls:
  l['mock']=l['topic'].startswith(MOCK_PREFIX)
  if l['mock'] and expire_mock(l):l['submitted_at']=iso_time(moscow_stamp())
  page_file,page_name=homework_source(l)
  l['homework_filename']=page_name if page_file!=l['localfile'] else ''
  if l['filename'] and l['homework_filename'] and l['localfile']:
   lesson_path=DATA/l['localfile']
   homework_path=homework_pdf_path(page_file)
   l['same_pdf']=bool(homework_path and lesson_path.is_file() and homework_path.is_file()
                      and await asyncio.to_thread(same_file_contents,lesson_path,homework_path,shallow=False))
  l['pdf_conditions']=bool(page_file) and not any(task.get('image') for task in lesson_tasks(l).values())
  l['python_submission']=(rows('SELECT code FROM python_submissions WHERE lesson=?',l['id']) or [None])[0] if python_assignment(l) else None
  if python_assignment(l):
   l['python_tasks']=await python_prototypes(l['topic'],homework_pdf_path(page_file))
   l['python_answers']={item['task']:item['code'] for item in rows('SELECT task,code FROM python_task_submissions WHERE lesson=?',l['id'])}

  del l['homework_localfile'],l['localfile']
  l['files']=attachment_groups(l['id'],l['mock'])
  l['drafts']={x['task']:x['answer'] for x in rows('SELECT task,answer FROM drafts WHERE lesson=?',l['id'])}
  l['tasks']=public_tasks(l)
  l['attempt_stats']=attempt_summary(l['id'])
  if l['mock'] and l['submitted_at']:
   primary=sum(item['best'] or 0 for item in l['attempt_stats'].values())
   l['mock_result']={'primary':primary,'score':EGE_SCALE[primary]}
  if l['submitted_at']:
   l['correct_answers']={key:task['answer'] for key,task in lesson_tasks(l).items()
                         if not l['attempt_stats'].get(key,{}).get('right')}
   review=correction_for(l['id'])
   l['correction_id']=review['id'] if review else None
  del l['task_snapshot']
  l['attempts']=rows('''SELECT task,answer,correct,points FROM attempts WHERE id IN
                       (SELECT MAX(id) FROM attempts WHERE lesson=? GROUP BY task)''',l['id']) if u not in ADMINS or r.query.get('preview')=='1' else []

 schedule_rows=rows('SELECT * FROM schedule ORDER BY start') if u in ADMINS and not r.query.get('student') else rows('SELECT id,student,title,topic,start,duration,status,lesson,course,lesson_topic,rescheduled_from FROM schedule WHERE student=? ORDER BY start',s)
 zone_user=s if r.query.get('preview')=='1' else u
 zone=time_zone(zone_user,r)
 device_zone=not rows('SELECT 1 FROM user_timezones WHERE uid=?',zone_user)
 if zone!=MSK:
  for slot in schedule_rows:
   slot['start_msk']=slot['start']
   slot['instant']=datetime.fromisoformat(slot['start']).replace(tzinfo=MSK).isoformat()
   slot['start']=local_time(slot['start'],zone).isoformat(timespec='minutes')
   if slot['rescheduled_from']:slot['rescheduled_from']=local_time(slot['rescheduled_from'],zone).isoformat(timespec='minutes')
 offset=int(datetime.now(zone).utcoffset().total_seconds()//60)-180
 public_mocks=[topic for topic in mock_topics() if mock_ready(template_record(topic))]
 reports=rows('''SELECT hr.task,hr.description,hr.created_at,l.title,l.student
  FROM homework_reports hr JOIN lessons l ON l.id=hr.lesson ORDER BY hr.id DESC''') if u in ADMINS and r.query.get('preview')!='1' else []
 return web.json_response({'homework_reports':reports,'public_mocks':public_mocks,'menu_preferences':saved_menu_preferences(u),'admin':u in ADMINS,'admin_ids':sorted(ADMINS) if u in ADMINS else [],'me':u,'students':rows('SELECT * FROM users ORDER BY name') if u in ADMINS else [],'topics':ege_topics(),'mock_topics':mock_topics() if u in ADMINS else [],'server_time':int(time.time()),'version':BUILD,'updated_at':UPDATED_AT,'python_topics':[*PYTHON_TOPICS,*custom_topics(PYTHON_PREFIX)],'python_titles':{topic:'Python · Урок '+number.replace('-','.')+' — '+topic for topic,number in PYTHON_TOPICS.items()},'catalog':{topic:list(json.loads(template_record(topic)['tasks'])) for topic in ASSIGNABLE_TOPICS},'payments':rows('SELECT * FROM payments ORDER BY day DESC') if u in ADMINS else [],'plans':rows('SELECT * FROM plans') if u in ADMINS and not r.query.get('student') else rows('SELECT * FROM plans WHERE student=?',s),'lessons':ls,'schedule':schedule_rows,'timezone_device':device_zone,'timezone_offset':offset,'timezone_offsets':MSK_OFFSETS if offset in MSK_OFFSETS else [offset,*MSK_OFFSETS], 'year_end':year_end()})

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
 if not rows('SELECT id FROM users WHERE id=?',s) or not title:
  raise web.HTTPBadRequest(text='Проверь поля')
 slot=rows("SELECT course FROM schedule WHERE id=? AND student=? AND status IN ('planned','rescheduled')",sid,s) if sid else []
 if sid and not slot:raise web.HTTPBadRequest(text='Занятие уже закрыто или не найдено')
 previous_course=slot[0]['course'] if slot else 'ege'
 lesson_course=topic_course(lesson_topic,topic_course(topic,previous_course))
 course=topic_course(topic,lesson_course)
 if any(value and value not in BANK and value not in homework_topics() for value in (topic,lesson_topic)):
  raise web.HTTPBadRequest(text='Выберите тему из списка')
 homework=template_record(topic)
 if topic.startswith(MOCK_PREFIX) and not mock_ready(homework):
  raise web.HTTPBadRequest(text='Перед выдачей заполните все 27 ответов в банке ДЗ')
 content=f.file.read() if getattr(f,'file',None) else b''
 attachments=read_homework_files(form) if has_homework else []
 if content and (not content.startswith(b'%PDF-') or len(content)>19*1024*1024):raise web.HTTPBadRequest(text='PDF до 19 МБ')
 issued=moscow_stamp() if has_homework else None
 try:
  days=int(form.get('deadline_days','7'))
  if not 1<=days<=365:raise ValueError()
  deadline=iso_time(issued+timedelta(days=days)) if issued else None
  if issued and form.get('deadline') and 'deadline_days' not in form:
   local_deadline=datetime.fromisoformat(form['deadline'])
   if local_deadline.tzinfo:raise ValueError()
   deadline=iso_time(local_deadline)
 except ValueError:raise web.HTTPBadRequest(text='Укажите срок от 1 до 365 дней')
 filename=f.filename if content else ''; localfile=''; fileid=''
 is_mock=topic.startswith(MOCK_PREFIX)
 real_student=s>0 and not rows('SELECT id FROM users WHERE id=? AND test=1',s)
 if content:
  localfile=secrets.token_hex(24)+'.pdf'
  (DATA/localfile).write_bytes(content)
  if real_student and not is_mock:
   from aiogram.types import BufferedInputFile
   sent=await bot.send_document(s,BufferedInputFile(content,filename=filename),caption='Конспект: '+title[:200])
   fileid=sent.document.file_id
 if real_student and not is_mock and homework['localfile']:
  from aiogram.types import FSInputFile
  await bot.send_document(s,FSInputFile(homework_pdf_path(homework['localfile']),filename=homework['filename']),caption='Домашняя работа: '+title[:185])
 with db:
  lid=db.execute('INSERT INTO lessons(student,title,file,filename,topic,deadline,localfile,course,lesson_topic,has_homework,task_snapshot,homework_filename,homework_localfile,issued_at,deadline_days) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',(s,title,fileid,filename,topic,deadline,localfile,course,lesson_topic,int(has_homework),homework['tasks'],homework['filename'],homework['localfile'],iso_time(issued) if issued else None,days)).lastrowid
  if has_homework:copy_template_materials(lid,homework)
  db.executemany('INSERT INTO homework_attachments(lesson,kind,filename,content) VALUES (?,?,?,?)',
                 [(lid,'assignment',filename,content) for filename,content in attachments])
  if sid:db.execute("UPDATE schedule SET status='completed',lesson=?,title=?,topic=?,note=?,lesson_topic=?,course=? WHERE id=?",(lid,title,topic,str(form.get('note','')),lesson_topic,lesson_course,sid))
 if real_student and is_mock:
  try:
   await bot.send_message(s,'Новый пробник: '+title[:200],
                          reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='Открыть кабинет',web_app=WebAppInfo(url=version_url()))]]))
  except TelegramAPIError as error:
   logging.getLogger(__name__).warning('Mock assignment notification failed (%s)',type(error).__name__)
 return web.json_response({'ok':True,'id':lid})

async def start_mock(r):
 data=await r.json();uid=auth(r)
 st=student(r,uid)
 if 'topic' in data:
  topic=data['topic']
  if not isinstance(topic,str) or topic not in mock_topics():raise web.HTTPNotFound()
  template=template_record(topic)
  if not mock_ready(template):raise web.HTTPNotFound()
  existing=rows('SELECT id FROM lessons WHERE student=? AND topic=? ORDER BY id DESC LIMIT 1',st,topic)
  if existing:return web.json_response({'ok':True,'id':existing[0]['id']})
  now=iso_time(moscow_stamp())
  with db:
   lid=db.execute("""INSERT INTO lessons
    (student,title,file,filename,topic,course,has_homework,task_snapshot,homework_filename,homework_localfile,issued_at,viewed_at,mock_ends_at)
    VALUES (?,?,'','',?,'ege',1,?,?,?,?,?,?)""",
    (st,topic.removeprefix(MOCK_PREFIX),topic,template['tasks'],template['filename'],template['localfile'],now,now,int(time.time())+MOCK_DURATION)).lastrowid
   copy_template_materials(lid,template)
  return web.json_response({'ok':True,'id':lid})
 try:lid=int(data['lesson'])
 except (KeyError,ValueError,TypeError):raise web.HTTPBadRequest()
 matches=rows('SELECT * FROM lessons WHERE id=? AND student=?',lid,student(r,uid))
 if not matches or not matches[0]['topic'].startswith(MOCK_PREFIX):raise web.HTTPNotFound()
 lesson=matches[0]
 if lesson['submitted_at']:raise web.HTTPConflict(text='Пробник уже завершён')
 deadline=lesson['deadline']
 if not lesson['mock_ends_at'] and deadline and datetime.fromisoformat(deadline)<=moscow_stamp():
  if lesson['topic'] not in mock_topics() or not mock_ready(template_record(lesson['topic'])):
   raise web.HTTPConflict(text='Срок сдачи пробника истёк')
 write('UPDATE lessons SET mock_ends_at=? WHERE id=? AND mock_ends_at IS NULL',int(time.time())+MOCK_DURATION,lid)
 return web.json_response({'ok':True})

def expire_mock(lesson):
 end=lesson['mock_ends_at']
 if lesson['submitted_at'] or not end or time.time()<end:return False
 lid=lesson['id']
 if not rows('SELECT 1 FROM lessons WHERE id=? AND student=?',lid,lesson['student']):return False
 drafts={item['task']:item['answer'] for item in rows('SELECT task,answer FROM drafts WHERE lesson=?',lid)}
 grade_answers(lesson,drafts)
 return True

async def submit_answers(r):
 uid=auth(r);st=student(r,uid);data=await r.json()
 try:lid=int(data['lesson']);answers=data['answers']
 except (KeyError,TypeError,ValueError):raise web.HTTPBadRequest(text='Выберите домашку')
 lessons=rows('SELECT * FROM lessons WHERE id=? AND student=?',lid,st)
 if not lessons:raise web.HTTPForbidden()
 lesson=lessons[0]
 if lesson['submitted_at']:raise web.HTTPConflict(text='Домашка уже проверена')
 tasks=lesson_tasks(lesson)
 if not tasks or lesson['course']=='python' or not isinstance(answers,dict) or any(key not in tasks for key in answers):
  raise web.HTTPBadRequest(text='Проверьте бланк ответов')
 is_mock=lesson['topic'].startswith(MOCK_PREFIX)
 if is_mock and not lesson['mock_ends_at']:raise web.HTTPConflict(text='Сначала начните пробник')
 if is_mock and expire_mock(lesson):
  return web.json_response({'checked':len(tasks),'right':sum(item['right'] for item in attempt_summary(lid).values()),'correction_id':None})
 for key,answer in answers.items():
  if not isinstance(answer,str) or len(answer)>4000:
   raise web.HTTPBadRequest(text='Проверьте ответ № '+key)
 return web.json_response(grade_answers(lesson,answers))

def grade_answers(lesson,answers):
 lid=lesson['id']
 tasks=lesson_tasks(lesson)
 locked={row['task'] for row in rows('SELECT DISTINCT task FROM attempts WHERE lesson=? AND correct=1',lid)}
 unchecked=[key for key in tasks if key not in locked]
 attempts=[]
 drafts=[]
 for key in unchecked:
  answer=answers.get(key,'').strip()
  number=exam_number(lesson['topic'],key)
  score=score_answer(number,tasks[key]['answer'],answer)
  attempts.append((lid,key,answer,int(score==(2 if number in (26,27) else 1)),score))
  drafts.append((lid,key,answer))
 with db:
  db.executemany('INSERT INTO attempts(lesson,task,answer,correct,points) VALUES(?,?,?,?,?)',attempts)
  db.executemany('INSERT OR REPLACE INTO drafts VALUES(?,?,?)',drafts)
  db.execute('UPDATE lessons SET submitted_at=? WHERE id=?',(iso_time(moscow_stamp()),lid))
  review=None if lesson['topic'].startswith(MOCK_PREFIX) else create_error_review(lesson,{row[1] for row in attempts if not row[3]})
 return {'checked':len(attempts),'right':sum(row[3] for row in attempts),'correction_id':review}

async def draft(r):
 u=auth(r);s=student(r,u);d=await r.json();lid=int(d['lesson']);k=str(d['task']);ls=rows('SELECT id,student,topic,task_snapshot,submitted_at,mock_ends_at FROM lessons WHERE id=? AND student=?',lid,s)
 if not ls or k not in lesson_tasks(ls[0]):raise web.HTTPForbidden()
 if ls[0]['topic'].startswith(MOCK_PREFIX) and (not ls[0]['mock_ends_at'] or expire_mock(ls[0])):
  raise web.HTTPConflict(text='Пробник ещё не начат или время истекло')
 if not ls[0]['submitted_at'] and not rows('SELECT id FROM attempts WHERE lesson=? AND task=? AND correct=1',lid,k):write('INSERT OR REPLACE INTO drafts VALUES(?,?,?)',lid,k,str(d['answer'])[:4000])
 return web.json_response({'ok':True})

async def schedule(r):
 async with upload_lock:return await schedule_inner(r)

async def schedule_inner(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 zone=time_zone(uid,r)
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
  ensure_free(datetime.fromisoformat(start),slot['duration'],existing,zone)
  write("UPDATE schedule SET start=?,status='rescheduled',rescheduled_from=COALESCE(rescheduled_from,start) WHERE id=?",start,sid)
  return web.json_response({'ok':True})
 if d.get('cancel') or d.get('complete') or d.get('missed'):
  if not old or old[0]['status'] not in ('planned','rescheduled'):raise web.HTTPBadRequest(text='Занятие закрыто')
  write('UPDATE schedule SET status=? WHERE id=?','cancelled' if d.get('cancel') else 'missed' if d.get('missed') else 'completed',sid);return web.json_response({'ok':True})
 try:
  start=datetime.fromisoformat(d['start']);duration=int(d['duration']);st=int(d['student']);title=str(d['title']).strip();topic=d.get('topic','');rate=int(d.get('rate',0));end=date.fromisoformat(d.get('end') or start.date().isoformat());scope=d.get('scope','one');lesson_topic=str(d.get('lesson_topic',old[0]['lesson_topic'] if old else ''))
  fallback=old[0]['course'] if old else d.get('course','ege')
  course=topic_course(lesson_topic,topic_course(topic,fallback))
  if start.tzinfo or not 1<=duration<=480 or not 0<=rate<=1000000 or not title or any(value and value not in BANK and value not in homework_topics() for value in (topic,lesson_topic)) or course not in ('ege','python') or not rows('SELECT id FROM users WHERE id=?',st) or not 0<=(end-start.date()).days<=370:raise ValueError()
 except Exception:raise web.HTTPBadRequest(text='Проверь поля расписания')
 if old and old[0]['status'] not in ('planned','rescheduled'):raise web.HTTPBadRequest(text='Занятие закрыто')
 series=old[0]['series'] if old else secrets.token_hex(12);targets=old
 if old and series and scope=='future' and st!=old[0]['student']:raise web.HTTPBadRequest(text='Нельзя менять ученика всей серии')
 if old and series and scope=='future' and old[0]['status']=='planned':
  targets=rows("SELECT * FROM schedule WHERE series=? AND start>=? AND status='planned' ORDER BY start",series,old[0]['start'])
 if old:
  old_wall=local_time(old[0]['start'],zone)
  offset=start-old_wall
  dates=[(x['id'],moscow_time(local_time(x['start'],zone)+offset,zone) if offset else datetime.fromisoformat(x['start']),x) for x in targets]
 else:
  dates=[(0,moscow_time(start+timedelta(weeks=i),zone),None) for i in range((end-start.date()).days//7+1)]
 excluded={x[0] for x in dates}
 existing=[slot for slot in rows("SELECT * FROM schedule WHERE status NOT IN ('cancelled','missed') ORDER BY start,id")
           if slot['id'] not in excluded]
 for _,dt,_ in dates:
  ensure_free(dt,duration,existing,zone)
  existing.append({'start':dt.isoformat(timespec='minutes'),'duration':duration,'student':st})
 with db:
  for ident,dt,x in dates:
   # Future series changes preserve individually planned topics after the selected lesson.
   t,bank=(x['title'],x['topic']) if x and ident!=sid else (title,topic)
   teaching_topic=x['lesson_topic'] if x and ident!=sid else lesson_topic
   item_course=x['course'] if x and ident!=sid else course
   if ident:db.execute('UPDATE schedule SET student=?,title=?,topic=?,start=?,duration=?,rate=?,course=?,lesson_topic=? WHERE id=?',(st,t,bank,dt.isoformat(timespec='minutes'),duration,rate,item_course,teaching_topic,ident))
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
def topic_course(topic,fallback='ege'):
 if is_python_topic(topic):return 'python'
 if topic in BANK or topic.startswith((MOCK_PREFIX,EGE_PREFIX)):return 'ege'
 return fallback

def pupil_details(data):
 name=str(data.get('name','')).strip()
 grade=data.get('grade')
 try:
  if isinstance(grade,(float,bool)):raise ValueError()
  grade=int(grade) if grade not in ('',None) else None
  if not name or len(name)>100 or (grade is not None and not 1<=grade<=11):raise ValueError()
 except (TypeError,ValueError):
  raise web.HTTPBadRequest(text='Введите имя и класс от 1 до 11')
 return name,grade

async def create_student(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 name,grade=pupil_details(data)
 ident=-secrets.randbelow(10**12)-1
 write('INSERT INTO users(id,name,test,grade,name_custom) VALUES(?,?,?,?,1)',ident,name,int(bool(data.get('test',True))),grade)
 return web.json_response({'ok':True,'id':ident})

async def update_student(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 name,grade=pupil_details(data)
 try:ident=int(data['student'])
 except (KeyError,TypeError,ValueError):raise web.HTTPBadRequest()
 if ident in ADMINS or not rows('SELECT id FROM users WHERE id=?',ident):raise web.HTTPNotFound()
 write('UPDATE users SET name=?,grade=?,name_custom=1 WHERE id=?',name,grade,ident)
 return web.json_response({'ok':True})

async def invite(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 d=await r.json();st=int(d['student'])
 if st>=0 or not rows('SELECT id FROM users WHERE id=? AND test=0',st):raise web.HTTPBadRequest()
 token=secrets.token_urlsafe(24);write('DELETE FROM invites WHERE student=?',st);write('INSERT INTO invites VALUES(?,?)',token,st);me=await bot.get_me();return web.json_response({'url':'https://t.me/'+me.username+'?start=join_'+token})
def pdf_layout_topic(topic,is_python):
 number=PYTHON_TOPICS.get(topic) if is_python else None
 return number.replace('-','.') if number else topic.removeprefix(EGE_PREFIX)

async def python_prototypes(topic,path):
 if not path or not path.is_file():return []
 async with PDF_WORKERS:
  try:data=await asyncio.to_thread(page_layout,str(path),pdf_layout_topic(topic,True),(),True)
  except (ValueError,RuntimeError):return []
 return list(data['tasks'])

async def save_pupil_card(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 name,grade=pupil_details(data)
 try:
  ident=int(data.get('student') or 0)
  rate=int(data['rate'])
  duration=int(data['duration'])
  color=data['color']
  if not 0<=rate<=1000000 or not 1<=duration<=480 or not isinstance(color,str) or not re.fullmatch(r'#[0-9a-fA-F]{6}',color):raise ValueError()
  slots=read_weekly_slots(data.get('slots',[]))
 except (KeyError,ValueError,TypeError):
  raise web.HTTPBadRequest(text='Проверьте цвет, время и ставку')
 async with upload_lock:
  with db:
   if not ident:
    ident=-secrets.randbelow(10**12)-1
    db.execute('INSERT INTO users(id,name,test,grade,color,default_rate,name_custom) VALUES(?,?,?,?,?,?,1)',
               (ident,name,int(bool(data.get('test',True))),grade,color.lower(),rate))
   else:
    profiles=rows('SELECT default_rate FROM users WHERE id=?',ident)
    if ident in ADMINS or not profiles:raise web.HTTPNotFound()
    now=datetime.now(MSK).replace(tzinfo=None).isoformat(timespec='minutes')
    fallback=rows("""SELECT rate FROM schedule WHERE student=? AND status IN ('planned','rescheduled')
                     AND start>=? ORDER BY start LIMIT 1""",ident,now)
    previous=profiles[0]['default_rate']
    baseline=previous if previous is not None else fallback[0]['rate'] if fallback else rate
    db.execute('UPDATE users SET name=?,grade=?,color=?,default_rate=?,name_custom=1 WHERE id=?',
               (name,grade,color.lower(),rate,ident))
    if rate!=baseline:
     db.execute("""UPDATE schedule SET rate=? WHERE student=? AND start>=?
                   AND status IN ('planned','rescheduled')""",(rate,ident,now))
   if slots:create_weekly_slots(ident,duration,rate,'ege',slots,time_zone(uid,r))
 return web.json_response({'id':ident})

def read_weekly_slots(raw):
 slots=[(int(slot['day']),datetime.strptime(slot['time'],'%H:%M').time()) for slot in raw]
 if len(slots)>7 or any(not 0<=day<=6 for day,_ in slots) or len({day for day,_ in slots})!=len(slots):
  raise ValueError()
 return slots

async def weekly(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 try:
  ident=int(data['student']);duration=int(data['duration']);rate=int(data['rate']);course=data.get('course','ege')
  slots=read_weekly_slots(data['slots'])
  if not slots or not rows('SELECT id FROM users WHERE id=?',ident) or not 1<=duration<=480 or not 0<=rate<=1000000 or course not in ('ege','python'):raise ValueError()
 except (KeyError,ValueError,TypeError):
  raise web.HTTPBadRequest(text='Проверьте дни, время и стоимость')
 with db:create_weekly_slots(ident,duration,rate,course,slots,time_zone(uid,r))
 return web.json_response({'ok':True})

def create_weekly_slots(st,duration,rate,course,slots,zone):
 end=date.fromisoformat(year_end());now=datetime.now(zone).replace(tzinfo=None);today=now.date()
 if not 0<=(end-today).days<=370:raise web.HTTPBadRequest(text='Укажите дату окончания учебного года в настройках')
 existing=weekly_conflicts(st);new=[]
 for day,clock in slots:
  dt=datetime.combine(today+timedelta(days=(day-today.weekday())%7),clock);series=secrets.token_hex(12)
  if dt<now:dt+=timedelta(days=7)
  while dt.date()<=end:
   stored=moscow_time(dt,zone)
   ensure_free(stored,duration,existing+new,zone)
   new.append(dict(start=stored.isoformat(timespec='minutes'),duration=duration,series=series,student=st));dt+=timedelta(days=7)
 if not new:raise web.HTTPBadRequest(text='До конца учебного года нет занятий в выбранные дни')
 db.executemany('INSERT INTO schedule(student,title,topic,start,duration,rate,course,series,recurring) VALUES(?,?,?,?,?,?,?,?,1)',[(st,'Тема не задана','',x['start'],duration,rate,course,x['series']) for x in new])

def weekly_conflicts(student_id):
 return rows("""SELECT schedule.* FROM schedule JOIN users ON users.id=schedule.student
 WHERE status NOT IN ('cancelled','missed') AND users.test=(SELECT test FROM users WHERE id=?)""",student_id)

def ensure_free(start,duration,existing,zone):
 end=start+timedelta(minutes=duration)
 for slot in existing:
  other=datetime.fromisoformat(slot['start'])
  if start<other+timedelta(minutes=slot['duration']) and end>other:
   names=rows('SELECT name FROM users WHERE id=?',slot['student'])
   name=names[0]['name'] if names else f"ученик № {slot['student']}"
   wall=local_time(slot['start'],zone).strftime('%d.%m.%Y в %H:%M')
   raise web.HTTPConflict(text=f'Пересечение занятий с учеником «{name}». В расписании уже есть занятие {wall}.')

async def weekly_series(r):
 async with upload_lock:return await weekly_series_inner(r)

async def weekly_series_inner(r):
 uid=auth(r)
 if uid not in ADMINS:raise web.HTTPForbidden()
 zone=time_zone(uid,r)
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
  ensure_free(start,duration,existing,zone)
  start_text=start.isoformat(timespec='minutes')
  updates.append((start_text,duration,rate,slot['id']))
  existing.append({'start':start_text,'duration':duration,'student':slot['student']})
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

def add_submission_files(lid,kind,attachments):
 db.executemany('''INSERT INTO homework_attachments(lesson,kind,filename,content)
                  SELECT ?,?,?,? WHERE NOT EXISTS (
                   SELECT 1 FROM homework_attachments WHERE lesson=? AND kind=? AND filename=? AND content=?
                  )''',[(lid,kind,filename,content)*2 for filename,content in attachments])

async def submit_homework_file(r):
 uid=auth(r);st=student(r,uid)
 form=await r.post()
 try:lid=int(form.get('lesson',''))
 except ValueError:raise web.HTTPBadRequest(text='Выберите домашнее задание')
 lessons=rows('SELECT topic,course,task_snapshot,has_homework,submitted_at FROM lessons WHERE id=? AND student=?',lid,st)
 if not lessons:raise web.HTTPNotFound()
 if python_assignment(lessons[0]):raise web.HTTPBadRequest(text='Отправьте файлы вместе с домашкой Python')
 if lessons[0]['submitted_at']:raise web.HTTPConflict(text='Домашка уже проверена')
 task=str(form.get('task',''))
 tasks=lesson_tasks(lessons[0])
 if not lessons[0]['has_homework'] or (task not in tasks if tasks else bool(task)):
  raise web.HTTPBadRequest(text='Выберите номер задания')
 kind='submission:'+task if task else 'submission'
 attachments=read_homework_files(form)
 if not attachments:raise web.HTTPBadRequest(text='Выберите файлы')
 with db:
  add_submission_files(lid,kind,attachments)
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

def build_mock_download(materials):
 archive=BytesIO()
 with ZipFile(archive,'w',compression=ZIP_DEFLATED) as output:
  used=set()
  for name,content in materials:
   safe=Path(name.replace(chr(92),'/')).name.strip()
   if safe in ('','.','..'):safe='Файл'
   stem,suffix=Path(safe).stem,Path(safe).suffix
   candidate=safe
   index=2
   while candidate.casefold() in used:
    candidate=f'{stem} ({index}){suffix}'
    index+=1
   used.add(candidate.casefold())
   output.writestr(candidate,content)
 return archive.getvalue()

async def download_mock(r):
 uid=auth(r)
 try:lid=int(r.query['lesson'])
 except (KeyError,ValueError):raise web.HTTPBadRequest()
 matches=rows('SELECT * FROM lessons WHERE id=? AND student=?',lid,student(r,uid))
 if not matches or not matches[0]['topic'].startswith(MOCK_PREFIX):raise web.HTTPNotFound()
 lesson=matches[0]
 if uid not in ADMINS and not lesson['mock_ends_at']:
  raise web.HTTPForbidden(text='Сначала начните пробник')
 _,filename=homework_source(lesson)
 materials=[(mock_material_name(item['filename']),item['content']) for item in rows(
  "SELECT filename,content FROM homework_attachments WHERE lesson=? AND (kind='assignment' OR kind LIKE 'assignment:%') ORDER BY id",lid)]
 if not materials:raise web.HTTPNotFound(text='У этого пробника нет дополнительных файлов')
 content=await asyncio.to_thread(build_mock_download,materials)
 return web.Response(body=content,content_type='application/zip',headers={
  'Content-Disposition':content_disposition_header('attachment',filename=Path(filename).stem+'.zip'),
  'Cache-Control':'private, no-store','X-Content-Type-Options':'nosniff',
 })

async def download_homework_file(r):
 uid=auth(r);st=student(r,uid)
 try:lid=int(r.query.get('lesson',''))
 except ValueError:raise web.HTTPBadRequest()
 try:file_id=int(r.query['file']) if 'file' in r.query else None
 except ValueError:raise web.HTTPBadRequest()
 matches=rows("""SELECT hf.filename,hf.content,l.topic FROM homework_attachments hf
 JOIN lessons l ON l.id=hf.lesson WHERE l.id=? AND hf.kind=? AND l.student=?
 AND (? IS NULL OR hf.id=?) AND (? OR l.topic NOT LIKE ? OR l.mock_ends_at IS NOT NULL)
 ORDER BY hf.id""",lid,r.query.get('kind'),st,file_id,file_id,uid in ADMINS,MOCK_PREFIX+'%')
 if not matches:raise web.HTTPNotFound(text='Файл не найден')
 item=matches[0]
 filename=mock_material_name(item['filename']) if item['topic'].startswith(MOCK_PREFIX) and r.query.get('kind')=='assignment' else item['filename']
 return web.Response(body=item['content'],content_type='application/octet-stream',
  headers={'Content-Disposition':content_disposition_header('attachment',filename=filename),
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

LESSON_RECORD_TABLES=('attempts','drafts','homework_files','homework_attachments',
 'homework_reports','python_submissions','python_task_submissions')
STUDENT_RECORD_TABLES=('schedule','lessons','payments','plans','invites')
ACCOUNT_RECORD_TABLES=('sessions','login_codes','user_timezones','menu_preferences')

async def delete_student(r):
 if auth(r) not in ADMINS:raise web.HTTPForbidden()
 data=await r.json()
 if not isinstance(data,dict) or data.get('confirm')!='УДАЛИТЬ':
  raise web.HTTPBadRequest(text='Подтвердите удаление ученика')
 st=data.get('student')
 if type(st) is not int or not -(2**63)<=st<2**63:raise web.HTTPBadRequest()
 if st in ADMINS:raise web.HTTPForbidden()
 async with upload_lock:
  if not rows('SELECT 1 FROM users WHERE id=?',st):raise web.HTTPNotFound(text='Ученик не найден')
  files={item['localfile'] for item in rows('SELECT localfile FROM lessons WHERE student=?',st)
         if re.fullmatch(r'[0-9a-f]{48}\.pdf',item['localfile'] or '')}
  with db:
   if st>0:db.execute('INSERT OR IGNORE INTO deleted_student_access VALUES (?)',(st,))
   for table in LESSON_RECORD_TABLES:
    db.execute(f'DELETE FROM {table} WHERE lesson IN (SELECT id FROM lessons WHERE student=?)',(st,))
   for table in STUDENT_RECORD_TABLES:
    db.execute(f'DELETE FROM {table} WHERE student=?',(st,))
   for table in ACCOUNT_RECORD_TABLES:
    db.execute(f'DELETE FROM {table} WHERE uid=?',(st,))
   db.execute('DELETE FROM users WHERE id=?',(st,))
  files_remaining=0
  for filename in files:
   if (rows('SELECT 1 FROM lessons WHERE localfile=? OR homework_localfile=? LIMIT 1',filename,filename)
       or rows('SELECT 1 FROM homework_templates WHERE localfile=? LIMIT 1',filename)
       or rows('SELECT 1 FROM mock_materials WHERE pdf=? LIMIT 1',filename)):
    continue
   try:(DATA/filename).unlink(missing_ok=True)
   except OSError:
    files_remaining+=1
    logging.getLogger(__name__).exception('Could not remove a deleted student PDF')
 return web.json_response({'ok':True,'files_remaining':files_remaining})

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
  for table in (*LESSON_RECORD_TABLES,*STUDENT_RECORD_TABLES):
   db.execute(f'DELETE FROM {table}')
  for table in ACCOUNT_RECORD_TABLES:
   db.execute(f'DELETE FROM {table} WHERE uid {where}',ids)
  db.execute(f'DELETE FROM users WHERE id {where}',ids)
 return web.json_response({'ok':True})

async def pdf(r):
 u=auth(r);st=student(r,u);ls=rows('SELECT * FROM lessons WHERE id=? AND student=?',int(r.query['lesson']),st)
 if not ls:raise web.HTTPForbidden()
 l=ls[0]
 if u not in ADMINS and l['topic'].startswith(MOCK_PREFIX) and not l['mock_ends_at']:
  raise web.HTTPForbidden(text='Сначала начните пробник')
 if r.query.get('kind')=='homework':return local_pdf_response(*homework_source(l))
 filename=l['filename'] or l['title']+'.pdf'
 headers={'Cache-Control':'private, no-store',
          'Content-Disposition':content_disposition_header('attachment',filename=filename)}
 if l['localfile'] and (DATA/l['localfile']).is_file():return web.FileResponse(DATA/l['localfile'],headers={**headers,'Content-Type':'application/pdf'})
 if not l['file']:raise web.HTTPNotFound()
 import io
 buf=io.BytesIO();await bot.download(l['file'],destination=buf);return web.Response(body=buf.getvalue(),content_type='application/pdf',headers=headers)
async def about(r):
 return web.FileResponse(ROOT/'static'/'about.html',headers={'Cache-Control':'no-cache'})

async def index(r):return web.FileResponse(ROOT/'index.html',headers={'Cache-Control':'no-store'})
def create_app():
 close_preexisting_homework()
 app=web.Application(client_max_size=46*1024**2,middlewares=[renew_browser_session])
 app.router.add_post('/api/delete_student',delete_student)
 app.add_routes([web.get('/',index),web.get('/about',about),web.get('/login',login),web.get('/auth/telegram',telegram_login_start,allow_head=False),web.get(TELEGRAM_CALLBACK,telegram_login_callback,allow_head=False),web.post('/api/logout',logout),web.post('/api/finance',finance),web.post('/api/plan',plan),web.get('/api/state',state),web.post('/api/settings',settings),web.post('/api/timezone',change_timezone),web.get('/api/menu-settings',menu_settings),web.post('/api/menu-settings',menu_settings),web.post('/api/create_student',create_student),web.post('/api/update_student',update_student),web.post('/api/pupil-card',save_pupil_card),web.post('/api/student_color',set_student_color),web.get('/api/attempts',attempt_history),web.post('/api/weekly',weekly),web.post('/api/weekly_series',weekly_series),web.post('/api/homework_file',submit_homework_file),web.get('/api/homework_file',download_homework_file),web.get('/api/mock-download',download_mock),web.get('/homework-material/{filename}',homework_material),web.post('/api/reset_students',reset_students),web.post('/api/unschedule_student',unschedule_student),web.post('/api/invite',invite),web.get('/api/pdf',pdf),web.get('/api/templates',get_templates),web.post('/api/templates',update_template),web.get('/api/template-pdf',template_pdf),web.get('/api/bank-preview',bank_preview),web.get('/api/bank-material',bank_material),web.post('/api/bank-check',bank_check),web.get('/api/homework-pages',homework_pages),web.get('/api/homework-page/{number}',homework_page),web.post('/api/python-submission',send_python),web.post('/api/upload',upload),web.post('/api/start-mock',start_mock),web.post('/api/submit-answers',submit_answers),web.post('/api/error-review',open_error_review),web.post('/api/view-homework',view_homework),web.post('/api/homework-report',report_homework),web.post('/api/resend',resend),web.post('/api/draft',draft),web.post('/api/schedule',schedule),web.static('/static',ROOT/'static')])
 return app

async def wait_for_bot_api(bot):
 delay=1
 while True:
  try:
   await bot.me()
   return
  except (TelegramNetworkError,TelegramServerError) as error:
   logging.getLogger(__name__).warning('Telegram Bot API unavailable at startup (%s); retrying in %s s',
                                       type(error).__name__,delay)
   await asyncio.sleep(delay)
   delay=min(delay*2,30)

async def main():
 global bot
 if not TOKEN or not URL or not ADMINS:raise RuntimeError('Set BOT_TOKEN, WEBAPP_URL, ADMIN_IDS')
 bot=Bot(TOKEN)
 runner=web.AppRunner(create_app())
 try:
  await runner.setup()
  await web.TCPSite(runner,'0.0.0.0',int(os.getenv('PORT','3000'))).start()
  # aiogram reuses the successful getMe result when it starts polling.
  await wait_for_bot_api(bot)
  await dp.start_polling(bot,close_bot_session=False)
 finally:
  await runner.cleanup()
  await bot.session.close()

if __name__=='__main__':asyncio.run(main())
