import os, html, sqlite3, hashlib, secrets, base64, io, random, math, time, shutil, tempfile
from operator import mul
from datetime import datetime, timedelta
import streamlit as st
import streamlit.components.v1 as components
import extra_streamlit_components as stx
from PIL import Image

# ======================= تنظیمات =======================
st.set_page_config(page_title="دوتاس | تخته نرد آنلاین", page_icon="🎲", layout="wide")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# دیتابیس و فایل تخته در پوشه‌ی محلی ذخیره می‌شوند، نه داخل OneDrive؛
# همگام‌سازی OneDrive فایل را قفل می‌کرد و همین تخته را کند یا باز نشدنی می‌کرد.
DATA_DIR = os.environ.get("TWOTAS_DATA") or os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "twotas")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
    open(os.path.join(DATA_DIR, ".w"), "w").close()
except OSError:   # روی بعضی سرورها پوشه‌ی کاربر قابل نوشتن نیست
    DATA_DIR = os.path.join(tempfile.gettempdir(), "twotas")
    os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "twotas.db")
OLD_DB = os.path.join(APP_DIR, "twotas.db")
if os.path.exists(OLD_DB) and not os.path.exists(DB_PATH):
    shutil.copy2(OLD_DB, DB_PATH)   # کاربران و سکه‌های قبلی حفظ می‌شوند

FEES = {1: 150, 3: 420, 5: 1080}   # ورودی بازی آنلاین بر اساس تعداد دست
START_COINS = 500                  # سکه‌ی هدیه‌ی ثبت‌نام
WHEEL_HOURS = 2
WHEEL = [0, 20, 50, 0, 100, 10, 500, 0]
WHEEL_W = [3, 3, 2, 3, 1, 3, 0.3, 3]
RAKE = 0.05
SESSION_MIN = 30
COOKIE = "dtas"


def fa(n):
    return f"{int(n):,}".translate(str.maketrans("0123456789,", "۰۱۲۳۴۵۶۷۸۹،"))


def esc(s):
    return html.escape(str(s))


# ======================= دیتابیس =======================
class Conn(sqlite3.Connection):
    def __exit__(self, t, v, tb):
        r = super().__exit__(t, v, tb)
        self.close()
        return r


def conn():
    c = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None, factory=Conn)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def init():
    with conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL, salt TEXT NOT NULL, pw TEXT NOT NULL,
            name TEXT NOT NULL, avatar TEXT DEFAULT '',
            coins INTEGER NOT NULL DEFAULT 0, games INTEGER NOT NULL DEFAULT 0,
            wins INTEGER NOT NULL DEFAULT 0, last_wheel TEXT DEFAULT '',
            created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS prizes(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            title TEXT NOT NULL, icon TEXT DEFAULT '🏅',
            amount INTEGER DEFAULT 0, created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS queue(
            user_id INTEGER PRIMARY KEY REFERENCES users(id),
            hands INTEGER NOT NULL, joined TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS matches(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            p1 INTEGER NOT NULL REFERENCES users(id), p2 INTEGER NOT NULL REFERENCES users(id),
            hands INTEGER NOT NULL, fee INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'active', winner INTEGER,
            theme TEXT NOT NULL DEFAULT 'modern', created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS chat(
            id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL,
            uid INTEGER, name TEXT, text TEXT, created TEXT);
        CREATE INDEX IF NOT EXISTS ix_chat_room ON chat(room, id);
        CREATE TABLE IF NOT EXISTS groups_(
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
            owner INTEGER NOT NULL REFERENCES users(id), created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS group_members(
            group_id INTEGER REFERENCES groups_(id), user_id INTEGER REFERENCES users(id),
            PRIMARY KEY(group_id, user_id));
        CREATE TABLE IF NOT EXISTS sessions(
            token TEXT PRIMARY KEY, uid INTEGER NOT NULL REFERENCES users(id), expires TEXT NOT NULL);
        """)
        cols = [r[1] for r in c.execute("PRAGMA table_info(matches)")]
        if "theme" not in cols:
            c.execute("ALTER TABLE matches ADD COLUMN theme TEXT NOT NULL DEFAULT 'modern'")


def now_utc():
    return datetime.utcnow().isoformat(timespec="seconds")


def hash_pw(pw, salt):
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt.encode(), 200000).hex()


# ---------- کاربران ----------
def register(username, password, name):
    username = username.strip().lower()
    if len(username) < 3 or not username.replace("_", "").isalnum():
        return None, "نام کاربری باید حداقل ۳ حرف انگلیسی/عدد باشد."
    if len(password) < 6:
        return None, "رمز عبور حداقل ۶ کاراکتر باشد."
    salt = secrets.token_hex(8)
    c = conn()
    try:
        # ساخت حساب و هدیه‌ی ۵۰۰ سکه‌ای در یک تراکنش: یا هر دو انجام می‌شوند یا هیچ‌کدام.
        # این هدیه فقط همین یک بار و فقط موقع ساخت حساب داده می‌شود؛ ورود دوباره سکه را عوض نمی‌کند.
        c.execute("BEGIN IMMEDIATE")
        cur = c.execute(
            "INSERT INTO users(username,salt,pw,name,coins,created) VALUES(?,?,?,?,?,?)",
            (username, salt, hash_pw(password, salt), (name.strip() or username)[:20], START_COINS, now_utc()))
        uid = cur.lastrowid
        c.execute("INSERT INTO prizes(user_id,title,icon,amount,created) VALUES(?,?,?,?,?)",
                  (uid, "هدیه‌ی ثبت‌نام", "🎁", START_COINS, now_utc()))
        c.execute("COMMIT")
        return uid, ""
    except sqlite3.IntegrityError:
        c.execute("ROLLBACK")
        return None, "این نام کاربری قبلاً گرفته شده."
    finally:
        c.close()


def login(username, password):
    with conn() as c:
        u = c.execute("SELECT id, salt, pw FROM users WHERE username=?", (username.strip().lower(),)).fetchone()
    if u and secrets.compare_digest(u["pw"], hash_pw(password, u["salt"])):
        return u["id"]
    return None


def get_user(uid):
    if uid is None:
        return None
    with conn() as c:
        return c.execute("SELECT id, username, name, avatar, coins, games, wins, last_wheel, created FROM users WHERE id=?",
                         (uid,)).fetchone()


def set_name(uid, name):
    with conn() as c:
        c.execute("UPDATE users SET name=? WHERE id=?", (name.strip()[:20], uid))


def set_avatar(uid, file_bytes):
    img = Image.open(io.BytesIO(file_bytes)).convert("RGB")
    m = min(img.size)
    l, t = (img.width - m) // 2, (img.height - m) // 2
    img = img.crop((l, t, l + m, t + m)).resize((256, 256))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    with conn() as c:
        c.execute("UPDATE users SET avatar=? WHERE id=?", (data, uid))


# ---------- نشست ----------
def exp_time():
    return (datetime.utcnow() + timedelta(minutes=SESSION_MIN)).isoformat(timespec="seconds")


def sess_new(uid):
    tok = secrets.token_urlsafe(32)
    with conn() as c:
        c.execute("INSERT INTO sessions VALUES(?,?,?)", (tok, uid, exp_time()))
    return tok


def sess_check(tok):
    if not tok:
        return None
    with conn() as c:
        r = c.execute("SELECT uid, expires FROM sessions WHERE token=?", (tok,)).fetchone()
        if not r or datetime.fromisoformat(r["expires"]) < datetime.utcnow():
            c.execute("DELETE FROM sessions WHERE token=?", (tok,))
            return None
        # تمدید نشست فقط وقتی لازم است، نه هر چند ثانیه
        if datetime.fromisoformat(r["expires"]) - datetime.utcnow() < timedelta(minutes=SESSION_MIN - 5):
            c.execute("UPDATE sessions SET expires=? WHERE token=?", (exp_time(), tok))
        return r["uid"]


def sess_drop(tok):
    if tok:
        with conn() as c:
            c.execute("DELETE FROM sessions WHERE token=?", (tok,))


# ---------- جوایز و سکه ----------
def add_prize(uid, title, icon="🏅", amount=0):
    with conn() as c:
        c.execute("INSERT INTO prizes(user_id,title,icon,amount,created) VALUES(?,?,?,?,?)",
                  (uid, title, icon, amount, now_utc()))
        if amount:
            c.execute("UPDATE users SET coins=coins+? WHERE id=?", (amount, uid))


def charge(uid, fee):
    """کم کردن ورودی از سکه‌ی کاربر؛ اگر سکه کافی نباشد False برمی‌گرداند."""
    with conn() as c:
        cur = c.execute("UPDATE users SET coins=coins-? WHERE id=? AND coins>=?", (fee, uid, fee))
        return cur.rowcount == 1


def prizes(uid):
    with conn() as c:
        return c.execute("SELECT id, title, icon, amount, created FROM prizes WHERE user_id=? ORDER BY id DESC",
                         (uid,)).fetchall()


def wheel_wait(uid):
    last = get_user(uid)["last_wheel"]
    if not last:
        return 0
    left = datetime.fromisoformat(last) + timedelta(hours=WHEEL_HOURS) - datetime.utcnow()
    return max(0, int(left.total_seconds()))


def spin_wheel(uid):
    if wheel_wait(uid) > 0:
        return None
    idx = secrets.SystemRandom().choices(range(len(WHEEL)), weights=WHEEL_W)[0]
    with conn() as c:
        c.execute("UPDATE users SET last_wheel=? WHERE id=?", (now_utc(), uid))
    if WHEEL[idx]:
        add_prize(uid, "گردونه‌ی شانس", "🎡", WHEEL[idx])
    return idx, WHEEL[idx]


# ---------- صف و مسابقه ----------
def my_state(uid):
    with conn() as c:
        m = c.execute("SELECT id, p1, p2, hands, fee, status, winner, theme, created FROM matches "
                      "WHERE status='active' AND (p1=? OR p2=?)", (uid, uid)).fetchone()
        if m:
            return "match", m
        q = c.execute("SELECT user_id, hands, joined FROM queue WHERE user_id=?", (uid,)).fetchone()
        return ("queue", q) if q else (None, None)


def join_queue(uid, hands):
    fee = FEES[hands]
    c = conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        if c.execute("SELECT 1 FROM queue WHERE user_id=?", (uid,)).fetchone() or \
           c.execute("SELECT 1 FROM matches WHERE status='active' AND (p1=? OR p2=?)", (uid, uid)).fetchone():
            c.execute("ROLLBACK")
            return "شما همین الان در صف یا مسابقه هستید."
        if c.execute("SELECT coins FROM users WHERE id=?", (uid,)).fetchone()[0] < fee:
            c.execute("ROLLBACK")
            return f"سکه‌ی کافی نداری. ورودی این میز {fa(fee)} سکه است."
        opp = c.execute("""SELECT q.user_id FROM queue q JOIN users u ON u.id=q.user_id
                           WHERE q.hands=? AND q.user_id!=? AND u.coins>=? ORDER BY q.joined LIMIT 1""",
                        (hands, uid, fee)).fetchone()
        if opp:
            c.execute("DELETE FROM queue WHERE user_id=?", (opp[0],))
            c.execute("UPDATE users SET coins=coins-? WHERE id IN (?,?)", (fee, uid, opp[0]))
            c.execute("INSERT INTO matches(p1,p2,hands,fee,theme,created) VALUES(?,?,?,?,?,?)",
                      (opp[0], uid, hands, fee, random.choice(list(THEMES)), now_utc()))
        else:
            c.execute("INSERT INTO queue(user_id,hands,joined) VALUES(?,?,?)", (uid, hands, now_utc()))
        c.execute("COMMIT")
        return ""
    finally:
        c.close()


def leave_queue(uid):
    with conn() as c:
        c.execute("DELETE FROM queue WHERE user_id=?", (uid,))


def finish_match(match_id, winner_id):
    c = conn()
    try:
        c.execute("BEGIN IMMEDIATE")
        m = c.execute("SELECT id, p1, p2, hands, fee FROM matches WHERE id=? AND status='active'",
                      (match_id,)).fetchone()
        if not m or winner_id not in (m["p1"], m["p2"]):
            c.execute("ROLLBACK")
            return False
        pot = m["fee"] + m["fee"]
        prize = int(pot - mul(pot, RAKE))
        c.execute("UPDATE matches SET status='finished', winner=? WHERE id=?", (winner_id, match_id))
        c.execute("UPDATE users SET games=games+1 WHERE id IN (?,?)", (m["p1"], m["p2"]))
        c.execute("UPDATE users SET wins=wins+1, coins=coins+? WHERE id=?", (prize, winner_id))
        c.execute("INSERT INTO prizes(user_id,title,icon,amount,created) VALUES(?,?,?,?,?)",
                  (winner_id, f"برد مسابقه {m['hands']} دست", "🏆", prize, now_utc()))
        c.execute("COMMIT")
        return True
    finally:
        c.close()


# ---------- چت ----------
def can_access(uid, room):
    if room == "lobby":
        return True
    with conn() as c:
        if room.startswith("m-"):
            return c.execute("SELECT 1 FROM matches WHERE id=? AND status='active' AND (p1=? OR p2=?)",
                             (int(room[2:]), uid, uid)).fetchone() is not None
        if room.startswith("g-"):
            return c.execute("SELECT 1 FROM group_members WHERE group_id=? AND user_id=?",
                             (int(room[2:]), uid)).fetchone() is not None
    return False


def chat_add(room, uid, name, text):
    text = text.strip()[:200]
    if text and can_access(uid, room):
        with conn() as c:
            c.execute("INSERT INTO chat(room,uid,name,text,created) VALUES(?,?,?,?,?)",
                      (room, uid, name, text, now_utc()))


def chat_list(room, uid, limit=40):
    if not can_access(uid, room):
        return []
    with conn() as c:
        return c.execute("SELECT uid,name,text,created FROM chat WHERE room=? ORDER BY id DESC LIMIT ?",
                         (room, limit)).fetchall()


# ---------- گروه‌ها ----------
def create_group(uid, name):
    with conn() as c:
        cur = c.execute("INSERT INTO groups_(name,owner,created) VALUES(?,?,?)",
                        (name.strip()[:30], uid, now_utc()))
        c.execute("INSERT INTO group_members VALUES(?,?)", (cur.lastrowid, uid))
        return cur.lastrowid


def join_group(uid, gid):
    with conn() as c:
        if c.execute("SELECT 1 FROM groups_ WHERE id=?", (gid,)).fetchone():
            c.execute("INSERT OR IGNORE INTO group_members VALUES(?,?)", (gid, uid))
            return True
    return False


def my_groups(uid):
    with conn() as c:
        return c.execute("""SELECT g.id, g.name FROM groups_ g
                            JOIN group_members m ON m.group_id=g.id
                            WHERE m.user_id=? ORDER BY g.id DESC""", (uid,)).fetchall()


# ---------- آمار ----------
def leaderboard(limit=10):
    with conn() as c:
        return c.execute("SELECT id,name,avatar,wins,games,coins FROM users "
                         "ORDER BY wins DESC, coins DESC, id LIMIT ?", (limit,)).fetchall()


def live_matches(limit=8):
    with conn() as c:
        return c.execute("""SELECT m.id,m.hands,m.theme,a.name AS n1,b.name AS n2 FROM matches m
                            JOIN users a ON a.id=m.p1 JOIN users b ON b.id=m.p2
                            WHERE m.status='active' ORDER BY m.id DESC LIMIT ?""", (limit,)).fetchall()


def counts():
    with conn() as c:
        return (c.execute("SELECT COUNT(1) FROM users").fetchone()[0],
                c.execute("SELECT COUNT(1) FROM queue").fetchone()[0],
                c.execute("SELECT COUNT(1) FROM matches WHERE status='active'").fetchone()[0])


# ======================= تم‌های میز (رنگ‌ها طوری انتخاب شده‌اند که مهره‌ها روی همه‌ی خانه‌ها دیده شوند) =======================
THEMES = {
    "chaykhane": {"name": "چایخانه‌ی قدیمی", "frame": "#6b4423", "frame2": "#2e1a0b", "felt": "#150d07",
                  "l": "#e0b47a", "d": "#6a3a1c", "ck1": "#fbf8f1", "ck2": "#241208", "accent": "#f2c06a"},
    "village":   {"name": "حیاط خانه‌ی قدیمی", "frame": "#7a5532", "frame2": "#33210f", "felt": "#1f160e",
                  "l": "#c9966a", "d": "#6b4326", "ck1": "#f6ecd8", "ck2": "#2a1a0f", "accent": "#e8bd62"},
    "modern":    {"name": "مدرن آبی", "frame": "#24384d", "frame2": "#0a121b", "felt": "#0b141d",
                  "l": "#6fa8c9", "d": "#2f5f82", "ck1": "#f0f7fc", "ck2": "#0a141d", "accent": "#7cc4e8"},
    "persian":   {"name": "فیروزه‌ای ایرانی", "frame": "#136a70", "frame2": "#052e30", "felt": "#06191b",
                  "l": "#3fb8a8", "d": "#0f5c60", "ck1": "#fff8e6", "ck2": "#052b2d", "accent": "#f0cd7a"},
    "royal":     {"name": "شاهانه‌ی مشکی و طلا", "frame": "#3a1c60", "frame2": "#0c0516", "felt": "#0a0612",
                  "l": "#9a62c4", "d": "#4a2870", "ck1": "#fff7dc", "ck2": "#140a1e", "accent": "#f5c542"},
}

# ======================= تصاویر و حریف‌ها =======================
# هیچ تصویر یا فونتی از اینترنت (گوگل و ...) خوانده نمی‌شود؛ روی گوشی و شبکه‌های محدود هم همیشه دیده می‌شود.
SCENES = {"hero": ("#1b0f08", "#7a4516", "🎲", 0.2), "tea": ("#2e1708", "#9a5a22", "☕", 0.5),
          "bazaar": ("#2a1420", "#8a4a2a", "🏮", 0.5), "royal": ("#1c0f34", "#7a46a0", "👑", 0.5),
          "cup": ("#0b2f22", "#2f8a55", "🏆", 0.5)}


def scene(kind):
    c1, c2, em, pos = SCENES[kind]
    w, h = 800, 400
    cx = int(mul(w, pos))
    pts = "".join(f'<polygon points="{x},{h} {x + 56},{h} {x + 28},{h - 120}" fill="{c2}" fill-opacity="{0.22 if (x // 56) % 2 else 0.12}"/>'
                  for x in range(0, w, 56))
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}">'
           f'<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="{c1}"/><stop offset="1" stop-color="{c2}"/></linearGradient>'
           f'<radialGradient id="r"><stop offset="0" stop-color="#f59e0b" stop-opacity=".55"/><stop offset="1" stop-color="#f59e0b" stop-opacity="0"/></radialGradient></defs>'
           f'<rect width="{w}" height="{h}" fill="url(#g)"/>{pts}'
           f'<circle cx="{cx}" cy="{h // 2}" r="170" fill="url(#r)"/>'
           f'<text x="{cx}" y="{h // 2 + 55}" font-size="150" text-anchor="middle">{em}</text></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode("utf-8")).decode()


IMG = {k: scene(k) for k in SCENES}

# fee = ورودی (سکه). برد مقابل حریف دارای ورودی = دو برابر ورودی، یعنی سود خالص برابر ورودی.
OPPS = [
    {"name": "مش رجب", "level": 0, "tag": "مبتدی", "fee": 0, "reward": 100, "emoji": "👴", "table": "chaykhane",
     "bio": "یار مبتدی چایخانه؛ بی‌حوصله و کم‌دقت بازی می‌کند."},
    {"name": "ننه خدیجه", "level": 0, "tag": "مبتدی", "fee": 0, "reward": 90, "emoji": "👵", "table": "village",
     "bio": "همیشه دو تا تاس می‌ریزد و بعدش حواسش به گپ‌های محله است."},
    {"name": "نوید تهرانی", "level": 1, "tag": "آسان", "fee": 100, "reward": 200, "emoji": "🧢", "table": "modern",
     "bio": "بازیکن دوستانه؛ فقط جلو رفتن و زدن مهره را بلد است."},
    {"name": "سامان بندری", "level": 1, "tag": "آسان", "fee": 120, "reward": 240, "emoji": "😎", "table": "modern",
     "bio": "اهل شوخی است و معمولاً مهره‌هایش را همان اول رها می‌کند."},
    {"name": "مهتاب شیرازی", "level": 2, "tag": "متوسط", "fee": 250, "reward": 500, "emoji": "👩", "table": "persian",
     "bio": "مهره‌هایش را کنار هم می‌چیند و خانه می‌سازد."},
    {"name": "کیانا اصفهانی", "level": 2, "tag": "متوسط", "fee": 300, "reward": 600, "emoji": "🧕", "table": "persian",
     "bio": "با گرفتن نقطه‌های کلیدی، کم‌کم بازی را به دست می‌گیرد."},
    {"name": "استاد خسرو", "level": 3, "tag": "حرفه‌ای", "fee": 500, "reward": 1000, "emoji": "🧔", "table": "royal",
     "bio": "استاد نردبازی؛ ریسک را می‌سنجد و غافلگیرت می‌کند."},
    {"name": "شاهرخ ماهر", "level": 3, "tag": "حرفه‌ای", "fee": 600, "reward": 1200, "emoji": "🕴️", "table": "royal",
     "bio": "حریفی که تقریباً هیچ اشتباهی نمی‌کند؛ اگر بردی، واقعاً لیاقتش را داشته‌ای."},
]


def money_line(o):
    if not o["fee"]:
        return f"ورودی رایگان · جایزه‌ی هر برد {fa(o['reward'])} سکه"
    return f"ورودی {fa(o['fee'])} سکه · برد: {fa(o['reward'])} سکه (سود خالص {fa(o['fee'])})"


def prize_cell(o, g, sr, won, done):
    if o["fee"] == 0:
        return f"+{fa(g['prize'])}", "سکه‌ی جایزه"
    if not done:
        return "در جریان", f"ورودی {fa(o['fee'])} سکه تا پایان مسابقه"
    if g["prize"]:
        return f"+{fa(g['prize'])}", f"برد؛ سود خالص {fa(o['fee'])} سکه"
    return f"-{fa(o['fee'])}", "ورودی از دست رفت"


LV_BG = ["#15542e", "#1d4b5e", "#6b4a10", "#6b1a1a"]


def opp_av(o, cls="ph"):
    return f'<span class="emo {cls}" style="background:{LV_BG[o["level"]]}">{o["emoji"]}</span>'


# ======================= موتور بازی تخته نرد =======================
def new_game(opp=0, theme=None):
    b = [0 for _ in range(26)]
    for p, n in {24: 2, 13: 5, 8: 3, 6: 5}.items():
        b[p] = n
    for p, n in {1: 2, 12: 5, 17: 3, 19: 5}.items():
        b[p] = -n
    return {"gid": secrets.randbits(30), "seq": 0, "ev": [],
            "b": b, "bar": {1: 0, -1: 0}, "off": {1: 0, -1: 0}, "dice": [], "winner": 0, "mars": False,
            "rec": False, "prize": 0, "opp": opp, "theme": theme or OPPS[opp]["table"], "shown": None,
            "log": ["بازی شروع شد. نوبت توست؛ تاس را بریز."]}


def emit(g, k):
    g["seq"] += 1
    k["n"] = g["seq"]
    g["ev"] = (g["ev"] + [k])[-60:]


def light(g):
    return {"b": g["b"][:], "bar": dict(g["bar"]), "off": dict(g["off"])}


def cnt(g, s, q):
    v = g["b"][q if s == 1 else 25 - q]
    return v if s == 1 else -v


def moves(g, s, d):
    out = []
    if g["bar"][s]:
        if cnt(g, s, 25 - d) >= -1:
            out.append((25, 25 - d))
        return out
    home = all(cnt(g, s, q) <= 0 for q in range(7, 25))
    top = max([q for q in range(1, 25) if cnt(g, s, q) > 0], default=0)
    for q in range(1, 25):
        if cnt(g, s, q) <= 0:
            continue
        t = q - d
        if t >= 1:
            if cnt(g, s, t) >= -1:
                out.append((q, t))
        elif home and (t == 0 or q == top):
            out.append((q, 0))
    return out


def apply_move(g, s, q, t):
    if q == 25:
        g["bar"][s] -= 1
    else:
        g["b"][q if s == 1 else 25 - q] -= s
    if t <= 0:
        g["off"][s] += 1
        return False
    i = t if s == 1 else 25 - t
    hit = g["b"][i] == -s
    if hit:
        g["b"][i] = 0
        g["bar"][-s] += 1
    g["b"][i] += s
    return hit


def pips(g, s):
    return sum(mul(q, cnt(g, s, q)) for q in range(1, 25) if cnt(g, s, q) > 0) + mul(25, g["bar"][s])


def exposed(g, s):
    n = 0
    for q in range(1, 25):
        if cnt(g, s, q) == 1:
            i = q if s == 1 else 25 - q
            r0 = i if s == -1 else 25 - i
            if g["bar"][-s] or any(cnt(g, -s, r) > 0 for r in range(r0 + 1, min(r0 + 7, 25))):
                n += 1
    return n


def evaluate(g, s, level):
    if level == 1:
        return pips(g, -s) - pips(g, s) + mul(6, g["off"][s])
    pts = sum(1 for q in range(1, 25) if cnt(g, s, q) >= 2)
    blots = sum(1 for q in range(1, 25) if cnt(g, s, q) == 1)
    sc = pips(g, -s) - pips(g, s) + mul(3, pts) - mul(2, blots) + mul(8, g["off"][s])
    if level == 3:
        sc += mul(2, sum(1 for q in range(1, 7) if cnt(g, s, q) >= 2)) - mul(5, exposed(g, s))
    return sc


def after(h, o):
    x = light(h)
    apply_move(x, -1, o[0], o[1])
    return x


def bot_plan(g, level, dice):
    h = light(g)
    plan = []
    if level == 3 and len(dice) == 2 and dice[0] != dice[1]:
        best = None
        for order in (dice, dice[::-1]):
            for m1 in (moves(h, -1, order[0]) or [None]):
                h1 = after(h, m1) if m1 else light(h)
                for m2 in (moves(h1, -1, order[1]) or [None]):
                    h2 = after(h1, m2) if m2 else h1
                    sc = evaluate(h2, -1, 3)
                    if best is None or sc > best[0]:
                        best = (sc, [m for m in (m1, m2) if m])
        return best[1] if best else []
    for d in dice:
        opts = moves(h, -1, d)
        if not opts:
            continue
        m = random.choice(opts) if level == 0 else max(opts, key=lambda o: evaluate(after(h, o), -1, level))
        apply_move(h, -1, m[0], m[1])
        plan.append(m)
    return plan


def check_win(g):
    for s in (1, -1):
        if g["off"][s] == 15:
            g["winner"], g["mars"] = s, g["off"][-s] == 0


def roll_dice():
    a, b = random.randint(1, 6), random.randint(1, 6)
    return a, b, ([a, a, a, a] if a == b else [a, b])


def bot_turn(g):
    o = OPPS[g["opp"]]
    a, b, dice = roll_dice()
    g["shown"] = [a, b, -1]
    emit(g, {"k": "roll", "who": -1, "a": a, "b": b})
    g["log"].append(f'{o["name"]} تاس {a} و {b} ریخت.')
    for q, t in bot_plan(g, o["level"], dice):
        hit = apply_move(g, -1, q, t)
        emit(g, {"k": "mv", "s": -1, "q": q, "t": t, "hit": hit})
        if hit:
            g["log"].append("یکی از مهره‌های تو زده شد!")
        if g["off"][-1] == 15:
            break


def player_options(g):
    return [(q, t, d) for d in sorted(set(g["dice"])) for q, t in moves(g, 1, d)]


def end_turn(g):
    g["dice"] = []
    if not g["winner"]:
        bot_turn(g)
        check_win(g)


def roll_player(g):
    a, b, g["dice"] = roll_dice()
    g["shown"] = [a, b, 1]
    emit(g, {"k": "roll", "who": 1, "a": a, "b": b})
    g["log"].append(f"تو تاس {a} و {b} ریختی.")
    if not player_options(g):
        g["log"].append("حرکتی نداری و نوبت رد شد.")
        end_turn(g)


def play_player(g, q, t, d):
    if (q, t, d) not in player_options(g):
        return
    hit = apply_move(g, 1, q, t)
    emit(g, {"k": "mv", "s": 1, "q": q, "t": t, "hit": hit})
    if hit:
        g["log"].append("مهره‌ی حریف را زدی!")
    g["dice"].remove(d)
    check_win(g)
    if g["winner"] or not player_options(g):
        end_turn(g)


def board_state(g):
    opts = [[q, max(t, 0), d] for q, t, d in player_options(g)] if (g["dice"] and not g["winner"]) else []
    return {"gid": g["gid"], "seq": g["seq"], "b": g["b"],
            "bar": {"1": g["bar"][1], "-1": g["bar"][-1]},
            "off": {"1": g["off"][1], "-1": g["off"][-1]},
            "opts": opts, "canRoll": (not g["dice"]) and not g["winner"],
            "shown": g["shown"], "ev": g["ev"], "th": THEMES[g["theme"]]}


def record_bot_game(uid, won, prize, name):
    with conn() as c:
        c.execute("UPDATE users SET games=games+1, wins=wins+? WHERE id=?", (1 if won else 0, uid))
    if won and prize:
        add_prize(uid, f"برد مقابل {name}", "🏆", prize)


# ======================= تخته‌ی بازی (کامپوننت دوطرفه‌ی کنار برنامه) =======================
# در متن جاوااسکریپت علامت × به‌جای ضرب نوشته شده و موقع ساخت فایل به علامت ضرب تبدیل می‌شود.
BOARD_HTML = r'''<!DOCTYPE html><html><head><meta charset="utf-8">
<style>
html,body{margin:0;background:transparent;overflow:hidden;font-family:Tahoma,sans-serif}
#w{position:relative;width:100%}
svg{width:100%;height:auto;display:block;filter:drop-shadow(0 18px 28px rgba(0,0,0,.6))}
#roll{position:absolute;left:44.5%;top:50%;transform:translate(-50%,-50%);padding:14px 30px;font-size:19px;font-weight:800;border:0;border-radius:999px;background:#f59e0b;color:#1a1412;cursor:pointer;box-shadow:0 8px 26px rgba(245,158,11,.55);font-family:inherit}
#bd{position:relative}
svg{touch-action:manipulation}
#hud{display:flex;justify-content:center;align-items:center;gap:12px;padding:8px 0 4px;min-height:56px}
.hl{color:#d8c3ad;font-size:15px;font-weight:700}
.hd{width:46px;height:46px;border-radius:12px;background:#fffdf7;color:#1a1412;font-size:28px;font-weight:800;line-height:46px;text-align:center;border:2px solid #f59e0b;box-shadow:0 4px 10px rgba(0,0,0,.4)}
.hd.bot{background:#3d2314;color:#ffc174}
@media (max-width:600px){#roll{padding:10px 18px;font-size:15px}}
</style></head><body><div id="w"><div id="bd">
<svg id="sv" viewBox="0 0 1100 640" xmlns="http://www.w3.org/2000/svg"></svg>
<button id="roll" style="display:none">🎲 ریختن تاس</button></div>
<div id="hud"></div></div>
<script>
var NS='http://www.w3.org/2000/svg';
var sv=document.getElementById('sv'),rb=document.getElementById('roll'),W=document.getElementById('w');
var S=null,L=null,TH=null,gid=null,lastSeq=0,busy=false,sel=null,nonce=Date.now(),AC=null,DG=null,diceVal=null,diceWho=1;
function send(t,d){window.parent.postMessage(Object.assign({isStreamlitMessage:true,type:t},d||{}),'\u002a');}
function fit(){send('streamlit:setFrameHeight',{height:Math.ceil(W.getBoundingClientRect().height)+4});}
function wait(ms){return new Promise(function(r){setTimeout(r,ms);});}
function el(tag,a,par){var e=document.createElementNS(NS,tag);for(var k in a){e.setAttribute(k,a[k]);}if(par){par.appendChild(e);}return e;}
function tx(x,y,s,a,par){var e=el('text',Object.assign({x:x,y:y,'text-anchor':'middle'},a||{}),par);e.textContent=s;return e;}
function ptX(p){var c=p>=13?p-13:12-p;return 40+c×70+(c>=6?60:0)+35;}
function ckY(p,j){return p>=13?62+j×50:578-j×50;}
function barY(s,j){return s===1?450+j×52:190-j×52;}
function ix(s,q){return s===1?q:25-q;}
function state2L(s){return {b:s.b.slice(),bar:{'1':s.bar['1'],'-1':s.bar['-1']},off:{'1':s.off['1'],'-1':s.off['-1']}};}
function movMap(){var m={};((S&&S.opts)||[]).forEach(function(o){if(!m[o[0]]){m[o[0]]={};}if(m[o[0]][o[1]]===undefined){m[o[0]][o[1]]=o[2];}});return m;}
function chk(cx,cy,w,par){var g=el('g',{},par);
  el('circle',{cx:cx,cy:cy+3,r:26,fill:'#000','fill-opacity':.45},g);
  el('circle',{cx:cx,cy:cy,r:25,fill:w?TH.ck1:TH.ck2,stroke:w?TH.ck2:TH.accent,'stroke-width':3},g);
  el('circle',{cx:cx,cy:cy,r:16,fill:'none',stroke:w?TH.ck2:TH.accent,'stroke-opacity':.45,'stroke-width':2},g);
  el('circle',{cx:cx-7,cy:cy-8,r:7,fill:'#ffffff','fill-opacity':w?.55:.18},g);return g;}
var PIP={1:[[32,32]],2:[[16,16],[48,48]],3:[[16,16],[32,32],[48,48]],4:[[16,16],[48,16],[16,48],[48,48]],5:[[16,16],[48,16],[32,32],[16,48],[48,48]],6:[[16,16],[16,32],[16,48],[48,16],[48,32],[48,48]]};
function dieG(v,x,y,rot,par){var bot=diceWho===-1;var g=el('g',{transform:'translate('+x+','+y+') rotate('+rot+' 42 42) scale(1.3125)'},par);el('rect',{x:3,y:5,width:64,height:64,rx:12,fill:'#000','fill-opacity':.35},g);el('rect',{width:64,height:64,rx:12,fill:bot?'#3d2314':'#fffdf7',stroke:TH.accent,'stroke-width':2},g);PIP[v].forEach(function(p){el('circle',{cx:p[0],cy:p[1],r:6,fill:bot?'#ffc174':'#1a1412'},g);});return g;}
function hudSet(){var h=document.getElementById('hud');if(!h){return;}if(!diceVal){h.innerHTML='';return;}var c=diceWho===-1?' bot':'';h.innerHTML='<span class="hl">'+(diceWho===-1?'تاس حریف':'تاس تو')+'</span><span class="hd'+c+'">'+diceVal[0]+'</span><span class="hd'+c+'">'+diceVal[1]+'</span>';}
function redrawDice(){if(!DG){return;}DG.innerHTML='';hudSet();if(diceVal&&!(S&&S.canRoll&&!busy)){dieG(diceVal[0],397,278,-8,DG);dieG(diceVal[1],499,278,9,DG);}}
function updateRoll(){rb.style.display=(S&&S.canRoll&&!busy)?'block':'none';}
function draw(){
  sv.innerHTML='';
  var M=movMap(),tg=(sel!==null&&M[sel])?M[sel]:{};
  var defs=el('defs',{},sv),lg=el('linearGradient',{id:'wd',x1:0,y1:0,x2:1,y2:1},defs);
  el('stop',{offset:0,'stop-color':TH.frame},lg);el('stop',{offset:1,'stop-color':TH.frame2},lg);
  el('rect',{width:1100,height:640,rx:28,fill:'url(#wd)'},sv);
  el('rect',{x:30,y:30,width:910,height:580,rx:10,fill:TH.felt,stroke:TH.accent,'stroke-width':3},sv);
  el('rect',{x:462,y:30,width:56,height:580,fill:TH.frame2},sv);
  el('rect',{x:958,y:30,width:112,height:580,rx:10,fill:TH.felt,stroke:TH.accent,'stroke-width':3},sv);
  [[16,16],[1084,16],[16,624],[1084,624]].forEach(function(c){el('circle',{cx:c[0],cy:c[1],r:7,fill:TH.accent},sv);});
  for(var p=1;p<=24;p++){
    var x0=ptX(p)-35,top=p>=13;
    var pts=top?(x0+',36 '+(x0+70)+',36 '+(x0+35)+',282'):(x0+',604 '+(x0+70)+',604 '+(x0+35)+',358');
    el('polygon',{points:pts,fill:p%2?TH.l:TH.d,stroke:'#000','stroke-opacity':.25,'stroke-width':1.5},sv);
    if(tg[p]!==undefined){el('polygon',{points:pts,fill:'#96d5a3','fill-opacity':.5,stroke:'#96d5a3','stroke-width':3},sv);}
    tx(ptX(p),top?24:630,String(p),{'font-size':13,fill:'#e8dccb'},sv);
    var n=L.b[p],k=Math.min(Math.abs(n),5);
    for(var j=0;j<k;j++){chk(ptX(p),ckY(p,j),n>0,sv);}
    if(Math.abs(n)>5){tx(ptX(p),ckY(p,4)+6,String(Math.abs(n)),{'font-size':18,'font-weight':700,fill:n>0?'#1a1412':TH.accent},sv);}
    if(n>0&&M[p]!==undefined&&p!==sel){el('circle',{cx:ptX(p),cy:ckY(p,k-1),r:31,fill:'none',stroke:'#96d5a3','stroke-width':5},sv);}
    if(n>0&&p===sel){el('circle',{cx:ptX(p),cy:ckY(p,k-1),r:31,fill:'none',stroke:'#ffffff','stroke-width':4},sv);}
  }
  var pb=L.bar['1'],bb=L.bar['-1'];
  for(var a=0;a<pb;a++){chk(490,barY(1,a),true,sv);}
  for(var c2=0;c2<bb;c2++){chk(490,barY(-1,c2),false,sv);}
  if(M[25]!==undefined&&pb>0){el('circle',{cx:490,cy:barY(1,pb-1),r:31,fill:'none',stroke:'#96d5a3','stroke-width':5},sv);}
  if(tg[0]!==undefined){el('rect',{x:958,y:330,width:112,height:280,rx:10,fill:'#96d5a3','fill-opacity':.4,stroke:'#96d5a3','stroke-width':3},sv);}
  tx(490,250,'میله‌ی حریف: '+bb,{'font-size':15,fill:'#ffc174'},sv);
  tx(490,420,'میله‌ی تو: '+pb,{'font-size':15,fill:'#faf7f2'},sv);
  for(var o1=0;o1<L.off['1'];o1++){el('rect',{x:968,y:588-o1×16,width:92,height:14,rx:4,fill:'#faf7f2',stroke:'#d8c3ad'},sv);}
  for(var o2=0;o2<L.off['-1'];o2++){el('rect',{x:968,y:38+o2×16,width:92,height:14,rx:4,fill:'#24150e',stroke:TH.accent},sv);}
  tx(1014,200,'خارج‌شده حریف: '+L.off['-1'],{'font-size':14,fill:'#ffc174'},sv);
  tx(1014,440,'خارج‌شده تو: '+L.off['1'],{'font-size':14,fill:'#faf7f2'},sv);
  DG=el('g',{},sv);redrawDice();
  for(var hp=1;hp<=24;hp++){
    var hx=ptX(hp)-35,ht=hp>=13;
    var hpts=ht?(hx+',36 '+(hx+70)+',36 '+(hx+35)+',282'):(hx+',604 '+(hx+70)+',604 '+(hx+35)+',358');
    el('polygon',{points:hpts,fill:'transparent',style:'cursor:pointer','data-p':hp},sv);
  }
  el('rect',{x:462,y:30,width:56,height:580,fill:'transparent',style:'cursor:pointer','data-p':25},sv);
  el('rect',{x:958,y:30,width:112,height:580,fill:'transparent',style:'cursor:pointer','data-p':0},sv);
  updateRoll();
}
function beep(f,dur,type){try{if(!AC){AC=new (window.AudioContext||window.webkitAudioContext)();}if(AC.state==='suspended'){AC.resume();}var o=AC.createOscillator(),g=AC.createGain();o.type=type||'square';o.frequency.value=f;g.gain.setValueAtTime(.12,AC.currentTime);g.gain.exponentialRampToValueAtTime(.001,AC.currentTime+dur);o.connect(g);g.connect(AC.destination);o.start();o.stop(AC.currentTime+dur);}catch(e){}}
function lift(s,q){if(q===25){L.bar[String(s)]-=1;}else{L.b[ix(s,q)]-=s;}}
function land(s,t){if(t<=0){L.off[String(s)]+=1;return false;}var i=ix(s,t),hit=L.b[i]===-s;if(hit){L.b[i]=0;L.bar[String(-s)]+=1;}L.b[i]+=s;return hit;}
async function tumble(a,b,who){diceWho=who;
  for(var i=0;i<12;i++){diceVal=[1+Math.floor(Math.random()×6),1+Math.floor(Math.random()×6)];redrawDice();beep(180+i×22,.05,'triangle');await wait(65);}
  diceVal=[a,b];redrawDice();beep(520,.14,'sine');await wait(250);
}
function fly(e){
  return new Promise(function(res){
    var s=e.s,src,dst;
    if(e.q===25){src=[490,barY(s,L.bar[String(s)]-1)];}
    else{var i=ix(s,e.q),c=Math.min(Math.abs(L.b[i]),5);src=[ptX(i),ckY(i,c-1)];}
    if(e.t<=0){var o=L.off[String(s)];dst=[1014,s===1?595-o×16:45+o×16];}
    else{var i2=ix(s,e.t),c2=L.b[i2]===-s?0:Math.min(Math.abs(L.b[i2]),4);dst=[ptX(i2),ckY(i2,c2)];}
    lift(s,e.q);draw();
    var st=null,dur=520,fg=el('g',{},sv);chk(0,0,s===1,fg);
    function step(ts){
      if(st===null){st=ts;}
      var k=Math.min(1,(ts-st)/dur),ez=k<.5?2×k×k:1-Math.pow(-2×k+2,2)/2;
      fg.setAttribute('transform','translate('+(src[0]+(dst[0]-src[0])×ez)+','+(src[1]+(dst[1]-src[1])×ez-Math.sin(Math.PI×k)×55)+')');
      if(k<1){requestAnimationFrame(step);return;}
      if(fg.parentNode){fg.parentNode.removeChild(fg);}
      var hit=land(s,e.t);
      beep(hit?80:170,hit?.25:.09,hit?'sawtooth':'square');
      draw();res();
    }
    requestAnimationFrame(step);
  });
}
async function play(evs){
  for(var i=0;i<evs.length;i++){
    var e=evs[i];
    if(e.k==='roll'){await tumble(e.a,e.b,e.who);}
    else if(e.k==='mv'){await fly(e);await wait(140);}
  }
}
function onRender(s){
  S=s;TH=s.th;
  if(s.gid!==gid){gid=s.gid;lastSeq=s.seq;L=state2L(s);busy=false;sel=null;diceVal=s.shown?s.shown.slice(0,2):null;diceWho=s.shown?s.shown[2]:1;draw();fit();return;}
  var evs=(s.ev||[]).filter(function(e){return e.n>lastSeq;});
  lastSeq=s.seq;sel=null;
  if(!evs.length){L=state2L(s);diceVal=s.shown?s.shown.slice(0,2):null;diceWho=s.shown?s.shown[2]:1;busy=false;draw();fit();return;}
  busy=true;draw();
  play(evs).then(function(){busy=false;L=state2L(S);diceVal=S.shown?S.shown.slice(0,2):null;diceWho=S.shown?S.shown[2]:1;draw();fit();});
}
sv.addEventListener('click',function(e){
  if(busy||!S){return;}
  var h=e.target.closest?e.target.closest('[data-p]'):null;
  if(!h){return;}
  var p=Number(h.getAttribute('data-p')),M=movMap();
  if(sel!==null&&M[sel]&&M[sel][p]!==undefined){
    var q=sel,d=M[sel][p];sel=null;busy=true;draw();
    send('streamlit:setComponentValue',{value:{act:'move',q:q,t:p,d:d,n:++nonce},dataType:'json'});
    return;
  }
  sel=(M[p]!==undefined&&sel!==p)?p:null;
  draw();
});
rb.addEventListener('click',function(){
  if(busy){return;}
  busy=true;updateRoll();
  send('streamlit:setComponentValue',{value:{act:'roll',n:++nonce},dataType:'json'});
});
window.addEventListener('message',function(ev){var d=ev.data;if(d&&d.type==='streamlit:render'){onRender(d.args.state);}});
new ResizeObserver(fit).observe(W);
send('streamlit:componentReady',{apiVersion:1});
</script></body></html>'''

BOARD_SRC = BOARD_HTML.replace("×", chr(42))
BOARD_DIR = os.path.join(DATA_DIR, "board")
os.makedirs(BOARD_DIR, exist_ok=True)
board_file = os.path.join(BOARD_DIR, "index.html")
try:
    same = open(board_file, encoding="utf-8").read() == BOARD_SRC
except OSError:
    same = False
if not same:   # هر بار دوباره‌نویسی فایل، سرو شدن تخته را کند و ناپایدار می‌کرد
    tmp_file = board_file + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        f.write(BOARD_SRC)
    os.replace(tmp_file, board_file)
board_cmp = components.declare_component("twotas_board", path=BOARD_DIR)


def wheel_html(idx, animate, text):
    n = len(WHEEL)
    seg = 360 / n
    parts = []
    for i, amt in enumerate(WHEEL):
        a0, a1 = mul(i, seg), mul(i + 1, seg)
        pt = lambda a, r: (150 + mul(r, math.sin(math.radians(a))), 150 - mul(r, math.cos(math.radians(a))))
        x0, y0 = pt(a0, 140)
        x1, y1 = pt(a1, 140)
        col = "#3a2a22" if amt == 0 else ("#f59e0b" if i % 2 else "#15542e")
        tc = "#a08e7a" if amt == 0 else ("#1a1412" if i % 2 else "#faf7f2")
        label = "پوچ" if amt == 0 else fa(amt)
        parts.append(f'<path d="M150,150 L{x0:.1f},{y0:.1f} A140,140 0 0,1 {x1:.1f},{y1:.1f} Z" fill="{col}" stroke="#1a1412" stroke-width="2"/>'
                     f'<text x="150" y="58" transform="rotate({mul(i + 0.5, seg)} 150 150)" text-anchor="middle" font-size="20" font-weight="800" fill="{tc}">{label}</text>')
    final = 2160 + 360 - mul(seg, idx + 0.5) if idx is not None else 0
    style = "transition:transform 5.2s cubic-bezier(.12,.75,.15,1);transform:rotate(0deg)" if animate \
        else f"transform:rotate({final}deg)"
    js = (f"setTimeout(function(){{document.getElementById('wh').style.transform='rotate({final}deg)';}},200);"
          f"setTimeout(function(){{document.getElementById('res').style.opacity=1;}},5500);") if animate \
        else "document.getElementById('res').style.opacity=1;"
    return (f'<body style="margin:0;background:transparent;text-align:center;font-family:Tahoma,sans-serif">'
            f'<svg viewBox="0 0 300 310" style="width:min(100%,330px)"><circle cx="150" cy="150" r="148" fill="#5a3a1e" stroke="#f2c06a" stroke-width="4"/>'
            f'<g id="wh" style="transform-origin:150px 150px;{style}">{"".join(parts)}</g>'
            f'<circle cx="150" cy="150" r="22" fill="#261a13" stroke="#f2c06a" stroke-width="3"/>'
            f'<text x="150" y="156" text-anchor="middle" font-size="14" fill="#ffc174">دوتاس</text>'
            f'<polygon points="134,2 166,2 150,36" fill="#f59e0b" stroke="#1a1412" stroke-width="2"/></svg>'
            f'<div id="res" style="opacity:0;transition:opacity .5s;color:#ffc174;font-weight:800;font-size:17px;min-height:26px">{text}</div>'
            f'<script>{js}</script></body>')


# ======================= استایل =======================
CSS = """
<style>
:root{--card:#261a13;--bd:#4a3222;--inset:#160f0c;--pri:#f59e0b;--pril:#ffc174;--mut:#d8c3ad;--out:#a08e7a;--txt:#ede0dc;color-scheme:dark}
html,body,.stApp,.stApp p,.stApp span,.stApp label,.stApp button,.stApp input,.stApp h1,.stApp h2,.stApp h3,.stApp small{font-family:Vazirmatn,Vazir,IRANSans,Tahoma,'Segoe UI','Noto Sans Arabic','Noto Naskh Arabic',system-ui,sans-serif!important}
.stApp{background:#181210;color:var(--txt);direction:rtl;background-image:radial-gradient(ellipse at 50% -10%,rgba(245,158,11,.12),transparent 55%)}
.stApp p,.stApp label,.stApp li,.stApp h1,.stApp h2,.stApp h3,.stApp h4,
[data-testid="stWidgetLabel"] p,[data-testid="stMarkdownContainer"] p{color:var(--txt)}
.stApp .muted,.stApp p.muted{color:var(--out)}
.stApp .coin{color:var(--pril)}
.stApp .hero p.muted{color:var(--mut)}
.stApp input,.stApp textarea{color:var(--txt)!important;background:#160f0c!important}
.stApp input::placeholder,.stApp textarea::placeholder{color:var(--out)!important}
.stApp [data-baseweb="popover"] > div,.stApp [data-baseweb="popover"] [role="dialog"],
div[data-testid="stPopoverBody"]{background:#261a13!important;color:var(--txt)!important;border:1px solid var(--bd)}
.stApp [role="dialog"]{background:#261a13!important;color:var(--txt)!important}
.stTabs [data-baseweb="tab"]{color:var(--mut)!important;background:transparent!important}
.stTabs [aria-selected="true"]{color:var(--pril)!important}
.stTabs [data-baseweb="tab-highlight"]{background:var(--pri)!important}
.stTabs [data-baseweb="tab-border"]{background:var(--bd)!important}
.stCaptionContainer,.stApp [data-testid="stCaptionContainer"] p{color:var(--out)!important}
[data-testid="stForm"]{background:#1d140f;border:1px solid #4a3222;border-radius:16px}
[data-testid="stFileUploaderDropzone"]{background:#160f0c;border:1px dashed #5c381e}
[data-testid="stFileUploaderDropzone"] span,[data-testid="stFileUploaderDropzone"] small,[data-testid="stFileUploaderDropzone"] p,[data-testid="stFileUploaderDropzone"] div{color:#d8c3ad!important}
.stNumberInput button{background:#3d2314!important;color:#faf7f2!important}
#MainMenu,footer,[data-testid="stHeader"],[data-testid="stToolbar"]{display:none!important}
.block-container{max-width:1480px;padding-top:1rem}
h1,h2,h3,p,label,div[data-testid="stMarkdownContainer"]{text-align:right}
div[role="radiogroup"]{gap:4px;background:#130d0b;padding:5px;border-radius:14px;flex-wrap:nowrap;box-shadow:inset 0 2px 6px rgba(0,0,0,.5)}
div[role="radiogroup"] label{padding:8px 14px;border-radius:10px;cursor:pointer;margin:0;transition:.2s}
div[role="radiogroup"] label>div:first-child{display:none}
div[role="radiogroup"] label:hover{background:#251e1c}
div[role="radiogroup"] label:has(input:checked){background:#2f2826;box-shadow:0 2px 8px rgba(0,0,0,.35)}
div[role="radiogroup"] label:has(input:checked) p{color:#ffc174;font-weight:800}
div[role="radiogroup"] label p{color:var(--mut)}
.logo{display:flex;align-items:center;gap:10px}
.logo .lg{width:44px;height:44px;border-radius:12px;background:var(--pri);display:grid;place-items:center;font-size:24px;box-shadow:0 4px 14px rgba(245,158,11,.35)}
.logo b{display:block;color:var(--pril);font-size:22px;line-height:1.1}
.logo small{color:var(--mut);letter-spacing:.14em;font-size:10px}
.chip{display:flex;align-items:center;gap:10px;justify-content:flex-end}
.chip b{display:block;font-size:13px;line-height:1.2;color:var(--txt)}
.chip small{color:var(--out);font-size:11px}
.coinp{background:#130d0b;border-radius:999px;padding:6px 14px;box-shadow:inset 0 2px 6px rgba(0,0,0,.5);color:var(--pril);font-weight:800}
.card{background:var(--card);border:1px solid var(--bd);border-radius:16px;padding:20px;box-shadow:0 4px 16px -2px rgba(10,6,4,.6);margin-bottom:14px;transition:.25s;color:var(--txt)}
.card:hover{border-color:rgba(245,158,11,.4)}
.hero{border-radius:22px;padding:46px 42px;margin:18px 0;border:1px solid var(--bd);background-size:cover;background-position:center;box-shadow:0 16px 36px -10px rgba(0,0,0,.8)}
.hero h1{color:#faf7f2;font-weight:800;font-size:40px;margin:14px 0 0}
.hero h2{color:var(--pril);font-weight:800;font-size:30px;margin:0 0 8px}
.tcard{padding:0;overflow:hidden}
.tcard .img{height:130px;background-size:cover;background-position:center}
.tcard .tb{padding:14px 16px 6px}
.tcard h3{margin:0 0 4px;font-size:18px;color:var(--txt)}
.muted{color:var(--out);font-size:13px}
.pill{display:inline-block;padding:3px 14px;border-radius:999px;background:rgba(245,158,11,.16);color:var(--pril);font-size:12px;font-weight:700}
.coin{color:var(--pril);font-weight:800}
.row{display:flex;align-items:center;gap:12px}
.av{width:44px;height:44px;border-radius:50%;object-fit:cover;border:2px solid var(--pri);background:var(--inset);display:inline-flex;align-items:center;justify-content:center}
.av-big{width:132px;height:132px;font-size:48px}
.emo{display:inline-flex;align-items:center;justify-content:center;border-radius:50%;background:#160f0c;border:3px solid var(--pri)}
.emo.av{width:44px;height:44px;font-size:24px;border-width:2px}
.emo.ph{width:104px;height:104px;font-size:52px;margin:0 auto 8px;display:flex}
.opp .emo.ph{display:flex}
.prize{display:flex;gap:12px;align-items:center;background:var(--inset);border:1px solid #3a2417;border-radius:14px;padding:12px;margin-bottom:10px;color:var(--txt)}
.prize .ic{width:44px;height:44px;border-radius:12px;background:#15542e;display:grid;place-items:center;font-size:22px}
.stButton>button,.stFormSubmitButton>button{border-radius:999px;font-weight:700;border:1px solid #5c381e;background:#3d2314;color:#faf7f2;padding:.5rem 1.2rem;transition:.2s}
.stButton>button p,.stFormSubmitButton>button p{color:inherit}
.stButton>button:hover{border-color:var(--pri);color:var(--pril)}
.stButton>button:disabled{background:#2a1e18;color:var(--out);border-color:#3a2a20}
.stButton>button[kind="primary"],.stFormSubmitButton>button[kind="primary"]{background:var(--pri);color:#1a1412;border:0}
.stButton>button[kind="primary"] p,.stFormSubmitButton>button[kind="primary"] p{color:#1a1412!important}
.stButton>button[kind="primary"]:hover,.stFormSubmitButton>button[kind="primary"]:hover{color:#1a1412;filter:brightness(1.08)}
.stTextInput input{background:#160f0c;border:1px solid #3a2417;color:var(--txt)}
.radar{width:150px;height:150px;border-radius:50%;border:2px solid rgba(245,158,11,.45);position:relative;margin:10px auto;background:radial-gradient(circle,rgba(245,158,11,.25) 0,transparent 60%)}
.radar::after{content:"";position:absolute;inset:0;border-radius:50%;border:2px solid var(--pri);animation:ping 2s ease-out infinite}
@keyframes ping{0%{transform:scale(.3);opacity:.9}100%{transform:scale(1.5);opacity:0}}
.pop{border-radius:22px;padding:26px;text-align:center;border:1px solid var(--bd);margin-bottom:16px;box-shadow:0 16px 36px -6px rgba(0,0,0,.8);background:radial-gradient(circle at 50% 0,rgba(245,158,11,.25),transparent 60%),#261a13;color:var(--txt)}
.pop.lose{background:radial-gradient(circle at 50% 0,rgba(147,0,10,.35),transparent 60%),#261a13}
.pop h2{text-align:center;margin:6px 0;color:var(--pril)}
.pop.lose h2{color:#ffb4ab}
.st3{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:14px}
.st3 div{background:#130d0b;border-radius:14px;padding:12px;color:var(--txt)}
.st3 b{display:block;font-size:20px;color:var(--pril)}
.st3 .muted{display:block}
.chatc{padding:14px}
.chatc .ch{font-weight:800;color:var(--pril);margin-bottom:10px}
.msgs{max-height:380px;min-height:220px;overflow-y:auto;display:flex;flex-direction:column-reverse;gap:8px}
.msg{background:#2f2826;color:var(--txt);border-radius:12px;padding:8px 12px;max-width:92%;align-self:flex-end}
.msg.mine{background:#5a3b12;align-self:flex-start}
.msg small{color:var(--pril);font-size:11px;display:block}
.opp{text-align:center;padding:18px 14px}
.opp .ph{width:104px;height:104px;border-radius:50%;object-fit:cover;border:3px solid var(--pri);margin:0 auto 8px;display:block}
.opp h3,.opp p{text-align:center;margin:4px 0}
.opp h3{color:var(--txt)}
.lv{display:inline-block;padding:2px 14px;border-radius:999px;font-weight:800;font-size:12px}
.lv0{background:#15542e;color:#96d5a3}.lv1{background:#1d4b5e;color:#9ad4ee}.lv2{background:#6b4a10;color:#ffc174}.lv3{background:#6b1a1a;color:#ffb4ab}
.opp.l0{border-top:4px solid #3fa05c}.opp.l1{border-top:4px solid #4aa3c8}.opp.l2{border-top:4px solid #f59e0b}.opp.l3{border-top:4px solid #d9423a}
.boardwrap{background:#130d0b;border-radius:20px;padding:10px;border:1px solid var(--bd)}
.stApp{overflow-x:hidden}
.topbar{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:2px 0 10px}
.topbar .chip{min-width:0}
.row{flex-wrap:wrap}
div[role="radiogroup"]{overflow-x:auto;scrollbar-width:none;max-width:100%}
div[role="radiogroup"]::-webkit-scrollbar{display:none}
div[role="radiogroup"] label{white-space:nowrap;flex:0 0 auto}
@media (max-width:768px){
  .block-container{padding:.6rem .6rem 2rem!important}
  [data-testid="stHorizontalBlock"]{flex-wrap:wrap!important;gap:.5rem!important}
  [data-testid="stHorizontalBlock"]>div{min-width:100%!important;flex:1 1 100%!important}
  @@GRID@@{min-width:calc(50% - .5rem)!important;flex:1 1 calc(50% - .5rem)!important}
  .st-key-topnav [data-testid="stHorizontalBlock"]{flex-wrap:wrap!important}
  .st-key-topnav [data-testid="stHorizontalBlock"]>div:nth-child(1){min-width:100%!important;flex:1 1 100%!important}
  .st-key-topnav [data-testid="stHorizontalBlock"]>div:nth-child(n+2){min-width:calc(50% - .5rem)!important;flex:1 1 calc(50% - .5rem)!important}
  .chip .nm{display:none}
  .logo small{display:none}
  .tcard .img{height:90px}
  .opp{padding:12px 8px}
  .opp h3{font-size:15px}
  div[role="radiogroup"]{overflow-x:auto;max-width:100%}
  .hero{padding:24px 18px}.hero h1{font-size:28px}.hero h2{font-size:22px}
  .logo b{font-size:18px}.chip b{font-size:12px}
  .st3{grid-template-columns:1fr}
  .opp .ph,.emo.ph{width:84px;height:84px;font-size:42px}
  .card{padding:14px}
}
</style>"""
CSS = CSS.replace("@@GRID@@", ",".join(f'.st-key-grid2x{i} [data-testid="stHorizontalBlock"]>div' for i in range(1, 13)))
st.markdown(CSS, unsafe_allow_html=True)


def avatar(u, big=False):
    cls = "av av-big" if big else "av"
    if u["avatar"]:
        return f'<img class="{cls}" src="{u["avatar"]}">'
    return f'<span class="{cls}">👤</span>'


def stars(o):
    return "".join("⭐" for _ in range(o["level"] + 1))


HANDS = lambda x: f"{fa(x)} دست"
GRID = [0]


def kcontainer(key):
    try:
        return st.container(key=key)
    except TypeError:   # نسخه‌های قدیمی‌تر استریم‌لیت
        return st.container()


def grid_cols(n):
    GRID[0] += 1
    with kcontainer(f"grid2x{GRID[0]}"):
        return st.columns(n)


# ======================= راه‌اندازی و نشست =======================
@st.cache_resource
def init_once():
    init()
    with conn() as c:
        c.execute("PRAGMA journal_mode=WAL")
    return True


init_once()
cookies = stx.CookieManager(key="cookies")


def finish_login(uid):
    tok = sess_new(uid)
    cookies.set(COOKIE, tok, expires_at=datetime.utcnow() + timedelta(days=1))
    st.session_state.uid, st.session_state.tok = uid, tok
    time.sleep(0.6)
    st.rerun()


def auth_page():
    st.markdown('<div class="card hero"><h1>🎲 دوتاس</h1>'
                '<p class="muted">تخته نرد آنلاین و دورهمی دوستانه. برای شروع وارد شو یا ثبت‌نام کن. هر بازیکن جدید ۵۰۰ سکه هدیه می‌گیرد.</p></div>',
                unsafe_allow_html=True)
    t1, t2 = st.tabs(["ورود", "ثبت‌نام"])
    with t1, st.form("login"):
        u = st.text_input("نام کاربری")
        p = st.text_input("رمز عبور", type="password")
        if st.form_submit_button("ورود", type="primary"):
            uid = login(u, p)
            if uid:
                finish_login(uid)
            st.error("نام کاربری یا رمز اشتباه است.")
    with t2, st.form("reg"):
        u = st.text_input("نام کاربری (انگلیسی)")
        n = st.text_input("نام نمایشی")
        p = st.text_input("رمز عبور", type="password")
        if st.form_submit_button("ساخت حساب", type="primary"):
            uid, err = register(u, p, n)
            if uid:
                finish_login(uid)
            st.error(err)


if "uid" not in st.session_state:
    tok = cookies.get(COOKIE)
    uid = sess_check(tok)
    if uid:
        st.session_state.uid, st.session_state.tok = uid, tok
    elif tok is None and not st.session_state.get("ck_wait"):
        st.session_state.ck_wait = True
        time.sleep(0.5)
        st.rerun()
    else:
        auth_page()
        st.stop()

me = get_user(st.session_state.get("uid"))
if not me:
    st.session_state.pop("uid", None)
    st.rerun()

if "goto" in st.session_state:
    st.session_state.nav = st.session_state.pop("goto")


def go(p):
    st.session_state.nav = p


def logout():
    sess_drop(st.session_state.get("tok"))
    try:
        cookies.delete(COOKIE)
    except Exception:
        pass
    st.session_state.pop("uid", None)
    st.session_state.pop("tok", None)


def start_bot(opp, hands):
    """شروع بازی با هوش مصنوعی. ورودی از سکه‌ی کاربر کم می‌شود. اگر خطا باشد متنش برمی‌گردد."""
    fee = OPPS[opp]["fee"]
    if fee and not charge(st.session_state.uid, fee):
        return f"سکه‌ی کافی نداری. ورودی این حریف {fa(fee)} سکه است."
    st.session_state.game = new_game(opp)
    st.session_state.series = {"hands": hands, "you": 0, "bot": 0, "n": 1, "fee": fee, "paid": False}
    st.session_state.goto = "میز بازی"
    return ""


def rematch(opp, hands):
    err = start_bot(opp, hands)
    if err:
        st.session_state.flash = err


# ======================= چت =======================
@st.fragment(run_every=3)
def chat_box(room):
    sess_check(st.session_state.get("tok"))
    box = st.container()
    with st.form("chat_" + room, clear_on_submit=True):
        t = st.text_input("پیام", placeholder="پیامت را بنویس...", label_visibility="collapsed", key="ti_" + room)
        if st.form_submit_button("ارسال", type="primary") and t.strip():
            chat_add(room, me["id"], me["name"], t)
    msgs = "".join(f'<div class="msg{" mine" if m["uid"] == me["id"] else ""}"><small>{esc(m["name"])} · {esc(m["created"][11:16])}</small>'
                   f'<div>{esc(m["text"])}</div></div>' for m in chat_list(room, me["id"]))
    if room == "lobby":
        title = "سالن گفتگوی بازیکنان"
    elif room.startswith("m-"):
        title = "گفتگوی مسابقه"
    else:
        title = "گفتگوی گروه"
    with box:
        st.markdown(f'<div class="chatc"><div class="ch">💬 {title}</div><div class="msgs">'
                    f'{msgs or "<p class=muted>هنوز پیامی نیست. سلام کن!</p>"}</div></div>', unsafe_allow_html=True)


# ======================= دیالوگ‌ها =======================
@st.dialog("چند دست بازی کنیم؟")
def hands_dialog_ai(opp):
    o = OPPS[opp]
    st.markdown(f'<div class="row">{opp_av(o, "av")}<div><b>{o["name"]}</b> <span class="lv lv{o["level"]}">{o["tag"]}</span><br>'
                f'<span class="muted">{money_line(o)} · میز {THEMES[o["table"]]["name"]}</span></div></div>',
                unsafe_allow_html=True)
    h = st.radio("تعداد دست", [1, 3, 5], horizontal=True, format_func=HANDS)
    if o["fee"] and me["coins"] < o["fee"]:
        st.warning(f"برای این حریف {fa(o['fee'])} سکه ورودی لازم است و سکه‌ی کافی نداری.")
    if st.button("شروع بازی", type="primary"):
        err = start_bot(opp, h)
        if err:
            st.error(err)
        else:
            st.rerun()


@st.dialog("حریف آنلاین؛ چند دست؟")
def hands_dialog_online():
    h = st.radio("تعداد دست", [1, 3, 5], horizontal=True,
                 format_func=lambda x: f"{fa(x)} دست · ورودی {fa(FEES[x])} سکه")
    pot = FEES[h] + FEES[h]
    st.markdown(f'<p class="muted">جایزه‌ی برنده: <span class="coin">{fa(int(pot - mul(pot, RAKE)))}</span> سکه · '
                'میز به‌صورت رندوم انتخاب می‌شود</p>', unsafe_allow_html=True)
    if st.button("جستجوی حریف", type="primary"):
        err = join_queue(me["id"], h)
        if err:
            st.error(err)
        else:
            st.session_state.goto = "شروع بازی"
            st.rerun()


# ======================= نوار بالا =======================
kind, mrow = my_state(me["id"])
room = f"m-{mrow['id']}" if kind == "match" else "lobby"
PAGES = ["لابی", "شروع بازی", "میز بازی", "گروه‌ها", "رده‌بندی", "پروفایل من"] + \
        (["ادمین"] if os.environ.get("ADMIN_PASSWORD") else [])
st.markdown('<div class="topbar"><div class="logo"><span class="lg">🎲</span><div><b>دوتاس</b><small>2TAS GAMING</small></div></div>'
            f'<div class="chip">{avatar(me)}<div class="nm"><b>{esc(me["name"])}</b><small>@{esc(me["username"])}</small></div>'
            f'<span class="coinp">🪙 {fa(me["coins"])}</span></div></div>', unsafe_allow_html=True)
with kcontainer("topnav"):
    n1, n2, n3 = st.columns([6, 1.2, 0.9])
page = n1.radio("منو", PAGES, horizontal=True, key="nav", label_visibility="collapsed")
with n2.popover("💬 چت"):
    chat_box(room)
n3.button("خروج", on_click=logout)
if "flash" in st.session_state:
    st.error(st.session_state.pop("flash"))


# ======================= لابی =======================
def do_spin():
    r = spin_wheel(me["id"])
    if r:
        st.session_state.wheel = {"idx": r[0], "amt": r[1], "played": False}


def lobby():
    users, waiting, active = counts()
    st.markdown(f'<div class="hero" style="background-image:linear-gradient(270deg,rgba(24,18,16,.97) 30%,rgba(24,18,16,.45)),url({IMG["hero"]})">'
                f'<span class="pill">🟢 {fa(users)} بازیکن · {fa(waiting)} در صف · {fa(active)} مسابقه‌ی زنده</span>'
                '<h1>بفرمایید پای تخته!</h1><h2>تخته نرد آنلاین و دورهمی دوتاس</h2>'
                '<p class="muted" style="max-width:560px">با هوش مصنوعی در هشت سطح و میزهای متفاوت رقابت کن، با دوستانت گروه بزن و سکه‌های طلا جمع کن.</p></div>',
                unsafe_allow_html=True)
    b1, b2, _ = st.columns([1.5, 1.5, 2.5])
    b1.button("🎲 شروع بازی سریع", type="primary", on_click=go, args=("شروع بازی",))
    if b2.button("👥 جستجوی حریف آنلاین"):
        hands_dialog_online()
    st.markdown("### انتخاب نوع میز و حریف")
    cards = [("☕", "میز چایخانه سنتی", "tea", "مش رجب رایگان است؛ بقیه‌ی حریف‌ها با ورودی سکه و جایزه‌ی دو برابر", "نشستن پای میز", "ai"),
             ("🪙", "میز بازار بزرگ", "bazaar", "حریف آنلاین واقعی · ورودی ۱۵۰ تا ۱۰۸۰ سکه بر اساس تعداد دست", "ورود به بازار", "on"),
             ("👑", "میز شاهانه", "royal", "رقابت سنگین با حریف آنلاین · جایزه‌ی بزرگ‌تر", "چالش در میز شاهانه", "on"),
             ("🏆", "جام هفتگی دوتاس", "cup", "مسابقه‌ی هفتگی با جوایز نقدی. به‌زودی فعال می‌شود.", "", "")]
    for col, (ic, name, key, desc, btn, mode) in zip(grid_cols(4), cards):
        with col:
            st.markdown(f'<div class="card tcard"><div class="img" style="background-image:url({IMG[key]})"></div>'
                        f'<div class="tb"><h3>{ic} {name}</h3><p class="muted">{desc}</p></div></div>', unsafe_allow_html=True)
            if mode == "ai":
                st.button(btn, key="t" + key, on_click=go, args=("شروع بازی",), type="primary")
            elif mode == "on":
                if st.button(btn, key="t" + key):
                    hands_dialog_online()
            else:
                st.button("به‌زودی", key="t" + key, disabled=True)
    cl, cr = st.columns(2)
    with cl:
        st.markdown("### 🎡 گردونه‌ی شانس رایگان")
        w = st.session_state.get("wheel")
        if w:
            txt = f"🎉 {fa(w['amt'])} سکه برنده شدی!" if w["amt"] else "😅 پوچ شد! دفعه‌ی بعد شانست را امتحان کن."
            components.html(wheel_html(w["idx"], not w["played"], txt), height=400)
            w["played"] = True
        else:
            components.html(wheel_html(None, False, ""), height=400)
        wait = wheel_wait(me["id"])
        if wait:
            hh, mm = divmod(wait // 60, 60)
            st.markdown(f'<div class="card muted">گردونه‌ی بعدی: {fa(hh)} ساعت و {fa(mm)} دقیقه‌ی دیگر</div>',
                        unsafe_allow_html=True)
        else:
            st.button("🎡 چرخاندن گردونه", type="primary", on_click=do_spin)
    with cr:
        st.markdown("### 🏅 برترین‌ها")
        top = leaderboard(3)
        if not top:
            st.markdown('<div class="card muted">هنوز بازیکنی نیست.</div>', unsafe_allow_html=True)
        for u in top:
            st.markdown(f'<div class="card row">{avatar(u)}<b>{esc(u["name"])}</b><span class="muted">{fa(u["wins"])} برد</span></div>',
                        unsafe_allow_html=True)
        st.markdown("### 🔴 تماشای زنده‌ی بازی‌ها")
        live = live_matches()
        if not live:
            st.markdown('<div class="card muted">الان مسابقه‌ی آنلاینی در جریان نیست.</div>', unsafe_allow_html=True)
        for m in live:
            st.markdown(f'<div class="card"><b>{esc(m["n1"])}</b> در برابر <b>{esc(m["n2"])}</b> '
                        f'<span class="pill">{fa(m["hands"])} دست</span> <span class="muted">میز {THEMES[m["theme"]]["name"]}</span></div>',
                        unsafe_allow_html=True)


# ======================= شروع بازی =======================
@st.fragment(run_every=3)
def queue_status():
    sess_check(st.session_state.get("tok"))
    k, row = my_state(me["id"])
    if k == "match":
        a, b = get_user(row["p1"]), get_user(row["p2"])
        st.success(f"حریف پیدا شد! مسابقه‌ی {fa(row['id'])}: {a['name']} در برابر {b['name']} "
                   f"({fa(row['hands'])} دست) · میز {THEMES[row['theme']]['name']}. "
                   "ورودی از هر دو کسر شد. برای حرف زدن از «چت» بالای صفحه استفاده کن.")
    elif k == "queue":
        st.markdown(f'<div class="card" style="text-align:center"><div class="radar"></div>'
                    f'<h3 style="text-align:center">در حال جستجوی رقیب هم‌سطح...</h3>'
                    f'<p class="muted" style="text-align:center">میز {fa(row["hands"])} دست</p></div>',
                    unsafe_allow_html=True)
        st.button("انصراف از صف", on_click=leave_queue, args=(me["id"],))


def queue_page():
    t1, t2 = st.tabs(["🤖 بازی با هوش مصنوعی", "👥 رقیب آنلاین"])
    with t1:
        st.markdown("### حریفت را انتخاب کن (از مبتدی تا حرفه‌ای)")
        for start in range(0, len(OPPS), 4):
            cols = grid_cols(4)
            for col, i in zip(cols, range(start, min(start + 4, len(OPPS)))):
                o = OPPS[i]
                with col:
                    st.markdown(f'<div class="card opp l{o["level"]}">{opp_av(o)}<h3>{o["name"]}</h3>'
                                f'<span class="lv lv{o["level"]}">{o["tag"]}</span><p>{stars(o)}</p>'
                                f'<p class="muted">{o["bio"]}</p>'
                                f'<p class="muted">میز: {THEMES[o["table"]]["name"]}</p>'
                                f'<p class="muted">{money_line(o)}</p></div>',
                                unsafe_allow_html=True)
                    if st.button(f"بازی با {o['name']}", key=f"o{i}",
                                 type="primary" if o["level"] >= 2 else "secondary"):
                        hands_dialog_ai(i)
    with t2:
        st.markdown('<div class="card"><h3>👥 رقیب آنلاین واقعی</h3><p class="muted">ورودی هر میز از سکه‌ی خودت کسر می‌شود و '
                    'جایزه‌ی برنده ۹۵٪ مجموع ورودی‌هاست. میز به‌صورت رندوم انتخاب می‌شود.</p></div>',
                    unsafe_allow_html=True)
        if st.button("جستجوی حریف آنلاین", type="primary"):
            hands_dialog_online()
        queue_status()


# ======================= میز بازی =======================
def settle_game():
    g, sr = st.session_state.game, st.session_state.series
    if g["winner"] and not g["rec"]:
        o, won = OPPS[g["opp"]], g["winner"] == 1
        g["rec"] = True
        sr["you" if won else "bot"] += 1
        done = max(sr["you"], sr["bot"]) >= sr["hands"] // 2 + 1
        if o["fee"] == 0:
            # حریف رایگان: هر دست برد جایزه دارد (با مارس دو برابر)
            g["prize"] = (o["reward"] + o["reward"] if g["mars"] else o["reward"]) if won else 0
            record_bot_game(me["id"], won, g["prize"], o["name"])
        else:
            # حریف با ورودی: ورودی اول مسابقه گرفته شده؛ برنده‌ی مسابقه دو برابر ورودی می‌گیرد
            g["prize"] = 0
            record_bot_game(me["id"], won, 0, o["name"])
            if done and sr["you"] > sr["bot"] and not sr["paid"]:
                sr["paid"] = True
                g["prize"] = o["reward"]
                add_prize(me["id"], f"برد مقابل {o['name']}", "🏆", o["reward"])


def next_hand():
    st.session_state.game = new_game(st.session_state.game["opp"], st.session_state.game["theme"])
    st.session_state.series["n"] += 1


def table():
    g, sr = st.session_state.get("game"), st.session_state.get("series")
    if not g:
        st.markdown('<div class="card"><h3>بازی فعالی نداری</h3><p class="muted">یک حریف انتخاب کن و بازی را شروع کن.</p></div>',
                    unsafe_allow_html=True)
        st.button("انتخاب حریف", type="primary", on_click=go, args=("شروع بازی",))
        return
    o = OPPS[g["opp"]]
    need = sr["hands"] // 2 + 1

    st.markdown(f'<div class="card row">{opp_av(o, "av")}<div><h3 style="margin:0">{o["name"]} '
                f'<span class="lv lv{o["level"]}">{o["tag"]}</span></h3>'
                f'<p class="muted" style="margin:0">دست {fa(sr["n"])} از {fa(sr["hands"])} · {money_line(o)} · میز {THEMES[g["theme"]]["name"]}</p></div>'
                f'<span class="pill" style="margin-right:auto">امتیاز: تو {fa(sr["you"])} - {fa(sr["bot"])} {o["name"]}</span>'
                f'<span class="pill">PIP تو {fa(pips(g, 1))} · PIP حریف {fa(pips(g, -1))}</span></div>',
                unsafe_allow_html=True)

    # تخته: کلیک روی مهره و خانه مستقیم داخل خود تخته است
    val = board_cmp(state=board_state(g), key="board", default=None)
    if val and val.get("n") != st.session_state.get("bn"):
        st.session_state.bn = val.get("n")
        if val.get("act") == "roll" and not g["dice"] and not g["winner"]:
            roll_player(g)
        elif val.get("act") == "move":
            play_player(g, int(val["q"]), int(val["t"]), int(val["d"]))
        settle_game()
        st.rerun()

    if g["winner"]:
        won, done = g["winner"] == 1, max(sr["you"], sr["bot"]) >= need
        pc = prize_cell(o, g, sr, won, done)
        title = f"پیروزی مقتدرانه بر {o['name']}!" if won else f"این دست به {o['name']} رسید"
        sub = ("مارس! حریف هیچ مهره‌ای خارج نکرد." if g["mars"] else "همه‌ی مهره‌هات را زودتر از حریف جمع کردی.") \
            if won else "ناراحت نباش، دوباره امتحان کن!"
        st.markdown(f'<div class="pop {"" if won else "lose"}"><div style="font-size:52px">{"🏆" if won else "🫖"}</div>'
                    f'<h2>{title}</h2><p class="muted" style="text-align:center">{sub}</p><div class="st3">'
                    f'<div><b>{pc[0]}</b><span class="muted">{pc[1]}</span></div>'
                    f'<div><b>{fa(sr["you"])} - {fa(sr["bot"])}</b><span class="muted">نتیجه‌ی مسابقه</span></div>'
                    f'<div><b>{fa(15 - g["off"][-1 if won else 1])}</b><span class="muted">مهره‌ی باقی‌مانده‌ی بازنده</span></div></div></div>',
                    unsafe_allow_html=True)
        c1, c2, _ = st.columns([1.3, 1.3, 3])
        if done:
            c1.button("🔁 انتقام فوری", type="primary", on_click=rematch, args=(g["opp"], sr["hands"]))
            c2.button("انتخاب حریف دیگر", on_click=go, args=("شروع بازی",))
        else:
            c1.button("شروع دست بعدی", type="primary", on_click=next_hand)

    st.markdown('<div class="card muted">' + "<br>".join(esc(x) for x in g["log"][-5:]) + "</div>",
                unsafe_allow_html=True)


# ======================= گروه‌ها =======================
def groups_page():
    st.subheader("👥 گروه‌های من")
    c1, c2 = st.columns(2)
    with c1, st.form("newg", clear_on_submit=True):
        gname = st.text_input("نام گروه جدید", max_chars=30)
        if st.form_submit_button("ساخت گروه", type="primary") and gname.strip():
            create_group(me["id"], gname)
            st.rerun()
    with c2, st.form("joing"):
        gid_in = st.number_input("شناسه‌ی گروه (برای عضویت)", min_value=1, step=1)
        if st.form_submit_button("عضویت در گروه", type="primary"):
            if join_group(me["id"], int(gid_in)):
                st.success("عضو گروه شدی.")
                st.rerun()
            else:
                st.error("گروهی با این شناسه پیدا نشد.")
    mine = my_groups(me["id"])
    if not mine:
        st.markdown('<div class="card muted">هنوز عضو گروهی نیستی. یک گروه بساز یا با شناسه‌ی گروه دوستت عضو شو.</div>',
                    unsafe_allow_html=True)
        return
    tabs = st.tabs([f"{g['name']} (#{g['id']})" for g in mine])
    for t, g in zip(tabs, mine):
        with t:
            st.caption(f"شناسه‌ی این گروه: {g['id']} — این شناسه را به دوستانت بده تا عضو شوند.")
            chat_box(f"g-{g['id']}")


# ======================= رده‌بندی =======================
def board():
    st.subheader("رده‌بندی برترین‌ها")
    rows = leaderboard(20)
    if not rows:
        st.markdown('<div class="card muted">هنوز بازیکنی ثبت‌نام نکرده.</div>', unsafe_allow_html=True)
    for i, u in enumerate(rows, 1):
        st.markdown(f'<div class="card row"><b class="coin">{fa(i)}</b>{avatar(u)}<b>{esc(u["name"])}</b>'
                    f'<span class="muted">{fa(u["wins"])} برد از {fa(u["games"])} بازی · {fa(u["coins"])} سکه</span></div>',
                    unsafe_allow_html=True)


# ======================= پروفایل =======================
def profile():
    left, right = st.columns([1, 2])
    with left:
        st.markdown(f'<div class="card" style="text-align:center">{avatar(me, True)}<h2>{esc(me["name"])}</h2>'
                    f'<p class="muted">@{esc(me["username"])}</p>'
                    f'<p><b class="coin">{fa(me["coins"])}</b> سکه · <b>{fa(me["games"])}</b> بازی · <b>{fa(me["wins"])}</b> برد</p></div>',
                    unsafe_allow_html=True)
        up = st.file_uploader("عکس پروفایل", type=["png", "jpg", "jpeg", "webp"])
        if up and st.button("ذخیره‌ی عکس", type="primary"):
            set_avatar(me["id"], up.getvalue())
            st.rerun()
        with st.form("nm"):
            n = st.text_input("نام نمایشی", value=me["name"], max_chars=20)
            if st.form_submit_button("ذخیره‌ی نام", type="primary") and n.strip():
                set_name(me["id"], n)
                st.rerun()
    with right:
        pr = prizes(me["id"])
        st.subheader(f"🏆 جوایز من ({fa(len(pr))})")
        if not pr:
            st.markdown('<div class="card muted" style="text-align:center;padding:40px">🎲<br>هنوز جایزه‌ای نگرفتی. '
                        'در بازی‌ها و گردونه‌ی شانس شرکت کن.</div>', unsafe_allow_html=True)
        for p in pr:
            amt = f' · {fa(p["amount"])} سکه' if p["amount"] else ""
            st.markdown(f'<div class="prize"><div class="ic">{esc(p["icon"])}</div><div><b>{esc(p["title"])}</b><br>'
                        f'<span class="muted">{esc(p["created"][:10])}{amt}</span></div></div>', unsafe_allow_html=True)


# ======================= ادمین =======================
def admin():
    if st.text_input("رمز ادمین", type="password") != os.environ.get("ADMIN_PASSWORD"):
        st.info("رمز ادمین را وارد کن.")
        return
    st.subheader("پایان مسابقه")
    with conn() as c:
        act = c.execute("SELECT m.id,a.id a_id,a.name an,b.id b_id,b.name bn FROM matches m "
                        "JOIN users a ON a.id=m.p1 JOIN users b ON b.id=m.p2 WHERE m.status='active'").fetchall()
    for m in act:
        st.write(f"مسابقه {m['id']}: {m['an']} در برابر {m['bn']}")
        c1, c2 = st.columns(2)
        if c1.button(f"برنده: {m['an']}", key=f"w1{m['id']}"):
            finish_match(m["id"], m["a_id"])
            st.rerun()
        if c2.button(f"برنده: {m['bn']}", key=f"w2{m['id']}"):
            finish_match(m["id"], m["b_id"])
            st.rerun()
    st.subheader("اهدای جایزه‌ی دستی")
    with st.form("gp"):
        un = st.text_input("نام کاربری برنده")
        ti = st.text_input("عنوان جایزه", value="جام هفتگی دوتاس")
        am = st.number_input("سکه", min_value=0, step=100)
        if st.form_submit_button("اهدا", type="primary"):
            with conn() as c:
                t = c.execute("SELECT id FROM users WHERE username=?", (un.strip().lower(),)).fetchone()
            if t:
                add_prize(t["id"], ti, "🏆", int(am))
                st.success("ثبت شد.")
            else:
                st.error("کاربر پیدا نشد.")


{"لابی": lobby, "شروع بازی": queue_page, "میز بازی": table, "گروه‌ها": groups_page,
 "رده‌بندی": board, "پروفایل من": profile, "ادمین": admin}[page]()

