import os
import json
import time
import logging
import asyncio
from typing import Optional

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

# ============================================================
#  CONFIGURATION — Vercel Environment Variables me set Karein
# ============================================================
BOT_TOKEN    = os.getenv("9006976537:AAFakNDWWY_Ebugk5KotJuoIyGK9Om9IMYA", "").strip()
# Optional: Agar OWNER_ID yahan na dalein, to jo sabse pehle /start karega
# woh automatically Bot ka OWNER / ADMIN ban kar Redis me save ho jayega!
ENV_OWNER_ID = os.getenv("OWNER_ID", "8063296289").strip()

DEFAULT_API_URL = os.getenv("API_BASE_URL", "https://kr-ffi-like.vercel.app").rstrip("/")
DEFAULT_API_KEY = os.getenv("API_KEY", "KANHAIYA_VIP_KEY")
CRON_SECRET     = os.getenv("CRON_SECRET", "📥").strip()

# Upstash Redis (Permanent storage: Owner, Users, Settings, Auto-Like, Accounts, Stats)
UPSTASH_URL   = os.getenv("UPSTASH_REDIS_REST_URL", "https://sweet-fawn-263256.upstash.io")
UPSTASH_TOKEN = os.getenv("UPSTASH_REDIS_REST_TOKEN", "gQAAAAAABARYAAIgcDE2ZGRhODgxOGI0NzE0NDk3YjI0MmViZDllNzVjYmM1NA")

TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
HTTP_TIMEOUT = httpx.Timeout(25.0, connect=8.0)
MAX_BULK = 30
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_FILE = os.path.join(BASE_DIR, "accounts.json")

SUPPORTED_REGIONS = ["IND", "BD", "BR", "SG", "ID", "PK", "VN", "TH", "ME", "EU", "NA", "TW", "RU", "SAC"]

def _parse_account_json_file(path: str) -> list:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw_list = data.get("accounts", []) if isinstance(data, dict) else data
        if not isinstance(raw_list, list):
            return []
        out = []
        for item in raw_list:
            if isinstance(item, dict):
                u = str(item.get("uid", "")).strip()
                p = str(item.get("password", "")).strip()
                if u and p and "YAHAN_" not in u.upper() and "YAHAN_" not in p.upper():
                    out.append({"uid": u, "password": p})
        return out
    except Exception as e:
        logger.warning(f"Failed reading {path}: {e}")
        return []

def discover_region_files() -> dict:
    """
    Auto-discovers all region account files in the repo folder:
      accounts.ind.json, accounts.bd.json, account.br.json, etc.
    Returns dict: {"IND": "/path/to/accounts.ind.json", ...}
    """
    found = {}
    search_dirs = [BASE_DIR, os.getcwd()]
    seen_dirs = set()
    for d in search_dirs:
        d = os.path.abspath(d)
        if d in seen_dirs or not os.path.isdir(d):
            continue
        seen_dirs.add(d)
        for fname in sorted(os.listdir(d)):
            low = fname.lower()
            if not low.endswith(".json"):
                continue
            if low.startswith("accounts.") and low.count(".") >= 2:
                reg = low[len("accounts."):-len(".json")].strip().upper()
            elif low.startswith("account.") and low.count(".") >= 2:
                reg = low[len("account."):-len(".json")].strip().upper()
            else:
                continue
            if reg and reg not in found:
                found[reg] = os.path.join(d, fname)
    return found

def get_region_summary() -> dict:
    """Returns {"IND": count, "BD": count, ..., "DEFAULT": count}"""
    summary = {}
    for reg, path in discover_region_files().items():
        cnt = len(_parse_account_json_file(path))
        summary[reg] = cnt
    def_cnt = len(_parse_account_json_file(ACCOUNTS_FILE)) if os.path.exists(ACCOUNTS_FILE) else 0
    if def_cnt > 0:
        summary["DEFAULT"] = def_cnt
    return summary

def load_repo_accounts(region: Optional[str] = None) -> list:
    """
    Auto-loads guest accounts from region-specific JSON files:
      1) If region given (e.g. IND, BD): checks accounts.ind.json / account.ind.json
      2) Falls back to accounts.json if region file not found or empty
      3) If region is None or AUTO: merges all region files + accounts.json
    """
    reg_files = discover_region_files()
    reg_up = (region or "").strip().upper()

    if reg_up and reg_up != "AUTO":
        if reg_up in reg_files:
            accs = _parse_account_json_file(reg_files[reg_up])
            if accs:
                return accs
        # Direct filename check fallback
        for prefix in ("accounts", "account"):
            for d in (BASE_DIR, os.getcwd()):
                p = os.path.join(d, f"{prefix}.{reg_up.lower()}.json")
                if os.path.exists(p):
                    accs = _parse_account_json_file(p)
                    if accs:
                        return accs
        # Fallback to generic accounts.json
        for p in (ACCOUNTS_FILE, "accounts.json"):
            if os.path.exists(p):
                accs = _parse_account_json_file(p)
                if accs:
                    return accs
        return []

    # AUTO / None: return all discovered region accounts (preferring IND first)
    ordered = []
    seen_uids = set()
    reg_keys = sorted(reg_files.keys(), key=lambda r: (0 if r == "IND" else (1 if r == "BD" else 2), r))
    for rk in reg_keys:
        for a in _parse_account_json_file(reg_files[rk]):
            if a["uid"] not in seen_uids:
                seen_uids.add(a["uid"])
                ordered.append(a)
    for p in (ACCOUNTS_FILE, "accounts.json"):
        if os.path.exists(p):
            for a in _parse_account_json_file(p):
                if a["uid"] not in seen_uids:
                    seen_uids.add(a["uid"])
                    ordered.append(a)
    return ordered

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("Faizanprolinkebot")

app = FastAPI(title="FAIZANPRO LIKE BOT (Vercel Webhook + Auto-Like + Admin)", version="2.0.0")

# ============================================================
#  STORAGE LAYER (Upstash Redis + /tmp fallback)
# ============================================================
_MEM_FILE = "/tmp/pro_like_bot_v2.json"

def has_redis() -> bool:
    return bool(UPSTASH_URL and UPSTASH_TOKEN)

async def _redis(*args):
    if not has_redis():
        return None
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(5.0)) as c:
            r = await c.post(
                UPSTASH_URL,
                headers={"Authorization": f"Bearer {UPSTASH_TOKEN}"},
                json=list(args),
            )
            if r.status_code == 200:
                return r.json().get("result")
    except Exception as e:
        logger.warning(f"Redis error: {e}")
    return None

def _load_tmp() -> dict:
    try:
        if os.path.exists(_MEM_FILE):
            with open(_MEM_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {
        "owner_id": None,
        "users": {},
        "banned": [],
        "settings": {
            "api_url": DEFAULT_API_URL,
            "api_key": DEFAULT_API_KEY,
            "maintenance": False,
            "force_channel": "",
        },
        "awaiting": {},
        "accounts": {},
        "autolike": {},
        "stats": {},
    }

def _save_tmp(d: dict):
    try:
        with open(_MEM_FILE, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
    except Exception:
        pass

# --- Owner (Auto-Claim on First /start) ---
async def get_owner_id() -> Optional[int]:
    if ENV_OWNER_ID.isdigit():
        return int(ENV_OWNER_ID)
    if has_redis():
        val = await _redis("GET", "probot:owner_id")
        if val and str(val).isdigit():
            return int(val)
        return None
    d = _load_tmp()
    return int(d["owner_id"]) if d.get("owner_id") else None

async def claim_owner_if_empty(user_id: int) -> bool:
    """Returns True if this user just became the Owner."""
    current = await get_owner_id()
    if current is not None:
        return False
    if has_redis():
        res = await _redis("SETNX", "probot:owner_id", str(user_id))
        return res == 1
    d = _load_tmp()
    if not d.get("owner_id"):
        d["owner_id"] = user_id
        _save_tmp(d)
        return True
    return False

async def is_owner(user_id: int) -> bool:
    oid = await get_owner_id()
    return oid is not None and int(user_id) == int(oid)

# --- Settings (API URL, API Key, Maintenance, Force Channel) ---
async def get_settings() -> dict:
    defaults = {
        "api_url": DEFAULT_API_URL,
        "api_key": DEFAULT_API_KEY,
        "maintenance": False,
        "force_channel": "",
    }
    if has_redis():
        raw = await _redis("GET", "probot:settings")
        if raw:
            try:
                loaded = json.loads(raw)
                defaults.update(loaded)
                return defaults
            except Exception:
                pass
        return defaults
    d = _load_tmp()
    defaults.update(d.get("settings", {}))
    return defaults

async def update_setting(key: str, value):
    st = await get_settings()
    st[key] = value
    if has_redis():
        await _redis("SET", "probot:settings", json.dumps(st, ensure_ascii=False))
    else:
        d = _load_tmp()
        d["settings"] = st
        _save_tmp(d)
    return st

# --- Users Registry & Ban System ---
async def register_user(user: dict) -> bool:
    """Saves user ID, name, username permanently. Returns True if brand new user."""
    uid = str(user.get("id"))
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    existing = None
    if has_redis():
        raw = await _redis("HGET", "probot:users", uid)
        if raw:
            try:
                existing = json.loads(raw)
            except Exception:
                pass
        is_new = existing is None
        entry = {
            "id": int(uid),
            "name": user.get("first_name", "User"),
            "username": user.get("username", ""),
            "joined_at": existing.get("joined_at", now) if existing else now,
            "last_seen": now,
        }
        await _redis("HSET", "probot:users", uid, json.dumps(entry, ensure_ascii=False))
        return is_new
    else:
        d = _load_tmp()
        is_new = uid not in d["users"]
        existing = d["users"].get(uid)
        d["users"][uid] = {
            "id": int(uid),
            "name": user.get("first_name", "User"),
            "username": user.get("username", ""),
            "joined_at": existing.get("joined_at", now) if existing else now,
            "last_seen": now,
        }
        _save_tmp(d)
        return is_new

async def get_all_users() -> list:
    if has_redis():
        raw = await _redis("HGETALL", "probot:users")
        out = []
        if isinstance(raw, list):
            for i in range(0, len(raw), 2):
                try:
                    out.append(json.loads(raw[i + 1]))
                except Exception:
                    pass
        return out
    d = _load_tmp()
    return list(d["users"].values())

async def is_banned(user_id: int) -> bool:
    if has_redis():
        res = await _redis("SISMEMBER", "probot:banned", str(user_id))
        return res == 1
    d = _load_tmp()
    return int(user_id) in [int(x) for x in d.get("banned", [])]

async def set_ban(user_id: int, ban: bool = True):
    if has_redis():
        if ban:
            await _redis("SADD", "probot:banned", str(user_id))
        else:
            await _redis("SREM", "probot:banned", str(user_id))
    else:
        d = _load_tmp()
        bset = set(int(x) for x in d.get("banned", []))
        if ban:
            bset.add(int(user_id))
        else:
            bset.discard(int(user_id))
        d["banned"] = list(bset)
        _save_tmp(d)

async def get_banned_count() -> int:
    if has_redis():
        res = await _redis("SCARD", "probot:banned")
        return int(res or 0)
    d = _load_tmp()
    return len(d.get("banned", []))

# --- Awaiting State (Multi-Step Prompts) ---
async def set_awaiting(user_id: int, state: Optional[str]):
    key = f"probot:await:{user_id}"
    if state:
        if has_redis():
            await _redis("SETEX", key, "600", state)
        else:
            d = _load_tmp()
            d["awaiting"][str(user_id)] = state
            _save_tmp(d)
    else:
        if has_redis():
            await _redis("DEL", key)
        else:
            d = _load_tmp()
            d["awaiting"].pop(str(user_id), None)
            _save_tmp(d)

async def get_awaiting(user_id: int) -> Optional[str]:
    if has_redis():
        val = await _redis("GET", f"probot:await:{user_id}")
        return str(val) if val else None
    d = _load_tmp()
    return d["awaiting"].get(str(user_id))

# --- User Saved Guest Accounts ---
async def get_user_accounts(user_id: int) -> list:
    if has_redis():
        raw = await _redis("GET", f"probot:accs:{user_id}")
        if raw:
            try:
                data = json.loads(raw)
                return data if isinstance(data, list) else []
            except Exception:
                return []
        return []
    d = _load_tmp()
    return d["accounts"].get(str(user_id), [])

async def get_effective_accounts(user_id: int, region: Optional[str] = None) -> tuple:
    """
    Returns (accounts_list, source_label).
    Priority:
      1) Region-specific file (accounts.<region>.json) when a region is explicitly requested
      2) User's saved accounts in Redis (if any)
      3) Repo accounts.<region>.json / accounts.json from GitHub/Vercel
    """
    reg_up = (region or "").strip().upper()
    if reg_up and reg_up != "AUTO":
        reg_files = discover_region_files()
        if reg_up in reg_files:
            reg_accs = _parse_account_json_file(reg_files[reg_up])
            if reg_accs:
                return reg_accs, f"accounts.{reg_up.lower()}.json"
    saved = await get_user_accounts(user_id)
    if saved:
        return saved, "Saved (Redis)"
    repo_accs = load_repo_accounts(reg_up if reg_up else None)
    if repo_accs:
        label = f"accounts.{reg_up.lower()}.json" if (reg_up and reg_up != "AUTO" and reg_up in discover_region_files()) else "accounts.*.json (GitHub)"
        return repo_accs, label
    return [], "None"

async def save_user_accounts(user_id: int, new_accs: list) -> int:
    existing = await get_user_accounts(user_id)
    by_uid = {a["uid"]: a for a in existing if isinstance(a, dict) and a.get("uid")}
    for a in new_accs:
        if a.get("uid") and a.get("password"):
            by_uid[a["uid"]] = {"uid": a["uid"], "password": a["password"]}
    merged = list(by_uid.values())[:MAX_BULK]
    if has_redis():
        await _redis("SET", f"probot:accs:{user_id}", json.dumps(merged, ensure_ascii=False))
    else:
        d = _load_tmp()
        d["accounts"][str(user_id)] = merged
        _save_tmp(d)
    return len(merged)

async def clear_user_accounts(user_id: int):
    if has_redis():
        await _redis("DEL", f"probot:accs:{user_id}")
    else:
        d = _load_tmp()
        d["accounts"].pop(str(user_id), None)
        _save_tmp(d)

# --- Per-User API Key Storage (When Owner changes API Key, users set it via button) ---
async def get_user_api_key(user_id: int) -> Optional[str]:
    if has_redis():
        val = await _redis("GET", f"probot:user_apikey:{user_id}")
        return str(val).strip() if val else None
    d = _load_tmp()
    val = d.get("user_apikeys", {}).get(str(user_id))
    return str(val).strip() if val else None

async def set_user_api_key(user_id: int, api_key: str):
    key_clean = api_key.strip()
    if has_redis():
        await _redis("SET", f"probot:user_apikey:{user_id}", key_clean)
    else:
        d = _load_tmp()
        d.setdefault("user_apikeys", {})[str(user_id)] = key_clean
        _save_tmp(d)

async def clear_user_api_key(user_id: int):
    if has_redis():
        await _redis("DEL", f"probot:user_apikey:{user_id}")
    else:
        d = _load_tmp()
        d.get("user_apikeys", {}).pop(str(user_id), None)
        _save_tmp(d)

# --- Auto-Like Targets (Per User) ---
async def set_autolike(user_id: int, target_uid: str, region: str = "AUTO", enabled: bool = True):
    entry = {
        "user_id": int(user_id),
        "target": str(target_uid),
        "region": region.upper(),
        "enabled": enabled,
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "last_run": "Never",
    }
    if has_redis():
        await _redis("HSET", "probot:autolike", str(user_id), json.dumps(entry, ensure_ascii=False))
    else:
        d = _load_tmp()
        d["autolike"][str(user_id)] = entry
        _save_tmp(d)
    return entry

async def get_autolike(user_id: int) -> Optional[dict]:
    if has_redis():
        raw = await _redis("HGET", "probot:autolike", str(user_id))
        if raw:
            try:
                return json.loads(raw)
            except Exception:
                return None
        return None
    d = _load_tmp()
    return d["autolike"].get(str(user_id))

async def del_autolike(user_id: int):
    if has_redis():
        await _redis("HDEL", "probot:autolike", str(user_id))
    else:
        d = _load_tmp()
        d["autolike"].pop(str(user_id), None)
        _save_tmp(d)

async def get_all_autolikes() -> list:
    if has_redis():
        raw = await _redis("HGETALL", "probot:autolike")
        out = []
        if isinstance(raw, list):
            for i in range(0, len(raw), 2):
                try:
                    out.append(json.loads(raw[i + 1]))
                except Exception:
                    pass
        return out
    d = _load_tmp()
    return list(d.get("autolike", {}).values())

# --- Stats ---
async def inc_stat(user_id: int, field: str, inc: int = 1):
    if has_redis():
        await _redis("HINCRBY", f"probot:stats:{user_id}", field, str(inc))
        await _redis("HINCRBY", "probot:global_stats", field, str(inc))
    else:
        d = _load_tmp()
        st = d["stats"].setdefault(str(user_id), {})
        st[field] = st.get(field, 0) + inc
        gst = d["stats"].setdefault("_global", {})
        gst[field] = gst.get(field, 0) + inc
        _save_tmp(d)

async def get_stats(user_id: Optional[int] = None) -> dict:
    key = f"probot:stats:{user_id}" if user_id is not None else "probot:global_stats"
    if has_redis():
        raw = await _redis("HGETALL", key)
        if isinstance(raw, list) and raw:
            return {raw[i]: int(raw[i + 1]) for i in range(0, len(raw), 2)}
        return {}
    d = _load_tmp()
    return d["stats"].get(str(user_id) if user_id is not None else "_global", {})

# ============================================================
#  TELEGRAM API HELPERS
# ============================================================
async def tg_call(method: str, payload: dict) -> dict:
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT) as c:
            r = await c.post(f"{TG_API}/{method}", json=payload)
            return r.json()
    except Exception as e:
        logger.error(f"TG {method} error: {e}")
        return {"ok": False, "description": str(e)}

async def send_msg(chat_id: int, text: str, reply_markup: Optional[dict] = None) -> Optional[int]:
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = await tg_call("sendMessage", payload)
    if res.get("ok"):
        return res["result"]["message_id"]
    return None

async def edit_msg(chat_id: int, message_id: int, text: str, reply_markup: Optional[dict] = None):
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": "HTML"}
    if reply_markup:
        payload["reply_markup"] = reply_markup
    await tg_call("editMessageText", payload)

async def answer_cb(cb_id: str, text: str = "", alert: bool = False):
    await tg_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": text, "show_alert": alert})

async def check_force_join(user_id: int) -> Optional[str]:
    """Returns channel username if user still needs to join, else None."""
    if await is_owner(user_id):
        return None
    st = await get_settings()
    ch = (st.get("force_channel") or "").strip()
    if not ch:
        return None
    res = await tg_call("getChatMember", {"chat_id": ch, "user_id": user_id})
    if not res.get("ok"):
        return None  # Ignore if bot isn't admin in channel
    status = (res.get("result") or {}).get("status", "")
    if status in ("creator", "administrator", "member"):
        return None
    return ch

# ============================================================
#  KEYBOARDS (Professional Hacker-Style Inline UI)
# ============================================================
def kb_main(owner: bool = False) -> dict:
    rows = [
        [{"text": "⚡ Single Like", "callback_data": "btn_single"},
         {"text": "🔥 Bulk Like (Max 30)", "callback_data": "btn_bulk"}],
        [{"text": "🤖 Auto-Like Setup", "callback_data": "btn_autolike"},
         {"text": "💾 Save Accounts", "callback_data": "btn_save"}],
        [{"text": "📂 My Accounts", "callback_data": "btn_myaccs"},
         {"text": "📊 My Stats", "callback_data": "btn_stats"}],
        [{"text": "🔑 Set API Key", "callback_data": "btn_set_apikey"},
         {"text": "ℹ️ Help Guide", "callback_data": "btn_help"}],
    ]
    if owner:
        rows.append([{"text": "👑 Admin Control Panel", "callback_data": "adm_menu"}])
    return {"inline_keyboard": rows}

def kb_back() -> dict:
    return {"inline_keyboard": [[{"text": "⬅️ Back to Menu", "callback_data": "btn_menu"}]]}

def kb_accs() -> dict:
    return {"inline_keyboard": [
        [{"text": "🔥 Bulk Like with Saved", "callback_data": "btn_bulk_saved"}],
        [{"text": "🗑 Clear Saved Accounts", "callback_data": "btn_clear_accs"}],
        [{"text": "⬅️ Back to Menu", "callback_data": "btn_menu"}],
    ]}

def kb_autolike(has_target: bool) -> dict:
    rows = [[{"text": "➕ Set / Change Target UID", "callback_data": "al_prompt"}]]
    if has_target:
        rows.append([
            {"text": "▶️ Run Auto-Like Now", "callback_data": "al_run_now"},
            {"text": "🗑 Remove Auto-Like", "callback_data": "al_remove"},
        ])
    rows.append([{"text": "⬅️ Back to Menu", "callback_data": "btn_menu"}])
    return {"inline_keyboard": rows}

def kb_admin() -> dict:
    return {"inline_keyboard": [
        [{"text": "👥 Users & Stats", "callback_data": "adm_stats"},
         {"text": "📋 User List", "callback_data": "adm_users"}],
        [{"text": "📢 Broadcast Msg", "callback_data": "adm_broadcast"},
         {"text": "⚡ Run All Auto-Likes", "callback_data": "adm_run_autolikes"}],
        [{"text": "🔗 Set API URL", "callback_data": "adm_set_url"},
         {"text": "🔑 Set API Key", "callback_data": "adm_set_key"}],
        [{"text": "📣 Force Join Ch.", "callback_data": "adm_set_ch"},
         {"text": "🛠 Maintenance", "callback_data": "adm_toggle_maint"}],
        [{"text": "🚫 Ban User", "callback_data": "adm_ban"},
         {"text": "✅ Unban User", "callback_data": "adm_unban"}],
        [{"text": "⬅️ User Menu", "callback_data": "btn_menu"}],
    ]}

def kb_adm_back() -> dict:
    return {"inline_keyboard": [[{"text": "⬅️ Back to Admin", "callback_data": "adm_menu"}]]}

# ============================================================
#  CORE LIKE CALLERS
# ============================================================
def parse_accounts(text: str) -> list:
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ":" in ln:
            u, p = ln.split(":", 1)
            if u.strip() and p.strip():
                out.append({"uid": u.strip(), "password": p.strip()})
    return out[:MAX_BULK]

async def do_single_like(chat_id: int, user_id: int, g_uid: str, g_pass: str, target: str, region: str = "AUTO"):
    st = await get_settings()
    active_key = (await get_user_api_key(user_id)) or st["api_key"]
    msg_id = await send_msg(chat_id, f"⏳ <b>Processing...</b>\n🎯 Target: <code>{target}</code>\n🔐 Generating JWT & sending like...")
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, verify=False) as c:
            r = await c.get(f"{st['api_url']}/like", params={
                "key": active_key,
                "uid": g_uid,
                "password": g_pass,
                "target": target,
                "region": region,
            })
            d = r.json()
    except Exception as e:
        d = {"status": "error", "error": str(e)[:120]}

    await inc_stat(user_id, "requests", 1)
    p = d.get("player") or {}
    counted = d.get("like_counted")
    gained = d.get("likes_gained")
    before = d.get("likes_before")
    after = d.get("likes_after")

    if d.get("status") == "success" and (counted is True or counted is None):
        await inc_stat(user_id, "likes_ok", 1)
        likes_line = (
            f"❤️ <b>Likes:</b> <code>{before}</code> → <code>{after}</code> (<b>+{gained}</b>)"
            if (before is not None and after is not None)
            else f"❤️ <b>Likes:</b> <code>{p.get('likes', '-')}</code>"
        )
        text = (
            "╔══════════════════════════╗\n"
            "║  ✅ <b>LIKE SUBMITTED!</b>      ║\n"
            "╚══════════════════════════╝\n"
            f"👤 <b>Player:</b> <code>{p.get('nickname', 'Unknown')}</code>\n"
            f"🎯 <b>Target UID:</b> <code>{d.get('target', target)}</code>\n"
            f"⭐ <b>Level:</b> <code>{p.get('level', '-')}</code> | <b>Region:</b> <code>{d.get('region', region)}</code>\n"
            f"{likes_line}\n"
            f"⏱ <b>Time:</b> <code>{d.get('time_taken', '-')}</code>"
        )
    elif d.get("status") == "not_counted":
        text = (
            "⚠️ <b>REQUEST SENT, NOT COUNTED</b>\n"
            "────────────────────────\n"
            f"👤 <b>Player:</b> <code>{p.get('nickname', 'Unknown')}</code> (UID: <code>{target}</code>)\n"
            f"❤️ <b>Likes:</b> <code>{before}</code> → <code>{after}</code> (<b>+0</b>)\n"
            f"📝 <b>Reason:</b> <i>{d.get('note') or 'Already liked (24h), low level, or daily limit reached.'}</i>"
        )
    else:
        text = (
            "❌ <b>LIKE FAILED!</b>\n"
            "────────────────────────\n"
            f"🎯 <b>Target:</b> <code>{target}</code>\n"
            f"🚫 <b>Error:</b> <code>{d.get('error') or 'Unknown error'}</code>"
        )

    if msg_id:
        await edit_msg(chat_id, msg_id, text, kb_back())
    else:
        await send_msg(chat_id, text, kb_back())

async def do_bulk_like(chat_id: int, user_id: int, target: str, accounts: list, region: str = "AUTO", return_summary: bool = False):
    st = await get_settings()
    active_key = (await get_user_api_key(user_id)) or st["api_key"]
    accounts = accounts[:MAX_BULK]
    msg_id = None
    if not return_summary:
        msg_id = await send_msg(
            chat_id,
            f"🔥 <b>BULK LIKE RUNNING...</b>\n🎯 Target: <code>{target}</code>\n📦 Accounts: <code>{len(accounts)}</code>\n⏳ Please wait..."
        )
    try:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, verify=False) as c:
            r = await c.post(f"{st['api_url']}/like", json={
                "key": active_key,
                "target": target,
                "region": region,
                "accounts": accounts,
            })
            d = r.json()
    except Exception as e:
        d = {"status": "error", "error": str(e)[:120]}

    await inc_stat(user_id, "requests", 1)
    p = d.get("player") or {}
    before, after, gained = d.get("likes_before"), d.get("likes_after"), d.get("likes_gained")
    http_ok = d.get("likes_sent", 0)
    jwt_ok = d.get("jwt_generated", 0)

    if d.get("status") in ("success", "partial"):
        await inc_stat(user_id, "likes_ok", int(gained if (gained and gained > 0) else http_ok))
        likes_line = (
            f"❤️ <b>Likes:</b> <code>{before}</code> → <code>{after}</code> (<b>+{gained}</b>)"
            if (before is not None and after is not None)
            else f"❤️ <b>HTTP 200 Sent:</b> <code>+{http_ok}</code>"
        )
        text = (
            "╔══════════════════════════╗\n"
            "║  🔥 <b>BULK LIKE COMPLETE!</b>  ║\n"
            "╚══════════════════════════╝\n"
            f"👤 <b>Player:</b> <code>{p.get('nickname', 'Unknown')}</code>\n"
            f"🎯 <b>Target UID:</b> <code>{d.get('target', target)}</code>\n"
            f"🌍 <b>Region:</b> <code>{d.get('region', region)}</code> | <b>Level:</b> <code>{p.get('level', '-')}</code>\n"
            f"📦 <b>Accounts:</b> <code>{d.get('total_accounts', len(accounts))}</code> | <b>JWT OK:</b> <code>{jwt_ok}</code>\n"
            f"{likes_line}\n"
            f"⏱ <b>Time:</b> <code>{d.get('time_taken', '-')}</code>"
        )
        if return_summary:
            return {"ok": True, "gained": gained if gained is not None else http_ok, "text": text}
    else:
        text = f"❌ <b>BULK LIKE FAILED!</b>\n🚫 <b>Error:</b> <code>{d.get('error') or 'Unknown error'}</code>"
        if return_summary:
            return {"ok": False, "gained": 0, "text": text}

    if msg_id:
        await edit_msg(chat_id, msg_id, text, kb_back())
    else:
        await send_msg(chat_id, text, kb_back())

async def run_all_autolikes() -> dict:
    """Runs all enabled auto-like tasks using each user's saved guest accounts."""
    jobs = await get_all_autolikes()
    ran = 0
    ok_count = 0
    for job in jobs:
        if not job.get("enabled", True):
            continue
        uid = int(job["user_id"])
        target = str(job["target"])
        reg = job.get("region", "AUTO")
        accs, _src = await get_effective_accounts(uid, reg)
        if not accs:
            continue
        ran += 1
        res = await do_bulk_like(uid, uid, target, accs, reg, return_summary=True)
        job["last_run"] = time.strftime("%Y-%m-%d %H:%M:%S")
        if has_redis():
            await _redis("HSET", "probot:autolike", str(uid), json.dumps(job, ensure_ascii=False))
        if res and res.get("ok"):
            ok_count += 1
            await send_msg(uid, f"🤖 <b>DAILY AUTO-LIKE REPORT</b>\n\n{res['text']}")
    return {"total_jobs": len(jobs), "executed": ran, "succeeded": ok_count}

# ============================================================
#  MESSAGE HANDLER
# ============================================================
async def handle_message(msg: dict):
    user = msg.get("from") or {}
    user_id = user.get("id")
    name = user.get("first_name", "Player")
    chat_id = (msg.get("chat") or {}).get("id")
    text = (msg.get("text") or "").strip()
    if not chat_id or not user_id or not text:
        return

    # 1. Auto-save every user who messages the bot
    is_new = await register_user(user)

    # 2. First user to /start automatically becomes OWNER/ADMIN if OWNER_ID env isn't set
    became_owner = False
    if text.startswith("/start"):
        became_owner = await claim_owner_if_empty(user_id)

    owner_flag = await is_owner(user_id)

    # 3. Ban check
    if not owner_flag and await is_banned(user_id):
        return await send_msg(chat_id, "⛔ Aapko Admin ne block kar diya hai.")

    # 4. Maintenance mode check
    st = await get_settings()
    if not owner_flag and st.get("maintenance"):
        return await send_msg(chat_id, "🛠 <b>Bot Maintenance Mode mein hai.</b>\nPlease thodi der baad try karein.")

    # 5. Force Join check
    if not owner_flag:
        ch = await check_force_join(user_id)
        if ch:
            ch_link = f"https://t.me/{ch.lstrip('@')}"
            kb = {"inline_keyboard": [
                [{"text": f"📢 Join {ch}", "url": ch_link}],
                [{"text": "✅ I Joined", "callback_data": "btn_menu"}],
            ]}
            return await send_msg(chat_id, f"🔒 Bot use karne ke liye pehle hamara channel <b>{ch}</b> join karein.", kb)

    # --- Commands ---
    if text.startswith("/"):
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]

        if cmd == "/cancel":
            await set_awaiting(user_id, None)
            return await send_msg(chat_id, "❌ Cancel kar diya gaya.", kb_main(owner_flag))

        await set_awaiting(user_id, None)

        if cmd == "/start":
            badge = "👑 <b>You are now the OWNER / ADMIN!</b>\n<i>(Aapne sabse pehle /start kiya, isliye aapki ID Admin ke roop mein save ho gayi hai.)</i>\n\n" if became_owner else ""
            storage_tag = "Upstash Redis ✅" if has_redis() else "Temp Memory ⚠️"
            return await send_msg(
                chat_id,
                "╔══════════════════════╗\n"
                "║         <b>⚡  FAIZAN BHAI OFC  ⚡       </b>║\n"
                "╚══════════════════════╝\n"
                f"{badge}"
                f"👋 Welcome, <b>{name}</b>! (ID: <code>{user_id}</code>)\n"
                f"🗄 <b>Storage:</b> <code>{storage_tag}</code> | 📁 <b>accounts.json:</b> <code>{len(load_repo_accounts())}</code>\n\n"
                "<b>Features:</b>\n"
                "• /like — Ek account se Single Like bhejein\n"
                "• /bulk — Ek saath 30 accounts se Bulk Like\n"
                "• /autolike — Daily Auto-Like set karein\n"
                "• /save — Apne guest accounts Redis mein save karein\n"
                "• /accounts — Saved accounts dekhein | /stats — Stats\n"
                "• /setkey — Apni new API Key set karein (code edit kiye bina)\n"
                + ("• /admin — 👑 Full Admin Control Panel\n" if owner_flag else "")
                + "\nNeeche diye gaye button se start karein 👇",
                kb_main(owner_flag),
            )

        if cmd == "/admin":
            if not owner_flag:
                return await send_msg(chat_id, "⛔ Yeh command sirf Admin ke liye hai.")
            return await _send_admin_panel(chat_id)

        if cmd == "/help":
            return await send_msg(
                chat_id,
                "ℹ️ <b>Professional Like Bot Guide</b>\n"
                "────────────────────────\n"
                "<b>1) Single Like:</b> <code>/like GUEST_UID PASS TARGET_UID</code>\n"
                "<b>2) Bulk Like:</b> <code>/bulk</code> bhejein (first line TARGET_UID, neeche UID:PASS)\n"
                "<b>3) Save & Reuse:</b> <code>/save</code> mein account save karein → phir <code>/bulk TARGET_UID</code>\n"
                "<b>4) Auto-Like:</b> <code>/autolike TARGET_UID [AUTO|IND|BD|BR]</code> set karein — bot roz saved accounts se Auto-Like bhej dega!",
                kb_back(),
            )

        if cmd == "/like":
            # Auto-mode: /like TARGET_UID [REGION]  (picks account from accounts.json / saved)
            if len(args) in (1, 2) and args[0].isdigit():
                reg = args[1].upper() if len(args) >= 2 else "AUTO"
                accs, src = await get_effective_accounts(user_id, reg)
                if not accs:
                    return await send_msg(
                        chat_id,
                        f"⚠️ <b>{reg} server ka koi account nahi mila!</b>\n"
                        f"GitHub par <code>accounts.{reg.lower() if reg != 'AUTO' else 'ind'}.json</code> update karein ya <code>/save</code> se account add karein.",
                        kb_main(owner_flag),
                    )
                pick = accs[0]
                return await do_single_like(chat_id, user_id, pick["uid"], pick["password"], args[0], reg)
            # Manual mode: /like GUEST_UID PASSWORD TARGET_UID [REGION]
            if len(args) >= 3 and args[2].isdigit():
                reg = args[3].upper() if len(args) >= 4 else "AUTO"
                return await do_single_like(chat_id, user_id, args[0], args[1], args[2], reg)
            accs, src = await get_effective_accounts(user_id)
            await set_awaiting(user_id, "single_like_auto" if accs else "single_like")
            if accs:
                return await send_msg(
                    chat_id,
                    f"⚡ <b>Single Like ({src}: {len(accs)} accounts)</b>\n"
                    f"Bas <b>TARGET_UID</b> bhejein (jaise: <code>9230844760</code> ya <code>9230844760 IND</code>).\\n"
                    f"<i>(Manual use karna ho to: <code>UID PASS TARGET_UID</code>)</i>",
                )
            return await send_msg(chat_id, "⚡ Is format mein bhejein:\n<code>GUEST_UID PASSWORD TARGET_UID</code>")

        if cmd == "/bulk":
            if args and args[0].isdigit():
                reg = args[1].upper() if len(args) >= 2 else "AUTO"
                accs, src = await get_effective_accounts(user_id, reg)
                if not accs:
                    return await send_msg(
                        chat_id,
                        f"⚠️ <b>{reg} server ka koi account nahi mila!</b>\n"
                        f"GitHub par <code>accounts.{reg.lower() if reg != 'AUTO' else 'ind'}.json</code> update karein ya <code>/save</code> se account add karein.",
                        kb_main(owner_flag),
                    )
                return await do_bulk_like(chat_id, user_id, args[0], accs[:MAX_BULK], reg)
            accs, src = await get_effective_accounts(user_id)
            if accs:
                await set_awaiting(user_id, "bulk_saved")
                return await send_msg(
                    chat_id,
                    f"🔥 <b>Auto Bulk Like ({src}: {len(accs)} accounts)</b>\n"
                    f"Bas <b>TARGET_UID</b> bhejein — bot automatically <code>{src}</code> se saare accounts use karke Like bhej dega!\n"
                    f"<i>(jaise: <code>9230844760</code>)</i>",
                )
            await set_awaiting(user_id, "bulk_like")
            return await send_msg(
                chat_id,
                f"🔥 <b>Bulk Like (Max {MAX_BULK})</b>\nFirst line mein <b>TARGET_UID</b> aur neeche <b>UID:PASSWORD</b>:\n\n"
                "<code>9230844760\n1234567890:PASSWORD_1\n9876543210:PASSWORD_2</code>",
            )

        if cmd == "/save":
            await set_awaiting(user_id, "save_accs")
            return await send_msg(
                chat_id,
                f"💾 <b>Save Guest Accounts (Max {MAX_BULK})</b>\nHar line mein ek <code>UID:PASSWORD</code> bhejein:",
            )

        if cmd == "/accounts":
            reg_arg = args[0].upper() if args else None
            reg_sum = get_region_summary()
            reg_lines = [f"• <b>{r}:</b> <code>{c}</code> (<code>accounts.{r.lower()}.json</code>)" for r, c in reg_sum.items() if r != "DEFAULT"]
            if reg_sum.get("DEFAULT", 0) > 0:
                reg_lines.append(f"• <b>DEFAULT:</b> <code>{reg_sum['DEFAULT']}</code> (<code>accounts.json</code>)")
            accs, src = await get_effective_accounts(user_id, reg_arg)
            if not accs and not reg_lines:
                return await send_msg(
                    chat_id,
                    "📂 Abhi koi account nahi hai.\n"
                    "GitHub par <code>accounts.ind.json</code>, <code>accounts.bd.json</code> etc. update karein ya <code>/save</code> se add karein.",
                    kb_main(owner_flag),
                )
            sum_block = "\n".join(reg_lines) if reg_lines else "<i>Koi region file nahi mili.</i>"
            return await send_msg(
                chat_id,
                f"📂 <b>SERVER-WISE ACCOUNTS</b>\n────────────────────────\n"
                f"{sum_block}\n\n"
                f"📌 Active Source: <code>{src}</code> ({len(accs)} accounts)\n"
                f"<i>Use: <code>/bulk TARGET_UID IND</code> ya <code>/bulk TARGET_UID BD</code></i>",
                kb_accs(),
            )

        if cmd == "/clear":
            await clear_user_accounts(user_id)
            return await send_msg(chat_id, "🗑 Aapke saare saved accounts delete kar diye gaye hain.", kb_main(owner_flag))

        if cmd == "/autolike":
            if args and args[0].isdigit():
                reg = args[1].upper() if len(args) >= 2 else "AUTO"
                await set_autolike(user_id, args[0], reg, True)
                accs = await get_user_accounts(user_id)
                note = f"✅ <b>{len(accs)}</b> saved accounts linked hain." if accs else "⚠️ <b>Note:</b> Abhi koi account save nahi hai! Pehle <code>/save</code> se account add karein."
                return await send_msg(chat_id, f"🤖 <b>AUTO-LIKE SET!</b>\n🎯 Target: <code>{args[0]}</code> ({reg})\n{note}", kb_autolike(True))
            return await _send_autolike_menu(chat_id, user_id)

        if cmd == "/setkey":
            if args:
                new_k = args[0].strip()
                if len(new_k) < 4:
                    return await send_msg(chat_id, "⚠️ API Key kam se kam 4 characters ki honi chahiye.")
                await set_user_api_key(user_id, new_k)
                return await send_msg(
                    chat_id,
                    f"✅ <b>Aapki API Key save ho gayi!</b>\n"
                    f"🔑 Key: <code>{new_k}</code>\n\n"
                    f"Ab is bot ki sabhi /like, /bulk aur /autolike API calls isi Key se hongi.",
                    kb_back(),
                )
            cur_k = await get_user_api_key(user_id)
            st_cur = await get_settings()
            shown = cur_k if cur_k else f"{st_cur['api_key']} (Default)"
            await set_awaiting(user_id, "user_set_apikey")
            return await send_msg(
                chat_id,
                f"🔑 <b>SET YOUR API KEY</b>\n"
                f"────────────────────────\n"
                f"Current API Key: <code>{shown}</code>\n\n"
                f"New API Key type karke bhejein — ab bot hamari API ko isi Key se call karega.\n"
                f"<i>(Default par wapas jaane ke liye /resetkey aur cancel karne ke liye /cancel bhejein)</i>",
            )

        if cmd == "/mykey":
            cur_k = await get_user_api_key(user_id)
            st_cur = await get_settings()
            shown = cur_k if cur_k else f"{st_cur['api_key']} (Default)"
            return await send_msg(
                chat_id,
                f"🔑 <b>Aapki current API Key:</b>\n<code>{shown}</code>\n\n"
                f"Change karne ke liye <b>🔑 Set API Key</b> button dabayein ya <code>/setkey NEW_KEY</code> bhejein.",
                kb_back(),
            )

        if cmd == "/resetkey":
            await clear_user_api_key(user_id)
            return await send_msg(chat_id, "✅ Aapki custom API Key remove kar di gayi hai. Ab bot default Key use karega.", kb_back())

        if cmd == "/stats":
            st_u = await get_stats(user_id)
            accs = await get_user_accounts(user_id)
            al = await get_autolike(user_id)
            return await send_msg(
                chat_id,
                "📊 <b>YOUR STATS</b>\n────────────────────────\n"
                f"📨 <b>Requests:</b> <code>{st_u.get('requests', 0)}</code>\n"
                f"❤️ <b>Likes Sent:</b> <code>{st_u.get('likes_ok', 0)}</code>\n"
                f"💾 <b>Saved Accounts:</b> <code>{len(accs)}</code>\n"
                f"🤖 <b>Auto-Like Target:</b> <code>{al['target'] if al else 'Off'}</code>",
                kb_back(),
            )

        return

    # --- Pending Text Inputs ---
    state = await get_awaiting(user_id)
    if not state:
        return
    await set_awaiting(user_id, None)

    if state == "single_like_auto":
        parts = text.split()
        # Allow manual override: UID PASS TARGET [REG]
        if len(parts) >= 3 and parts[2].isdigit():
            reg = parts[3].upper() if len(parts) >= 4 else "AUTO"
            return await do_single_like(chat_id, user_id, parts[0], parts[1], parts[2], reg)
        # Auto mode: TARGET [REG]
        if parts and parts[0].isdigit():
            reg = parts[1].upper() if len(parts) >= 2 else "AUTO"
            accs, src = await get_effective_accounts(user_id, reg)
            if not accs:
                return await send_msg(chat_id, f"⚠️ <b>{reg}</b> ka koi account nahi mila. GitHub par <code>accounts.{reg.lower() if reg != 'AUTO' else 'ind'}.json</code> update karein.", kb_main(owner_flag))
            pick = accs[0]
            return await do_single_like(chat_id, user_id, pick["uid"], pick["password"], parts[0], reg)
        return await send_msg(chat_id, "⚠️ Sahi <code>TARGET_UID</code> bhejein.", kb_main(owner_flag))

    if state == "single_like":
        parts = text.split()
        if len(parts) < 3 or not parts[2].isdigit():
            return await send_msg(chat_id, "⚠️ Sahi format:\n<code>GUEST_UID PASSWORD TARGET_UID</code>", kb_main(owner_flag))
        reg = parts[3].upper() if len(parts) >= 4 else "AUTO"
        return await do_single_like(chat_id, user_id, parts[0], parts[1], parts[2], reg)

    if state == "bulk_like":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if len(lines) < 2 or not lines[0].isdigit():
            return await send_msg(chat_id, "⚠️ First line mein <b>TARGET_UID</b> aur neeche <code>UID:PASSWORD</code> bhejein.", kb_main(owner_flag))
        accs = parse_accounts("\n".join(lines[1:]))
        if not accs:
            return await send_msg(chat_id, "⚠️ Koi valid <code>UID:PASSWORD</code> nahi mila.", kb_main(owner_flag))
        return await do_bulk_like(chat_id, user_id, lines[0], accs, "AUTO")

    if state == "bulk_saved":
        parts = text.split()
        if not parts or not parts[0].isdigit():
            return await send_msg(chat_id, "⚠️ Please valid number wala <code>TARGET_UID</code> bhejein.", kb_main(owner_flag))
        reg = parts[1].upper() if len(parts) >= 2 else "AUTO"
        accs, src = await get_effective_accounts(user_id, reg)
        if not accs:
            return await send_msg(chat_id, f"⚠️ <b>{reg}</b> ka koi account nahi mila. GitHub par <code>accounts.{reg.lower() if reg != 'AUTO' else 'ind'}.json</code> update karein.", kb_main(owner_flag))
        return await do_bulk_like(chat_id, user_id, parts[0], accs[:MAX_BULK], reg)

    if state == "save_accs":
        accs = parse_accounts(text)
        if not accs:
            return await send_msg(chat_id, "⚠️ Koi valid <code>UID:PASSWORD</code> nahi mila.", kb_main(owner_flag))
        total = await save_user_accounts(user_id, accs)
        return await send_msg(chat_id, f"💾 <b>{len(accs)} accounts save ho gaye!</b>\nTotal saved: <code>{total}/{MAX_BULK}</code>", kb_accs())

    if state == "user_set_apikey":
        if len(text) < 4:
            return await send_msg(chat_id, "⚠️ API Key kam se kam 4 characters ki honi chahiye.", kb_main(owner_flag))
        await set_user_api_key(user_id, text)
        return await send_msg(
            chat_id,
            f"✅ <b>Aapki API Key save ho gayi!</b>\n"
            f"🔑 Key: <code>{text}</code>\n\n"
            f"Ab is bot ki sabhi /like, /bulk aur /autolike API calls isi Key se hongi.",
            kb_main(owner_flag),
        )

    if state == "al_set":
        parts = text.split()
        if not parts[0].isdigit():
            return await send_msg(chat_id, "⚠️ Please valid number wala <code>TARGET_UID</code> bhejein.", kb_autolike(False))
        reg = parts[1].upper() if len(parts) >= 2 else "AUTO"
        await set_autolike(user_id, parts[0], reg, True)
        accs = await get_user_accounts(user_id)
        note = f"✅ <b>{len(accs)}</b> saved accounts linked hain." if accs else "⚠️ Pehle <code>/save</code> se account bhi add karein."
        return await send_msg(chat_id, f"🤖 <b>AUTO-LIKE ACTIVE!</b>\n🎯 Target: <code>{parts[0]}</code> ({reg})\n{note}", kb_autolike(True))

    # --- Admin-only Pending Inputs ---
    if not owner_flag:
        return

    if state == "adm_set_url":
        if not text.startswith("http"):
            return await send_msg(chat_id, "⚠️ Sahi URL bhejein (https://...)", kb_adm_back())
        await update_setting("api_url", text.rstrip("/"))
        return await send_msg(chat_id, f"✅ API URL update ho gaya:\\n<code>{text.rstrip('/')}</code>", kb_adm_back())

    if state == "adm_set_key":
        await update_setting("api_key", text)
        return await send_msg(chat_id, f"✅ API Key update ho gayi:\\n<code>{text}</code>", kb_adm_back())

    if state == "adm_set_ch":
        val = "" if text.lower() in ("off", "none", "remove") else text
        await update_setting("force_channel", val)
        return await send_msg(chat_id, f"✅ Force Join Channel set: <code>{val or 'OFF'}</code>", kb_adm_back())

    if state == "adm_ban":
        if not text.isdigit():
            return await send_msg(chat_id, "⚠️ Valid numeric User ID bhejein.", kb_adm_back())
        await set_ban(int(text), True)
        return await send_msg(chat_id, f"🚫 User <code>{text}</code> ban kar diya gaya.", kb_adm_back())

    if state == "adm_unban":
        if not text.isdigit():
            return await send_msg(chat_id, "⚠️ Valid numeric User ID bhejein.", kb_adm_back())
        await set_ban(int(text), False)
        return await send_msg(chat_id, f"✅ User <code>{text}</code> unban kar diya gaya.", kb_adm_back())

    if state == "adm_broadcast":
        users = await get_all_users()
        sent = 0
        for u in users:
            res = await send_msg(u["id"], f"📢 <b>ANNOUNCEMENT</b>\n────────────────────────\n{text}")
            if res:
                sent += 1
        return await send_msg(chat_id, f"✅ Broadcast sent: <b>{sent}/{len(users)}</b> users ko.", kb_adm_back())

async def _send_autolike_menu(chat_id: int, user_id: int, edit_id: Optional[int] = None):
    al = await get_autolike(user_id)
    accs = await get_user_accounts(user_id)
    if al:
        txt = (
            "🤖 <b>AUTO-LIKE STATUS</b>\n────────────────────────\n"
            f"🎯 <b>Target UID:</b> <code>{al['target']}</code>\n"
            f"🌍 <b>Region:</b> <code>{al.get('region', 'AUTO')}</code>\n"
            f"💾 <b>Saved Accounts:</b> <code>{len(accs)}</code>\n"
            f"🕒 <b>Last Run:</b> <code>{al.get('last_run', 'Never')}</code>"
        )
    else:
        txt = (
            "🤖 <b>AUTO-LIKE SETUP</b>\n────────────────────────\n"
            "Abhi koi Auto-Like Target set nahi hai.\n"
            "Set karne par bot roz aapke saved accounts se automatically Like bhejega!"
        )
    if edit_id:
        await edit_msg(chat_id, edit_id, txt, kb_autolike(bool(al)))
    else:
        await send_msg(chat_id, txt, kb_autolike(bool(al)))

async def _send_admin_panel(chat_id: int, edit_id: Optional[int] = None):
    st = await get_settings()
    users = await get_all_users()
    gst = await get_stats(None)
    al_jobs = await get_all_autolikes()
    banned = await get_banned_count()
    txt = (
        "╔══════════════════════════╗\n"
        "║  👑 <b>ADMIN CONTROL PANEL</b> ║\n"
        "╚══════════════════════════╝\n"
        f"👥 <b>Total Users:</b> <code>{len(users)}</code> | <b>Banned:</b> <code>{banned}</code>\n"
        f"❤️ <b>Total Likes:</b> <code>{gst.get('likes_ok', 0)}</code> | <b>Auto-Like Jobs:</b> <code>{len(al_jobs)}</code>\n"
        f"🛠 <b>Maintenance:</b> <code>{'ON' if st.get('maintenance') else 'OFF'}</code>\n"
        f"📣 <b>Force Join:</b> <code>{st.get('force_channel') or 'OFF'}</code>\n"
        f"🌐 <b>API:</b> <code>{st.get('api_url')}</code>"
    )
    if edit_id:
        await edit_msg(chat_id, edit_id, txt, kb_admin())
    else:
        await send_msg(chat_id, txt, kb_admin())

# ============================================================
#  CALLBACK QUERY HANDLER
# ============================================================
async def handle_callback(cb: dict):
    cb_id = cb.get("id")
    user_id = (cb.get("from") or {}).get("id")
    msg = cb.get("message") or {}
    chat_id = (msg.get("chat") or {}).get("id")
    message_id = msg.get("message_id")
    action = cb.get("data", "")

    owner_flag = await is_owner(user_id)
    if not owner_flag and await is_banned(user_id):
        return await answer_cb(cb_id, "⛔ You are banned!", alert=True)

    await answer_cb(cb_id)
    await set_awaiting(user_id, None)

    if action == "btn_menu":
        storage_tag = "Upstash Redis ✅" if has_redis() else "Temp Memory ⚠️"
        return await edit_msg(
            chat_id, message_id,
            "╔══════════════════════════╗\n"
            "║  <b>⚡ FAIZAN BHAI OFC </b>  ║\n"
            "╚══════════════════════════╝\n"
            f"🗄 <b>Storage:</b> <code>{storage_tag}</code>\n\nNeeche diye gaye button se start karein 👇",
            kb_main(owner_flag),
        )

    if action == "btn_single":
        accs, src = await get_effective_accounts(user_id)
        if accs:
            await set_awaiting(user_id, "single_like_auto")
            return await edit_msg(
                chat_id, message_id,
                f"⚡ <b>Single Like ({src}: {len(accs)} accounts)</b>\n"
                f"Bas <b>TARGET_UID</b> bhejein (jaise: <code>9230844760</code>)\n<i>(Cancel: /cancel)</i>",
            )
        await set_awaiting(user_id, "single_like")
        return await edit_msg(chat_id, message_id, "⚡ Is format mein bhejein:\n<code>GUEST_UID PASSWORD TARGET_UID</code>\n<i>(Cancel: /cancel)</i>")

    if action == "btn_bulk":
        accs, src = await get_effective_accounts(user_id)
        if accs:
            await set_awaiting(user_id, "bulk_saved")
            return await edit_msg(
                chat_id, message_id,
                f"🔥 <b>Auto Bulk Like ({src}: {len(accs)} accounts)</b>\n"
                f"Bas <b>TARGET_UID</b> bhejein — bot automatically <code>{src}</code> se saare accounts use karke Like bhej dega!\n<i>(Cancel: /cancel)</i>",
            )
        await set_awaiting(user_id, "bulk_like")
        return await edit_msg(chat_id, message_id, f"🔥 <b>Bulk Like (Max {MAX_BULK})</b>\nFirst line mein <b>TARGET_UID</b> aur neeche <b>UID:PASSWORD</b>:\n\n<code>9230844760\n1234567890:PASSWORD_1\n9876543210:PASSWORD_2</code>")

    if action == "btn_save":
        await set_awaiting(user_id, "save_accs")
        return await edit_msg(chat_id, message_id, f"💾 Har line mein ek <code>UID:PASSWORD</code> bhejein (Max {MAX_BULK}):")

    if action == "btn_myaccs":
        reg_sum = get_region_summary()
        reg_lines = [f"• <b>{r}:</b> <code>{c}</code> (<code>accounts.{r.lower()}.json</code>)" for r, c in reg_sum.items() if r != "DEFAULT"]
        if reg_sum.get("DEFAULT", 0) > 0:
            reg_lines.append(f"• <b>DEFAULT:</b> <code>{reg_sum['DEFAULT']}</code> (<code>accounts.json</code>)")
        accs, src = await get_effective_accounts(user_id)
        if not accs and not reg_lines:
            return await edit_msg(chat_id, message_id, "📂 koi account nahi hai. GitHub par <code>accounts.ind.json</code>, <code>accounts.bd.json</code> etc. update karein.", kb_main(owner_flag))
        sum_block = "\n".join(reg_lines) if reg_lines else "<i>Koi region file nahi mili.</i>"
        return await edit_msg(
            chat_id, message_id,
            f"📂 <b>SERVER-WISE ACCOUNTS</b>\n────────────────────────\n"
            f"{sum_block}\n\n"
            f"📌 Total Loaded: <code>{len(accs)}</code> ({src})\n"
            f"<i>Example: <code>/bulk TARGET_UID IND</code> | <code>/bulk TARGET_UID BD</code></i>",
            kb_accs(),
        )

    if action == "btn_bulk_saved":
        await set_awaiting(user_id, "bulk_saved")
        return await edit_msg(chat_id, message_id, "🎯 Jis player ko Like bhejna hai uska <b>TARGET_UID</b> bhejein:")

    if action == "btn_clear_accs":
        await clear_user_accounts(user_id)
        return await edit_msg(chat_id, message_id, "🗑 Aapke saare saved accounts delete kar diye gaye hain.", kb_main(owner_flag))

    if action == "btn_autolike":
        return await _send_autolike_menu(chat_id, user_id, message_id)

    if action == "al_prompt":
        await set_awaiting(user_id, "al_set")
        return await edit_msg(chat_id, message_id, "🤖 Apna Auto-Like <b>TARGET_UID</b> bhejein (optional region ke saath: <code>9230844760 IND</code>):")

    if action == "al_remove":
        await del_autolike(user_id)
        return await edit_msg(chat_id, message_id, "🗑 Auto-Like remove kar diya gaya.", kb_main(owner_flag))

    if action == "al_run_now":
        al = await get_autolike(user_id)
        accs, _src = await get_effective_accounts(user_id, al.get("region", "AUTO") if al else None)
        if not al or not accs:
            return await edit_msg(chat_id, message_id, "⚠️ Auto-Like run karne ke liye Target UID aur Saved Accounts dono zaroori hain.", kb_autolike(bool(al)))
        return await do_bulk_like(chat_id, user_id, al["target"], accs, al.get("region", "AUTO"))

    if action == "btn_stats":
        st_u = await get_stats(user_id)
        accs = await get_user_accounts(user_id)
        al = await get_autolike(user_id)
        return await edit_msg(
            chat_id, message_id,
            "📊 <b>YOUR STATS</b>\n────────────────────────\n"
            f"📨 <b>Requests:</b> <code>{st_u.get('requests', 0)}</code>\n"
            f"❤️ <b>Likes Sent:</b> <code>{st_u.get('likes_ok', 0)}</code>\n"
            f"💾 <b>Saved Accounts:</b> <code>{len(accs)}</code>\n"
            f"🤖 <b>Auto-Like Target:</b> <code>{al['target'] if al else 'Off'}</code>",
            kb_back(),
        )

    if action == "btn_set_apikey":
        cur_k = await get_user_api_key(user_id)
        st_cur = await get_settings()
        shown = cur_k if cur_k else f"{st_cur['api_key']} (Default)"
        await set_awaiting(user_id, "user_set_apikey")
        return await edit_msg(
            chat_id, message_id,
            f"🔑 <b>SET YOUR API KEY</b>\n"
            f"────────────────────────\n"
            f"Current API Key: <code>{shown}</code>\n\n"
            f"New API Key type karke bhejein — ab bot hamari API ko isi Key se call karega.\n"
            f"<i>(Default par wapas jaane ke liye /resetkey aur Cancel: /cancel)</i>",
        )

    if action == "btn_help":
        return await edit_msg(
            chat_id, message_id,
            "ℹ️ <b>Kaise use karein?</b>\n────────────────────────\n"
            "• <b>Single Like:</b> <code>/like UID PASS TARGET_UID</code>\n"
            "• <b>Bulk Like:</b> <code>/bulk</code> bhejein (Max 30 account)\n"
            "• <b>Save Accounts:</b> <code>/save</code> → Redis mein save\n"
            "• <b>Auto-Like:</b> <code>/autolike TARGET_UID</code> set karein",
            kb_back(),
        )

    # --- Admin-only callbacks ---
    if action.startswith("adm_"):
        if not owner_flag:
            return await answer_cb(cb_id, "⛔ Admin Only!", alert=True)

        if action == "adm_menu":
            return await _send_admin_panel(chat_id, message_id)

        if action == "adm_stats":
            users = await get_all_users()
            gst = await get_stats(None)
            al = await get_all_autolikes()
            return await edit_msg(
                chat_id, message_id,
                "📊 <b>GLOBAL BOT STATS</b>\n────────────────────────\n"
                f"👥 <b>Total Users:</b> <code>{len(users)}</code>\n"
                f"📨 <b>Total Requests:</b> <code>{gst.get('requests', 0)}</code>\n"
                f"❤️ <b>Total Likes:</b> <code>{gst.get('likes_ok', 0)}</code>\n"
                f"🤖 <b>Active Auto-Likes:</b> <code>{len(al)}</code>",
                kb_adm_back(),
            )

        if action == "adm_users":
            users = await get_all_users()
            if not users:
                return await edit_msg(chat_id, message_id, "Abhi koi user nahi hai.", kb_adm_back())
            lines = [f"• <code>{u['id']}</code> — {u.get('name', 'User')}" for u in users[:25]]
            more = f"\n<i>...aur {len(users) - 25} user</i>" if len(users) > 25 else ""
            return await edit_msg(chat_id, message_id, f"👥 <b>USERS ({len(users)})</b>\n────────────────────────\n" + "\n".join(lines) + more, kb_adm_back())

        if action == "adm_run_autolikes":
            await edit_msg(chat_id, message_id, "⏳ Sabhi users ke Auto-Like run ho rahe hain...")
            res = await run_all_autolikes()
            return await send_msg(chat_id, f"🤖 <b>AUTO-LIKE BATCH DONE</b>\nJobs: {res['total_jobs']} | Ran: {res['executed']} | OK: {res['succeeded']}", kb_adm_back())

        if action == "adm_toggle_maint":
            st = await get_settings()
            new_val = not bool(st.get("maintenance"))
            await update_setting("maintenance", new_val)
            return await _send_admin_panel(chat_id, message_id)

        prompts = {
            "adm_broadcast": ("adm_broadcast", "📢 Jo message sabhi users ko bhejna hai, use type karke bhejein:"),
            "adm_set_url": ("adm_set_url", "🔗 Naya API Base URL bhejein (jaise <code>https://kr-ffi-like.vercel.app</code>):"),
            "adm_set_key": ("adm_set_key", "🔑 New API Key bhejein:"),
            "adm_set_ch": ("adm_set_ch", "📣 Force Join channel ka @username bhejein (band karne ke liye <code>off</code> likhein):"),
            "adm_ban": ("adm_ban", "🚫 Jis User ID ko ban karna hai, woh bhejein:"),
            "adm_unban": ("adm_unban", "✅ Jis User ID ko unban karna hai, woh bhejein:"),
        }
        if action in prompts:
            st_name, prompt_txt = prompts[action]
            await set_awaiting(user_id, st_name)
            return await edit_msg(chat_id, message_id, f"{prompt_txt}\n<i>(Cancel: /cancel)</i>")

# ============================================================
#  FASTAPI ROUTES (Vercel Webhook + Cron Auto-Like)
# ============================================================
@app.get("/")
async def index():
    oid = await get_owner_id()
    return {
        "status": "online",
        "service": "KANHAIYA PRO LIKE BOT v2 (Vercel Webhook)",
        "storage": "upstash_redis" if has_redis() else "temp_memory",
        "owner_claimed": oid is not None,
        "endpoints": {
            "webhook": "POST /webhook",
            "set_webhook": "GET /set_webhook",
            "cron_autolike": "GET /cron/autolike",
            "health": "GET /health",
        },
    }

@app.get("/health")
async def health():
    return {
        "status": "ok",
        "mode": "webhook",
        "storage": "upstash_redis" if has_redis() else "temp_memory",
        "owner_claimed": (await get_owner_id()) is not None,
        "accounts_json_count": len(load_repo_accounts()),
        "region_files": get_region_summary(),
    }

@app.get("/cron/autolike")
async def cron_autolike(secret: str = ""):
    if CRON_SECRET and secret != CRON_SECRET:
        return JSONResponse(status_code=401, content={"ok": False, "error": "Invalid cron secret"})
    res = await run_all_autolikes()
    return {"ok": True, **res}

@app.get("/set_webhook")
async def set_webhook(request: Request):
    if "YAHAN_APNA_" in BOT_TOKEN:
        return JSONResponse(status_code=400, content={"ok": False, "error": "Set BOT_TOKEN in Vercel Env Vars first!"})
    host = request.headers.get("host")
    webhook_url = f"https://{host}/webhook"
    res = await tg_call("setWebhook", {
        "url": webhook_url,
        "drop_pending_updates": True,
        "allowed_updates": ["message", "callback_query"],
    })
    commands = [
        {"command": "start", "description": "Open Pro Like Bot menu"},
        {"command": "like", "description": "Send single like"},
        {"command": "bulk", "description": "Send bulk likes (max 30)"},
        {"command": "autolike", "description": "Setup daily Auto-Like"},
        {"command": "save", "description": "Save guest accounts in Redis"},
        {"command": "accounts", "description": "View saved accounts"},
        {"command": "setkey", "description": "Set your API Key (no code edit)"},
        {"command": "mykey", "description": "View active API Key"},
        {"command": "stats", "description": "View your stats"},
        {"command": "admin", "description": "Open Admin Control Panel"},
        {"command": "help", "description": "Usage guide"},
        {"command": "cancel", "description": "Cancel current prompt"},
    ]
    cmd_res = await tg_call("setMyCommands", {"commands": commands})
    return {
        "webhook_url": webhook_url,
        "set_webhook_result": res,
        "set_commands_result": cmd_res,
    }

@app.post("/webhook")
async def webhook(request: Request):
    try:
        update = await request.json()
        if "message" in update:
            await handle_message(update["message"])
        elif "callback_query" in update:
            await handle_callback(update["callback_query"])
    except Exception as e:
        logger.error(f"Webhook error: {e}")
    return {"ok": True}
