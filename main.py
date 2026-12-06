import os, json, random, time, secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx, jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from bson import ObjectId
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from motor.motor_asyncio import AsyncIOMotorClient
from pydantic import BaseModel
import redis.asyncio as aioredis

BASE = Path(__file__).parent
load_dotenv(BASE / ".env")
SECRET = os.getenv("JWT_SECRET", "dev-secret")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
db = AsyncIOMotorClient(os.getenv("MONGO_URL", "mongodb://localhost:27017")).petalquiz


# ---------- Redis (with an automatic in-memory fallback) ----------
class MemoryRedis:
    """Tiny stand-in for the Redis calls this app uses, so live rooms work
    even when Redis isn't installed. State is lost when the server restarts."""
    def __init__(self): self.d, self.exp = {}, {}
    def _alive(self, k):
        if k in self.exp and self.exp[k] < time.time():
            self.d.pop(k, None); self.exp.pop(k, None)
        return k in self.d
    async def exists(self, k): return int(self._alive(k))
    async def expire(self, k, secs): self.exp[k] = time.time() + secs
    async def delete(self, k): self.d.pop(k, None); self.exp.pop(k, None)
    async def hset(self, k, mapping):
        self._alive(k); self.d.setdefault(k, {}).update({a: str(b) for a, b in mapping.items()})
    async def hget(self, k, f): return self.d.get(k, {}).get(f) if self._alive(k) else None
    async def hgetall(self, k): return dict(self.d[k]) if self._alive(k) else {}
    async def sadd(self, k, v):
        self._alive(k); s = self.d.setdefault(k, set())
        if v in s: return 0
        s.add(v); return 1
    async def zadd(self, k, mapping, nx=False):
        self._alive(k); z = self.d.setdefault(k, {})
        for m, sc in mapping.items():
            if nx and m in z: continue
            z[m] = float(sc)
    async def zincrby(self, k, amt, m):
        self._alive(k); z = self.d.setdefault(k, {}); z[m] = z.get(m, 0) + amt; return z[m]
    async def zrevrange(self, k, a, b, withscores=False):
        z = self.d.get(k, {}) if self._alive(k) else {}
        items = sorted(z.items(), key=lambda x: -x[1])[a:b + 1]
        return items if withscores else [m for m, _ in items]


R = None  # set in lifespan below

@asynccontextmanager
async def lifespan(app):
    global R
    url = os.getenv("REDIS_URL")
    R = None
    if url:
        try:
            client = aioredis.from_url(url, decode_responses=True)
            await client.ping()
            R = client
            print("✔ Connected to Redis")
        except Exception as e:
            print(f"⚠ Redis not reachable ({e}).")
    if R is None:
        R = MemoryRedis()
        print("ℹ Using built-in in-memory store for live rooms (no Redis needed).")
    yield

ph = PasswordHasher()
app = FastAPI(title="PetalQuiz", lifespan=lifespan)
GAPS = [0, 1, 3, 7, 14]  # Leitner boxes 1-5 -> days until the card returns

class Auth(BaseModel): email: str; password: str; name: str = ""
class Gen(BaseModel): topic: str; count: int = 5
class Quiz(BaseModel): title: str; questions: list
class Ans(BaseModel): qi: int; c: int

def uid_from(token):
    if not token: return None
    try: return jwt.decode(token, SECRET, algorithms=["HS256"])["sub"]
    except Exception: return None

def need_user(req: Request):
    u = uid_from(req.cookies.get("token"))
    if not u: raise HTTPException(401, "Please log in")
    return u

def oid(s):
    try: return ObjectId(s)
    except Exception: raise HTTPException(404, "Not found")

# ---------- auth ----------
def login_cookie(res: Response, user_id):
    t = jwt.encode({"sub": user_id, "exp": datetime.now(timezone.utc) + timedelta(days=7)}, SECRET, "HS256")
    res.set_cookie("token", t, httponly=True, samesite="lax", secure=COOKIE_SECURE, max_age=7 * 86400)

@app.post("/api/signup")
async def signup(a: Auth, res: Response):
    email = a.email.strip().lower()
    if len(a.password) < 6: raise HTTPException(400, "Password needs 6+ characters")
    if await db.users.find_one({"email": email}): raise HTTPException(400, "Email already registered")
    name = a.name.strip() or email.split("@")[0]
    r = await db.users.insert_one({"email": email, "name": name, "hash": ph.hash(a.password)})
    login_cookie(res, str(r.inserted_id))
    return {"name": name}

@app.post("/api/login")
async def login(a: Auth, res: Response):
    u = await db.users.find_one({"email": a.email.strip().lower()})
    if not u or "hash" not in u:
        raise HTTPException(400, "Wrong email or password")
    try:
        ph.verify(u["hash"], a.password)
    except (VerifyMismatchError, TypeError):
        raise HTTPException(400, "Wrong email or password")
    login_cookie(res, str(u["_id"]))
    return {"name": u["name"]}

@app.post("/api/logout")
async def logout(res: Response): res.delete_cookie("token"); return {}

@app.get("/api/me")
async def me(req: Request):
    u = uid_from(req.cookies.get("token"))
    doc = await db.users.find_one({"_id": ObjectId(u)}) if u else None
    return {"name": doc["name"]} if doc else {"name": None}

# ---------- AI (Groq cloud) ----------
@app.post("/api/ai/quiz")
async def ai_quiz(g: Gen, req: Request):
    need_user(req)
    key = os.getenv("GROQ_API_KEY")
    if not key: raise HTTPException(500, "Set GROQ_API_KEY in .env")
    n = max(1, min(g.count, 15))
    prompt = (f"Write a {n}-question multiple choice quiz about: {g.topic}. Reply as JSON: "
              '{"title": str, "questions": [{"q": str, "options": [4 strings], "answer": index 0-3, "explanation": str}]}')
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post("https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"), "temperature": 0.6,
                      "response_format": {"type": "json_object"},
                      "messages": [{"role": "user", "content": prompt}]})
    except httpx.HTTPError as e:
        raise HTTPException(502, f"Could not reach Groq: {e}")
    if r.status_code != 200: raise HTTPException(502, "Groq error: " + r.text[:150])
    try:
        return json.loads(r.json()["choices"][0]["message"]["content"])
    except Exception:
        raise HTTPException(502, "AI returned an unreadable answer, please try again")

# ---------- quizzes ----------
@app.post("/api/quizzes")
async def save_quiz(q: Quiz, req: Request):
    u = need_user(req)
    qs = []
    for x in q.questions:
        if not isinstance(x, dict) or not x.get("q"): continue
        opts = x.get("options", [])
        if not isinstance(opts, list) or len(opts) < 2: continue
        try: ans = int(x.get("answer", 0))
        except (TypeError, ValueError): ans = 0
        if not 0 <= ans < len(opts): ans = 0
        qs.append({"q": str(x["q"]), "options": [str(o) for o in opts], "answer": ans,
                   "explanation": str(x.get("explanation", ""))})
    if not qs: raise HTTPException(400, "Add at least one question with 2 options")

    doc = {"owner": u, "title": q.title or "Untitled quiz", "questions": qs}
    for attempt in range(3):  # shareSlug avoids clashes with an old unique index
        doc["shareSlug"] = secrets.token_urlsafe(8 + attempt)
        try:
            r = await db.quizzes.insert_one(doc)
            return {"id": str(r.inserted_id)}
        except Exception as e:
            if "duplicate key" in str(e).lower() and attempt < 2:
                doc.pop("_id", None); continue
            raise HTTPException(500, f"Failed to save quiz: {e}")

@app.get("/api/quizzes")
async def mine(req: Request):
    u = need_user(req)
    return [{"id": str(d["_id"]), "title": d["title"], "n": len(d["questions"])}
            async for d in db.quizzes.find({"owner": u}).sort("_id", -1)]

@app.get("/api/quizzes/{qid}")
async def get_quiz(qid: str):  # public: powers share links, answers are hidden
    d = await db.quizzes.find_one({"_id": oid(qid)})
    if not d: raise HTTPException(404, "Quiz not found")
    return {"id": qid, "title": d["title"],
            "items": [{"quiz": qid, "qi": i, "q": x["q"], "options": x["options"]} for i, x in enumerate(d["questions"])]}

@app.post("/api/quizzes/{qid}/answer")
async def answer(qid: str, a: Ans, req: Request):
    d = await db.quizzes.find_one({"_id": oid(qid)})
    if not d or not 0 <= a.qi < len(d["questions"]): raise HTTPException(404, "Not found")
    q = d["questions"][a.qi]; ok = a.c == q["answer"]
    u = uid_from(req.cookies.get("token"))
    if u:  # Leitner: wrong -> box 1 (returns now); right -> up a box, longer gap
        card = await db.cards.find_one({"user": u, "quiz": qid, "qi": a.qi})
        if not ok: box = 1
        elif card: box = min(5, card["box"] + 1)
        else: box = None  # right first time: no card needed
        if box:
            due = datetime.now(timezone.utc) + timedelta(days=GAPS[box - 1])
            await db.cards.update_one({"user": u, "quiz": qid, "qi": a.qi}, {"$set": {"box": box, "due": due}}, upsert=True)
    return {"ok": ok, "answer": q["answer"], "explanation": q.get("explanation", "")}

@app.get("/api/review")
async def review(req: Request):
    u = need_user(req); items = []
    async for c in db.cards.find({"user": u, "due": {"$lte": datetime.now(timezone.utc)}}).limit(20):
        try: d = await db.quizzes.find_one({"_id": ObjectId(c["quiz"])})
        except Exception: continue
        if d and c["qi"] < len(d["questions"]):
            x = d["questions"][c["qi"]]
            items.append({"quiz": c["quiz"], "qi": c["qi"], "q": x["q"], "options": x["options"]})
    return {"title": "Review: questions to remember", "items": items}

# ---------- live rooms (state in Redis or the in-memory fallback, sockets in memory) ----------
@app.post("/api/rooms/{qid}")
async def make_room(qid: str, req: Request):
    u = need_user(req)
    d = await db.quizzes.find_one({"_id": oid(qid)})
    if not d: raise HTTPException(404, "Quiz not found")
    while True:
        code = f"{random.randint(0, 999999):06d}"
        if not await R.exists(f"room:{code}"): break
    await R.hset(f"room:{code}", mapping={"host": u, "idx": -1, "start": 0, "quiz": json.dumps(d["questions"])})
    await R.expire(f"room:{code}", 6 * 3600)
    return {"code": code}

conns = {}  # code -> {ws: (name, is_host)}
async def bcast(code, msg):
    for ws in list(conns.get(code, {})):
        try: await ws.send_json(msg)
        except Exception: conns[code].pop(ws, None)

async def board(code):
    return [{"n": n, "s": int(s)} for n, s in await R.zrevrange(f"scores:{code}", 0, 9, withscores=True)]

async def roster(code):
    await bcast(code, {"t": "players", "p": [n for n, h in conns.get(code, {}).values()]})

@app.websocket("/ws/{code}")
async def room_ws(ws: WebSocket, code: str, name: str = "Guest", host: int = 0):
    await ws.accept()
    room = await R.hgetall(f"room:{code}")
    if not room:
        await ws.send_json({"t": "err", "m": "Room not found. Check the code."})
        return await ws.close()
    qs = json.loads(room["quiz"])
    # Host only if the client asked to host AND the login cookie owns the room.
    # (Without the flag, opening a second tab while logged in would join as host.)
    is_host = bool(host) and uid_from(ws.cookies.get("token")) == room["host"]
    name = (name or "Guest")[:20]
    conns.setdefault(code, {})[ws] = (name, is_host)
    # Allow host to participate in scoring too
    await R.zadd(f"scores:{code}", {name: 0}, nx=True)
    await ws.send_json({"t": "hello", "host": is_host})
    await roster(code)
    try:
        while True:
            m = await ws.receive_json()
            t = m.get("t")
            idx = int(await R.hget(f"room:{code}", "idx"))
            if is_host and t == "next":
                idx += 1
                if idx >= len(qs):
                    await bcast(code, {"t": "end", "lb": await board(code)}); continue
                await R.hset(f"room:{code}", mapping={"idx": idx, "start": time.time()})
                await R.delete(f"ans:{code}")
                await bcast(code, {"t": "q", "i": idx, "n": len(qs), "q": qs[idx]["q"], "o": qs[idx]["options"]})
            elif is_host and t == "reveal" and idx >= 0:
                q = qs[idx]
                await bcast(code, {"t": "reveal", "a": q["answer"], "e": q.get("explanation", ""), "lb": await board(code)})
            elif t == "answer" and idx >= 0:
                if await R.sadd(f"ans:{code}", name) == 0: continue
                if m.get("c") == qs[idx]["answer"]:
                    el = time.time() - float(await R.hget(f"room:{code}", "start"))
                    await R.zincrby(f"scores:{code}", int(100 + max(0, 100 - el * 5)), name)
                await ws.send_json({"t": "locked"})
    except WebSocketDisconnect:
        pass
    finally:
        conns.get(code, {}).pop(ws, None)
        if code in conns: await roster(code)

@app.get("/")
async def index(): return FileResponse(BASE / "static" / "index.html")
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
