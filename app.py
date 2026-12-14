import smtplib
from email.message import EmailMessage
import html, io, json, os, secrets, sqlite3, threading, webbrowser
from datetime import datetime,timedelta
from hashlib import pbkdf2_hmac
from flask import Flask, Response, request
from werkzeug.serving import make_server
import argparse
import getpass
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlencode
from contextlib import closing
from http.cookies import SimpleCookie

ROOT=Path(__file__).resolve().parent
DATA=Path(os.environ.get('KEY_JOURNAL_DATA',ROOT/'data'))
DATA.mkdir(exist_ok=True)
DB=DATA/'keys.db'
SESSIONS={}
STAFF=('Охранник поста','Начальник охраны','Начальник ИТ-отдела')
def now(): return datetime.now().isoformat(timespec='minutes')
def db():
    c=sqlite3.connect(DB,timeout=10)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c
def init():
    with closing(db()) as c, c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(login TEXT PRIMARY KEY, name TEXT NOT NULL, role INTEGER NOT NULL, salt BLOB NOT NULL, hash BLOB NOT NULL);
        CREATE TABLE IF NOT EXISTS rooms(id INTEGER PRIMARY KEY,name TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS keys(id INTEGER PRIMARY KEY, number TEXT UNIQUE, room_id INTEGER REFERENCES rooms, blocked INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS holders(id INTEGER PRIMARY KEY,name TEXT,kind TEXT,identifier TEXT,document TEXT,email TEXT, UNIQUE(kind,identifier));
        CREATE TABLE IF NOT EXISTS issues(id INTEGER PRIMARY KEY,holder_id INTEGER REFERENCES holders,issued_at TEXT,issued_by TEXT REFERENCES users);
        CREATE TABLE IF NOT EXISTS items(id INTEGER PRIMARY KEY,issue_id INTEGER REFERENCES issues,key_id INTEGER REFERENCES keys,due TEXT,returned TEXT,received_by TEXT, UNIQUE(issue_id,key_id));
        CREATE UNIQUE INDEX IF NOT EXISTS one_open_issue ON items(key_id) WHERE returned IS NULL;
        CREATE TABLE IF NOT EXISTS incidents(id INTEGER PRIMARY KEY,item_id INTEGER REFERENCES items,kind TEXT,description TEXT,action TEXT,created TEXT,author TEXT);
        CREATE TABLE IF NOT EXISTS notices(id INTEGER PRIMARY KEY,item_id INTEGER REFERENCES items,recipient TEXT,created TEXT,sent TEXT,UNIQUE(item_id,recipient));
        INSERT OR IGNORE INTO rooms VALUES(1,'101 · Приёмная'),(2,'204 · Архив'),(3,'305 · Переговорная'),(4,'012 · Склад');
        INSERT OR IGNORE INTO keys(id,number,room_id) VALUES(1,'К-101',1),(2,'К-204',2),(3,'К-305',3),(4,'К-012',4);
        """)
        c.execute("UPDATE OR IGNORE keys SET number=substr(number,3)||'-А' WHERE number IN ('К-101','К-204','К-305','К-012')")
        columns={row['name'] for row in c.execute('PRAGMA table_info(users)')}
        if 'authorized' not in columns:
            c.execute('ALTER TABLE users ADD COLUMN authorized INTEGER NOT NULL DEFAULT 0')
        rooms = [(5,'102 · Ресепшен'),(6,'105 · Служба охраны'),(7,'112 · Серверная'),(8,'201 · Бухгалтерия'),(9,'205 · Отдел кадров'),(10,'209 · Канцелярия'),(11,'302 · Кабинет руководителя'),(12,'310 · Учебный класс')]
        c.executemany('INSERT OR IGNORE INTO rooms VALUES(?,?)',rooms)
        catalogue=c.execute('SELECT id,name FROM rooms WHERE id BETWEEN 1 AND 12 ORDER BY id').fetchall()
        for room in catalogue:
            number=room['name'].split(' · ')[0]
            # Shared teams and shift desks need more copies than restricted rooms.
            copy_counts={1:3,2:1,3:4,4:2,5:3,6:4,7:1,8:2,9:2,10:3,11:1,12:4}
            copies='АБВГ'[:copy_counts[room['id']]]
            for copy in copies:
                c.execute('INSERT OR IGNORE INTO keys(number,room_id) VALUES(?,?)',(f'{number}-{copy}',room['id']))
        seed_staff(c)
        seed_history(c)

EMPLOYEES=(
 ('Егорова Наталья Сергеевна','Т-1042'),('Ким Дмитрий Александрович','Т-1087'),
 ('Соколов Андрей Викторович','Т-1013'),('Морозова Елена Андреевна','Т-1027'),
 ('Волков Павел Дмитриевич','Т-1031'),('Лебедева Ольга Константиновна','Т-1048'),
 ('Козлов Игорь Сергеевич','Т-1052'),('Новикова Анна Владимировна','Т-1059'),
 ('Фёдоров Максим Олегович','Т-1064'),('Захарова Марина Павловна','Т-1071'),
 ('Белов Артём Николаевич','Т-1078'),('Орлова Дарья Игоревна','Т-1083'),
 ('Гусев Денис Александрович','Т-1090'),('Титова Светлана Юрьевна','Т-1096'),
 ('Кузнецов Роман Валерьевич','Т-1102'),('Зайцева Ирина Сергеевна','Т-1108'),
 ('Медведев Алексей Павлович','Т-1114'),('Калинина Екатерина Дмитриевна','Т-1120'),
 ('Семёнов Владимир Олегович','Т-1126'),('Шарапова Ольга Владимировна','Т-1132'),
 ('Романов Кирилл Андреевич','Т-1138'),('Виноградова Полина Алексеевна','Т-1144'),
 ('Дмитриев Сергей Константинович','Т-1150'),('Кузьмина Вера Николаевна','Т-1156'),
 ('Петров Никита Сергеевич','Т-1162'),('Смирнова Алина Дмитриевна','Т-1168'),
 ('Тарасов Евгений Викторович','Т-1174'),('Борисова Людмила Андреевна','Т-1180'),
 ('Комаров Владислав Игоревич','Т-1186'),('Белова Яна Павловна','Т-1192'),
 ('Нестеров Артём Павлович','Т-1198'),('Филиппова Оксана Сергеевна','Т-1204'),
 ('Николаев Дмитрий Олегович','Т-1210'),('Андреева Ксения Владимировна','Т-1216'),
 ('Макаров Илья Андреевич','Т-1222'),('Сорокина Галина Павловна','Т-1226'),
 ('Осипов Виктор Сергеевич','Т-1230'),('Ершова Алёна Дмитриевна','Т-1236'),
)
STAFF_ACCOUNTS=(('guard','Иванов Иван Иванович',0),('chief','Власова Дарья Сергеевна',1),('admin','Любомирский Кирилл Михайлович',2))
DEFAULT_PASSWORD='12345'
VISITORS=(
 ('Соколов Павел Дмитриевич','В-4582','Паспорт РФ · 4510 782345'),
 ('Морозова Ксения Андреевна','В-4591','Паспорт РФ · 4511 234567'),
 ('Волков Артём Сергеевич','В-4613','Паспорт РФ · 4509 876543'),
 ('Орлова Марина Павловна','В-4620','Паспорт РФ · 4512 345098'),
 ('Захаров Илья Олегович','В-4634','Заграничный паспорт · 71 1234567'),
 ('Гусарова Ева Викторовна','В-4647','Паспорт РФ · 4510 556677'),
 ('Фролов Кирилл Андреевич','В-4652','Паспорт РФ · 4513 889900'),
 ('Беляева Дарья Константиновна','В-4666','Временное удостоверение личности · 77 4455667'),
 ('Титов Максим Русланович','В-4675','Паспорт РФ · 4511 112233'),
 ('Шмелева Ольга Игоревна','В-4688','Паспорт РФ · 4514 778899'),
)

def seed_staff(c):
    # Учётные записи персонала создаются при первом запуске,
    # пароль по умолчанию рекомендуется сменить командой --provision.
    for login,name,role in STAFF_ACCOUNTS:
        c.execute('INSERT OR IGNORE INTO users(login,name,role,salt,hash,authorized) VALUES(?,?,?,?,?,1)',
                  (login,name,role,*password_pair(DEFAULT_PASSWORD)))
    # Справочник сотрудников бизнес-центра для подсказок при выдаче.
    for name,tab in EMPLOYEES:
        c.execute('INSERT OR IGNORE INTO holders(name,kind,identifier,email) VALUES(?,?,?,?)',
                  (name,'Сотрудник',tab,mail_for(name)))
    # Посетители для тестовых данных.
    for name,pas,doc in VISITORS:
        c.execute('INSERT OR IGNORE INTO holders(name,kind,identifier,document,email) VALUES(?,?,?,?,?)',
                  (name,'Посетитель',pas,doc,''))

def seed_history(c):
    # Тестовые операции, чтобы журнал выглядел «живым» при первом запуске.
    import random
    rnd=random.Random(20261214)
    if c.execute('SELECT COUNT(*) FROM issues').fetchone()[0]:
        return
    holders=c.execute("SELECT id FROM holders WHERE kind='Сотрудник' ORDER BY id").fetchall()
    guests=c.execute("SELECT id FROM holders WHERE kind='Посетитель' ORDER BY id").fetchall()
    keys=c.execute('SELECT id FROM keys ORDER BY id').fetchall()
    names=[h['id'] for h in holders]; gids=[g['id'] for g in guests]; kids=[k['id'] for k in keys]
    for n in range(18):
        holder=rnd.choice(names)
        issued=datetime.now().replace(hour=rnd.randint(8,18),minute=rnd.choice((0,10,20,30,40,50)),second=0,microsecond=0)-timedelta(days=rnd.randint(1,20))
        issue=c.execute('INSERT INTO issues(holder_id,issued_at,issued_by) VALUES(?,?,?)',(holder,issued.isoformat(timespec='minutes'),'guard')).lastrowid
        for key in rnd.sample(kids,rnd.randint(1,2)):
            due=issued.replace(hour=rnd.randint(17,20),minute=rnd.choice((0,30)))+timedelta(days=rnd.randint(0,1))
            returned=due-timedelta(days=rnd.randint(0,1))
            returned=returned.replace(hour=rnd.randint(9,19),minute=rnd.choice((5,15,25,35)))
            c.execute('INSERT INTO items(issue_id,key_id,due,returned,received_by) VALUES(?,?,?,?,?)',
                      (issue,key,due.isoformat(timespec='minutes'),returned.isoformat(timespec='minutes'),'guard'))
    # Несколько ключей сейчас на руках; один — с просрочкой.
    open_pairs=[(rnd.choice(names),rnd.choice(kids),rnd.randint(2,8)) for _ in range(4)]
    open_pairs.append((rnd.choice(gids),rnd.choice(kids),-6))
    for holder,key,offset in open_pairs:
        busy=c.execute('SELECT 1 FROM items WHERE key_id=? AND returned IS NULL',(key,)).fetchone()
        if busy:
            continue
        issued=datetime.now().replace(hour=rnd.randint(8,10),minute=rnd.choice((0,15,30)),second=0,microsecond=0)-timedelta(days=rnd.randint(0,1))
        due=(datetime.now().replace(hour=18,minute=0,second=0,microsecond=0)+timedelta(days=offset))
        issue=c.execute('INSERT INTO issues(holder_id,issued_at,issued_by) VALUES(?,?,?)',(holder,issued.isoformat(timespec='minutes'),'guard')).lastrowid
        c.execute('INSERT INTO items(issue_id,key_id,due) VALUES(?,?,?)',(issue,key,due.isoformat(timespec='minutes')))
    # Пара инцидентов по закрытым выдачам.
    closed=c.execute('SELECT id,key_id FROM items WHERE returned IS NOT NULL ORDER BY id').fetchall()
    if len(closed)>=2:
        c.execute('INSERT INTO incidents(item_id,kind,description,action,created,author) VALUES(?,?,?,?,?,?)',
                  (closed[0]['id'],'Повреждение','Ключ с трещиной в пластике — получатель доложил при возврате.','Выдан дубликат, ключ списан.',datetime.now().isoformat(timespec='minutes'),'chief'))
        c.execute('INSERT INTO incidents(item_id,kind,description,action,created,author) VALUES(?,?,?,?,?,?)',
                  (closed[1]['id'],'Невозврат','Ключ не возвращён в срок, держатель ушёл с территории.','Связались с руководителем, ключ вернули на следующий день.',datetime.now().isoformat(timespec='minutes'),'chief'))
        c.execute('UPDATE keys SET blocked=1 WHERE id=?',(closed[0]['key_id'],))

TRANSLIT={'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','ё':'e','ж':'zh','з':'z','и':'i','й':'y','к':'k','л':'l','м':'m','н':'n','о':'o','п':'p','р':'r','с':'s','т':'t','у':'u','ф':'f','х':'h','ц':'c','ч':'ch','ш':'sh','щ':'sch','ъ':'','ы':'y','ь':'','э':'e','ю':'yu','я':'ya'}
def mail_for(name):
    parts=name.lower().replace('ё','е').split()
    if len(parts)<2:return ''
    first,last=parts[1],parts[0]
    local=''.join(TRANSLIT.get(ch,ch) for ch in last)+'.'+''.join(TRANSLIT.get(ch,ch) for ch in first)[0]
    return f'{local}@bc.ru'

def password_pair(secret):
    salt=secrets.token_bytes(16)
    return salt,password(secret,salt)

def tick(c):
    c.execute("""INSERT OR IGNORE INTO notices(item_id,recipient,created)
      SELECT i.id,r.recipient,? FROM items i CROSS JOIN (SELECT 'Держатель' recipient UNION ALL SELECT 'Начальник охраны') r
      WHERE i.returned IS NULL AND i.due<=?""",(now(),now()))
    c.commit()
    target=DATA/('backup-'+datetime.now().date().isoformat()+'.db')
    if not target.exists():
        with closing(db()) as src, closing(sqlite3.connect(target)) as dst: src.backup(dst)
def password(value,salt): return pbkdf2_hmac('sha256',value.encode(),salt,310000)
def esc(v): return html.escape(str(v if v is not None else ''),quote=True)
def table(head,rows):
    def cell(value):
        text=str(value if value is not None else '')
        badge=BADGES.get(text)
        return f'<td><span class="badge {badge[0]}">{esc(text)}</span></td>' if badge else f'<td>{esc(text)}</td>'
    return '<div class="scroll"><table><thead><tr>'+''.join(f'<th>{esc(x)}</th>' for x in head)+'</tr></thead><tbody>'+(''.join('<tr>'+''.join(cell(x) for x in row)+'</tr>' for row in rows) or f'<tr><td colspan="{len(head)}">Нет записей</td></tr>')+'</tbody></table></div>'
CSS = r"""
:root{
  --bg:#0a0f16; --panel:#0e1622; --panel2:#101b2a;
  --line:#1c2c42; --line-soft:#16233a;
  --ink:#d7e2ee; --ink-soft:#8fa3b8; --ink-faint:#5c7186;
  --brand:#e8b23a; --brand-dark:#c99727; --brand-ink:#1a1405;
  --ok:#34d399; --warn:#fbbf24; --bad:#f87171; --off:#64748b; --info:#22d3ee;
  --mono:"JetBrains Mono","Consolas","Courier New",monospace;
  --sans:"Inter","Segoe UI",system-ui,Arial,sans-serif;
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;font:14px/1.55 var(--sans);color:var(--ink);background:var(--bg)}
/* сканлайн-текстура поверх всего */
body::before{content:"";position:fixed;inset:0;z-index:999;pointer-events:none;
  background:repeating-linear-gradient(0deg,rgba(255,255,255,.022) 0 1px,transparent 1px 3px)}
body::after{content:"";position:fixed;inset:0;z-index:998;pointer-events:none;
  background:radial-gradient(ellipse 90% 70% at 50% 0%,rgba(232,178,58,.045),transparent 60%)}
a{color:var(--brand)}
::selection{background:rgba(232,178,58,.28);color:#fff}
/* тонкий скроллбар */
*{scrollbar-width:thin;scrollbar-color:#26374e transparent}
*::-webkit-scrollbar{width:8px;height:8px}
*::-webkit-scrollbar-thumb{background:#26374e;border-radius:4px}
*::-webkit-scrollbar-track{background:transparent}
/* ---------- Шапка ---------- */
header{background:linear-gradient(180deg,#0d1520,#0a111a);color:var(--ink);padding:0 22px;min-height:56px;display:flex;align-items:center;gap:26px;flex-wrap:wrap;border-bottom:1px solid var(--line);box-shadow:0 1px 0 rgba(232,178,58,.07)}
header>div{display:flex;align-items:baseline;gap:10px;padding:10px 0}
header strong{font-size:15px;font-weight:700;letter-spacing:.14em;text-transform:uppercase;color:#fff;font-family:var(--mono)}
header strong::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--ok);margin-right:9px;box-shadow:0 0 8px var(--ok);animation:led 1.6s ease-in-out infinite}
@keyframes led{0%,100%{opacity:1}50%{opacity:.35}}
header small{color:var(--ink-faint);font-size:11px;font-family:var(--mono);letter-spacing:.08em;text-transform:uppercase}
nav{display:flex;gap:2px;flex-wrap:wrap}
nav a{color:var(--ink-soft);text-decoration:none;padding:18px 12px;font-size:12px;font-family:var(--mono);letter-spacing:.1em;text-transform:uppercase;border-bottom:2px solid transparent;margin-bottom:-1px}
nav a:hover{color:#fff;background:rgba(255,255,255,.03)}
nav a:focus-visible{outline:2px solid var(--brand);outline-offset:-2px}
header>span{margin-left:auto;color:var(--ink-faint);font-size:12px;font-family:var(--mono)}
header form{margin:0;display:inline}
header button{background:transparent;border:1px solid var(--line);color:var(--ink-soft);min-height:30px;padding:4px 12px;font-size:11.5px;font-family:var(--mono);letter-spacing:.06em;text-transform:uppercase}
header button:hover{border-color:var(--brand);color:var(--brand)}
/* ---------- Каркас ---------- */
main{max-width:1180px;margin:24px auto;padding:0 22px}
main>h1{font-size:17px;font-weight:700;margin:0 0 16px;letter-spacing:.12em;text-transform:uppercase;font-family:var(--mono);color:#fff}
main>h1::before{content:"//";color:var(--brand);margin-right:9px}
h2{font-size:14px;font-weight:600;margin:0 0 12px}
h3{font-size:11.5px;font-weight:700;margin:16px 0 8px;text-transform:uppercase;letter-spacing:.14em;color:var(--ink-soft);font-family:var(--mono)}
section{background:var(--panel);border:1px solid var(--line);padding:18px 20px;margin:14px 0;box-shadow:inset 0 1px 0 rgba(255,255,255,.025)}
.muted{color:var(--ink-faint)}
.hint{font-size:12.5px;color:var(--ink-faint);margin:6px 0}
/* ---------- Уведомления ---------- */
.note{border:1px solid rgba(52,211,153,.35);background:rgba(52,211,153,.07);color:var(--ok);padding:9px 13px;font-size:13px;margin:0 0 14px;font-family:var(--mono)}
.note.error{border-color:rgba(248,113,113,.4);background:rgba(248,113,113,.07);color:var(--bad)}
/* ---------- Формы ---------- */
label{display:block;font-weight:600;font-size:11px;font-family:var(--mono);letter-spacing:.1em;text-transform:uppercase;color:var(--ink-soft);margin:0 0 3px}
input,select,textarea{display:block;width:100%;border:1px solid var(--line);padding:8px 10px;font:inherit;font-size:13.5px;margin:3px 0 12px;background:#0a1220;color:var(--ink);caret-color:var(--brand)}
input:hover,select:hover,textarea:hover{border-color:#2a3f5c}
input:focus,select:focus,textarea:focus{outline:none;border-color:var(--brand);box-shadow:0 0 0 1px rgba(232,178,58,.45),0 0 14px rgba(232,178,58,.12)}
input[type=checkbox]{width:auto;display:inline;margin:0;min-height:0;accent-color:var(--brand)}
input::placeholder{color:var(--ink-faint)}
.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:14px}
.toolbar{display:flex;gap:14px;align-items:end;flex-wrap:wrap}
.toolbar label{flex:1;min-width:150px}
/* ---------- Кнопки ---------- */
button,.button{display:inline-block;background:var(--brand);border:1px solid var(--brand-dark);color:var(--brand-ink);padding:8px 18px;font:inherit;font-size:12px;font-weight:700;font-family:var(--mono);letter-spacing:.08em;text-transform:uppercase;cursor:pointer;text-decoration:none;min-height:36px;line-height:1.3;box-shadow:0 0 14px rgba(232,178,58,.18)}
button:hover,.button:hover{background:#f3c04e;box-shadow:0 0 20px rgba(232,178,58,.35)}
button:active,.button:active{background:var(--brand-dark)}
button:disabled{background:#1a2433;border-color:var(--line);color:var(--ink-faint);cursor:default;box-shadow:none}
button.secondary,.button.secondary{background:transparent;color:var(--ink-soft);border-color:var(--line);box-shadow:none}
button.secondary:hover,.button.secondary:hover{border-color:var(--brand);color:var(--brand);background:rgba(232,178,58,.06)}
button:focus-visible,a:focus-visible{outline:2px solid var(--brand);outline-offset:2px}
.actions{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}
/* ---------- Таблицы ---------- */
table{border-collapse:collapse;width:100%;text-align:left;font-size:13px}
.scroll{overflow:auto}
th{background:var(--panel2);color:var(--ink-faint);font-size:10.5px;font-weight:700;text-transform:uppercase;letter-spacing:.14em;padding:9px 12px;border-bottom:1px solid var(--line);white-space:nowrap;font-family:var(--mono)}
td{padding:9px 12px;border-bottom:1px solid var(--line-soft);vertical-align:top}
tbody tr{transition:background .12s ease}
tbody tr:hover{background:rgba(232,178,58,.05)}
tbody tr:last-child td{border-bottom:0}
/* ---------- Бейджи статусов ---------- */
.badge{display:inline-flex;align-items:center;gap:7px;padding:2px 10px;font-size:11px;font-weight:600;font-family:var(--mono);letter-spacing:.05em;text-transform:uppercase;white-space:nowrap;border:1px solid}
.badge::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor;flex:none}
.b-ok{color:var(--ok);border-color:rgba(52,211,153,.4);background:rgba(52,211,153,.07)}
.b-warn{color:var(--warn);border-color:rgba(251,191,36,.4);background:rgba(251,191,36,.07)}
.b-bad{color:var(--bad);border-color:rgba(248,113,113,.45);background:rgba(248,113,113,.07)}
.b-bad::before{box-shadow:0 0 7px var(--bad);animation:led 1.1s ease-in-out infinite}
.b-off{color:var(--off);border-color:rgba(100,116,139,.4);background:rgba(100,116,139,.08)}
.b-info{color:var(--info);border-color:rgba(34,211,238,.4);background:rgba(34,211,238,.07)}
.b-info::before{box-shadow:0 0 7px var(--info)}
/* ---------- Карточки и вкладки статусов ---------- */
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}
.cards section{margin:0;border-top:2px solid transparent}
.cards section:hover{border-top-color:var(--brand)}
.metric{display:block;font-size:28px;font-weight:700;color:#fff;margin-top:4px;font-family:var(--mono)}
.status-tabs{display:flex;gap:4px;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);padding:6px;margin:0 0 14px}
.status-tabs a{color:var(--ink-soft);text-decoration:none;padding:6px 13px;font-size:11.5px;font-family:var(--mono);letter-spacing:.07em;text-transform:uppercase}
.status-tabs a:hover{color:var(--ink);background:rgba(255,255,255,.04)}
.status-tabs a[aria-current]{background:var(--brand);color:var(--brand-ink);font-weight:700}
.status-tabs span{background:rgba(255,255,255,.09);padding:0 7px;margin-left:6px;font-size:11px}
/* ---------- Рабочая область журнала ---------- */
.workspace-tools{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;background:var(--panel2);border:1px solid var(--line);border-bottom:0;padding:10px 14px}
.workspace-tools .actions,.workspace-tools .toolbar{margin:0}
.workspace-tools .toolbar{display:flex;align-items:center;gap:10px}
.workspace-tools .toolbar label{display:flex;align-items:center;gap:7px;margin:0;font-weight:600;font-size:11px;font-family:var(--mono);letter-spacing:.08em;text-transform:uppercase;color:var(--ink-soft)}
.workspace-tools select{margin:0;width:auto}
.workspace-tools a{font-size:12px}
.workspace-grid{padding:0;margin:0;overflow:hidden}
.workspace-grid th{position:sticky;top:0;z-index:1}
.status-line{display:flex;justify-content:space-between;gap:12px;color:var(--ink-faint);font-size:11.5px;font-family:var(--mono);padding:9px 4px 0}
/* ---------- Панель выбора помещений ---------- */
.room-picker{min-width:170px;position:relative;z-index:3}
.room-picker summary{cursor:pointer;list-style:none;background:#0a1220;border:1px solid var(--line);padding:7px 12px;font-weight:600;font-size:12px;font-family:var(--mono);letter-spacing:.05em;color:var(--ink)}
.room-picker summary:hover{border-color:#2a3f5c}
.room-picker summary span{color:var(--ink-faint);font-weight:400}
.room-picker>div{position:absolute;min-width:260px;background:var(--panel2);border:1px solid var(--line);box-shadow:0 14px 40px rgba(0,0,0,.6);padding:8px 12px;max-height:230px;overflow:auto;margin-top:4px}
.room-picker label{display:flex;align-items:center;gap:8px;font-weight:400;font-size:13px;margin:0;padding:4px 0;color:var(--ink)}
/* ---------- Автоподбор ключей ---------- */
.picker{position:relative}
.picker input{margin-bottom:6px}
.suggestions{display:grid;gap:2px;max-height:230px;overflow:auto}
.suggestions button{text-align:left;background:var(--panel2);color:var(--ink);border:1px solid var(--line-soft);font-weight:400;font-size:13px;padding:7px 11px;text-transform:none;letter-spacing:0;box-shadow:none}
.suggestions button:hover{background:rgba(232,178,58,.08);border-color:rgba(232,178,58,.35);color:#fff}
/* ---------- Выбранные ключи ---------- */
.selection{background:rgba(232,178,58,.05);border:1px solid rgba(232,178,58,.3);padding:12px 14px;margin:10px 0}
.selection strong{font-size:13.5px}
.selection .terms{display:flex;gap:6px;flex-wrap:wrap;margin:6px 0}
.selection .terms button{min-height:30px;padding:3px 12px;font-size:12px;box-shadow:none}
.selection .terms button.active{background:var(--brand-dark);color:var(--brand-ink)}
.selection input[type=datetime-local]{max-width:230px}
.selection>.secondary{margin-top:10px}
/* ---------- Диалоговые окна ---------- */
.window{padding:0;width:min(760px,calc(100% - 24px));max-height:calc(100dvh - 40px);border:1px solid #2a3f5c;background:var(--panel);color:var(--ink);box-shadow:0 0 0 1px rgba(232,178,58,.12),0 24px 80px rgba(0,0,0,.7)}
.window::backdrop{background:rgba(4,8,14,.72);backdrop-filter:blur(3px)}
.window-bar{display:flex;align-items:center;justify-content:space-between;background:var(--panel2);border-bottom:1px solid var(--line);padding:12px 16px;position:sticky;top:0;z-index:1}
.window-bar h2{margin:0;font-size:12.5px;font-weight:700;font-family:var(--mono);letter-spacing:.12em;text-transform:uppercase;color:var(--brand)}
.window-close{background:transparent;border:1px solid transparent;color:var(--ink-faint);min-height:30px;padding:2px 10px;font-size:18px;box-shadow:none}
.window-close:hover{border-color:var(--line);color:var(--ink)}
.window-body{padding:18px 20px 8px}
.window-body p:empty{display:none}
#confirm-operation{width:min(430px,calc(100% - 24px))}
#confirm-operation .question{display:flex;gap:12px;align-items:flex-start;padding:6px 2px 12px}
#confirm-operation .question p{margin:4px 0 0;font-size:14px}
.question-mark{flex:none;width:34px;height:34px;background:rgba(232,178,58,.1);border:1px solid rgba(232,178,58,.4);color:var(--brand);font-size:18px;font-weight:700;display:flex;align-items:center;justify-content:center}
.window .actions,.window-actions{display:flex;justify-content:flex-end;gap:10px;margin:14px 0 12px}
/* ---------- Вход ---------- */
.auth{max-width:400px;margin:9vh auto 0}
.auth h1{font-size:15px}
/* ---------- Прочее ---------- */
.issue-layout{display:grid;grid-template-columns:1fr 1fr;gap:22px}
@media(max-width:720px){
  main{margin:14px auto;padding:0 12px}
  section{padding:14px}
  header{gap:12px;padding:0 14px}
  header>span{margin-left:0}
  nav a{padding:14px 9px}
  .issue-layout{grid-template-columns:1fr}
  .workspace-tools{margin-bottom:10px;border-bottom:1px solid var(--line)}
  .workspace-grid{border:1px solid var(--line)}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
"""

BADGES = {
    "В наличии": ("b-ok",), "На руках": ("b-info",), "Просрочен": ("b-bad",),
    "Недоступен": ("b-off",), "В очереди": ("b-warn",), "Отправлено": ("b-ok",),
}


def window(identifier,title,content):
    return f'<dialog class="window" id="{identifier}" aria-labelledby="{identifier}-title"><div class="window-bar"><h2 id="{identifier}-title">{title}</h2><button type="button" class="window-close" data-close aria-label="Закрыть">×</button></div><div class="window-body">{content}</div></dialog>'

CONFIRM_WINDOW=window('confirm-operation','Подтверждение операции','<div class="question"><span class="question-mark" aria-hidden="true">?</span><p id="confirm-question"></p></div><div class="actions"><button type="button" class="secondary" data-close autofocus>Отмена</button><button type="button" id="confirm-submit">Подтвердить</button></div>')

DOCUMENT_TYPES=('Паспорт РФ','Заграничный паспорт','Паспорт иностранного гражданина','Временное удостоверение личности','Другой документ')

def picker(mode, keys):
    buttons=[]
    for k in keys:
        number=k['number'].removeprefix('К-')+('-А' if k['number'].startswith('К-') else '')
        label=number
        if mode=='receive':label+=f' · {k["holder"]}'
        identifier=k['id'] if mode=='issue' else k['item']
        buttons.append(f'<button type="button" data-id="{identifier}" data-label="{esc(label)}" data-search="{esc(label+chr(32)+k["room"])}" hidden>{esc(label)}</button>')
    empty='Нет подходящих ключей.'
    return f'<div class="picker" data-mode="{mode}"><label>Найти ключ<input type="search" autocomplete="off" placeholder="Номер ключа, кабинет или помещение"></label><div class="suggestions">{"".join(buttons)}</div><p class="hint no-results" hidden>{empty}</p></div>'

HOLDER_SCRIPT=r"""<script>
(function(){
  const nameInput=document.querySelector('#issue-form input[name=name]');
  const idInput=document.querySelector('#issue-form input[name=identifier]');
  const emailInput=document.querySelector('#issue-form input[name=email]');
  if(!nameInput||!idInput||!window.HOLDERS)return;
  function attach(input){
    const box=document.createElement('div');
    box.className='suggestions holder-suggestions';
    input.after(box);
    input.addEventListener('input',()=>{
      const query=input.value.trim().toLowerCase();
      box.innerHTML='';
      if(query.length<2)return;
      const matches=HOLDERS.filter(h=>h.name.toLowerCase().includes(query)||h.identifier.toLowerCase().includes(query)||(h.email||'').toLowerCase().includes(query)).slice(0,8);
      for(const h of matches){
        const button=document.createElement('button');
        button.type='button';
        button.textContent=h.name+' · '+h.identifier;
        button.addEventListener('click',()=>{
          nameInput.value=h.name;
          idInput.value=h.identifier;
          if(emailInput&&!emailInput.value)emailInput.value=h.email||'';
          box.innerHTML='';
        });
        box.appendChild(button);
      }
    });
  }
  attach(nameInput);
  attach(idInput);
  if(emailInput)attach(emailInput);
})();
</script>
"""

PICKER_SCRIPT=r"""<script>
const confirmation=document.querySelector('#confirm-operation');
let pendingForm=null;
document.querySelectorAll('[data-window]').forEach(button=>{
  button.onclick=()=>document.getElementById(button.dataset.window).showModal();
});
document.querySelectorAll('[data-close]').forEach(button=>{
  button.onclick=()=>button.closest('dialog').close();
});
for (const id of ['issue-form','return-form']) {
  const form=document.querySelector('#'+id+' form');
  form.addEventListener('submit',event=>{
    event.preventDefault();
    pendingForm=form;
    const labels=[...form.querySelectorAll('.selection strong')].map(node=>node.textContent);
    document.querySelector('#confirm-question').textContent=id==='issue-form'
      ? 'Подтвердить выдачу ключей '+labels.join(', ')+'?'
      : 'Подтвердить возврат? '+document.querySelector('#receive-selection').textContent;
    confirmation.showModal();
  });
}
document.querySelector('#confirm-submit').onclick=()=>{
  if(pendingForm) HTMLFormElement.prototype.submit.call(pendingForm);
};
const holder = document.querySelector('#holder-kind');
const visitor = document.querySelector('#visitor');
function syncVisitor() {
  visitor.hidden = holder.value !== 'Посетитель';
  visitor.querySelectorAll('input,select').forEach(field => field.required = !visitor.hidden);
}
holder.addEventListener('change',syncVisitor);
syncVisitor();
const selected = document.querySelector('#selected-keys');
const submit = document.querySelector('#issue-button');
const selectedIds = new Set();

function selectForIssue(id,label) {
  if (selectedIds.has(id)) return;
  selectedIds.add(id);
  const row = document.createElement('div');
  row.className='selection';
  row.innerHTML='<strong></strong><input type="hidden" name="key"><p class="hint">На какой срок выдать?</p><div class="terms"></div><label hidden>Дата и время возврата<input type="datetime-local" required></label>';
  row.querySelector('strong').textContent=label;
  row.querySelector('[name=key]').value=id;
  const due=row.querySelector('[type=datetime-local]');
  due.name='due_'+id;
  const terms=row.querySelector('.terms');
  for (const [name,days] of [['1 день',1],['1 неделя',7],['1 месяц',-1],['Свой срок',0]]) {
    const button=document.createElement('button');
    button.type='button';
    button.className='secondary';
    button.textContent=name;
    button.onclick=()=>{
      terms.querySelectorAll('button').forEach(b=>b.classList.toggle('active',b===button));
      due.closest('label').hidden=false;
      if(days){
        const date=new Date();
        if(days===-1){
          const day=date.getDate();
          date.setDate(1);
          date.setMonth(date.getMonth()+1);
          const lastDay=new Date(date.getFullYear(),date.getMonth()+1,0).getDate();
          date.setDate(Math.min(day,lastDay));
        }else date.setDate(date.getDate()+days);
        date.setMinutes(date.getMinutes()-date.getTimezoneOffset());
        due.value=date.toISOString().slice(0,16);
      }else {due.value='';due.focus();}
      due.dispatchEvent(new Event('change'));
    };
    terms.append(button);
  }
  const previousDue=selected.querySelector('input[type=datetime-local]');
  if(previousDue){
    const copy=document.createElement('button');
    copy.type='button';
    copy.className='secondary';
    copy.textContent='Срок предыдущего ключа';
    copy.disabled=!previousDue.value;
    previousDue.addEventListener('input',()=>{copy.disabled=!previousDue.value;});
    previousDue.addEventListener('change',()=>{copy.disabled=!previousDue.value;});
    copy.onclick=()=>{
      due.closest('label').hidden=false;
      due.value=previousDue.value;
      due.dispatchEvent(new Event('change'));
      terms.querySelectorAll('button').forEach(button=>button.classList.remove('active'));
    };
    terms.append(copy);
  }
  selected.prepend(row);
  submit.disabled=false;
}

for (const picker of document.querySelectorAll('.picker')) {
  const query=picker.querySelector('input');
  const choices=[...picker.querySelectorAll('button')];
  function refresh() {
    const value=query.value.toLocaleLowerCase('ru').trim();
    const matches=choices.filter(b=>value.split(/\s+/).every(word=>b.dataset.search.toLocaleLowerCase('ru').includes(word)) &&
      (picker.dataset.mode!=='issue' || !selectedIds.has(b.dataset.id)));
    choices.forEach(b=>b.hidden=!matches.slice(0,8).includes(b));
    picker.querySelector('.no-results').hidden=matches.length>0;
  }
  query.addEventListener('input',()=>{
    if(picker.dataset.mode==='receive'){
      picker.closest('form').elements.item.value='';
      document.querySelector('#receive-button').disabled=true;
      document.querySelector('#receive-selection').textContent='';
    }
    refresh();
  });
  query.addEventListener('focus',refresh);
  query.addEventListener('keydown',event=>{
    if(event.key==='Enter'){
      event.preventDefault();
      const first=choices.find(button=>!button.hidden);
      if(first)first.click();
    }
  });
  for (const button of choices) button.onclick=()=>{
    const {id,label}=button.dataset;
    if(picker.dataset.mode==='issue'){
      selectForIssue(id,label);
      query.value='';
    }else{
      picker.closest('form').elements.item.value=id;
      picker.closest('form').action='/issue-items/'+id+'/return';
      document.querySelector('#receive-button').disabled=false;
      document.querySelector('#receive-selection').textContent='Выбран: '+label;
      query.value=label;
    }
    choices.forEach(b=>b.hidden=true);
    picker.querySelector('.no-results').hidden=true;
  };
}
</script>"""

app=Flask(__name__)
app.config['MAX_CONTENT_LENGTH']=65536

class JournalView:
    def send(self,body,status=200,kind='text/html; charset=utf-8',headers=()):
        response=Response(body,status=status,content_type=kind,headers=headers)
        response.headers['Cache-Control']='no-store'
        return response
    def user(self,c):
        cookie=SimpleCookie(request.headers.get('Cookie',''))
        token=cookie.get('session')
        self.token=token.value if token else ''
        login=SESSIONS.get(self.token)
        return c.execute('SELECT login,name,role FROM users WHERE login=? AND authorized=1',(login,)).fetchone()
    def page(self,title,content,user=None,notice='',bad=False,status=200):
        nav=''
        if user:
            links='<a href="/">Журнал</a>'
            if user['role']==1:links+='<a href="/keys">Ключи</a><a href="/incidents">Инциденты</a><a href="/reports">Отчёты</a><a href="/notices">Уведомления</a>'
            if user['role']==2:links+='<a href="/maintenance">Обслуживание</a>'
            nav=f'<nav>{links}</nav><span>{esc(user["name"])} · {STAFF[user["role"]]}</span>{self.form("/logout","<button>Выйти</button>")}'
        msg=f'<p class="note {"error" if bad else ""}" role="status">{esc(notice)}</p>' if notice else ''
        return self.send(f'<!DOCTYPE html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin><link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&family=JetBrains+Mono:wght@400;600;700&display=swap" rel="stylesheet"><title>{esc(title)} · Учёт ключей</title><style>{CSS}</style><header><div><strong>Учёт ключей</strong><small>ООО «Бизнес-Центр»</small></div>{nav}</header><main><h1>{esc(title)}</h1>{msg}{content}</main></html>',status)
    def form(self,action,content):
        return f'<form method="post" action="{action}"><input type="hidden" name="csrf" value="{esc(getattr(self,"token",""))}">{content}</form>'
    def auth(self,notice=''):
        form=self.form('/login','<label>Логин<input name="login" autocomplete="username" required></label><label>Пароль<input type="password" name="password" autocomplete="current-password" required></label><button>Войти</button>')
        return self.page('Вход','<section class="auth">'+form+'</section>',notice=notice,bad=bool(notice))
    def redirect(self,path='/',cookie=None):
        headers=[('Location',path)]
        if cookie is not None:headers.append(('Set-Cookie',f'session={cookie}; Path=/; HttpOnly; SameSite=Strict'+('' if cookie else '; Max-Age=0')))
        return self.send(b'',303,headers=headers)
    def get(self):
        q=request.args.to_dict(flat=False)
        v=lambda k:q.get(k,[''])[0]
        with closing(db()) as c:
            user=self.user(c)
            if not user or request.path=='/login':
                return self.auth()
            with c: tick(c)
            path=request.path
            if path=='/':
                keys=c.execute("""SELECT k.id,k.number,r.name room,h.name holder,i.due,i.id item,
                CASE WHEN k.blocked THEN 'Недоступен' WHEN i.id IS NULL THEN 'В наличии' WHEN i.due <= ? THEN 'Просрочен' ELSE 'На руках' END status
                FROM keys k JOIN rooms r ON r.id=k.room_id LEFT JOIN items i ON i.key_id=k.id AND i.returned IS NULL
                LEFT JOIN issues o ON o.id=i.issue_id LEFT JOIN holders h ON h.id=o.holder_id ORDER BY CAST(r.name AS INTEGER),k.number""",(now(),)).fetchall()
                all_keys=keys
                room_filter=q.get('room',[])
                if room_filter:keys=[k for k in keys if k['room'] in room_filter]
                if v('sort')=='status':
                    order={'В наличии':0,'На руках':1,'Просрочен':2,'Недоступен':3}
                    keys=sorted(keys,key=lambda k:(order.get(k['status'],4),k['room'],k['number']))
                rooms=sorted({k['room'] for k in all_keys},key=lambda room:int(room.split()[0]))
                options=''.join(
                    f'<label><input type="checkbox" name="room" value="{esc(room)}" {"checked" if room in room_filter else ""}>{esc(room)}</label>'
                    for room in rooms)
                sort_options='<option value="room">По помещению</option><option value="status"'+(' selected' if v('sort')=='status' else '')+'>По статусу</option>'
                filters=f'<form class="toolbar" id="key-filters"><input type="hidden" name="status" value="{esc(v("status"))}"><details class="room-picker"><summary>Помещения <span>{len(room_filter) or "Все"}</span></summary><div>{options}</div></details><label>Сортировка<select name="sort">{sort_options}</select></label><a href="/">Сбросить</a></form><script>document.querySelector("#key-filters").addEventListener("change",event=>{{event.currentTarget.requestSubmit();}});if(new URLSearchParams(location.search).has("room"))document.querySelector(".room-picker").open=true;</script>'
                if v('status'):keys=[k for k in keys if k['status']==v('status')]
                statuses=('В наличии','На руках','Просрочен','Недоступен')
                tabs=[('','Все',len(all_keys))]+[(status,status,sum(k['status']==status for k in all_keys)) for status in statuses]
                cards='<nav class="status-tabs" aria-label="Статус ключей">'+''.join(
                    f'<a {"aria-current=page" if value==v("status") else ""} href="/?{esc(urlencode(dict(status=value,room=room_filter,sort=v("sort")),doseq=True))}">{label} <span>{count}</span></a>'
                    for value,label,count in tabs)+'</nav>'
                commands=''
                if user['role']==0:
                    commands='<div class="actions"><button type="button" data-window="issue-form">＋ Выдать ключ</button><button type="button" class="secondary" data-window="return-form">↩ Принять ключ</button></div>'
                rows=[(k['number'],k['room'],k['holder'],k['due'],k['status']) for k in keys]
                content='<div class="workspace-tools">'+commands+filters+'</div>'+cards
                content+='<div class="workspace-grid">'+table(('Ключ','Помещение','Держатель','Срок','Статус'),rows)+'</div>'
                content+=f'<footer class="status-line"><span>Показано {len(keys)} из {len(all_keys)}</span><span>Помещений в справочнике: {len(rooms)}</span></footer>'
                if user['role']==0:
                    available=[k for k in all_keys if k['status']=='В наличии']
                    issued=[k for k in all_keys if k['item']]
                    issue_options=picker('issue',available)
                    return_options=picker('receive',issued)
                    form='<div class="issue-layout"><div><h3>Получатель</h3><div class="fields"><label>ФИО держателя<input name="name" required></label><label>Категория<select name="kind" id="holder-kind"><option>Сотрудник</option><option>Посетитель</option></select></label><label>Табельный номер или пропуск<input name="identifier" required></label><label>Почта держателя<input name="email" type="email"></label></div><div id="visitor" class="fields" hidden><label>Вид документа<select name="document_type"><option value="">Выберите документ</option><option>Паспорт РФ</option><option>Заграничный паспорт</option><option>Паспорт иностранного гражданина</option><option>Временное удостоверение личности</option><option>Другой документ</option></select></label><label>Реквизиты документа<input name="document" maxlength="65"></label></div></div><div><h3>Запись ключа</h3>'+issue_options+'<div id="selected-keys"></div></div></div><footer class="window-actions"><button class="secondary" type="button" data-close>Отмена</button><button id="issue-button" disabled>Выдать</button></footer>'
                    content+=window("issue-form","Выдача ключей",self.form("/issues",form))
                    content+=window("return-form","Приём ключа",self.form('/return',return_options+'<p id="receive-selection" class="hint"></p><input type="hidden" name="item"><footer class="window-actions"><button class="secondary" type="button" data-close>Отмена</button><button id="receive-button" disabled>Принять</button></footer>')) + CONFIRM_WINDOW
                    staff=c.execute("SELECT name,identifier,email FROM holders WHERE kind IN ('Сотрудник','Посетитель') ORDER BY name").fetchall()
                    content+='<script>var HOLDERS='+json.dumps([dict(s) for s in staff],ensure_ascii=False)+';</script>'+PICKER_SCRIPT+HOLDER_SCRIPT
                return self.page('Список всех ключей',content,user,v('ok'))
            if path in ('/keys','/reports','/reports/export','/incidents','/notices') and user['role']!=1 or path=='/maintenance' and user['role']!=2:
                return self.page('Доступ ограничен','',user,status=403)
            if path=='/keys':
                rows=c.execute("""SELECT k.number,r.name,
                CASE WHEN k.blocked THEN 'Недоступен' WHEN i.id IS NULL THEN 'В наличии' WHEN i.due<=? THEN 'Просрочен' ELSE 'На руках' END status
                FROM keys k JOIN rooms r ON r.id=k.room_id
                LEFT JOIN items i ON i.key_id=k.id AND i.returned IS NULL
                ORDER BY CAST(r.name AS INTEGER),k.number""",(now(),)).fetchall()
                rooms=c.execute('SELECT id,name FROM rooms ORDER BY CAST(name AS INTEGER)').fetchall()
                options=''.join(f'<option value="{r["id"]}">{esc(r["name"])}</option>' for r in rooms)
                form=self.form('/keys',f'<div class="fields"><label>Номер ключа<input name="number" required maxlength="20" placeholder="например, 305-Д"></label><label>Помещение<select name="room_id">{options}</select></label></div><button>Добавить ключ</button>')
                return self.page('Ключи','<section>'+form+'</section><section>'+table(('Ключ','Помещение','Статус'),rows)+'</section>',user,v('ok'))
            if path=='/incidents':
                items=c.execute('SELECT i.id,k.number,h.name FROM items i JOIN keys k ON k.id=i.key_id JOIN issues o ON o.id=i.issue_id JOIN holders h ON h.id=o.holder_id ORDER BY i.id DESC')
                form=self.form('/incidents','<label>Строка выдачи<select name="item" required><option value="">Выберите выдачу</option>'+''.join(f'<option value="{r[0]}">№ {r[0]} · {esc(r[1])} · {esc(r[2])}</option>' for r in items)+'</select></label><label>Тип<select name="kind"><option>Утрата</option><option>Повреждение</option><option>Невозврат</option></select></label><label>Описание<textarea name="description" required></textarea></label><label>Принятые меры<input name="action" required></label><button>Записать инцидент</button>')
                rows=c.execute('SELECT n.created,k.number,r.name,h.name,n.kind,n.description,n.action,n.author FROM incidents n JOIN items i ON i.id=n.item_id JOIN keys k ON k.id=i.key_id JOIN rooms r ON r.id=k.room_id JOIN issues o ON o.id=i.issue_id JOIN holders h ON h.id=o.holder_id ORDER BY n.id DESC')
                return self.page('Инциденты','<section>'+form+'</section><section>'+table(('Дата','Ключ','Помещение','Держатель','Тип','Описание','Меры','Автор'),rows)+'</section>',user,v('ok'))
            if path=='/notices':
                rows=c.execute("SELECT n.created,k.number,h.name,n.recipient,CASE WHEN n.sent IS NULL THEN 'В очереди' ELSE 'Отправлено' END FROM notices n JOIN items i ON i.id=n.item_id JOIN keys k ON k.id=i.key_id JOIN issues o ON o.id=i.issue_id JOIN holders h ON h.id=o.holder_id ORDER BY n.id DESC")
                return self.page('Уведомления','<section><p class="muted">Письма остаются в очереди, пока не настроена отправка через SMTP.</p>'+table(('Дата','Ключ','Держатель','Получатель','Состояние'),rows)+'</section>',user)
            if path=='/maintenance':
                return self.page('Обслуживание','<section><h2>Резервные копии</h2>'+table(('Файл',),[(p.name,) for p in sorted(DATA.glob('backup-*.db'))])+'</section>',user)
            if path in ('/reports','/reports/export'):
                sql="""SELECT o.id,k.number,r.name,h.name,o.issued_at,i.due,i.returned,i.received_by FROM items i
                JOIN keys k ON k.id=i.key_id JOIN rooms r ON r.id=k.room_id JOIN issues o ON o.id=i.issue_id JOIN holders h ON h.id=o.holder_id
                WHERE (?='' OR date(o.issued_at)>=?) AND (?='' OR date(o.issued_at)<=?)
                AND (?='' OR instr(lower(k.number || ' ' || r.name || ' ' || h.name),lower(?))>0) ORDER BY o.id DESC,i.id"""
                a,b,s=v('from'),v('to'),v('q')
                rows=list(c.execute(sql,(a,a,b,b,s,s)))
                head=('Выдача','Ключ','Помещение','Держатель','Выдан','Срок','Возвращён','Принял')
                if v('export')=='xlsx':
                    from openpyxl import Workbook
                    book=Workbook()
                    ws=book.active
                    ws.title='Операции'
                    for row in [head,*rows]:
                        ws.append(list(row))
                        for cell in ws[ws.max_row]:
                            if isinstance(cell.value,str):cell.data_type='s'
                    ws.freeze_panes='A2'
                    ws.auto_filter.ref=ws.dimensions
                    for col,width in zip('ABCDEFGH',[10,13,24,28,20,20,20,20]): ws.column_dimensions[col].width=width
                    out=io.BytesIO()
                    book.save(out)
                    return self.send(out.getvalue(),kind='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',headers=[('Content-Disposition','attachment; filename=key-report.xlsx')])
                if v('export')=='pdf':
                    from reportlab.lib.pagesizes import A4,landscape
                    from reportlab.pdfbase import pdfmetrics
                    from reportlab.pdfbase.ttfonts import TTFont
                    from reportlab.platypus import SimpleDocTemplate,Table,TableStyle,Paragraph
                    from reportlab.lib.styles import ParagraphStyle
                    font_candidates=[Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'/'arial.ttf',Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),Path('/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf')]
                    font_path=next((p for p in font_candidates if p.exists()),None)
                    if font_path is None:raise ValueError('Не найден TTF-шрифт для PDF-отчёта.')
                    pdfmetrics.registerFont(TTFont('Report',str(font_path)))
                    out=io.BytesIO()
                    style=ParagraphStyle('cell',fontName='Report',fontSize=8,leading=10)
                    values=[[Paragraph(esc(x),style) for x in row] for row in [head,*rows]]
                    grid=Table(values,colWidths=[44,66,100,125,92,92,92,80],repeatRows=1)
                    grid.setStyle(TableStyle([('GRID',(0,0),(-1,-1),.4,'#78918e'),('BACKGROUND',(0,0),(-1,0),'#dceee9')]))
                    SimpleDocTemplate(out,pagesize=landscape(A4),leftMargin=22,rightMargin=22).build([Paragraph('Отчёт об операциях с ключами',ParagraphStyle('title',fontName='Report',fontSize=16,spaceAfter=15)),grid])
                    return self.send(out.getvalue(),kind='application/pdf',headers=[('Content-Disposition','attachment; filename=key-report.pdf')])
                base={'from':a,'to':b,'q':s}
                form=f'<form class="fields"><label>С<input type="date" name="from" value="{esc(a)}"></label><label>По<input type="date" name="to" value="{esc(b)}"></label><label>Ключ, помещение или держатель<input name="q" value="{esc(s)}"></label><div><button>Найти</button></div></form>'
                return self.page('Отчёты',f'<section>{form}<p><a class="button" href="/reports/export?{esc(urlencode(dict(base,export="xlsx")))}">Скачать Excel</a> <a class="button" href="/reports/export?{esc(urlencode(dict(base,export="pdf")))}">Скачать PDF</a></p>{table(head,rows)}</section>',user)
            return self.page('Страница не найдена','',user,status=404)
    def post(self,item_id=None):
        values=request.form.to_dict(flat=False)
        def v(key):
            if key=='item' and item_id is not None:
                return str(item_id)
            return values.get(key,[''])[0].strip()
        path='/return' if item_id is not None else request.path
        with closing(db()) as c:
            user=self.user(c)
            try:
                with c:
                    if path=='/login':
                        login,secret=v('login').lower(),v('password')
                        row=c.execute('SELECT salt,hash FROM users WHERE login=? AND authorized=1',(login,)).fetchone()
                        if not row or not secrets.compare_digest(password(secret,row[0]),row[1]):
                            raise ValueError('Неверный логин или пароль.')
                        token=secrets.token_urlsafe(32)
                        SESSIONS[token]=login
                    else:
                        if not user or not secrets.compare_digest(v('csrf'),self.token):return self.page('Доступ ограничен','',user,status=403)
                        if path=='/logout':
                            SESSIONS.pop(self.token,None)
                            return self.redirect('/login','')
                        if (path in ('/issues','/return') and user['role']!=0) or (path in ('/incidents','/keys') and user['role']!=1):
                            return self.page('Доступ ограничен','',user,status=403)
                        if path=='/issues':
                            ids=list(dict.fromkeys(int(x) for x in values.get('key',[])))
                            if not ids or not v('name') or not v('identifier') or v('kind') not in ('Сотрудник','Посетитель') or (v('kind')=='Посетитель' and (not v('document') or v('document_type') not in DOCUMENT_TYPES or len(v('document'))>65)):
                                raise ValueError('Заполните сведения о держателе и выберите ключи.')
                            for key in ids:
                                date_value=v(f'due_{key}')
                                due=datetime.fromisoformat(date_value)
                                if due.tzinfo is not None:raise ValueError('Укажите срок в местном времени.')
                                if due<=datetime.now():raise ValueError('Укажите будущий срок возврата для каждого ключа.')
                            c.execute('BEGIN IMMEDIATE')
                            for key in ids:
                                available=c.execute('SELECT 1 FROM keys WHERE id=? AND blocked=0 AND NOT EXISTS(SELECT 1 FROM items WHERE key_id=? AND returned IS NULL)',(key,key)).fetchone()
                                if not available:raise ValueError('Один из ключей уже недоступен.')
                            c.execute('INSERT OR IGNORE INTO holders(name,kind,identifier,document,email) VALUES(?,?,?,?,?)',(v('name'),v('kind'),v('identifier'),f'{v("document_type")} · {v("document")}' if v('kind')=='Посетитель' else '',v('email')))
                            holder=c.execute('SELECT id,name FROM holders WHERE kind=? AND identifier=?',(v('kind'),v('identifier'))).fetchone()
                            if holder['name'].casefold()!=v('name').casefold():raise ValueError('Идентификатор уже связан с другим ФИО.')
                            c.execute("UPDATE holders SET email=COALESCE(NULLIF(?,''),email) WHERE id=?",(v('email'),holder['id']))
                            issue=c.execute('INSERT INTO issues(holder_id,issued_at,issued_by) VALUES(?,?,?)',(holder['id'],now(),user['login'])).lastrowid
                            c.executemany('INSERT INTO items(issue_id,key_id,due) VALUES(?,?,?)',[(issue,k,datetime.fromisoformat(v(f'due_{k}')).isoformat(timespec='minutes')) for k in ids])
                            result=f'Выдача № {issue} сохранена.'
                        elif path=='/return':
                            cur=c.execute('UPDATE items SET returned=?,received_by=? WHERE id=? AND returned IS NULL',(now(),user['login'],v('item')))
                            if cur.rowcount!=1:raise ValueError('Выберите ключ, который ещё не возвращён.')
                            result='Возврат сохранён.'
                        elif path=='/keys':
                            number=v('number').upper().strip()
                            if not number or not v('room_id').isdigit():
                                raise ValueError('Укажите номер ключа и помещение.')
                            room=c.execute('SELECT 1 FROM rooms WHERE id=?',(int(v('room_id')),)).fetchone()
                            if not room:raise ValueError('Помещение не найдено в справочнике.')
                            c.execute('INSERT INTO keys(number,room_id) VALUES(?,?)',(number,int(v('room_id'))))
                            result=f'Ключ {number} добавлен.'
                        elif path=='/incidents':
                            if v('kind') not in ('Утрата','Повреждение','Невозврат') or not v('description') or not v('action'):raise ValueError('Заполните описание и принятые меры.')
                            c.execute('INSERT INTO incidents(item_id,kind,description,action,created,author) VALUES(?,?,?,?,?,?)',(int(v('item')),v('kind'),v('description'),v('action'),now(),user['login']))
                            if v('kind') in ('Утрата','Повреждение'):
                                c.execute('UPDATE keys SET blocked=1 WHERE id=(SELECT key_id FROM items WHERE id=?)',(v('item'),))
                            result='Инцидент сохранён.'
                        else:return self.send('Не найдено',404)
                if path=='/login':return self.redirect('/',token)
                return self.redirect(('/incidents' if path=='/incidents' else '/keys' if path=='/keys' else '/')+'?'+urlencode({'ok':result}))
            except (ValueError,sqlite3.IntegrityError) as error:
                message=str(error) if isinstance(error,ValueError) else 'Запись конфликтует с данными журнала.'
                if path=='/login':return self.auth(message)
                return self.page('Проверьте данные','<p><a href="/">Вернуться в журнал</a></p>',user,message,True,400)

def deliver(c):
    host=os.environ.get('KEY_JOURNAL_SMTP_HOST')
    sender=os.environ.get('KEY_JOURNAL_SMTP_FROM')
    if not host or not sender:
        return
    pending=c.execute('''SELECT n.id,n.recipient,h.email,k.number,i.due FROM notices n
        JOIN items i ON i.id=n.item_id JOIN keys k ON k.id=i.key_id
        JOIN issues o ON o.id=i.issue_id JOIN holders h ON h.id=o.holder_id
        WHERE n.sent IS NULL AND i.returned IS NULL''').fetchall()
    for notice in pending:
        address=notice['email'] if notice['recipient']=='Держатель' else os.environ.get('KEY_JOURNAL_SECURITY_EMAIL')
        if not address:
            continue
        try:
            msg=EmailMessage()
            msg['From'],msg['To'],msg['Subject']=sender,address,'Просрочен возврат ключа'
            msg.set_content(f"Ключ {notice['number']}. Плановый срок возврата {notice['due']}.")
            with smtplib.SMTP(host,int(os.environ.get('KEY_JOURNAL_SMTP_PORT','587')),timeout=10) as client:
                client.starttls()
                login=os.environ.get('KEY_JOURNAL_SMTP_LOGIN')
                if login:
                    client.login(login,os.environ.get('KEY_JOURNAL_SMTP_PASSWORD',''))
                client.send_message(msg)
            with c:
                c.execute('UPDATE notices SET sent=? WHERE id=?',(now(),notice['id']))
        except (OSError,ValueError,smtplib.SMTPException) as error:
            print(f"Отправка уведомления {notice['id']}: {type(error).__name__}",flush=True)

def periodic():
    while True:
        with closing(db()) as c,c:
            tick(c)
            deliver(c)
        threading.Event().wait(60)
# Exact routes are registered with Flask. Each request gets its own view instance.
for route in ('/','/login','/keys','/reports','/reports/export','/incidents','/notices','/maintenance'):
    app.add_url_rule(route,'get:'+route,lambda: JournalView().get(),methods=['GET'])
for route in ('/login','/issues','/keys','/incidents','/logout','/issue-items/<int:item_id>/return'):
    app.add_url_rule(route,'post:'+route,lambda **params: JournalView().post(**params),methods=['POST'])

def provision(login,name,role,secret):
    if not login.strip() or not name.strip() or len(secret)<8:
        raise ValueError('Нужны логин, имя и пароль от восьми символов.')
    salt=secrets.token_bytes(16)
    with closing(db()) as c,c:
        c.execute("""INSERT INTO users(login,name,role,salt,hash,authorized) VALUES(?,?,?,?,?,1)
            ON CONFLICT(login) DO UPDATE SET name=excluded.name,role=excluded.role,salt=excluded.salt,
            hash=excluded.hash,authorized=1""",(login.strip().lower(),name.strip(),role,salt,password(secret,salt)))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--provision',action='store_true')
    args=parser.parse_args()
    init()
    if args.provision:
        login=input('Логин сотрудника: ')
        name=input('Имя сотрудника: ')
        print('0 — охранник поста, 1 — начальник охраны, 2 — начальник ИТ-отдела')
        role=input('Должность: ').strip()
        if role not in ('0','1','2'):
            parser.error('ROLE must be 0, 1 or 2')
        provision(login,name,int(role),getpass.getpass('Password: '))
    else:
        server=make_server('127.0.0.1',int(os.environ.get('KEY_JOURNAL_PORT','0')),app,threaded=True)
        threading.Thread(target=periodic,daemon=True).start()
        url=f'http://127.0.0.1:{server.server_port}'
        print(url,flush=True)
        if not os.environ.get('KEY_JOURNAL_NO_BROWSER'):
            threading.Timer(.4,lambda:webbrowser.open(url)).start()
        server.serve_forever()
