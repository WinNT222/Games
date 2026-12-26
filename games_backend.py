#!/usr/bin/env python3
"""Backend for WP8.1 Xbox Games Hub (Railway standalone or Flask Blueprint)."""

import base64
import hashlib
import html as html_lib
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from flask import Blueprint, Flask, jsonify, make_response, redirect, request, send_from_directory
    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR") or (
    "/data" if os.path.isdir("/data") else os.path.join(BASE_DIR, "data", "games_hub")
)
ONELIVE_ME_URL = os.environ.get("ONELIVE_ME_URL", "https://sup.live.net.co/api/me")
ONELIVE_PROFILE_ME_URL = os.environ.get("ONELIVE_PROFILE_ME_URL", "https://profile.live.net.co/me")
ONELIVE_USERINFO_URL = os.environ.get("ONELIVE_USERINFO_URL", "https://id.live.net.co/connect/userinfo")
ONELIVE_AUTH_URL = os.environ.get("ONELIVE_AUTH_URL", "https://id.live.net.co/connect/authorize")
ONELIVE_TOKEN_URL = os.environ.get("ONELIVE_TOKEN_URL", "https://id.live.net.co/connect/token")
ONELIVE_CLIENT_ID = os.environ.get("ONELIVE_CLIENT_ID", "oli_851c2b210e8ae5ca14464d49056f5841")
ONELIVE_WEB_CLIENT_ID = os.environ.get("ONELIVE_WEB_CLIENT_ID", "").strip()
ONELIVE_WEB_CLIENT_SECRET = os.environ.get("ONELIVE_WEB_CLIENT_SECRET", "").strip()
ONELIVE_WEB_REDIRECT_URI = os.environ.get("ONELIVE_WEB_REDIRECT_URI", "").strip()
ONELIVE_WEB_SCOPES = os.environ.get("ONELIVE_WEB_SCOPES", "").strip()
ONELIVE_API_KEY = os.environ.get("ONELIVE_API_KEY", "").strip()
ONELIVE_USER_AGENT = os.environ.get("ONELIVE_USER_AGENT", "OneLiveGames/1.0")

SONA_SITE = "https://360sona.com"
SONA_API_BASE = SONA_SITE + "/sona/v1"
SONA_APP_ID = os.environ.get("SONA_APP_ID", "xbxavatars").strip() or "xbxavatars"
SONA_REDIRECT_URI = os.environ.get("SONA_REDIRECT_URI", "").strip()
LIVE_STORE_GAMES_URL = "https://store.live.net.co/games"
STORE_CACHE_TTL = 900
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "https://xbx.up.railway.app").strip().rstrip("/") or "https://xbx.up.railway.app"
TITLE_ASSETS_PATH = os.path.join(BASE_DIR, "title_assets.json")

MANIFESTS_DIR = os.path.join(DATA_DIR, "manifests")
PROFILES_DIR = os.path.join(DATA_DIR, "profiles")
GAMES_DIR = os.path.join(DATA_DIR, "games")
ACHIEVEMENTS_DIR = os.path.join(DATA_DIR, "achievements")
HIDDEN_DIR = os.path.join(DATA_DIR, "hidden")
BLOCKS_DIR = os.path.join(DATA_DIR, "blocks")
OAUTH_DIR = os.path.join(DATA_DIR, "oauth")
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")
PENDING_SYNC_DIR = os.path.join(DATA_DIR, "pending_sync")
USER_CIDS_PATH = os.path.join(DATA_DIR, "user_cids.json")

for _d in (
    MANIFESTS_DIR,
    PROFILES_DIR,
    GAMES_DIR,
    ACHIEVEMENTS_DIR,
    HIDDEN_DIR,
    BLOCKS_DIR,
    OAUTH_DIR,
    SESSIONS_DIR,
    PENDING_SYNC_DIR,
):
    os.makedirs(_d, exist_ok=True)

CID_RE = re.compile(r"^[0-9A-Fa-f]{16}$")
USERNAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
HEX_2000_RE = re.compile(r"^[0-9a-fA-F]{2000}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_MANIFEST_INPUT = 64 * 1024
SESSION_TTL = 7 * 24 * 3600
OWNER_CACHE_TTL = 60
MAX_LIST_ITEMS = 500
MAX_GAMES = 200
MAX_ACHIEVEMENTS = 200

_lock = threading.Lock()
_owner_cache = {}  # (token_hash, cid) -> (username, expires_at)
_store_cache = {"games": None, "expires_at": 0.0}
_TITLE_ASSETS = None

TITLE_CATALOG = [
    {
        "titleId": 1481115675,  # 0x5848081B
        "slug": "doodlejump",
        "name": "Doodle Jump",
        "productId": "3a1fabb3-4a70-e011-81d2-78e7d1fa76f8",
        "aliases": ["doodle jump"],
        "gameUrl": "https://store.live.net.co/games",
        "achievements": [
            {"key": "DOJ_SPRING_SHOES_JUMPER", "name": "Spring Shoes Jumper", "gamerscore": 5, "description": "Jumped with spring shoes without falling", "icon": "ach_0.png"},
            {"key": "DOJ_SERIAL_SPRINGER", "name": "Serial Springer", "gamerscore": 5, "description": "Jumped on 3 springs in a row", "icon": "ach_1.png"},
            {"key": "DOJ_SUPER_SERIAL_SPRINGER", "name": "Super Serial Springer", "gamerscore": 10, "description": "Jump on 5 springs in a row", "icon": "ach_2.png"},
            {"key": "DOJ_MONSTER_BOUNCER", "name": "Monster Bouncer", "gamerscore": 10, "description": "Jump on 10 monsters in a game", "icon": "ach_3.png"},
            {"key": "DOJ_SUPER_MONSTER_BOUNCER", "name": "Super Monster Bouncer", "gamerscore": 20, "description": "Jump on 30 monsters in one game", "icon": "ach_4.png"},
            {"key": "DOJ_CONFLICT_AVOIDER", "name": "Conflict Avoider", "gamerscore": 10, "description": "Jump past 10 monsters in one game", "icon": "ach_5.png"},
            {"key": "DOJ_SUPER_CONFLICT_AVOIDER", "name": "Super Conflict Avoider", "gamerscore": 20, "description": "Jump past 30 monsters in one game", "icon": "ach_6.png"},
            {"key": "DOJ_SHARP_SHOOTER", "name": "Sharp Shooter", "gamerscore": 10, "description": "Shoot 5 monsters in a row without missing", "icon": "ach_7.png"},
            {"key": "DOJ_SUPER_SHARP_SHOOTER", "name": "Super Sharp Shooter", "gamerscore": 15, "description": "Shoot 10 monsters in a row without missing", "icon": "ach_8.png"},
            {"key": "DOJ_PROPELLERHEAD", "name": "Propellerhead", "gamerscore": 10, "description": "Fly 3 propellerhats in one game", "icon": "ach_9.png"},
            {"key": "DOJ_JETPACK_RIDER", "name": "Jetpack Rider", "gamerscore": 10, "description": "Fly 3 jetpacks in one game", "icon": "ach_10.png"},
            {"key": "DOJ_OLD_FASHIONED_JUMPER", "name": "Old-fashioned Jumper", "gamerscore": 15, "description": "Jump past 3 jetpacks without picking them", "icon": "ach_11.png"},
            {"key": "DOJ_UFO_ABDUCTION_SURVIVOR", "name": "UFO abduction survivor", "gamerscore": 60, "description": "Survive UFO abduction", "icon": "ach_12.png"},
        ],
    },
]

FALLBACK_STORE_GAMES = [
    {
        "id": 142,
        "name": "Bejeweled LIVE",
        "iconUrl": "https://cdn.store.live.net.co/icons/df79e03d6e13ba6a068f32d20d4f09df.png",
        "url": "https://store.live.net.co/game/142",
    },
    {
        "id": 44,
        "name": "Minecraft Pocket Edition",
        "iconUrl": "https://legacy.livestore.cdns.onelive.me/images/MinecraftPE.png",
        "url": "https://store.live.net.co/game/44",
    },
    {
        "id": 32,
        "name": "Sonic Dash",
        "iconUrl": "https://legacy.livestore.cdns.onelive.me/images/SonicDash.png",
        "url": "https://store.live.net.co/game/32",
    },
    {
        "id": 31,
        "name": "Where's My Perry?",
        "iconUrl": "https://legacy.livestore.cdns.onelive.me/images/WheresMyPerry.png",
        "url": "https://store.live.net.co/game/31",
    },
    {
        "id": 42,
        "name": "Shuffle Party",
        "iconUrl": "https://legacy.livestore.cdns.onelive.me/images/ShuffleParty.png",
        "url": "https://store.live.net.co/game/42",
    },
    {
        "id": 50,
        "name": "Sonic 4 Episode 1",
        "iconUrl": "https://legacy.livestore.cdns.onelive.me/images/Sonic4Ep1.png",
        "url": "https://store.live.net.co/game/50",
    },
    {
        "id": 30,
        "name": "Nokia Climate Mission 3D",
        "iconUrl": "https://legacy.livestore.cdns.onelive.me/images/ClimateMission3D.png",
        "url": "https://store.live.net.co/game/30",
    },
]


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_cid(cid):
    value = (cid or "").strip().upper()
    return value if CID_RE.match(value) else None


def _clean_username(name):
    value = (name or "").strip().lower()
    if value in (".", "..") or not USERNAME_RE.match(value):
        return None
    return value


def _clean_str(val, max_len):
    if not isinstance(val, str):
        return ""
    cleaned = "".join(ch for ch in val if ch >= " " or ch in "\n\t")
    return cleaned.strip()[:max_len]


def _clean_url(val):
    s = _clean_str(val, 512)
    if not s:
        return ""
    parsed = urllib.parse.urlparse(s)
    if parsed.scheme in ("http", "https") and parsed.netloc:
        return s
    return ""


def _atomic_write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, path)


def _atomic_write_json(path, obj):
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write_bytes(path, payload)


def _read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _safe_remove(path):
    try:
        if os.path.isfile(path):
            os.remove(path)
    except Exception:
        pass


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode_jwt_payload(jwt_str):
    if not isinstance(jwt_str, str):
        return {}
    parts = jwt_str.split(".")
    if len(parts) < 2:
        return {}
    try:
        padded = parts[1] + ("=" * ((4 - len(parts[1]) % 4) % 4))
        return json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace"))
    except Exception:
        return {}


def _prune_dir(directory):
    now = time.time()
    try:
        for name in os.listdir(directory):
            if not name.endswith(".json"):
                continue
            full = os.path.join(directory, name)
            data = _read_json(full, None)
            if not isinstance(data, dict) or float(data.get("expiresAt", 0)) <= now:
                _safe_remove(full)
    except Exception:
        pass


def _http_json(url, method="GET", headers=None, data=None, timeout=10):
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except Exception:
            parsed = {}
        return e.code, parsed
    except Exception:
        return 0, {}


def _infer_base_url(headers, path):
    lower = {k.lower(): v for k, v in (headers or {}).items() if isinstance(v, str)}
    host = lower.get("x-forwarded-host", "").split(",")[0].strip() or lower.get("host", "").strip()
    proto = lower.get("x-forwarded-proto", "").split(",")[0].strip() or "https"
    if not host:
        return ""
    if host.startswith("127.0.0.1") or host.startswith("localhost"):
        proto = "http"
    return f"{proto}://{host}{path}"


def extract_manifest_bytes(raw_bytes):
    if not raw_bytes or len(raw_bytes) > MAX_MANIFEST_INPUT:
        return None
    if len(raw_bytes) == 1000 and raw_bytes[:4] == b"\x00\x00\x00\x00":
        return raw_bytes

    try:
        text = raw_bytes.decode("utf-8", errors="strict").lstrip("\ufeff").strip()
    except UnicodeDecodeError:
        return None
    if not text:
        return None

    candidate = text
    if text.startswith("{"):
        try:
            obj = json.loads(text)
            val = obj.get("manifest") or obj.get("b64")
            if not isinstance(val, str):
                return None
            candidate = val.strip()
        except Exception:
            return None

    if HEX_2000_RE.match(candidate):
        raw = bytes.fromhex(candidate)
        return raw if len(raw) == 1000 and raw[:4] == b"\x00\x00\x00\x00" else None

    b64 = re.sub(r'[\s"\']+', "", candidate).replace("-", "+").replace("_", "/")
    if not b64:
        return None
    mod = len(b64) % 4
    if mod == 2:
        b64 += "=="
    elif mod == 3:
        b64 += "="
    elif mod == 1:
        return None

    try:
        decoded = base64.b64decode(b64, validate=True)
        if len(decoded) == 1000 and decoded[:4] == b"\x00\x00\x00\x00":
            return decoded
    except Exception:
        pass
    return None


def _get_title_asset(slug, asset):
    global _TITLE_ASSETS
    if not slug or not asset or "/" in slug or "\\" in slug or "/" in asset or "\\" in asset:
        return None
    with _lock:
        if _TITLE_ASSETS is None:
            loaded = {}
            raw = _read_json(TITLE_ASSETS_PATH, {})
            if isinstance(raw, dict):
                for s_key, files in raw.items():
                    if isinstance(files, dict):
                        decoded_files = {}
                        for f_name, b64 in files.items():
                            if isinstance(b64, str):
                                try:
                                    decoded_files[f_name] = base64.b64decode(b64)
                                except Exception:
                                    pass
                        loaded[s_key] = decoded_files
            _TITLE_ASSETS = loaded
        bucket = _TITLE_ASSETS.get(slug)
        return bucket.get(asset) if isinstance(bucket, dict) else None


def _clean_product_id(pid):
    return _clean_str(pid, 64).strip("{}").lower()


def _find_catalog(title_id=0, product_id=""):
    try:
        tid = int(title_id or 0)
    except Exception:
        tid = 0
    pid = _clean_product_id(product_id)
    for entry in TITLE_CATALOG:
        if tid and entry["titleId"] == tid:
            return entry
        if pid and entry["productId"].lower() == pid:
            return entry
    return None


def _find_catalog_by_game(game_id, name):
    try:
        tid = int(game_id or 0)
    except Exception:
        tid = 0
    norm_name = _clean_str(name, 120).lower()
    for entry in TITLE_CATALOG:
        if tid and entry["titleId"] == tid:
            return entry
        if norm_name and norm_name in entry["aliases"]:
            return entry
    return None


def _resolve_cid_for_user(user_str):
    cid = _clean_cid(user_str)
    if cid:
        return cid
    uname = _clean_username(user_str)
    if not uname:
        return None
    with _lock:
        mapping = _read_json(USER_CIDS_PATH, {})
        if not isinstance(mapping, dict):
            return None
        return _clean_cid(mapping.get(uname))


def _remember_user_cid(username, cid):
    clean_cid = _clean_cid(cid)
    uname = _clean_username(username)
    if not clean_cid or not uname:
        return
    with _lock:
        mapping = _read_json(USER_CIDS_PATH, {})
        if not isinstance(mapping, dict):
            mapping = {}
        if mapping.get(uname) != clean_cid:
            mapping[uname] = clean_cid
            _atomic_write_json(USER_CIDS_PATH, mapping)
    _drain_pending_sync(uname, clean_cid)


def _drain_pending_sync(uname, cid):
    path = os.path.join(PENDING_SYNC_DIR, f"{uname}.json")
    if not os.path.isfile(path):
        return
    data = _read_json(path, None)
    _safe_remove(path)
    if not isinstance(data, dict):
        return
    entries = data.get("entries")
    if isinstance(entries, dict):
        for item in entries.values():
            if isinstance(item, dict):
                _apply_game_unlocks(
                    cid,
                    item.get("titleId", 0),
                    item.get("productId", ""),
                    item.get("keys") or [],
                    _clean_url(item.get("baseUrl")) or PUBLIC_BASE_URL,
                )
    elif isinstance(data.get("keys"), list):
        _apply_game_unlocks(
            cid,
            data.get("titleId", 0),
            data.get("productId", ""),
            data.get("keys") or [],
            _clean_url(data.get("baseUrl")) or PUBLIC_BASE_URL,
        )


def _apply_game_unlocks(cid, title_id, product_id, keys, base_url):
    entry = _find_catalog(title_id=title_id, product_id=product_id)
    if not entry:
        return None
    base = (_clean_url(base_url) or PUBLIC_BASE_URL).rstrip("/")
    tid = entry["titleId"]
    slug = entry["slug"]
    catalog_keys = {a["key"] for a in entry["achievements"]}
    incoming = {k.strip() for k in (keys or []) if isinstance(k, str) and k.strip() in catalog_keys}

    ach_path = os.path.join(ACHIEVEMENTS_DIR, f"{cid}_{tid}.json")
    existing_list = _read_json(ach_path, [])
    existing_by_key = {}
    if isinstance(existing_list, list):
        for ea in existing_list:
            if isinstance(ea, dict) and ea.get("key"):
                existing_by_key[ea["key"]] = ea

    now_iso = _now_iso()
    cleaned = []
    earned_count = 0
    total_gs = 0
    possible_gs = 0

    for ach in entry["achievements"]:
        key = ach["key"]
        prev = existing_by_key.get(key) or {}
        was_earned = bool(prev.get("isEarned", False))
        is_earned = was_earned or (key in incoming)
        gs = int(ach["gamerscore"])
        possible_gs += gs
        if is_earned:
            earned_count += 1
            total_gs += gs
            earned_dt = _clean_str(prev.get("earnedDateTime"), 64) or now_iso
            pic_url = f"{base}/title-art/{slug}/{ach['icon']}"
        else:
            earned_dt = ""
            pic_url = f"{base}/title-art/{slug}/locked.png"

        cleaned.append({
            "key": key,
            "name": ach["name"],
            "description": ach["description"],
            "howToEarn": ach["description"],
            "gamerscore": gs,
            "isEarned": is_earned,
            "earnedDateTime": earned_dt,
            "earnedOnline": is_earned,
            "displayBeforeEarned": True,
            "pictureUrl": pic_url,
            "gameName": entry["name"],
        })

    _atomic_write_json(ach_path, cleaned)

    games_path = os.path.join(GAMES_DIR, f"{cid}.json")
    existing_games = _read_json(games_path, [])
    if not isinstance(existing_games, list):
        existing_games = []

    aliases = set(entry["aliases"])
    filtered = []
    prev_lp = ""
    for g in existing_games:
        if not isinstance(g, dict):
            continue
        gid = 0
        try:
            gid = int(g.get("id", 0))
        except Exception:
            pass
        gname = _clean_str(g.get("name"), 120).lower()
        if gid == tid or (gname and gname in aliases):
            lp = _clean_str(g.get("lastPlayed"), 64)
            if lp and lp > prev_lp:
                prev_lp = lp
            continue
        filtered.append(g)

    last_played = now_iso if now_iso >= prev_lp else prev_lp
    merged_game = {
        "id": tid,
        "name": entry["name"],
        "type": 0,
        "imageUrl": f"{base}/title-art/{slug}/box.png",
        "gameUrl": entry.get("gameUrl") or "https://store.live.net.co/games",
        "lastPlayed": last_played,
        "achievementsEarned": earned_count,
        "totalAchievements": len(cleaned),
        "gamerscore": total_gs,
        "totalPossibleGamerscore": possible_gs,
    }
    filtered.insert(0, merged_game)
    _atomic_write_json(games_path, filtered[:MAX_GAMES])

    return {
        "ok": True,
        "cid": cid,
        "titleId": tid,
        "achievementsEarned": earned_count,
        "totalAchievements": len(cleaned),
        "gamerscore": total_gs,
        "totalPossibleGamerscore": possible_gs,
    }


def sync_game_unlocks(user_str, title_id, product_id, keys, base_url):
    entry = _find_catalog(title_id=title_id, product_id=product_id)
    if not entry:
        return None, "Unknown game"
    base = (_clean_url(base_url) or PUBLIC_BASE_URL).rstrip("/")
    catalog_keys = {a["key"] for a in entry["achievements"]}
    valid_keys = sorted({k.strip() for k in (keys or []) if isinstance(k, str) and k.strip() in catalog_keys})

    cid = _resolve_cid_for_user(user_str)
    if cid:
        return _apply_game_unlocks(cid, entry["titleId"], entry["productId"], valid_keys, base), None

    uname = _clean_username(user_str)
    if not uname:
        return None, "Invalid username or CID"

    path = os.path.join(PENDING_SYNC_DIR, f"{uname}.json")
    with _lock:
        saved = _read_json(path, {})
        if not isinstance(saved, dict):
            saved = {}
        entries = saved.get("entries")
        if not isinstance(entries, dict):
            entries = {}
        tid_str = str(entry["titleId"])
        prev_item = entries.get(tid_str) if isinstance(entries.get(tid_str), dict) else {}
        merged_keys = sorted(set(prev_item.get("keys") or []) | set(valid_keys))
        entries[tid_str] = {
            "titleId": entry["titleId"],
            "productId": entry["productId"],
            "keys": merged_keys,
            "baseUrl": base,
            "updatedAt": _now_iso(),
        }
        _atomic_write_json(path, {"entries": entries})

    return {
        "ok": True,
        "queued": True,
        "titleId": entry["titleId"],
        "keysCount": len(merged_keys),
    }, None


def verify_owner_profile(cid, headers):
    cid = _clean_cid(cid)
    if not cid:
        return False, ""

    lower_headers = {k.lower(): v for k, v in (headers or {}).items() if isinstance(v, str)}
    auth = lower_headers.get("authorization", "").strip()
    api_key = lower_headers.get("x-onelive-api-key", "").strip()
    client_id = lower_headers.get("x-onelive-client-id", "").strip() or ONELIVE_CLIENT_ID

    if not auth.lower().startswith("bearer ") or len(api_key) < 8:
        return False, ""
    token = auth[7:].strip()
    if not token:
        return False, ""

    token_hash = hashlib.sha256(f"{token}:{api_key}:{client_id}".encode("utf-8")).hexdigest()
    now = time.time()
    with _lock:
        expired = [k for k, (_, exp) in _owner_cache.items() if exp <= now]
        for k in expired:
            del _owner_cache[k]
        cached = _owner_cache.get((token_hash, cid))
        if cached and cached[1] > now:
            cached_user = cached[0]
            cached_hit = True
        else:
            cached_user = ""
            cached_hit = False

    if cached_hit:
        if cached_user:
            _remember_user_cid(cached_user, cid)
        return True, cached_user

    st, data = _http_json(
        ONELIVE_ME_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "X-OneLive-Api-Key": api_key,
            "X-OneLive-Client-Id": client_id,
            "User-Agent": ONELIVE_USER_AGENT,
            "Accept": "application/json",
        },
    )
    if st != 200 or not isinstance(data, dict):
        return False, ""
    profile = data.get("profile")
    if not isinstance(profile, dict) or _clean_cid(profile.get("cid")) != cid:
        return False, ""
    username = _clean_str(profile.get("username") or profile.get("displayName") or "", 64)

    with _lock:
        _owner_cache[(token_hash, cid)] = (username, now + OWNER_CACHE_TTL)
    if username:
        _remember_user_cid(username, cid)
    return True, username


def verify_owner_headers(cid, headers):
    ok, _ = verify_owner_profile(cid, headers)
    return ok


def _manifest_paths_for_session(sess):
    paths = []
    cid = _clean_cid(sess.get("cid"))
    uname = _clean_username(sess.get("username"))
    if cid:
        paths.append(os.path.join(MANIFESTS_DIR, f"{cid}.bin"))
    if uname:
        paths.append(os.path.join(MANIFESTS_DIR, f"u_{uname}.bin"))
    return paths


def _session_has_avatar(sess):
    return any(os.path.isfile(p) for p in _manifest_paths_for_session(sess))


def create_web_session(cid, username, sub=""):
    _prune_dir(SESSIONS_DIR)
    token = secrets.token_hex(32)
    clean_cid = _clean_cid(cid) or ""
    clean_user = _clean_str(username, 64) or clean_cid or _clean_str(sub, 64)
    _atomic_write_json(
        os.path.join(SESSIONS_DIR, f"{token}.json"),
        {
            "cid": clean_cid,
            "username": clean_user,
            "sub": _clean_str(sub, 128),
            "expiresAt": time.time() + SESSION_TTL,
        },
    )
    if clean_cid and clean_user:
        _remember_user_cid(clean_user, clean_cid)
    return token


def get_web_session(headers):
    lower = {k.lower(): v for k, v in (headers or {}).items() if isinstance(v, str)}
    token = lower.get("x-web-session", "").strip().lower()
    if not TOKEN_RE.match(token):
        return None
    path = os.path.join(SESSIONS_DIR, f"{token}.json")
    data = _read_json(path, None)
    if not isinstance(data, dict) or float(data.get("expiresAt", 0)) <= time.time():
        _safe_remove(path)
        return None
    cid = _clean_cid(data.get("cid")) or ""
    username = _clean_str(data.get("username") or cid, 64)
    if not cid and not _clean_username(username):
        return None
    sona = data.get("sona") if isinstance(data.get("sona"), dict) else None
    sess = {
        "token": token,
        "cid": cid,
        "username": username,
        "sonaLinked": bool(sona and sona.get("access")),
        "sonaUser": _clean_str((sona or {}).get("username") or "", 64),
        "_raw": data,
    }
    sess["hasAvatar"] = _session_has_avatar(sess)
    return sess


def _session_public(sess):
    return {
        "ok": True,
        "cid": sess["cid"],
        "username": sess["username"],
        "hasAvatar": sess["hasAvatar"],
        "sonaLinked": sess["sonaLinked"],
        "sonaUser": sess["sonaUser"],
    }


def _save_session_raw(token, data):
    _atomic_write_json(os.path.join(SESSIONS_DIR, f"{token}.json"), data)


def delete_web_session(headers):
    lower = {k.lower(): v for k, v in (headers or {}).items() if isinstance(v, str)}
    token = lower.get("x-web-session", "").strip().lower()
    if TOKEN_RE.match(token):
        _safe_remove(os.path.join(SESSIONS_DIR, f"{token}.json"))


def _oauth_enabled():
    return bool(ONELIVE_WEB_CLIENT_ID)


def _start_oauth_redirect(headers):
    _prune_dir(OAUTH_DIR)
    redirect_uri = ONELIVE_WEB_REDIRECT_URI or _infer_base_url(headers, "/auth/callback")
    if not redirect_uri:
        return None
    state = _b64url(secrets.token_bytes(24))
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    scopes = ONELIVE_WEB_SCOPES or ("openid profile read_profile read_network" if ONELIVE_API_KEY else "openid profile read_profile")

    _atomic_write_json(
        os.path.join(OAUTH_DIR, f"ol_{state}.json"),
        {"verifier": verifier, "redirect": redirect_uri, "expiresAt": time.time() + 600},
    )
    params = urllib.parse.urlencode(
        {
            "client_id": ONELIVE_WEB_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "state": state,
            "scope": scopes,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
    )
    return f"{ONELIVE_AUTH_URL}?{params}"


def _finish_oauth_callback(code, state):
    if not code or not state or not re.match(r"^[A-Za-z0-9_-]{16,128}$", state):
        return None
    state_path = os.path.join(OAUTH_DIR, f"ol_{state}.json")
    saved = _read_json(state_path, None)
    _safe_remove(state_path)
    if not isinstance(saved, dict) or float(saved.get("expiresAt", 0)) <= time.time():
        return None

    form = {
        "grant_type": "authorization_code",
        "client_id": ONELIVE_WEB_CLIENT_ID,
        "redirect_uri": saved.get("redirect", ""),
        "code": code,
        "code_verifier": saved.get("verifier", ""),
    }
    if ONELIVE_WEB_CLIENT_SECRET:
        form["client_secret"] = ONELIVE_WEB_CLIENT_SECRET

    st, tok = _http_json(
        ONELIVE_TOKEN_URL,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": ONELIVE_USER_AGENT,
            "Accept": "application/json",
        },
        data=urllib.parse.urlencode(form).encode("utf-8"),
    )
    if st < 200 or st >= 300 or not isinstance(tok, dict):
        return None

    access_token = tok.get("access_token", "")
    id_token = tok.get("id_token", "")
    if not access_token:
        return None

    cid = ""
    username = ""
    sub = ""

    # 1. Try Network API if ONELIVE_API_KEY is configured (gives exact 16-hex CID + username)
    if ONELIVE_API_KEY:
        mst, me = _http_json(
            ONELIVE_ME_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "X-OneLive-Api-Key": ONELIVE_API_KEY,
                "X-OneLive-Client-Id": ONELIVE_WEB_CLIENT_ID,
                "User-Agent": ONELIVE_USER_AGENT,
                "Accept": "application/json",
            },
        )
        if mst == 200 and isinstance(me, dict):
            prof = me.get("profile") if isinstance(me.get("profile"), dict) else {}
            cid = _clean_cid(prof.get("cid")) or ""
            username = _clean_str(prof.get("username") or prof.get("displayName") or "", 64)

    # 2. Try Profile API (needs read_profile scope, no API key required)
    if not username:
        pst, pdata = _http_json(
            ONELIVE_PROFILE_ME_URL,
            headers={
                "Authorization": f"Bearer {access_token}",
                "User-Agent": ONELIVE_USER_AGENT,
                "Accept": "application/json",
            },
        )
        if pst == 200 and isinstance(pdata, dict):
            user = pdata.get("user") if isinstance(pdata.get("user"), dict) else {}
            username = _clean_str(user.get("username") or "", 64)
            sub = _clean_str(user.get("id") or "", 128)
            if not cid:
                cid = _clean_cid(user.get("cid")) or ""

    # 3. Try OIDC userinfo endpoint
    if not username:
        ust, uinfo = _http_json(
            ONELIVE_USERINFO_URL,
            headers={"Authorization": f"Bearer {access_token}", "User-Agent": ONELIVE_USER_AGENT, "Accept": "application/json"},
        )
        if ust == 200 and isinstance(uinfo, dict):
            username = _clean_str(uinfo.get("username") or uinfo.get("preferred_username") or uinfo.get("name") or "", 64)
            sub = sub or _clean_str(uinfo.get("sub") or "", 128)

    # 4. Fallback to id_token claims received directly over TLS from token endpoint
    if not username and id_token:
        claims = _decode_jwt_payload(id_token)
        username = _clean_str(claims.get("username") or claims.get("preferred_username") or claims.get("name") or "", 64)
        sub = sub or _clean_str(claims.get("sub") or "", 128)

    if not cid and not _clean_username(username):
        return None
    return create_web_session(cid, username, sub)


def _sona_api(path, body=None, token=None):
    url = f"{SONA_API_BASE}/{path.lstrip('/')}"
    headers = {"User-Agent": ONELIVE_USER_AGENT, "Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    return _http_json(url, method="POST" if body is not None else "GET", headers=headers, data=data, timeout=15)


def _start_sona_login(web_token, headers):
    token = (web_token or "").strip().lower()
    if not TOKEN_RE.match(token):
        return None, "not_linked"
    data = _read_json(os.path.join(SESSIONS_DIR, f"{token}.json"), None)
    if not isinstance(data, dict) or float(data.get("expiresAt", 0)) <= time.time():
        return None, "not_linked"
    redirect_uri = SONA_REDIRECT_URI or _infer_base_url(headers, "/sona/callback")
    if not redirect_uri:
        return None, "bad_redirect"

    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = _b64url(secrets.token_bytes(24))
    _atomic_write_json(
        os.path.join(OAUTH_DIR, f"sona_{state}.json"),
        {"session": token, "verifier": verifier, "redirect": redirect_uri, "expiresAt": time.time() + 600},
    )
    params = urllib.parse.urlencode(
        {
            "client": SONA_APP_ID,
            "redirect": redirect_uri,
            "method": "S256",
            "challenge": challenge,
            "state": state,
            "scope": "avatar:read",
        }
    )
    return f"{SONA_SITE}/link.html?{params}", None


def _finish_sona_callback(code, state):
    if not code or not state or not re.match(r"^[A-Za-z0-9_-]{16,128}$", state):
        return False
    state_path = os.path.join(OAUTH_DIR, f"sona_{state}.json")
    saved = _read_json(state_path, None)
    _safe_remove(state_path)
    if not isinstance(saved, dict) or float(saved.get("expiresAt", 0)) <= time.time():
        return False
    web_token = str(saved.get("session", "")).strip().lower()
    if not TOKEN_RE.match(web_token):
        return False
    sess_data = _read_json(os.path.join(SESSIONS_DIR, f"{web_token}.json"), None)
    if not isinstance(sess_data, dict) or float(sess_data.get("expiresAt", 0)) <= time.time():
        return False

    st, tok = _sona_api(
        "token",
        {
            "grant_type": "authorization_code",
            "client": SONA_APP_ID,
            "redirect": saved.get("redirect", ""),
            "code": code,
            "verifier": saved.get("verifier", ""),
        },
    )
    if st < 200 or st >= 300 or not isinstance(tok, dict):
        return False
    access = tok.get("access_token")
    expires_in = float(tok.get("expires_in") or 0)
    if not access or expires_in <= 0:
        return False

    sess_data["sona"] = {
        "access": access,
        "refresh": tok.get("refresh_token") or "",
        "until": time.time() + expires_in,
        "username": _clean_str(tok.get("username") or "", 64),
    }
    _save_session_raw(web_token, sess_data)
    return True


def _ensure_sona_token(sess):
    raw = sess.get("_raw")
    sona = raw.get("sona") if isinstance(raw, dict) else None
    if not isinstance(sona, dict) or not sona.get("access"):
        return None, ""
    if float(sona.get("until") or 0) > time.time() + 60:
        return sona["access"], _clean_str(sona.get("username") or "", 64)
    refresh = sona.get("refresh") or ""
    if not refresh:
        raw.pop("sona", None)
        _save_session_raw(sess["token"], raw)
        return None, ""
    st, tok = _sona_api("token", {"grant_type": "refresh_token", "client": SONA_APP_ID, "refresh_token": refresh})
    if st < 200 or st >= 300 or not isinstance(tok, dict) or not tok.get("access_token"):
        if st in (400, 401):
            raw.pop("sona", None)
            _save_session_raw(sess["token"], raw)
        return None, ""
    sona["access"] = tok["access_token"]
    sona["refresh"] = tok.get("refresh_token") or refresh
    sona["until"] = time.time() + float(tok.get("expires_in") or 3600)
    if tok.get("username"):
        sona["username"] = _clean_str(tok["username"], 64)
    raw["sona"] = sona
    _save_session_raw(sess["token"], raw)
    return sona["access"], _clean_str(sona.get("username") or "", 64)


def _get_sona_slots_for_session(sess):
    token, uname = _ensure_sona_token(sess)
    if not token:
        return False, "", []
    st, items = _sona_api("slots", None, token)
    if st == 401:
        raw = sess.get("_raw") or {}
        raw.pop("sona", None)
        _save_session_raw(sess["token"], raw)
        return False, "", []
    if st < 200 or st >= 300 or not isinstance(items, list):
        return False, uname, []
    valid = []
    for s in items:
        if not isinstance(s, dict):
            continue
        idx = s.get("idx")
        manifest = s.get("manifest")
        if isinstance(idx, int) and 0 <= idx < 20 and isinstance(manifest, str) and len(manifest) >= 1330:
            valid.append(
                {
                    "idx": idx,
                    "name": _clean_str(s.get("name") or f"Avatar {idx + 1}", 64),
                    "manifest": manifest,
                    "at": s.get("at") or 0,
                }
            )
    valid.sort(key=lambda x: x.get("at") or 0, reverse=True)
    return True, uname, valid


def _unlink_sona_for_session(sess):
    raw = sess.get("_raw") or {}
    sona = raw.get("sona") if isinstance(raw.get("sona"), dict) else None
    if sona and sona.get("access"):
        _sona_api("revoke", {}, sona["access"])
    raw.pop("sona", None)
    _save_session_raw(sess["token"], raw)


def _compute_games_totals(games):
    total_gs = 0
    total_possible = 0
    for g in games:
        total_gs += max(0, int(g.get("gamerscore") or 0))
        total_possible += max(0, int(g.get("totalPossibleGamerscore") or 0))
    return total_gs, total_possible


def _sanitize_game(item):
    if not isinstance(item, dict):
        return None
    try:
        game_id = int(item.get("id", 0))
    except Exception:
        return None
    if game_id <= 0 or game_id > 0xFFFFFFFF:
        return None
    name = _clean_str(item.get("name"), 120)
    if not name:
        return None
    try:
        game_type = max(0, int(item.get("type", 0)))
        ach_earned = max(0, int(item.get("achievementsEarned", 0)))
        ach_total = max(0, int(item.get("totalAchievements", 0)))
        gs = max(0, int(item.get("gamerscore", 0)))
        gs_total = max(0, int(item.get("totalPossibleGamerscore", 0)))
    except Exception:
        game_type = ach_earned = ach_total = gs = gs_total = 0

    return {
        "id": game_id,
        "name": name,
        "type": game_type,
        "imageUrl": _clean_url(item.get("imageUrl")),
        "gameUrl": _clean_url(item.get("gameUrl")),
        "lastPlayed": _clean_str(item.get("lastPlayed"), 64) or _now_iso(),
        "achievementsEarned": ach_earned,
        "totalAchievements": ach_total,
        "gamerscore": gs,
        "totalPossibleGamerscore": gs_total,
    }


def _sanitize_achievement(item):
    if not isinstance(item, dict):
        return None
    key = _clean_str(item.get("key") or item.get("id") or "", 64)
    name = _clean_str(item.get("name"), 120)
    if not key or not name:
        return None
    try:
        gs = max(0, int(item.get("gamerscore", 0)))
    except Exception:
        gs = 0
    return {
        "key": key,
        "name": name,
        "description": _clean_str(item.get("description"), 400),
        "howToEarn": _clean_str(item.get("howToEarn"), 400),
        "gamerscore": gs,
        "isEarned": bool(item.get("isEarned", False)),
        "earnedDateTime": _clean_str(item.get("earnedDateTime"), 64),
        "earnedOnline": bool(item.get("earnedOnline", False)),
        "displayBeforeEarned": bool(item.get("displayBeforeEarned", True)),
        "pictureUrl": _clean_url(item.get("pictureUrl")),
        "gameName": _clean_str(item.get("gameName"), 120),
    }


def get_profile_data(cid):
    stored = _read_json(os.path.join(PROFILES_DIR, f"{cid}.json"), {})
    if not isinstance(stored, dict):
        stored = {}
    games = _read_json(os.path.join(GAMES_DIR, f"{cid}.json"), [])
    gs, _ = _compute_games_totals(games if isinstance(games, list) else [])
    return {
        "cid": cid,
        "name": _clean_str(stored.get("name"), 64),
        "motto": _clean_str(stored.get("motto"), 100),
        "bio": _clean_str(stored.get("bio"), 500),
        "location": _clean_str(stored.get("location"), 64),
        "gamerscore": gs,
        "updatedAt": _clean_str(stored.get("updatedAt"), 64),
    }


def update_profile_data(cid, payload):
    if not isinstance(payload, dict):
        return None
    path = os.path.join(PROFILES_DIR, f"{cid}.json")
    existing = _read_json(path, {})
    if not isinstance(existing, dict):
        existing = {}
    for field, max_len in {"name": 64, "motto": 100, "bio": 500, "location": 64}.items():
        if field in payload:
            existing[field] = _clean_str(payload.get(field), max_len)
    existing["updatedAt"] = _now_iso()
    _atomic_write_json(path, existing)
    return get_profile_data(cid)


def get_games_data(cid):
    games = _read_json(os.path.join(GAMES_DIR, f"{cid}.json"), [])
    if not isinstance(games, list):
        games = []
    gs, total_possible = _compute_games_totals(games)
    return {"cid": cid, "gamerscore": gs, "totalPossibleGamerscore": total_possible, "games": games}


def update_games_data(cid, payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("games"), list):
        return None
    path = os.path.join(GAMES_DIR, f"{cid}.json")
    existing_list = _read_json(path, [])
    existing_by_id = {}
    existing_by_name = {}
    if isinstance(existing_list, list):
        for eg in existing_list:
            if not isinstance(eg, dict):
                continue
            try:
                eg_id = int(eg.get("id", 0))
            except Exception:
                eg_id = 0
            if eg_id > 0:
                existing_by_id[eg_id] = eg
            eg_name = _clean_str(eg.get("name"), 120).lower()
            if eg_name:
                existing_by_name[eg_name] = eg

    cleaned = []
    seen = set()
    for raw in payload["games"][:MAX_GAMES]:
        g = _sanitize_game(raw)
        if not g:
            continue
        catalog = _find_catalog_by_game(g["id"], g["name"])
        if catalog:
            g["id"] = catalog["titleId"]
            g["name"] = catalog["name"]
            if not g["imageUrl"]:
                g["imageUrl"] = f"{PUBLIC_BASE_URL}/title-art/{catalog['slug']}/box.png"
        if g["id"] in seen:
            continue
        prev = existing_by_id.get(g["id"]) or existing_by_name.get(g["name"].lower())
        if prev:
            if g["gamerscore"] == 0 and g["totalAchievements"] == 0:
                g["achievementsEarned"] = max(0, int(prev.get("achievementsEarned") or 0))
                g["totalAchievements"] = max(0, int(prev.get("totalAchievements") or 0))
                g["gamerscore"] = max(0, int(prev.get("gamerscore") or 0))
                g["totalPossibleGamerscore"] = max(0, int(prev.get("totalPossibleGamerscore") or 0))
            prev_lp = _clean_str(prev.get("lastPlayed"), 64)
            if prev_lp and prev_lp > g["lastPlayed"]:
                g["lastPlayed"] = prev_lp
            if not g["imageUrl"] and prev.get("imageUrl"):
                g["imageUrl"] = _clean_url(prev.get("imageUrl"))
        seen.add(g["id"])
        cleaned.append(g)

    if isinstance(existing_list, list):
        for eg in existing_list:
            if not isinstance(eg, dict):
                continue
            g = _sanitize_game(eg)
            if not g or g["id"] in seen:
                continue
            if g["totalAchievements"] > 0 or g["achievementsEarned"] > 0:
                seen.add(g["id"])
                cleaned.append(g)

    _atomic_write_json(path, cleaned[:MAX_GAMES])
    return get_games_data(cid)


def get_achievements_data(cid, title_id):
    items = _read_json(os.path.join(ACHIEVEMENTS_DIR, f"{cid}_{int(title_id)}.json"), [])
    if not isinstance(items, list):
        items = []
    gs = sum(max(0, int(a.get("gamerscore") or 0)) for a in items if a.get("isEarned"))
    possible = sum(max(0, int(a.get("gamerscore") or 0)) for a in items)
    return {"cid": cid, "titleId": int(title_id), "gamerscore": gs, "totalPossibleGamerscore": possible, "achievements": items}


def update_achievements_data(cid, title_id, payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("achievements"), list):
        return None
    title_id = int(title_id)
    cleaned = []
    seen = set()
    for raw in payload["achievements"][:MAX_ACHIEVEMENTS]:
        a = _sanitize_achievement(raw)
        if a and a["key"] not in seen:
            seen.add(a["key"])
            cleaned.append(a)
    _atomic_write_json(os.path.join(ACHIEVEMENTS_DIR, f"{cid}_{title_id}.json"), cleaned)

    result = get_achievements_data(cid, title_id)
    games_path = os.path.join(GAMES_DIR, f"{cid}.json")
    games = _read_json(games_path, [])
    if isinstance(games, list):
        earned_count = sum(1 for a in cleaned if a["isEarned"])
        for g in games:
            if int(g.get("id", 0)) == title_id:
                g["achievementsEarned"] = earned_count
                g["totalAchievements"] = len(cleaned)
                g["gamerscore"] = result["gamerscore"]
                g["totalPossibleGamerscore"] = result["totalPossibleGamerscore"]
                _atomic_write_json(games_path, games)
                break
    return result


def get_hidden_messages(cid):
    data = _read_json(os.path.join(HIDDEN_DIR, f"{cid}.json"), [])
    return [k for k in data if isinstance(k, str)][:MAX_LIST_ITEMS] if isinstance(data, list) else []


def add_hidden_message(cid, key):
    cleaned = _clean_str(key, 300)
    if not cleaned:
        return None
    items = get_hidden_messages(cid)
    if cleaned not in items:
        items.append(cleaned)
    items = items[-MAX_LIST_ITEMS:]
    _atomic_write_json(os.path.join(HIDDEN_DIR, f"{cid}.json"), items)
    return items


def get_blocks(cid):
    data = _read_json(os.path.join(BLOCKS_DIR, f"{cid}.json"), {})
    if not isinstance(data, dict):
        return {"cids": [], "gamertags": []}
    cids = [_clean_cid(c) for c in data.get("cids", []) if _clean_cid(c)]
    tags = [t.strip().lower() for t in data.get("gamertags", []) if isinstance(t, str) and t.strip()]
    return {"cids": cids[-MAX_LIST_ITEMS:], "gamertags": tags[-MAX_LIST_ITEMS:]}


def add_block(cid, target_cid="", target_tag=""):
    blocks = get_blocks(cid)
    norm_cid = _clean_cid(target_cid)
    norm_tag = _clean_str(target_tag, 64).lower()
    if not norm_cid and not norm_tag:
        return None
    if norm_cid and norm_cid not in blocks["cids"]:
        blocks["cids"].append(norm_cid)
    if norm_tag and norm_tag not in blocks["gamertags"]:
        blocks["gamertags"].append(norm_tag)
    blocks["cids"] = blocks["cids"][-MAX_LIST_ITEMS:]
    blocks["gamertags"] = blocks["gamertags"][-MAX_LIST_ITEMS:]
    _atomic_write_json(os.path.join(BLOCKS_DIR, f"{cid}.json"), blocks)
    return blocks


def remove_block(cid, target):
    blocks = get_blocks(cid)
    norm_cid = _clean_cid(target)
    norm_tag = (target or "").strip().lower()
    blocks["cids"] = [c for c in blocks["cids"] if c != norm_cid]
    blocks["gamertags"] = [t for t in blocks["gamertags"] if t != norm_tag]
    _atomic_write_json(os.path.join(BLOCKS_DIR, f"{cid}.json"), blocks)
    return blocks


def parse_live_store_games_html(page_html):
    games = []
    pattern = re.compile(
        r'<a\s+[^>]*href="/game/(\d+)"[^>]*>.*?<img\s+[^>]*src="([^"]+)"[^>]*>.*?</a>\s*<h2\s+class="app-name"[^>]*>(.*?)</h2>',
        re.S | re.I,
    )
    for match in pattern.finditer(page_html or ""):
        gid_str, img_src, raw_title = match.groups()
        title = re.sub(r"<[^>]+>", "", raw_title)
        title = html_lib.unescape(title).strip()
        title = re.sub(r"^[★☆]\s*", "", title).strip()
        icon_url = _clean_url(html_lib.unescape(img_src))
        gid = int(gid_str)
        if title and icon_url:
            games.append(
                {
                    "id": gid,
                    "name": title,
                    "iconUrl": icon_url,
                    "url": f"https://store.live.net.co/game/{gid}",
                }
            )
    return games


def get_live_store_games():
    now = time.time()
    with _lock:
        if _store_cache["games"] and _store_cache["expires_at"] > now:
            return _store_cache["games"]

    parsed = None
    try:
        req = urllib.request.Request(
            LIVE_STORE_GAMES_URL,
            headers={"User-Agent": ONELIVE_USER_AGENT, "Accept": "text/html"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            if resp.status == 200:
                body = resp.read().decode("utf-8", errors="replace")
                parsed = parse_live_store_games_html(body)
    except Exception:
        parsed = None

    if parsed:
        with _lock:
            _store_cache["games"] = parsed
            _store_cache["expires_at"] = now + STORE_CACHE_TTL
        return parsed
    return FALLBACK_STORE_GAMES


def get_spotlight_tiles():
    custom = _read_json(os.path.join(DATA_DIR, "spotlight.json"), None)
    if isinstance(custom, dict) and isinstance(custom.get("tiles"), list) and custom["tiles"]:
        return custom["tiles"]
    return []


if HAS_FLASK:
    bp = Blueprint("games_backend", __name__)

    @bp.after_request
    def _add_cors(resp):
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Allow-Methods"] = "GET, PUT, POST, DELETE, OPTIONS"
        resp.headers["Access-Control-Allow-Headers"] = (
            "Content-Type, Authorization, X-OneLive-Api-Key, X-OneLive-Client-Id, X-Web-Session"
        )
        return resp

    @bp.route("/health", methods=["GET"])
    def health():
        return jsonify({
            "ok": True,
            "service": "games-backend",
            "version": 8,
            "oneLiveConfigured": _oauth_enabled(),
            "sonaAppId": SONA_APP_ID,
        })

    @bp.route("/title-art/<slug>/<asset>", methods=["GET"])
    def title_art_route(slug, asset):
        data = _get_title_asset(slug, asset)
        if data is None:
            return jsonify({"error": "Not found"}), 404
        resp = make_response(data)
        resp.headers["Content-Type"] = "image/png"
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp

    @bp.route("/game-sync/unlock", methods=["POST", "OPTIONS"])
    def game_sync_unlock_route():
        if request.method == "OPTIONS":
            return "", 204
        payload = request.get_json(silent=True) or {}
        if not isinstance(payload, dict):
            return jsonify({"error": "Invalid JSON"}), 400
        base_url = _infer_base_url(request.headers, "") or PUBLIC_BASE_URL
        result, err = sync_game_unlocks(
            payload.get("user", ""),
            payload.get("titleId", 0),
            payload.get("productId", ""),
            payload.get("keys") or [],
            base_url,
        )
        if err:
            return jsonify({"error": err}), 400
        return jsonify(result)

    @bp.route("/store/games", methods=["GET"])
    def store_games_route():
        return jsonify({"games": get_live_store_games()})

    @bp.route("/auth/config", methods=["GET"])
    def auth_config():
        return jsonify({"oauthEnabled": _oauth_enabled()})

    @bp.route("/auth/login", methods=["GET"])
    def auth_login():
        if not _oauth_enabled():
            return redirect("/#auth_err=not_configured")
        url = _start_oauth_redirect(request.headers)
        return redirect(url if url else "/#auth_err=1")

    @bp.route("/auth/callback", methods=["GET"])
    def auth_callback():
        if request.args.get("error"):
            return redirect("/#auth_err=denied")
        token = _finish_oauth_callback(request.args.get("code", ""), request.args.get("state", ""))
        return redirect(f"/#session={token}" if token else "/#auth_err=1")

    @bp.route("/sona/login", methods=["GET"])
    def sona_login_route():
        url, err = _start_sona_login(request.args.get("session", ""), request.headers)
        return redirect(f"/#sona_err={err}" if err else url)

    @bp.route("/sona/callback", methods=["GET"])
    def sona_callback_route():
        if request.args.get("error"):
            return redirect("/#sona_err=denied")
        ok = _finish_sona_callback(request.args.get("code", ""), request.args.get("state", ""))
        return redirect("/#sona_ok=1" if ok else "/#sona_err=1")

    @bp.route("/me", methods=["GET", "OPTIONS"])
    def me_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not signed in"}), 401
        return jsonify(_session_public(sess))

    @bp.route("/me/avatar", methods=["DELETE", "OPTIONS"])
    def me_avatar_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not signed in"}), 401
        for p in _manifest_paths_for_session(sess):
            _safe_remove(p)
        return jsonify({"ok": True})

    @bp.route("/me/logout", methods=["POST", "OPTIONS"])
    def me_logout_route():
        if request.method == "OPTIONS":
            return "", 204
        delete_web_session(request.headers)
        return jsonify({"ok": True})

    @bp.route("/me/sona/slots", methods=["GET", "OPTIONS"])
    def me_sona_slots_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not signed in"}), 401
        ok, uname, slots = _get_sona_slots_for_session(sess)
        if not ok:
            return jsonify({"error": "360sona session expired"}), 401
        return jsonify({"ok": True, "sonaUser": uname, "slots": slots})

    @bp.route("/me/sona/use", methods=["POST", "OPTIONS"])
    def me_sona_use_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not signed in"}), 401
        payload = request.get_json(silent=True) or {}
        manifest_str = payload.get("manifest")
        if not isinstance(manifest_str, str) or not manifest_str.strip():
            idx = payload.get("idx")
            ok, _, slots = _get_sona_slots_for_session(sess)
            if not ok:
                return jsonify({"error": "360sona not linked"}), 401
            hit = next((s for s in slots if s["idx"] == idx), None)
            if not hit:
                return jsonify({"error": "Avatar slot not found"}), 404
            manifest_str = hit["manifest"]
        raw = extract_manifest_bytes(manifest_str.encode("utf-8"))
        if not raw:
            return jsonify({"error": "Invalid avatar manifest"}), 400
        paths = _manifest_paths_for_session(sess)
        for p in paths:
            _atomic_write_bytes(p, raw)
        return jsonify({"ok": True, "cid": sess["cid"], "username": sess["username"], "size": len(raw)})

    @bp.route("/me/sona/unlink", methods=["POST", "OPTIONS"])
    def me_sona_unlink_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not signed in"}), 401
        _unlink_sona_for_session(sess)
        return jsonify({"ok": True})

    @bp.route("/manifest/u/<username>", methods=["GET", "OPTIONS"])
    def manifest_by_username_route(username):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_username(username)
        if not clean:
            return jsonify({"error": "Invalid username"}), 400
        path = os.path.join(MANIFESTS_DIR, f"u_{clean}.bin")
        if not os.path.isfile(path):
            return jsonify({"error": "Not found"}), 404
        with open(path, "rb") as f:
            data = f.read()
        resp = make_response(data)
        resp.headers["Content-Type"] = "application/octet-stream"
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @bp.route("/manifest/<cid>", methods=["GET", "PUT", "DELETE", "OPTIONS"])
    @bp.route("/avatar/<cid>", methods=["GET", "PUT", "DELETE", "OPTIONS"])
    def manifest_route(cid):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        path = os.path.join(MANIFESTS_DIR, f"{clean}.bin")

        if request.method == "GET":
            if not os.path.isfile(path):
                return jsonify({"error": "Not found"}), 404
            with open(path, "rb") as f:
                data = f.read()
            resp = make_response(data)
            resp.headers["Content-Type"] = "application/octet-stream"
            resp.headers["Cache-Control"] = "no-store"
            return resp

        ok, username = verify_owner_profile(clean, request.headers)
        if not ok:
            return jsonify({"error": "Unauthorized"}), 401

        if request.method == "PUT":
            raw = extract_manifest_bytes(request.get_data(cache=False, as_text=False))
            if not raw:
                return jsonify({"error": "Invalid manifest"}), 400
            _atomic_write_bytes(path, raw)
            uname = _clean_username(username)
            if uname:
                _atomic_write_bytes(os.path.join(MANIFESTS_DIR, f"u_{uname}.bin"), raw)
            return jsonify({"ok": True, "cid": clean, "size": len(raw)})

        if not os.path.isfile(path):
            return jsonify({"error": "Not found"}), 404
        os.remove(path)
        uname = _clean_username(username)
        if uname:
            _safe_remove(os.path.join(MANIFESTS_DIR, f"u_{uname}.bin"))
        return jsonify({"ok": True})

    @bp.route("/profile/<cid>", methods=["GET", "PUT", "OPTIONS"])
    def profile_route(cid):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        if request.method == "GET":
            return jsonify(get_profile_data(clean))
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        updated = update_profile_data(clean, request.get_json(silent=True))
        return jsonify(updated) if updated is not None else (jsonify({"error": "Invalid JSON"}), 400)

    @bp.route("/games/<cid>", methods=["GET", "PUT", "OPTIONS"])
    def games_route(cid):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        if request.method == "GET":
            return jsonify(get_games_data(clean))
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        updated = update_games_data(clean, request.get_json(silent=True))
        return jsonify(updated) if updated is not None else (jsonify({"error": "Invalid JSON"}), 400)

    @bp.route("/achievements/<cid>/<int:title_id>", methods=["GET", "PUT", "OPTIONS"])
    def achievements_route(cid, title_id):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean or title_id <= 0 or title_id > 0xFFFFFFFF:
            return jsonify({"error": "Invalid parameters"}), 400
        if request.method == "GET":
            return jsonify(get_achievements_data(clean, title_id))
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        updated = update_achievements_data(clean, title_id, request.get_json(silent=True))
        return jsonify(updated) if updated is not None else (jsonify({"error": "Invalid JSON"}), 400)

    @bp.route("/hidden-messages/<cid>", methods=["GET", "POST", "OPTIONS"])
    def hidden_messages_route(cid):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        if request.method == "GET":
            return jsonify({"cid": clean, "keys": get_hidden_messages(clean)})
        items = add_hidden_message(clean, (request.get_json(silent=True) or {}).get("key", ""))
        return jsonify({"ok": True, "count": len(items)}) if items is not None else (jsonify({"error": "Missing key"}), 400)

    @bp.route("/blocks/<cid>", methods=["GET", "POST", "OPTIONS"])
    def blocks_route(cid):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        if request.method == "GET":
            blocks = get_blocks(clean)
            return jsonify({"cid": clean, "cids": blocks["cids"], "gamertags": blocks["gamertags"]})
        payload = request.get_json(silent=True) or {}
        blocks = add_block(clean, payload.get("cid", ""), payload.get("gamertag", ""))
        if blocks is None:
            return jsonify({"error": "Provide cid or gamertag"}), 400
        return jsonify({"ok": True, "cids": blocks["cids"], "gamertags": blocks["gamertags"]})

    @bp.route("/blocks/<cid>/<target>", methods=["DELETE", "OPTIONS"])
    def remove_block_route(cid, target):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        remove_block(clean, target)
        return jsonify({"ok": True})

    @bp.route("/spotlight", methods=["GET"])
    def spotlight_route():
        return jsonify({"tiles": get_spotlight_tiles()})

    app = Flask(__name__)
    app.register_blueprint(bp)

    @app.route("/", methods=["GET"])
    def standalone_index():
        return send_from_directory(BASE_DIR, "index.html", mimetype="text/html; charset=utf-8")
else:
    bp = None
    app = None


class _FallbackHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, PUT, POST, DELETE, OPTIONS")
        self.send_header(
            "Access-Control-Allow-Headers",
            "Content-Type, Authorization, X-OneLive-Api-Key, X-OneLive-Client-Id, X-Web-Session",
        )

    def _send_json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, code, data, content_type):
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _redirect(self, loc):
        self.send_response(302)
        self.send_header("Location", loc)
        self.end_headers()

    def _read_body(self):
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(min(length, MAX_MANIFEST_INPUT + 1024)) if length > 0 else b""

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _dispatch(self, method):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = urllib.parse.parse_qs(parsed.query)
        hdrs = dict(self.headers.items())

        if path == "/" and method == "GET":
            full = os.path.join(BASE_DIR, "index.html")
            return self._send_bytes(200, open(full, "rb").read(), "text/html; charset=utf-8") if os.path.isfile(full) else self._send_json(200, {"ok": True})

        if path == "/health" and method == "GET":
            return self._send_json(200, {"ok": True, "service": "games-backend", "version": 8, "oneLiveConfigured": _oauth_enabled(), "sonaAppId": SONA_APP_ID})

        m = re.match(r"^/title-art/([^/]+)/([^/]+)$", path)
        if m and method == "GET":
            data = _get_title_asset(urllib.parse.unquote(m.group(1)), urllib.parse.unquote(m.group(2)))
            if data is None:
                return self._send_json(404, {"error": "Not found"})
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/game-sync/unlock" and method == "POST":
            try:
                payload = json.loads(self._read_body().decode("utf-8"))
            except Exception:
                return self._send_json(400, {"error": "Invalid JSON"})
            if not isinstance(payload, dict):
                return self._send_json(400, {"error": "Invalid JSON"})
            base_url = _infer_base_url(hdrs, "") or PUBLIC_BASE_URL
            result, err = sync_game_unlocks(
                payload.get("user", ""),
                payload.get("titleId", 0),
                payload.get("productId", ""),
                payload.get("keys") or [],
                base_url,
            )
            return self._send_json(400, {"error": err}) if err else self._send_json(200, result)

        if path == "/store/games" and method == "GET":
            return self._send_json(200, {"games": get_live_store_games()})

        if path == "/auth/config" and method == "GET":
            return self._send_json(200, {"oauthEnabled": _oauth_enabled()})

        if path == "/auth/login" and method == "GET":
            if not _oauth_enabled():
                return self._redirect("/#auth_err=not_configured")
            url = _start_oauth_redirect(hdrs)
            return self._redirect(url if url else "/#auth_err=1")

        if path == "/auth/callback" and method == "GET":
            if (query.get("error") or [""])[0]:
                return self._redirect("/#auth_err=denied")
            tok = _finish_oauth_callback((query.get("code") or [""])[0], (query.get("state") or [""])[0])
            return self._redirect(f"/#session={tok}" if tok else "/#auth_err=1")

        if path == "/sona/login" and method == "GET":
            url, err = _start_sona_login((query.get("session") or [""])[0], hdrs)
            return self._redirect(f"/#sona_err={err}" if err else url)

        if path == "/sona/callback" and method == "GET":
            if (query.get("error") or [""])[0]:
                return self._redirect("/#sona_err=denied")
            ok = _finish_sona_callback((query.get("code") or [""])[0], (query.get("state") or [""])[0])
            return self._redirect("/#sona_ok=1" if ok else "/#sona_err=1")

        if path == "/spotlight" and method == "GET":
            return self._send_json(200, {"tiles": get_spotlight_tiles()})

        if path == "/me" and method == "GET":
            sess = get_web_session(hdrs)
            return self._send_json(200, _session_public(sess)) if sess else self._send_json(401, {"error": "Not signed in"})

        if path == "/me/avatar" and method == "DELETE":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not signed in"})
            for p in _manifest_paths_for_session(sess):
                _safe_remove(p)
            return self._send_json(200, {"ok": True})

        if path == "/me/logout" and method == "POST":
            delete_web_session(hdrs)
            return self._send_json(200, {"ok": True})

        if path == "/me/sona/slots" and method == "GET":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not signed in"})
            ok, uname, slots = _get_sona_slots_for_session(sess)
            return self._send_json(200, {"ok": True, "sonaUser": uname, "slots": slots}) if ok else self._send_json(401, {"error": "360sona session expired"})

        if path == "/me/sona/use" and method == "POST":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not signed in"})
            try:
                payload = json.loads(self._read_body().decode("utf-8"))
            except Exception:
                payload = {}
            manifest_str = (payload or {}).get("manifest")
            if not isinstance(manifest_str, str) or not manifest_str.strip():
                idx = (payload or {}).get("idx")
                ok, _, slots = _get_sona_slots_for_session(sess)
                if not ok:
                    return self._send_json(401, {"error": "360sona not linked"})
                hit = next((s for s in slots if s["idx"] == idx), None)
                if not hit:
                    return self._send_json(404, {"error": "Avatar slot not found"})
                manifest_str = hit["manifest"]
            raw = extract_manifest_bytes(manifest_str.encode("utf-8"))
            if not raw:
                return self._send_json(400, {"error": "Invalid avatar manifest"})
            for p in _manifest_paths_for_session(sess):
                _atomic_write_bytes(p, raw)
            return self._send_json(200, {"ok": True, "cid": sess["cid"], "username": sess["username"], "size": len(raw)})

        if path == "/me/sona/unlink" and method == "POST":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not signed in"})
            _unlink_sona_for_session(sess)
            return self._send_json(200, {"ok": True})

        m = re.match(r"^/manifest/u/([^/]+)$", path)
        if m and method == "GET":
            clean = _clean_username(urllib.parse.unquote(m.group(1)))
            if not clean:
                return self._send_json(400, {"error": "Invalid username"})
            fpath = os.path.join(MANIFESTS_DIR, f"u_{clean}.bin")
            return self._send_bytes(200, open(fpath, "rb").read(), "application/octet-stream") if os.path.isfile(fpath) else self._send_json(404, {"error": "Not found"})

        m = re.match(r"^/(?:manifest|avatar)/([0-9A-Fa-f]{16})$", path)
        if m:
            cid = m.group(1).upper()
            fpath = os.path.join(MANIFESTS_DIR, f"{cid}.bin")
            if method == "GET":
                return self._send_bytes(200, open(fpath, "rb").read(), "application/octet-stream") if os.path.isfile(fpath) else self._send_json(404, {"error": "Not found"})
            ok, username = verify_owner_profile(cid, hdrs)
            if not ok:
                return self._send_json(401, {"error": "Unauthorized"})
            if method == "PUT":
                raw = extract_manifest_bytes(self._read_body())
                if not raw:
                    return self._send_json(400, {"error": "Invalid manifest"})
                _atomic_write_bytes(fpath, raw)
                uname = _clean_username(username)
                if uname:
                    _atomic_write_bytes(os.path.join(MANIFESTS_DIR, f"u_{uname}.bin"), raw)
                return self._send_json(200, {"ok": True, "cid": cid, "size": len(raw)})
            if method == "DELETE":
                if not os.path.isfile(fpath):
                    return self._send_json(404, {"error": "Not found"})
                os.remove(fpath)
                uname = _clean_username(username)
                if uname:
                    _safe_remove(os.path.join(MANIFESTS_DIR, f"u_{uname}.bin"))
                return self._send_json(200, {"ok": True})

        m = re.match(r"^/profile/([0-9A-Fa-f]{16})$", path)
        if m:
            cid = m.group(1).upper()
            if method == "GET":
                return self._send_json(200, get_profile_data(cid))
            if method == "PUT":
                if not verify_owner_headers(cid, hdrs):
                    return self._send_json(401, {"error": "Unauthorized"})
                try:
                    payload = json.loads(self._read_body().decode("utf-8"))
                except Exception:
                    return self._send_json(400, {"error": "Invalid JSON"})
                updated = update_profile_data(cid, payload)
                return self._send_json(200, updated) if updated is not None else self._send_json(400, {"error": "Invalid JSON"})

        m = re.match(r"^/games/([0-9A-Fa-f]{16})$", path)
        if m:
            cid = m.group(1).upper()
            if method == "GET":
                return self._send_json(200, get_games_data(cid))
            if method == "PUT":
                if not verify_owner_headers(cid, hdrs):
                    return self._send_json(401, {"error": "Unauthorized"})
                try:
                    payload = json.loads(self._read_body().decode("utf-8"))
                except Exception:
                    return self._send_json(400, {"error": "Invalid JSON"})
                updated = update_games_data(cid, payload)
                return self._send_json(200, updated) if updated is not None else self._send_json(400, {"error": "Invalid JSON"})

        m = re.match(r"^/achievements/([0-9A-Fa-f]{16})/(\d+)$", path)
        if m:
            cid, title_id = m.group(1).upper(), int(m.group(2))
            if method == "GET":
                return self._send_json(200, get_achievements_data(cid, title_id))
            if method == "PUT":
                if not verify_owner_headers(cid, hdrs):
                    return self._send_json(401, {"error": "Unauthorized"})
                try:
                    payload = json.loads(self._read_body().decode("utf-8"))
                except Exception:
                    return self._send_json(400, {"error": "Invalid JSON"})
                updated = update_achievements_data(cid, title_id, payload)
                return self._send_json(200, updated) if updated is not None else self._send_json(400, {"error": "Invalid JSON"})

        m = re.match(r"^/hidden-messages/([0-9A-Fa-f]{16})$", path)
        if m:
            cid = m.group(1).upper()
            if not verify_owner_headers(cid, hdrs):
                return self._send_json(401, {"error": "Unauthorized"})
            if method == "GET":
                return self._send_json(200, {"cid": cid, "keys": get_hidden_messages(cid)})
            if method == "POST":
                try:
                    payload = json.loads(self._read_body().decode("utf-8"))
                except Exception:
                    payload = {}
                items = add_hidden_message(cid, (payload or {}).get("key", ""))
                return self._send_json(200, {"ok": True, "count": len(items)}) if items is not None else self._send_json(400, {"error": "Missing key"})

        m = re.match(r"^/blocks/([0-9A-Fa-f]{16})(?:/([^/]+))?$", path)
        if m:
            cid, target = m.group(1).upper(), m.group(2)
            if not verify_owner_headers(cid, hdrs):
                return self._send_json(401, {"error": "Unauthorized"})
            if method == "GET" and not target:
                b = get_blocks(cid)
                return self._send_json(200, {"cid": cid, "cids": b["cids"], "gamertags": b["gamertags"]})
            if method == "POST" and not target:
                try:
                    payload = json.loads(self._read_body().decode("utf-8"))
                except Exception:
                    payload = {}
                b = add_block(cid, (payload or {}).get("cid", ""), (payload or {}).get("gamertag", ""))
                return self._send_json(200, {"ok": True, "cids": b["cids"], "gamertags": b["gamertags"]}) if b else self._send_json(400, {"error": "Provide cid or gamertag"})
            if method == "DELETE" and target:
                remove_block(cid, urllib.parse.unquote(target))
                return self._send_json(200, {"ok": True})

        return self._send_json(404, {"error": "Not found"})

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")


def main():
    port = int(os.environ.get("PORT", "8080"))
    if HAS_FLASK and app is not None:
        app.run(host="0.0.0.0", port=port)
    else:
        server = ThreadingHTTPServer(("0.0.0.0", port), _FallbackHandler)
        print(f"games_backend listening on http://0.0.0.0:{port} (stdlib fallback)")
        server.serve_forever()


if __name__ == "__main__":
    main()
