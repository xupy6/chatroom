from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import random
import re
import uuid
import sqlite3
import time
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("CHAT_DB", str(BASE_DIR / "data" / "chat.db")))
SECRET = os.getenv("CHAT_SECRET", "change-me")
DAILY_AGENT_LIMIT = int(os.getenv("DAILY_AGENT_LIMIT", "1"))
MAX_ROOMS = int(os.getenv("MAX_ROOMS_PER_USER", "3"))
STICKER_DIR = BASE_DIR / "static" / "stickers"
STICKER_MAP = BASE_DIR / "static" / "stickers.json"
DEEPSEEK_KEY = os.getenv("DEEPSEEK_API_KEY", "")
ADMIN_USER = os.getenv("ADMIN_USER", "admin")

STICKERS: list[dict[str, str]] = []
if STICKER_MAP.exists():
    STICKERS = json.loads(STICKER_MAP.read_text(encoding="utf-8"))
STICKER_NAMES = [item["name"] for item in STICKERS]
STICKER_URL = {item["name"]: f"/stickers/{item['id']}.png" for item in STICKERS}

app = FastAPI(title="xupy chat")


# ---------------- db ----------------
def db() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with closing(db()) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                nickname TEXT NOT NULL,
                avatar TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                created_day TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                owner_id INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                sender_type TEXT NOT NULL,
                sender_id INTEGER,
                sender_name TEXT NOT NULL,
                avatar TEXT DEFAULT '',
                text TEXT DEFAULT '',
                sticker TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS room_members (
                room_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                PRIMARY KEY (room_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS room_agents (
                room_id INTEGER NOT NULL,
                agent_id INTEGER NOT NULL,
                PRIMARY KEY (room_id, agent_id)
            );
            CREATE TABLE IF NOT EXISTS agents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                style TEXT NOT NULL,
                created_at TEXT NOT NULL,
                created_day TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS games (
                room_id INTEGER PRIMARY KEY,
                state TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        conn.commit()
        _migrate_rooms(conn)
        _migrate_columns(conn)
        _ensure_world_room(conn)


def _migrate_rooms(conn: sqlite3.Connection) -> None:
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(rooms)")}
    if "code" not in columns:
        conn.execute("ALTER TABLE rooms ADD COLUMN code TEXT")
    if "is_public" not in columns:
        conn.execute("ALTER TABLE rooms ADD COLUMN is_public INTEGER NOT NULL DEFAULT 1")
    conn.commit()


def _migrate_columns(conn: sqlite3.Connection) -> None:
    user_cols = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
    if "is_admin" not in user_cols:
        conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
    msg_cols = {row["name"] for row in conn.execute("PRAGMA table_info(messages)")}
    if "image" not in msg_cols:
        conn.execute("ALTER TABLE messages ADD COLUMN image TEXT DEFAULT ''")
    conn.commit()


def _ensure_world_room(conn: sqlite3.Connection) -> None:
    row = conn.execute("SELECT id FROM rooms WHERE id = 1").fetchone()
    if not row:
        conn.execute(
            "INSERT INTO rooms (id, name, owner_id, created_at, code, is_public) VALUES (1, '世界聊天室', 0, ?, NULL, 1)",
            (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),),
        )
        conn.commit()


# ---------------- auth ----------------
def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or base64.b16encode(os.urandom(16)).decode()
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 120_000)
    return f"pbkdf2$120000${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, _, salt, _ = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt), stored)


def sign(payload: bytes) -> str:
    return hmac.new(SECRET.encode(), payload, hashlib.sha256).hexdigest()


def issue_token(user_id: int) -> str:
    body = base64.urlsafe_b64encode(
        json.dumps({"u": user_id, "exp": int(time.time()) + 86400 * 30}).encode()
    ).decode().rstrip("=")
    return f"{body}.{sign(body.encode())}"


def verify_token(token: str) -> int | None:
    try:
        body, signature = token.split(".", 1)
        if not hmac.compare_digest(sign(body.encode()), signature):
            return None
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if int(data.get("exp", 0)) < time.time():
            return None
        return int(data["u"])
    except Exception:
        return None


def current_user(authorization: str | None = Header(default=None)) -> sqlite3.Row:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "请先登录")
    user_id = verify_token(authorization.split(" ", 1)[1].strip())
    if not user_id:
        raise HTTPException(401, "登录已失效")
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        raise HTTPException(401, "用户不存在")
    return row


def public_user(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "username": row["username"],
        "nickname": row["nickname"],
        "avatar": row["avatar"] or row["nickname"][:1].upper(),
        "is_admin": bool(row["is_admin"]) if "is_admin" in row.keys() else False,
    }


def is_admin(row: sqlite3.Row) -> bool:
    try:
        return bool(row["is_admin"])
    except Exception:
        return False


def require_admin(user: sqlite3.Row = Depends(current_user)) -> sqlite3.Row:
    if not is_admin(user):
        raise HTTPException(403, "需要管理员权限")
    return user


def validate_credentials(username: str, password: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_]{6,32}", username):
        raise HTTPException(400, "用户名需 6-32 位英文字母/数字/下划线")
    if not re.fullmatch(r"[A-Za-z0-9_]{6,64}", password):
        raise HTTPException(400, "密码需 6 位以上英文字符/数字")


class RegisterIn(BaseModel):
    username: str
    password: str
    nickname: str = ""
    avatar: str = ""


class LoginIn(BaseModel):
    username: str
    password: str


class ProfileIn(BaseModel):
    nickname: str = ""
    avatar: str = ""


class RoomIn(BaseModel):
    name: str
    code: str = ""


class JoinIn(BaseModel):
    code: str


class AgentIn(BaseModel):
    name: str
    style: str


@app.on_event("startup")
async def _startup() -> None:
    init_db()


@app.post("/api/register")
async def register(payload: RegisterIn) -> dict[str, Any]:
    validate_credentials(payload.username, payload.password)
    nickname = (payload.nickname or payload.username)[:20]
    avatar = (payload.avatar or "")[:8]
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with closing(db()) as conn:
        if conn.execute("SELECT 1 FROM users WHERE username = ?", (payload.username,)).fetchone():
            raise HTTPException(409, "用户名已存在")
        first_user = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        admin_names = {name.strip() for name in ADMIN_USER.split(",") if name.strip()}
        conn.execute(
            "INSERT INTO users (username, password_hash, nickname, avatar, created_at, created_day, is_admin) VALUES (?,?,?,?,?,?,?)",
            (
                payload.username,
                hash_password(payload.password),
                nickname,
                avatar,
                now,
                date.today().isoformat(),
                1 if (first_user or payload.username in admin_names) else 0,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE username = ?", (payload.username,)).fetchone()
    return {"token": issue_token(row["id"]), "user": public_user(row)}


@app.post("/api/login")
async def login(payload: LoginIn) -> dict[str, Any]:
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ?", (payload.username,)).fetchone()
    if not row or not verify_password(payload.password, row["password_hash"]):
        raise HTTPException(401, "用户名或密码不正确")
    return {"token": issue_token(row["id"]), "user": public_user(row)}


@app.get("/api/me")
async def me(user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    return {"user": public_user(user)}


@app.post("/api/profile")
async def update_profile(payload: ProfileIn, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    nickname = (payload.nickname or user["nickname"]).strip()[:20]
    avatar = (payload.avatar or "")[:8]
    with closing(db()) as conn:
        conn.execute("UPDATE users SET nickname = ?, avatar = ? WHERE id = ?", (nickname, avatar, user["id"]))
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
    return {"user": public_user(row)}


# ---------------- rooms ----------------
@app.get("/api/rooms")
async def list_rooms(user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with closing(db()) as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT r.* FROM rooms r
            LEFT JOIN room_members m ON m.room_id = r.id AND m.user_id = ?
            WHERE r.id = 1 OR r.is_public = 1 OR r.owner_id = ? OR m.user_id IS NOT NULL
            ORDER BY (r.id = 1) DESC, r.id DESC
            """,
            (user["id"], user["id"]),
        ).fetchall()
    rooms = [
        {
            "id": room["id"],
            "name": room["name"],
            "owner_id": room["owner_id"],
            "is_owner": room["owner_id"] == user["id"],
            "is_public": bool(room["is_public"]),
            "world": room["id"] == 1,
            "members": len(hub.presence(room["id"])),
        }
        for room in rows
    ]
    return {"rooms": rooms, "max_rooms": MAX_ROOMS, "my_rooms": count_my_rooms(user["id"])}


def count_my_rooms(user_id: int) -> int:
    with closing(db()) as conn:
        return int(conn.execute("SELECT COUNT(*) FROM rooms WHERE owner_id = ?", (user_id,)).fetchone()[0])


@app.post("/api/rooms/join")
async def join_room(payload: JoinIn, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    code = payload.code.strip()
    if not code:
        raise HTTPException(400, "请输入房间号")
    with closing(db()) as conn:
        room = conn.execute("SELECT * FROM rooms WHERE code = ?", (code,)).fetchone()
        if not room:
            raise HTTPException(404, "房间号不存在")
        conn.execute("INSERT OR IGNORE INTO room_members (room_id, user_id) VALUES (?,?)", (room["id"], user["id"]))
        conn.commit()
    return {
        "room": {
            "id": room["id"],
            "name": room["name"],
            "owner_id": room["owner_id"],
            "is_owner": room["owner_id"] == user["id"],
            "is_public": False,
            "world": False,
            "members": len(hub.presence(room["id"])),
        }
    }


@app.post("/api/rooms")
async def create_room(payload: RoomIn, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    name = payload.name.strip()[:24]
    code = payload.code.strip()[:12]
    if not name:
        raise HTTPException(400, "房间名不能为空")
    if code and not re.fullmatch(r"[0-9A-Za-z]{4,12}", code):
        raise HTTPException(400, "房间号需 4-12 位字母或数字")
    if count_my_rooms(user["id"]) >= MAX_ROOMS:
        raise HTTPException(429, f"每人最多创建 {MAX_ROOMS} 个聊天室")

    with closing(db()) as conn:
        if code and conn.execute("SELECT 1 FROM rooms WHERE code = ?", (code,)).fetchone():
            raise HTTPException(409, "房间号已被占用")
        cur = conn.execute(
            "INSERT INTO rooms (name, owner_id, created_at, code, is_public) VALUES (?,?,?,?,?)",
            (
                name,
                user["id"],
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                code or None,
                0 if code else 1,
            ),
        )
        conn.commit()
        room_id = cur.lastrowid
        conn.execute("INSERT OR IGNORE INTO room_members (room_id, user_id) VALUES (?,?)", (room_id, user["id"]))
        conn.commit()
    return {
        "room": {
            "id": room_id,
            "name": name,
            "owner_id": user["id"],
            "is_owner": True,
            "is_public": not code,
            "world": False,
            "members": 0,
            "code": code,
        }
    }


@app.get("/api/rooms/{room_id}/messages")
async def room_messages(room_id: int, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT * FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT 100", (room_id,)
        ).fetchall()
        agents = conn.execute("SELECT * FROM agents").fetchall()
    messages = [dict(row) for row in reversed(rows)]
    for message in messages:
        if message.get("sticker"):
            message["sticker"] = STICKER_URL.get(message["sticker"], message["sticker"])
    return {
        "messages": messages,
        "agents": [{"id": a["id"], "name": a["name"], "style": a["style"]} for a in agents],
    }


# ---------------- agents ----------------
@app.get("/api/agents")
async def list_agents(user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with closing(db()) as conn:
        rows = conn.execute("SELECT * FROM agents WHERE owner_id = ? ORDER BY id DESC", (user["id"],)).fetchall()
        today = conn.execute(
            "SELECT COUNT(*) FROM agents WHERE owner_id = ? AND created_day = ?",
            (user["id"], date.today().isoformat()),
        ).fetchone()[0]
    return {
        "agents": [{"id": r["id"], "name": r["name"], "style": r["style"]} for r in rows],
        "can_create_today": today < DAILY_AGENT_LIMIT,
        "daily_limit": DAILY_AGENT_LIMIT,
    }


@app.post("/api/agents")
async def create_agent(payload: AgentIn, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    name = payload.name.strip()[:12]
    style = payload.style.strip()[:300]
    if not name:
        raise HTTPException(400, "给 Agent 起个名字")
    with closing(db()) as conn:
        today = conn.execute(
            "SELECT COUNT(*) FROM agents WHERE owner_id = ? AND created_day = ?",
            (user["id"], date.today().isoformat()),
        ).fetchone()[0]
        if today >= DAILY_AGENT_LIMIT and not is_admin(user):
            raise HTTPException(429, f"每天最多创建 {DAILY_AGENT_LIMIT} 个 Agent")
        conn.execute(
            "INSERT INTO agents (owner_id, name, style, created_at, created_day) VALUES (?,?,?,?,?)",
            (
                user["id"],
                name,
                style,
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                date.today().isoformat(),
            ),
        )
        conn.commit()
    return {"ok": True}


# ---------------- room agents ----------------
class RoomAgentIn(BaseModel):
    agent_id: int


@app.get("/api/rooms/{room_id}/agents")
async def room_agents(room_id: int, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with closing(db()) as conn:
        rows = conn.execute(
            "SELECT a.* FROM agents a JOIN room_agents ra ON ra.agent_id = a.id WHERE ra.room_id = ?",
            (room_id,),
        ).fetchall()
    return {"agents": [{"id": r["id"], "name": r["name"], "style": r["style"], "owner_id": r["owner_id"]} for r in rows]}


@app.post("/api/rooms/{room_id}/agents")
async def add_room_agent(room_id: int, payload: RoomAgentIn, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with closing(db()) as conn:
        room = conn.execute("SELECT * FROM rooms WHERE id = ?", (room_id,)).fetchone()
        if not room:
            raise HTTPException(404, "房间不存在")
        agent = conn.execute("SELECT * FROM agents WHERE id = ?", (payload.agent_id,)).fetchone()
        if not agent:
            raise HTTPException(404, "Agent 不存在")
        if not is_admin(user) and agent["owner_id"] != user["id"]:
            raise HTTPException(403, "只能添加自己的 Agent")
        exists = conn.execute(
            "SELECT 1 FROM room_agents WHERE room_id = ? AND agent_id = ?", (room_id, payload.agent_id)
        ).fetchone()
        conn.execute("INSERT OR IGNORE INTO room_agents (room_id, agent_id) VALUES (?,?)", (room_id, payload.agent_id))
        conn.commit()

    if not exists:
        await _bot_greeting(room_id, agent)
    return {"ok": True}


async def _bot_greeting(room_id: int, agent: sqlite3.Row) -> None:
    """Bot 进群后自动发一条打招呼消息（保存在房间里，之后常驻）。"""
    import random as _random

    name = agent["name"]
    style = (agent["style"] or "").strip()
    openers = [
        f"大家好，我是{name}，刚进群，多多关照。",
        f"{name} 来了，以后就在这儿聊天啦。",
        f"嗨，我是{name}，有什么想聊的直接 @ 我。",
    ]
    text = _random.choice(openers)
    if style:
        text += f"（{style[:20]}）" if _random.random() < 0.35 else ""
    sticker_name = _random.choice(STICKER_NAMES[:20]) if STICKER_NAMES else ""
    if sticker_name and _random.random() < 0.6:
        text = f"{text} [e:{sticker_name}]"

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with closing(db()) as conn:
        cur = conn.execute(
            "INSERT INTO messages (room_id, sender_type, sender_id, sender_name, avatar, text, sticker, created_at) "
            "VALUES (?, 'agent', ?, ?, ?, ?, '', ?)",
            (room_id, agent["id"], name, name[:1].upper(), text, now),
        )
        conn.commit()
        message_id = cur.lastrowid

    await hub.broadcast(
        room_id,
        {
            "type": "msg",
            "id": message_id,
            "sender_type": "agent",
            "sender_name": name,
            "avatar": name[:1].upper(),
            "text": text,
            "sticker": "",
            "created_at": now,
        },
    )


@app.delete("/api/rooms/{room_id}/agents/{agent_id}")
async def remove_room_agent(room_id: int, agent_id: int, user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    with closing(db()) as conn:
        conn.execute("DELETE FROM room_agents WHERE room_id = ? AND agent_id = ?", (room_id, agent_id))
        conn.commit()
    return {"ok": True}


# ---------------- uploads ----------------
UPLOAD_DIR = Path(os.getenv("UPLOAD_DIR", str(BASE_DIR / "data" / "uploads")))
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


@app.post("/api/upload")
async def upload_image(file: UploadFile = File(...), user: sqlite3.Row = Depends(current_user)) -> dict[str, Any]:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
        raise HTTPException(400, "只支持 png/jpg/gif/webp")
    data = await file.read()
    await file.close()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "图片不能超过 5MB")
    name = f"{uuid.uuid4().hex}{suffix}"
    (UPLOAD_DIR / name).write_bytes(data)
    return {"url": f"/api/uploads/{name}"}


@app.get("/api/uploads/{name}")
async def serve_upload(name: str) -> FileResponse:
    path = (UPLOAD_DIR / os.path.basename(name)).resolve()
    if not path.is_file() or not str(path).startswith(str(UPLOAD_DIR)):
        raise HTTPException(404, "文件不存在")
    return FileResponse(path)


# ---------------- admin ----------------
@app.get("/api/admin/overview")
async def admin_overview(user: sqlite3.Row = Depends(require_admin)) -> dict[str, Any]:
    with closing(db()) as conn:
        rooms = conn.execute(
            "SELECT r.id, r.name, r.owner_id, COUNT(m.id) AS messages FROM rooms r "
            "LEFT JOIN messages m ON m.room_id = r.id GROUP BY r.id ORDER BY r.id"
        ).fetchall()
        users = conn.execute(
            "SELECT u.id, u.username, u.nickname, u.is_admin, u.created_day, "
            "(SELECT COUNT(*) FROM messages m WHERE m.sender_id = u.id AND m.sender_type='user') AS messages "
            "FROM users u ORDER BY u.id"
        ).fetchall()
    return {
        "rooms": [dict(r) for r in rooms],
        "users": [dict(u) for u in users],
    }


@app.delete("/api/admin/rooms/{room_id}/messages")
async def admin_clear_room(room_id: int, user: sqlite3.Row = Depends(require_admin)) -> dict[str, Any]:
    with closing(db()) as conn:
        conn.execute("DELETE FROM messages WHERE room_id = ?", (room_id,))
        conn.commit()
    await hub.broadcast(room_id, {"type": "cleared"})
    return {"ok": True}


@app.delete("/api/admin/users/{user_id}")
async def admin_delete_user(user_id: int, user: sqlite3.Row = Depends(require_admin)) -> dict[str, Any]:
    if user_id == user["id"]:
        raise HTTPException(400, "不能删除自己")
    with closing(db()) as conn:
        conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.execute("DELETE FROM agents WHERE owner_id = ?", (user_id,))
        conn.execute("DELETE FROM room_members WHERE user_id = ?", (user_id,))
        conn.execute("DELETE FROM messages WHERE sender_id = ? AND sender_type = 'user'", (user_id,))
        conn.execute("DELETE FROM rooms WHERE owner_id = ? AND id != 1", (user_id,))
        conn.commit()
    return {"ok": True}


# ---------------- websocket hub ----------------
class Hub:
    def __init__(self) -> None:
        self.rooms: dict[int, dict[int, WebSocket]] = {}
        self.users: dict[int, tuple[int, dict[str, Any]]] = {}

    async def join(self, room_id: int, user_id: int, ws: WebSocket, profile: dict[str, Any]) -> None:
        self.rooms.setdefault(room_id, {})[user_id] = ws
        self.users[user_id] = (room_id, profile)
        await self.broadcast(room_id, {"type": "presence", "users": self.presence(room_id)})

    async def leave(self, room_id: int, user_id: int) -> None:
        self.rooms.get(room_id, {}).pop(user_id, None)
        self.users.pop(user_id, None)
        await self.broadcast(room_id, {"type": "presence", "users": self.presence(room_id)})

    def presence(self, room_id: int) -> list[dict[str, Any]]:
        return [
            profile
            for uid, (rid, profile) in self.users.items()
            if rid == room_id
        ]

    async def broadcast(self, room_id: int, payload: dict[str, Any]) -> None:
        peers = list(self.rooms.get(room_id, {}).values())
        dead = []
        for ws in peers:
            try:
                await ws.send_text(json.dumps(payload, ensure_ascii=False))
            except Exception:
                dead.append(ws)
        for ws in dead:
            for uid, (rid, _) in list(self.users.items()):
                if rid == room_id and self.rooms.get(room_id, {}).get(uid) is ws:
                    self.rooms[room_id].pop(uid, None)


hub = Hub()


def room_state(room_id: int) -> dict[str, Any] | None:
    with closing(db()) as conn:
        row = conn.execute("SELECT state FROM games WHERE room_id = ?", (room_id,)).fetchone()
    return json.loads(row["state"]) if row else None


def save_room_state(room_id: int, state: dict[str, Any]) -> None:
    with closing(db()) as conn:
        conn.execute(
            "INSERT INTO games (room_id, state, updated_at) VALUES (?,?,?) "
            "ON CONFLICT(room_id) DO UPDATE SET state = excluded.state, updated_at = excluded.updated_at",
            (room_id, json.dumps(state, ensure_ascii=False), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
        )
        conn.commit()


def agent_reply(agent_name: str, style: str, text: str, history: list[dict[str, Any]]) -> dict[str, str]:
    if not DEEPSEEK_KEY:
        return {"reply": "（还没配置 DeepSeek Key，AI 暂时说不了话）", "sticker": ""}
    try:
        from langchain_deepseek import ChatDeepSeek
        from langchain_core.messages import HumanMessage, SystemMessage
    except Exception:
        return {"reply": "（AI 依赖未安装）", "sticker": ""}

    system = (
        f"你是聊天室里的 AI 成员，名字叫「{agent_name}」。人设与说话风格：{style or '自然、简短、像朋友一样'}。\n"
        "用简体中文，回复简短口语化，1-2 句。\n"
        f"表情包要用行内标记 [e:名字] 写在句子里，可以放在任意位置、也可以用多个。\n"
        f"可用表情包名字：{'、'.join(STICKER_NAMES)}。\n"
        '只返回 JSON：{"reply": "带 [e:名字] 标记的话"}'
    )
    payload = {"recent": history[-12:], "user_message": text}
    llm = ChatDeepSeek(model="deepseek-chat", temperature=0.8, api_key=DEEPSEEK_KEY)
    response = llm.invoke([SystemMessage(content=system), HumanMessage(content=json.dumps(payload, ensure_ascii=False))])
    content = getattr(response, "content", response)
    if isinstance(content, list):
        content = "".join(str(p) for p in content)
    raw = str(content).strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*", "", raw)
        raw = re.sub(r"```\s*$", "", raw).strip()
    try:
        data = json.loads(raw)
        return {"reply": str(data.get("reply", "")).strip(), "sticker": str(data.get("sticker", "")).strip()}
    except Exception:
        return {"reply": raw, "sticker": ""}


@app.websocket("/ws/room/{room_id}")
async def room_socket(ws: WebSocket, room_id: int, token: str = Query(default="")) -> None:
    user_id = verify_token(token) if token else None
    if not user_id:
        await ws.close(code=4401)
        return
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        await ws.close(code=4401)
        return

    profile = {"id": row["id"], "name": row["nickname"], "avatar": row["avatar"] or row["nickname"][:1].upper()}
    await ws.accept()
    await hub.join(room_id, user_id, ws, profile)
    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue

            kind = data.get("type")
            if kind == "msg":
                text = str(data.get("text", ""))[:1000]
                sticker = str(data.get("sticker", ""))[:40]
                image = str(data.get("image", ""))[:200]
                if not text.strip() and not sticker and not image:
                    continue
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                with closing(db()) as conn:
                    cur = conn.execute(
                        "INSERT INTO messages (room_id, sender_type, sender_id, sender_name, avatar, text, sticker, image, created_at) "
                        "VALUES (?, 'user', ?, ?, ?, ?, ?, ?, ?)",
                        (room_id, user_id, profile["name"], profile["avatar"], text, sticker, image, now),
                    )
                    conn.commit()
                    message_id = cur.lastrowid
                await hub.broadcast(
                    room_id,
                    {
                        "type": "msg",
                        "id": message_id,
                        "sender_type": "user",
                        "sender_name": profile["name"],
                        "avatar": profile["avatar"],
                        "text": text,
                        "sticker": STICKER_URL.get(sticker, ""),
                        "image": image,
                        "created_at": now,
                    },
                )
                await maybe_agent_reply(room_id, text)
            elif kind == "profile":
                name = str(data.get("name", profile["name"]))[:20]
                profile = {"id": user_id, "name": name, "avatar": str(data.get("avatar", profile["avatar"]))[:8]}
                hub.users[user_id] = (room_id, profile)
                await hub.broadcast(room_id, {"type": "presence", "users": hub.presence(room_id)})
    except WebSocketDisconnect:
        await hub.leave(room_id, user_id)
    except Exception:
        await hub.leave(room_id, user_id)


async def maybe_agent_reply(room_id: int, text: str) -> None:
    """房间里的 Bot：被 @ 必须回；没被 @ 则各自按概率决定要不要接话。"""
    import random as _random

    with closing(db()) as conn:
        agents = conn.execute(
            "SELECT a.* FROM agents a JOIN room_agents ra ON ra.agent_id = a.id WHERE ra.room_id = ?",
            (room_id,),
        ).fetchall()
        history = conn.execute(
            "SELECT sender_name, text FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT 12", (room_id,)
        ).fetchall()

    if not agents:
        return

    mentioned = [a for a in agents if f"@{a['name']}" in text]
    if mentioned:
        chosen = mentioned[0]
    else:
        # 每条消息最多一个 Bot 接话，30% 概率，避免刷屏
        candidates = [a for a in agents if _random.random() < 0.3]
        if not candidates:
            return
        chosen = _random.choice(candidates)

    agent = chosen
    await hub.broadcast(room_id, {"type": "typing", "name": agent["name"]})
    try:
        result = await run_in_threadpool(
            agent_reply,
            agent["name"],
            agent["style"],
            text,
            [{"name": h["sender_name"], "text": h["text"]} for h in reversed(history)],
        )
    except Exception:
        result = {"reply": "", "sticker": ""}

    reply_text = (result.get("reply") or "").strip()
    sticker = result.get("sticker", "")
    if sticker not in STICKER_URL:
        sticker = ""
    if not reply_text and not sticker:
        return

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with closing(db()) as conn:
        cur = conn.execute(
            "INSERT INTO messages (room_id, sender_type, sender_id, sender_name, avatar, text, sticker, created_at) "
            "VALUES (?, 'agent', ?, ?, ?, ?, ?, ?)",
            (room_id, agent["id"], agent["name"], agent["name"][:1].upper(), reply_text, sticker, now),
        )
        conn.commit()
        message_id = cur.lastrowid
    await hub.broadcast(
        room_id,
        {
            "type": "msg",
            "id": message_id,
            "sender_type": "agent",
            "sender_name": agent["name"],
            "avatar": agent["name"][:1].upper(),
            "text": reply_text,
            "sticker": STICKER_URL.get(sticker, ""),
            "created_at": now,
        },
    )


@app.websocket("/ws/room/{room_id}")
async def room_socket(ws: WebSocket, room_id: int, token: str = Query(default="")) -> None:
    user_id = verify_token(token) if token else None
    if not user_id:
        await ws.close(code=4401)
        return
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if not row:
        await ws.close(code=4401)
        return

    profile = {"id": row["id"], "name": row["nickname"], "avatar": row["avatar"] or row["nickname"][:1].upper()}
    await ws.accept()
    await hub.join(room_id, user_id, ws, profile)
    try:
        while True:
            raw = await ws.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue

            kind = data.get("type")
            if kind == "msg":
                text = str(data.get("text", ""))[:1000]
                sticker = str(data.get("sticker", ""))[:40]
                image = str(data.get("image", ""))[:200]
                if not text.strip() and not sticker and not image:
                    continue
                now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                with closing(db()) as conn:
                    cur = conn.execute(
                        "INSERT INTO messages (room_id, sender_type, sender_id, sender_name, avatar, text, sticker, image, created_at) "
                        "VALUES (?, 'user', ?, ?, ?, ?, ?, ?, ?)",
                        (room_id, user_id, profile["name"], profile["avatar"], text, sticker, image, now),
                    )
                    conn.commit()
                    message_id = cur.lastrowid
                await hub.broadcast(
                    room_id,
                    {
                        "type": "msg",
                        "id": message_id,
                        "sender_type": "user",
                        "sender_name": profile["name"],
                        "avatar": profile["avatar"],
                        "text": text,
                        "sticker": STICKER_URL.get(sticker, ""),
                        "image": image,
                        "created_at": now,
                    },
                )
                await maybe_agent_reply(room_id, text)
            elif kind == "profile":
                name = str(data.get("name", profile["name"]))[:20]
                profile = {"id": user_id, "name": name, "avatar": str(data.get("avatar", profile["avatar"]))[:8]}
                hub.users[user_id] = (room_id, profile)
                await hub.broadcast(room_id, {"type": "presence", "users": hub.presence(room_id)})
    except WebSocketDisconnect:
        await hub.leave(room_id, user_id)
    except Exception:
        await hub.leave(room_id, user_id)


async def maybe_agent_reply(room_id: int, text: str) -> None:
    with closing(db()) as conn:
        agents = conn.execute(
            "SELECT a.* FROM agents a JOIN room_agents ra ON ra.agent_id = a.id WHERE ra.room_id = ?",
            (room_id,),
        ).fetchall()
        history = conn.execute(
            "SELECT sender_name, text FROM messages WHERE room_id = ? ORDER BY id DESC LIMIT 12", (room_id,)
        ).fetchall()

    mentioned = [a for a in agents if f"@{a['name']}" in text or a["name"] in text]
    if not mentioned:
        return
    agent = mentioned[0]

    await hub.broadcast(room_id, {"type": "typing", "name": agent["name"]})
    try:
        result = await run_in_threadpool(
            agent_reply,
            agent["name"],
            agent["style"],
            text,
            [{"name": h["sender_name"], "text": h["text"]} for h in reversed(history)],
        )
    except Exception:
        result = {"reply": "（AI 刚才走神了，再说一次？）", "sticker": ""}

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    sticker = result.get("sticker", "")
    if sticker not in STICKER_URL:
        sticker = ""
    with closing(db()) as conn:
        cur = conn.execute(
            "INSERT INTO messages (room_id, sender_type, sender_id, sender_name, avatar, text, sticker, created_at) "
            "VALUES (?, 'agent', ?, ?, ?, ?, ?, ?)",
            (room_id, agent["id"], agent["name"], agent["name"][:1].upper(), result.get("reply", ""), sticker, now),
        )
        conn.commit()
        message_id = cur.lastrowid
    await hub.broadcast(
        room_id,
        {
            "type": "msg",
            "id": message_id,
            "sender_type": "agent",
            "sender_name": agent["name"],
            "avatar": agent["name"][:1].upper(),
            "text": result.get("reply", ""),
            "sticker": STICKER_URL.get(sticker, ""),
            "created_at": now,
        },
    )


app.mount("/stickers", StaticFiles(directory=str(STICKER_DIR)), name="stickers")

STATIC_DIR = BASE_DIR / "static"


@app.get("/{full_path:path}")
async def spa(full_path: str) -> FileResponse:
    candidate = (STATIC_DIR / full_path).resolve()
    if full_path and str(candidate).startswith(str(STATIC_DIR)) and candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(STATIC_DIR / "index.html")
