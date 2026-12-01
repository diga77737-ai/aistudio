"""AI Studio MVP - single-file build for a free Docker host (Render).

Chat/credits/auth core + image studio (Cloudflare FLUX.1 schnell when keys are set,
optional Pollinations test mode) + admin API. Video slot is intentionally empty.

Env vars: APP_SECRET, ADMIN_EMAIL, ADMIN_PASSWORD, COOKIE_SECURE, DB_PATH, ASSET_DIR,
CF_ACCOUNT_ID, CF_API_TOKEN, ENABLE_POLLINATIONS
"""

# ---------- database ----------
import os, sqlite3, threading
DB_PATH = os.environ.get("DB_PATH", "data/app.db")
_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT UNIQUE NOT NULL, pw_salt BLOB NOT NULL, pw_hash BLOB NOT NULL,
  role TEXT NOT NULL DEFAULT 'user', plan TEXT NOT NULL DEFAULT 'free', status TEXT NOT NULL DEFAULT 'active',
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS credit_ledger(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id), delta INTEGER NOT NULL,
  reason TEXT NOT NULL, task_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL REFERENCES users(id), type TEXT NOT NULL,
  status TEXT NOT NULL, provider TEXT, prompt TEXT, params TEXT, error TEXT, cost_credits INTEGER NOT NULL DEFAULT 0,
  asset_file TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, finished_at TEXT);
CREATE TABLE IF NOT EXISTS plans(
  code TEXT PRIMARY KEY, name TEXT NOT NULL, signup_credits INTEGER NOT NULL DEFAULT 0, daily_image_limit INTEGER NOT NULL,
  price_monthly REAL NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, admin_id INTEGER, action TEXT NOT NULL, detail TEXT, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
"""

def db_connect():
    os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
    c = sqlite3.connect(DB_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c

def db_init():
    with _lock, db_connect() as c:
        c.executescript(SCHEMA)
        c.execute("INSERT OR IGNORE INTO plans(code,name,signup_credits,daily_image_limit,price_monthly) VALUES('free','Free',10,5,0)")
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('image_credit_cost','1')")
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('global_daily_image_cap','50')")
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('signups_open','1')")

def db_q(sql, args=(), one=False):
    with _lock, db_connect() as c:
        cur = c.execute(sql, args)
        rows = cur.fetchall()
        return (rows[0] if rows else None) if one else rows

def db_x(sql, args=()):
    with _lock, db_connect() as c:
        cur = c.execute(sql, args)
        return cur.lastrowid

def db_balance(uid):
    r = db_q("SELECT COALESCE(SUM(delta),0) b FROM credit_ledger WHERE user_id=?", (uid,), one=True)
    return r["b"]

def db_setting(key):
    r = db_q("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return r["value"] if r else None

# ---------- security ----------
import base64, hashlib, hmac, json, os, time

SECRET = os.environ.get("APP_SECRET", "")

def need_secret():
    if len(SECRET) < 16:
        raise RuntimeError("APP_SECRET must be set (16+ chars). See .env.example")

def hash_pw(pw: str, salt: bytes | None = None):
    salt = salt or os.urandom(16)
    return salt, hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)

def check_pw(pw: str, salt: bytes, h: bytes) -> bool:
    return hmac.compare_digest(hash_pw(pw, salt)[1], h)

def make_token(uid: int, ttl=7 * 86400) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"u": uid, "e": int(time.time()) + ttl}).encode()).decode()
    sig = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"

def read_token(tok: str):
    try:
        body, sig = tok.split(".")
        good = hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, good):
            return None
        d = json.loads(base64.urlsafe_b64decode(body))
        return d["u"] if d["e"] > time.time() else None
    except Exception:
        return None

class RateLimiter:
    def __init__(self, n, window):
        self.n, self.w, self.hits = n, window, {}
    def ok(self, key):
        now = time.time()
        h = [t for t in self.hits.get(key, []) if now - t < self.w]
        if len(h) >= self.n:
            self.hits[key] = h
            return False
        h.append(now); self.hits[key] = h
        return True

# ---------- providers ----------
"""Model providers. Add a model = add a class here and list it in IMAGE_PROVIDERS / VIDEO_PROVIDERS."""
import base64, os, urllib.parse
import httpx

class ProviderError(Exception):
    pass

class ImageProvider:
    name = "base"
    def available(self) -> bool: return False
    async def generate(self, prompt: str, width: int, height: int) -> tuple[bytes, str]:
        """returns (bytes, file extension)"""
        raise NotImplementedError

class CloudflareFlux(ImageProvider):
    """Cloudflare Workers AI, FLUX.1 schnell (Apache 2.0). Free allowance: 10,000 neurons/day per account."""
    name = "cloudflare-flux-schnell"
    def available(self): return bool(os.environ.get("CF_ACCOUNT_ID") and os.environ.get("CF_API_TOKEN"))
    async def generate(self, prompt, width, height):
        url = f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT_ID']}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(url, headers={"Authorization": f"Bearer {os.environ['CF_API_TOKEN']}"}, json={"prompt": prompt, "steps": 4})
        if r.status_code != 200:
            raise ProviderError(f"cloudflare {r.status_code}")
        img = r.json().get("result", {}).get("image")
        if not img:
            raise ProviderError("cloudflare: empty result")
        return base64.b64decode(img), "jpg"

class Pollinations(ImageProvider):
    """Keyless community API. Free tier: 1 image / 45s per IP. Commercial terms NOT verified: off unless ENABLE_POLLINATIONS=1."""
    name = "pollinations"
    def available(self): return os.environ.get("ENABLE_POLLINATIONS", "0") == "1"
    async def generate(self, prompt, width, height):
        import asyncio, re as _re
        u = "https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt) + f"?width={width}&height={height}&seed={secrets.randbelow(10**6)}"
        last = "pollinations: no attempt"
        for attempt in range(4):
            wait = 3 + attempt * 5
            try:
                async with httpx.AsyncClient(timeout=120, follow_redirects=True) as c:
                    r = await c.get(u)
                if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/"):
                    return r.content, "jpg"
                last = f"pollinations {r.status_code}"
                if r.status_code in (402, 429):
                    try:
                        m = _re.search(r"Retry after (\d+)", r.json()["error"]["message"])
                        if m:
                            wait = min(int(m.group(1)) + 3, 60)
                    except Exception:
                        pass
            except Exception as e:
                last = f"pollinations {type(e).__name__}"
            if attempt < 3:
                await asyncio.sleep(wait)
        raise ProviderError(last)

class VideoProvider:
    """Slot for a pay-per-use OFFICIAL video API. Implement generate() for the chosen vendor and register it below.
    Contract: returns (mp4 bytes, 'mp4'). Cost per clip must be set in admin before enabling."""
    name = "base"
    def available(self): return False
    async def generate(self, prompt: str, seconds: int, image: bytes | None = None) -> tuple[bytes, str]:
        raise NotImplementedError

IMAGE_PROVIDERS: list[ImageProvider] = [CloudflareFlux(), Pollinations()]
VIDEO_PROVIDERS: list[VideoProvider] = []  # intentionally empty: no free video exists. See README "Adding video".

def image_chain():
    order = [p for p in IMAGE_PROVIDERS if p.available()]
    return order

def video_provider():
    for p in VIDEO_PROVIDERS:
        if p.available():
            return p
    return None

# ---------- app ----------
import json, os, re, secrets, time
from datetime import datetime, timezone
from pathlib import Path
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

ASSET_DIR = Path(os.environ.get("ASSET_DIR", "data/assets"))
app = FastAPI(title="AI Studio MVP")
login_rl = RateLimiter(8, 300)
gen_rl = RateLimiter(6, 60)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

@app.on_event("startup")
def startup():
    need_secret()
    ASSET_DIR.mkdir(parents=True, exist_ok=True)
    db_init()
    admin = os.environ.get("ADMIN_EMAIL", "").lower()
    pw = os.environ.get("ADMIN_PASSWORD", "")
    if admin and len(pw) >= 10 and not db_q("SELECT 1 FROM users WHERE email=?", (admin,), one=True):
        salt, h = hash_pw(pw)
        uid = db_x("INSERT INTO users(email,pw_salt,pw_hash,role) VALUES(?,?,?,'super_admin')", (admin, salt, h))
        db_x("INSERT INTO credit_ledger(user_id,delta,reason) VALUES(?,?,?)", (uid, 1000, "admin_seed"))

def now(): return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def current_user(request: Request):
    tok = request.cookies.get("session", "")
    uid = read_token(tok)
    u = db_q("SELECT * FROM users WHERE id=?", (uid,), one=True) if uid else None
    if not u or u["status"] != "active":
        raise HTTPException(401, "not signed in")
    return u

def admin_user(u=Depends(current_user)):
    if u["role"] not in ("admin", "super_admin"):
        raise HTTPException(403, "admin only")
    return u

class Creds(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(min_length=8, max_length=200)

def set_session(resp: Response, uid: int):
    resp.set_cookie("session", make_token(uid), httponly=True, samesite="lax",
                    secure=os.environ.get("COOKIE_SECURE", "1") == "1", max_age=7 * 86400)

@app.post("/api/register")
def register(c: Creds, request: Request, resp: Response):
    ip = request.client.host if request.client else "?"
    if not login_rl.ok("reg:" + ip): raise HTTPException(429, "too many attempts")
    if db_setting("signups_open") != "1": raise HTTPException(403, "signups closed")
    email = c.email.strip().lower()
    if not EMAIL_RE.match(email): raise HTTPException(400, "invalid email")
    if db_q("SELECT 1 FROM users WHERE email=?", (email,), one=True): raise HTTPException(409, "email already registered")
    salt, h = hash_pw(c.password)
    uid = db_x("INSERT INTO users(email,pw_salt,pw_hash) VALUES(?,?,?)", (email, salt, h))
    free = db_q("SELECT signup_credits FROM plans WHERE code='free'", one=True)
    db_x("INSERT INTO credit_ledger(user_id,delta,reason) VALUES(?,?,?)", (uid, free["signup_credits"], "signup"))
    set_session(resp, uid)
    return {"ok": True}

@app.post("/api/login")
def login(c: Creds, request: Request, resp: Response):
    ip = request.client.host if request.client else "?"
    if not login_rl.ok("login:" + ip): raise HTTPException(429, "too many attempts")
    u = db_q("SELECT * FROM users WHERE email=?", (c.email.strip().lower(),), one=True)
    if not u or not check_pw(c.password, u["pw_salt"], u["pw_hash"]) or u["status"] != "active":
        raise HTTPException(401, "wrong email or password")
    set_session(resp, u["id"])
    return {"ok": True}

@app.post("/api/logout")
def logout(resp: Response):
    resp.delete_cookie("session"); return {"ok": True}

@app.get("/api/me")
def me(u=Depends(current_user)):
    return {"email": u["email"], "role": u["role"], "plan": u["plan"], "credits": db_balance(u["id"]),
            "image_cost": int(db_setting("image_credit_cost")), "daily_limit": daily_limit(u),
            "used_today": used_today(u["id"]),
            "capabilities": {"image": bool(image_chain()), "video": video_provider() is not None}}

def daily_limit(u):
    p = db_q("SELECT daily_image_limit d FROM plans WHERE code=?", (u["plan"],), one=True)
    return p["d"] if p else 0

def used_today(uid):
    day = now()[:10]
    return db_q("SELECT COUNT(*) n FROM tasks WHERE user_id=? AND type='image' AND status IN('done','running') AND created_at>=?", (uid, day), one=True)["n"]

def global_today():
    day = now()[:10]
    return db_q("SELECT COUNT(*) n FROM tasks WHERE type='image' AND status IN('done','running') AND created_at>=?", (day,), one=True)["n"]

class ImageReq(BaseModel):
    prompt: str = Field(min_length=3, max_length=1000)
    width: int = Field(1024, ge=256, le=1024)
    height: int = Field(1024, ge=256, le=1024)

@app.post("/api/generate/image")
async def gen_image(r: ImageReq, u=Depends(current_user)):
    if not gen_rl.ok(f"gen:{u['id']}"): raise HTTPException(429, "slow down")
    chain = image_chain()
    if not chain: raise HTTPException(503, "no image provider configured by the admin")
    cost = int(db_setting("image_credit_cost"))
    if db_balance(u["id"]) < cost: raise HTTPException(402, "not enough credits")
    if used_today(u["id"]) >= daily_limit(u): raise HTTPException(429, "daily limit for your plan reached")
    if global_today() >= int(db_setting("global_daily_image_cap")): raise HTTPException(503, "service daily capacity reached, try tomorrow")
    tid = db_x("INSERT INTO tasks(user_id,type,status,prompt,params,cost_credits) VALUES(?,?,?,?,?,?)",
               (u["id"], "image", "running", r.prompt, json.dumps({"w": r.width, "h": r.height}), cost))
    db_x("INSERT INTO credit_ledger(user_id,delta,reason,task_id) VALUES(?,?,?,?)", (u["id"], -cost, "image_reserve", tid))
    last = "unknown"
    for p in chain:
        try:
            data, ext = await p.generate(r.prompt, r.width, r.height)
            name = f"{tid}-{secrets.token_hex(6)}.{ext}"
            (ASSET_DIR / name).write_bytes(data)
            db_x("UPDATE tasks SET status='done',provider=?,asset_file=?,finished_at=? WHERE id=?", (p.name, name, now(), tid))
            return {"task_id": tid, "provider": p.name, "url": f"/api/assets/{tid}"}
        except Exception as e:  # provider failed, try next
            last = f"{p.name}: {type(e).__name__} {e}"[:200]
    db_x("UPDATE tasks SET status='failed',error=?,finished_at=? WHERE id=?", (last, now(), tid))
    db_x("INSERT INTO credit_ledger(user_id,delta,reason,task_id) VALUES(?,?,?,?)", (u["id"], cost, "image_refund", tid))
    raise HTTPException(502, "generation failed, credits refunded")

class VideoReq(BaseModel):
    prompt: str = Field(min_length=3, max_length=1000)
    seconds: int = Field(5, ge=2, le=10)

@app.post("/api/generate/video")
async def gen_video(r: VideoReq, u=Depends(current_user)):
    p = video_provider()
    if not p:
        raise HTTPException(501, "video is not connected. An admin must configure a paid official video API (see README).")
    raise HTTPException(501, "video provider registered but task pipeline for video is not enabled in this MVP")

@app.get("/api/assets/{task_id}")
def asset(task_id: int, u=Depends(current_user)):
    t = db_q("SELECT * FROM tasks WHERE id=?", (task_id,), one=True)
    if not t or not t["asset_file"] or (t["user_id"] != u["id"] and u["role"] == "user"):
        raise HTTPException(404, "not found")
    f = ASSET_DIR / Path(t["asset_file"]).name
    if not f.exists(): raise HTTPException(404, "file removed")
    return FileResponse(f, headers={"Cache-Control": "private, max-age=3600"})

@app.get("/api/history")
def history(u=Depends(current_user)):
    rows = db_q("SELECT id,type,status,provider,prompt,cost_credits,created_at FROM tasks WHERE user_id=? ORDER BY id DESC LIMIT 60", (u["id"],))
    return [dict(r) | {"url": f"/api/assets/{r['id']}" if r["status"] == "done" else None} for r in rows]

# ---- admin ----
@app.get("/api/admin/users")
def a_users(a=Depends(admin_user)):
    return [dict(r) | {"credits": db_balance(r["id"])} for r in db_q("SELECT id,email,role,plan,status,created_at FROM users ORDER BY id DESC LIMIT 500")]

class Adjust(BaseModel):
    user_id: int
    delta: int = Field(ge=-100000, le=100000)

@app.post("/api/admin/credits")
def a_credits(b: Adjust, a=Depends(admin_user)):
    if not db_q("SELECT 1 FROM users WHERE id=?", (b.user_id,), one=True): raise HTTPException(404, "no such user")
    db_x("INSERT INTO credit_ledger(user_id,delta,reason) VALUES(?,?,?)", (b.user_id, b.delta, "admin_adjust"))
    db_x("INSERT INTO audit_log(admin_id,action,detail) VALUES(?,?,?)", (a["id"], "credits", f"user {b.user_id} {b.delta:+d}"))
    return {"balance": db_balance(b.user_id)}

class Setting(BaseModel):
    key: str
    value: str = Field(max_length=100)

@app.post("/api/admin/settings")
def a_settings(s: Setting, a=Depends(admin_user)):
    if s.key not in ("image_credit_cost", "global_daily_image_cap", "signups_open"): raise HTTPException(400, "unknown setting")
    if not s.value.isdigit(): raise HTTPException(400, "number required")
    db_x("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (s.key, s.value))
    db_x("INSERT INTO audit_log(admin_id,action,detail) VALUES(?,?,?)", (a["id"], "setting", f"{s.key}={s.value}"))
    return {"ok": True}

@app.get("/api/admin/overview")
def a_overview(a=Depends(admin_user)):
    return {"users": db_q("SELECT COUNT(*) n FROM users", one=True)["n"],
            "images_today": global_today(),
            "failed_today": db_q("SELECT COUNT(*) n FROM tasks WHERE status='failed' AND created_at>=?", (now()[:10],), one=True)["n"],
            "settings": {r["key"]: r["value"] for r in db_q("SELECT * FROM settings")},
            "providers": [{"name": p.name, "configured": p.available()} for p in IMAGE_PROVIDERS],
            "audit": [dict(r) for r in db_q("SELECT * FROM audit_log ORDER BY id DESC LIMIT 20")]}

@app.get("/")
def index(): return HTMLResponse(INDEX_HTML)

# ---------- UI ----------
INDEX_HTML = """<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI Studio</title>
<style>
:root{--bg:#0f0e13;--card:#1a1822;--line:#2d2a3a;--gold:#d4af37;--txt:#f3f0e8;--mut:#9a95a8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font-family:system-ui,"Segoe UI",Tahoma,sans-serif}
header{display:flex;justify-content:space-between;align-items:center;padding:14px 18px;border-bottom:1px solid var(--line)}
h1{font-size:18px;margin:0;color:var(--gold)}main{max-width:900px;margin:0 auto;padding:18px}
.card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin-bottom:16px}
input,textarea,select{width:100%;background:#0f0e13;color:var(--txt);border:1px solid var(--line);border-radius:10px;padding:10px;font:inherit;margin:6px 0}
button{background:var(--gold);color:#111;border:0;border-radius:10px;padding:10px 16px;font:inherit;font-weight:600;cursor:pointer}
button.ghost{background:transparent;color:var(--txt);border:1px solid var(--line)}button:disabled{opacity:.5}
.tabs{display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap}.msg{color:var(--mut);min-height:20px}.err{color:#ff8a8a}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.grid figure{margin:0;background:#0f0e13;border-radius:10px;overflow:hidden;border:1px solid var(--line)}
.grid img{width:100%;display:block}.grid figcaption{font-size:12px;color:var(--mut);padding:8px}
table{width:100%;border-collapse:collapse;font-size:14px}td,th{padding:6px;border-bottom:1px solid var(--line);text-align:start}
.hide{display:none}
</style></head>
<body>
<header><h1>AI Studio</h1><div><span id="who"></span> <button class="ghost" id="lang">EN</button> <button class="ghost hide" id="out">خروج</button></div></header>
<main>
<section id="auth" class="card">
  <h2 data-t="signin">تسجيل الدخول / حساب جديد</h2>
  <input id="em" type="email" placeholder="email" autocomplete="email"><input id="pw" type="password" placeholder="password (8+)" autocomplete="current-password">
  <button id="login" data-t="login">دخول</button> <button class="ghost" id="reg" data-t="register">حساب جديد</button>
  <p class="msg" id="amsg"></p>
</section>
<section id="app" class="hide">
  <div class="card"><b id="credits"></b> <span class="msg" id="lim"></span></div>
  <div class="tabs"><button id="t-img">الصور</button><button class="ghost" id="t-vid">الفيديو</button><button class="ghost hide" id="t-adm">الأدمن</button></div>
  <div id="p-img" class="card">
    <textarea id="prompt" rows="3" maxlength="1000" placeholder="صف الصورة (الإنجليزية تعطي نتائج أفضل)"></textarea>
    <select id="size"><option value="1024x1024">1024×1024</option><option value="768x1024">768×1024 (طولي)</option><option value="1024x768">1024×768 (عرضي)</option></select>
    <button id="go">توليد صورة</button><p class="msg" id="gmsg"></p>
  </div>
  <div id="p-vid" class="card hide"><h3>الفيديو</h3><p class="msg" id="vmsg"></p><p>مفيش مزود فيديو متصل. التوليد الحقيقي محتاج API رسمي مدفوع. شوف README.</p></div>
  <div id="p-adm" class="card hide"><h3>الأدمن</h3><pre id="ov" class="msg"></pre>
    <div style="display:flex;gap:8px"><input id="auid" placeholder="user id"><input id="adel" placeholder="credits (+/-)"><button id="acr">تعديل الكريدت</button></div>
    <div style="display:flex;gap:8px"><input id="skey" placeholder="image_credit_cost | global_daily_image_cap | signups_open"><input id="sval" placeholder="value"><button id="aset">حفظ</button></div>
    <table id="utbl"></table><p class="msg" id="admsg"></p></div>
  <h3>أعمالك</h3><div class="grid" id="gal"></div>
</section>
</main>
<script>
const $=id=>document.getElementById(id);
let en=false,me=null;
async function api(p,o){const r=await fetch(p,Object.assign({headers:{'Content-Type':'application/json'}},o));
  let j={};try{j=await r.json()}catch(e){} if(!r.ok){let d=j.detail;if(Array.isArray(d))d=d.map(x=>x.msg||JSON.stringify(x)).join('; ');else if(d&&typeof d==='object')d=JSON.stringify(d);throw new Error(d||('HTTP '+r.status))}return j}
function show(id){['p-img','p-vid','p-adm'].forEach(x=>$(x).classList.toggle('hide',x!==id));
  [['t-img','p-img'],['t-vid','p-vid'],['t-adm','p-adm']].forEach(([b,p])=>$(b).classList.toggle('ghost',p!==id))}
$('t-img').onclick=()=>show('p-img');$('t-vid').onclick=()=>show('p-vid');
$('t-adm').onclick=()=>{show('p-adm');loadAdmin()};
$('lang').onclick=()=>{en=!en;document.documentElement.dir=en?'ltr':'rtl';document.documentElement.lang=en?'en':'ar';$('lang').textContent=en?'AR':'EN';
  $('t-img').textContent=en?'Images':'الصور';$('t-vid').textContent=en?'Video':'الفيديو';$('t-adm').textContent=en?'Admin':'الأدمن';
  $('go').textContent=en?'Generate image':'توليد صورة';$('login').textContent=en?'Sign in':'دخول';$('reg').textContent=en?'Create account':'حساب جديد';
  $('out').textContent=en?'Sign out':'خروج';render()};
async function auth(kind){try{await api('/api/'+kind,{method:'POST',body:JSON.stringify({email:$('em').value,password:$('pw').value})});await boot()}catch(e){$('amsg').textContent=e.message;$('amsg').className='msg err'}}
$('login').onclick=()=>auth('login');$('reg').onclick=()=>auth('register');
$('out').onclick=async()=>{await api('/api/logout',{method:'POST'});location.reload()};
function render(){if(!me)return;$('credits').textContent=(en?'Credits: ':'الرصيد: ')+me.credits;
  $('lim').textContent=(en?' Today: ':' اليوم: ')+me.used_today+'/'+me.daily_limit+(en?' images. Cost per image: ':' صور. تكلفة الصورة: ')+me.image_cost;
  if(!me.capabilities.image)$('gmsg').textContent=en?'No image provider is configured yet.':'مفيش مزود صور متصل. الأدمن لازم يضبط المفاتيح.'}
async function boot(){try{me=await api('/api/me')}catch(e){return}
  $('auth').classList.add('hide');$('app').classList.remove('hide');$('out').classList.remove('hide');$('who').textContent=me.email;
  if(me.role!=='user')$('t-adm').classList.remove('hide');render();loadGal()}
$('go').onclick=async()=>{const [w,h]=$('size').value.split('x').map(Number);$('go').disabled=true;$('gmsg').className='msg';$('gmsg').textContent=en?'Generating...':'جاري التوليد...';
  try{await api('/api/generate/image',{method:'POST',body:JSON.stringify({prompt:$('prompt').value,width:w,height:h})});$('gmsg').textContent=en?'Done':'تم'}
  catch(e){$('gmsg').textContent=e.message;$('gmsg').className='msg err'}
  $('go').disabled=false;me=await api('/api/me');render();loadGal()};
async function loadGal(){const h=await api('/api/history');const g=$('gal');g.replaceChildren();
  h.forEach(t=>{const f=document.createElement('figure');if(t.url){const i=document.createElement('img');i.src=t.url;i.loading='lazy';i.alt=t.prompt;f.appendChild(i)}
    const c=document.createElement('figcaption');c.textContent=t.status+' | '+t.prompt;f.appendChild(c);g.appendChild(f)})}
async function loadAdmin(){try{const o=await api('/api/admin/overview');$('ov').textContent=JSON.stringify(o,null,1);
  const u=await api('/api/admin/users');const t=$('utbl');t.replaceChildren();
  u.forEach(r=>{const tr=document.createElement('tr');[r.id,r.email,r.role,r.credits].forEach(v=>{const td=document.createElement('td');td.textContent=v;tr.appendChild(td)});t.appendChild(tr)})}catch(e){$('admsg').textContent=e.message}}
$('acr').onclick=async()=>{try{const r=await api('/api/admin/credits',{method:'POST',body:JSON.stringify({user_id:+$('auid').value,delta:+$('adel').value})});$('admsg').textContent='balance '+r.balance;loadAdmin()}catch(e){$('admsg').textContent=e.message}};
$('aset').onclick=async()=>{try{await api('/api/admin/settings',{method:'POST',body:JSON.stringify({key:$('skey').value,value:$('sval').value})});$('admsg').textContent='ok';loadAdmin()}catch(e){$('admsg').textContent=e.message}};
boot();
</script></body></html>
"""
