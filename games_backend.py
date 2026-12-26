#!/usr/bin/env python3
"""Drop-in Flask Blueprint (and standalone HTTP server) for WP8.1 Xbox Games Hub.

Usage inside an existing Flask app:
    from games_backend import bp as games_bp
    app.register_blueprint(games_bp)

Standalone usage (Railway / local):
    python games_backend.py
    gunicorn --workers 1 --threads 8 games_backend:app
"""

import base64
import hashlib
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
    from flask import Blueprint, Flask, Response, jsonify, make_response, redirect, request, send_from_directory
    HAS_FLASK = True
except ImportError:
    HAS_FLASK = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PUBLIC_DIR = BASE_DIR
DATA_DIR = os.environ.get("DATA_DIR") or (
    "/data" if os.path.isdir("/data") else os.path.join(BASE_DIR, "data", "games_hub")
)
ONELIVE_ME_URL = os.environ.get("ONELIVE_ME_URL", "https://sup.live.net.co/api/me")
ONELIVE_AUTH_URL = os.environ.get("ONELIVE_AUTH_URL", "https://id.live.net.co/connect/authorize")
ONELIVE_TOKEN_URL = os.environ.get("ONELIVE_TOKEN_URL", "https://id.live.net.co/connect/token")
ONELIVE_CLIENT_ID = os.environ.get("ONELIVE_CLIENT_ID", "oli_851c2b210e8ae5ca14464d49056f5841")
ONELIVE_WEB_CLIENT_ID = os.environ.get("ONELIVE_WEB_CLIENT_ID", "").strip()
ONELIVE_WEB_CLIENT_SECRET = os.environ.get("ONELIVE_WEB_CLIENT_SECRET", "").strip()
ONELIVE_WEB_REDIRECT_URI = os.environ.get("ONELIVE_WEB_REDIRECT_URI", "").strip()
ONELIVE_USER_AGENT = os.environ.get("ONELIVE_USER_AGENT", "OneLiveGames/1.0")
SONA_SITE = "https://360sona.com"
SONA_API_BASE = SONA_SITE + "/sona/v1"
SONA_BUILD_URL = SONA_API_BASE + "/avatar/build"
SONA_APP_ID = os.environ.get("SONA_APP_ID", "").strip()
SONA_REDIRECT_URI = os.environ.get("SONA_REDIRECT_URI", "").strip()

MANIFESTS_DIR = os.path.join(DATA_DIR, "manifests")
PROFILES_DIR = os.path.join(DATA_DIR, "profiles")
GAMES_DIR = os.path.join(DATA_DIR, "games")
ACHIEVEMENTS_DIR = os.path.join(DATA_DIR, "achievements")
HIDDEN_DIR = os.path.join(DATA_DIR, "hidden")
BLOCKS_DIR = os.path.join(DATA_DIR, "blocks")
CODES_DIR = os.path.join(DATA_DIR, "codes")
PAIRS_DIR = os.path.join(DATA_DIR, "pairs")
SESSIONS_DIR = os.path.join(DATA_DIR, "sessions")

for _d in (
    MANIFESTS_DIR,
    PROFILES_DIR,
    GAMES_DIR,
    ACHIEVEMENTS_DIR,
    HIDDEN_DIR,
    BLOCKS_DIR,
    CODES_DIR,
    PAIRS_DIR,
    SESSIONS_DIR,
):
    os.makedirs(_d, exist_ok=True)

CID_RE = re.compile(r"^[0-9A-Fa-f]{16}$")
HEX_2000_RE = re.compile(r"^[0-9a-fA-F]{2000}$")
CODE_RE = re.compile(r"^[A-Z0-9]{6}$")
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")
GUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEIGHT_RE = re.compile(r"height\s+([+-]?\d+(?:\.\d+)?)", re.I)
WEIGHT_RE = re.compile(r"weight\s+([+-]?\d+(?:\.\d+)?)", re.I)

COLOUR_MAP = [
    ("face paint 2", "facialFeature2"),
    ("face paint", "facialFeature"),
    ("eye shadow", "eyeShadow"),
    ("facial hair", "facialHair"),
    ("eyebrows", "eyebrows"),
    ("skin", "skin"),
    ("hair", "hair"),
    ("mouth", "mouth"),
    ("eyes", "eyes"),
]

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
MAX_MANIFEST_INPUT = 512 * 1024
CODE_TTL = 900
PAIR_TTL = 900
SESSION_TTL = 7 * 24 * 3600
OWNER_CACHE_TTL = 60
MAX_LIST_ITEMS = 500
MAX_GAMES = 200
MAX_ACHIEVEMENTS = 200

_lock = threading.Lock()
_owner_cache = {}  # (token_hash, cid) -> (username, expires_at)

_SEND_FALLBACK_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=/#code">
<title>avatar</title></head><body style="background:#000;color:#fff;font-family:'Segoe UI',sans-serif;padding:24px">
<a href="/#code" style="color:#107C10">open send code</a></body></html>"""


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_cid(cid):
    value = (cid or "").strip().upper()
    return value if CID_RE.match(value) else None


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


def _extract_param(raw, name):
    key = name.lower() + "="
    parts = []
    if "#" in raw:
        parts.append(raw.split("#", 1)[1])
    if "?" in raw:
        parts.append(raw.split("?", 1)[1].split("#", 1)[0])
    for sec in parts:
        for item in sec.split("&"):
            if item.lower().startswith(key):
                return urllib.parse.unquote(item[len(key):])
    return None


def _parse_shopping_list(text):
    items = []
    seen = set()
    for match in GUID_RE.finditer(text or ""):
        gid = match.group(0).lower()
        if gid not in seen:
            seen.add(gid)
            items.append(gid)
    if not items:
        return None

    payload = {"gender": "male", "items": items}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        low = line.lower()
        if low.startswith("body:"):
            if "female" in low:
                payload["gender"] = "female"
            elif "male" in low:
                payload["gender"] = "male"
            hm = HEIGHT_RE.search(line)
            if hm:
                payload["height"] = float(hm.group(1))
            wm = WEIGHT_RE.search(line)
            if wm:
                payload["weight"] = float(wm.group(1))
        elif low.startswith("colours:") or low.startswith("colors:"):
            colours = {}
            for label, key in COLOUR_MAP:
                cm = re.search(
                    r"(?:^|[,;:\n])\s*" + re.escape(label) + r"\s+(#[0-9a-fA-F]{6})\b",
                    line,
                    re.I,
                )
                if cm:
                    colours[key] = cm.group(1).lower()
            if colours:
                payload["colours"] = colours
    return payload


def _build_from_shopping_list(text):
    payload = _parse_shopping_list(text)
    if not payload:
        return None
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        SONA_BUILD_URL,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": ONELIVE_USER_AGENT,
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    manifest_val = data.get("manifest") if isinstance(data, dict) else None
    if not isinstance(manifest_val, str) or not manifest_val.strip():
        return None
    return extract_manifest_bytes(manifest_val.encode("utf-8"), allow_shopping_list=False)


def extract_manifest_bytes(raw_bytes, allow_shopping_list=True):
    """Accept raw 1000-byte manifest, JSON {manifest/b64}, hex2000, base64, sona code, or shopping list."""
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
    if "manifest=" in text.lower():
        extracted = _extract_param(text, "manifest")
        if extracted:
            candidate = extracted.strip()
    elif text.startswith("{"):
        try:
            obj = json.loads(text)
            val = obj.get("manifest") or obj.get("b64")
            if not isinstance(val, str):
                return None
            candidate = val.strip()
        except Exception:
            return None
    elif (
        "\n" in candidate
        or "\r" in candidate
        or candidate.lower().startswith("360sona avatar v1")
        or candidate.startswith("#")
    ):
        kept = []
        for line in candidate.splitlines():
            s = line.lstrip("> \t").strip()
            if not s or s.lower() == "360sona avatar v1" or s.startswith("#"):
                continue
            kept.append(s)
        candidate = "".join(kept)

    if HEX_2000_RE.match(candidate):
        raw = bytes.fromhex(candidate)
        return raw if len(raw) == 1000 and raw[:4] == b"\x00\x00\x00\x00" else None

    b64 = re.sub(r'[\s"\']+', "", candidate).replace("-", "+").replace("_", "/")
    if b64:
        mod = len(b64) % 4
        if mod == 2:
            b64 += "=="
        elif mod == 3:
            b64 += "="
        elif mod == 1:
            b64 = ""
        if b64:
            try:
                decoded = base64.b64decode(b64, validate=True)
                if len(decoded) == 1000 and decoded[:4] == b"\x00\x00\x00\x00":
                    return decoded
            except Exception:
                pass

    if allow_shopping_list and GUID_RE.search(text):
        return _build_from_shopping_list(text)
    return None


def verify_owner_profile(cid, headers):
    """Verify One Live ownership via https://sup.live.net.co/api/me. Returns (ok, username)."""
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
            return True, cached[0]

    req = urllib.request.Request(
        ONELIVE_ME_URL,
        headers={
            "Authorization": f"Bearer {token}",
            "X-OneLive-Api-Key": api_key,
            "X-OneLive-Client-Id": client_id,
            "User-Agent": ONELIVE_USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status != 200:
                return False, ""
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return False, ""

    profile = data.get("profile") if isinstance(data, dict) else None
    if not isinstance(profile, dict):
        return False, ""
    actual_cid = _clean_cid(profile.get("cid"))
    if actual_cid != cid:
        return False, ""
    username = _clean_str(profile.get("username") or profile.get("displayName") or "", 64)

    with _lock:
        _owner_cache[(token_hash, cid)] = (username, now + OWNER_CACHE_TTL)
    return True, username


def verify_owner_headers(cid, headers):
    ok, _ = verify_owner_profile(cid, headers)
    return ok


def _gen_code(directory):
    for _ in range(20):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
        if not os.path.exists(os.path.join(directory, f"{code}.json")):
            return code
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


def _prune_dir(directory, ttl_check=True):
    now = time.time()
    try:
        for name in os.listdir(directory):
            full = os.path.join(directory, name)
            if not name.endswith(".json"):
                continue
            data = _read_json(full, None)
            if not isinstance(data, dict) or (ttl_check and float(data.get("expiresAt", 0)) <= now):
                _safe_remove(full)
                if directory == CODES_DIR and name.endswith(".json"):
                    _safe_remove(full[:-5] + ".bin")
    except Exception:
        pass


def create_transfer_code(manifest_bytes):
    _prune_dir(CODES_DIR)
    code = _gen_code(CODES_DIR)
    _atomic_write_bytes(os.path.join(CODES_DIR, f"{code}.bin"), manifest_bytes)
    _atomic_write_json(os.path.join(CODES_DIR, f"{code}.json"), {"expiresAt": time.time() + CODE_TTL})
    return code


def lookup_transfer_code(code):
    norm = (code or "").strip().upper()
    if not CODE_RE.match(norm):
        return None
    meta_path = os.path.join(CODES_DIR, f"{norm}.json")
    bin_path = os.path.join(CODES_DIR, f"{norm}.bin")
    meta = _read_json(meta_path, None)
    if not isinstance(meta, dict) or float(meta.get("expiresAt", 0)) <= time.time():
        _safe_remove(meta_path)
        _safe_remove(bin_path)
        return None
    if not os.path.isfile(bin_path):
        return None
    with open(bin_path, "rb") as f:
        return f.read()


def create_pair_code(cid, username):
    _prune_dir(PAIRS_DIR)
    code = _gen_code(PAIRS_DIR)
    _atomic_write_json(
        os.path.join(PAIRS_DIR, f"{code}.json"),
        {"cid": cid, "username": username or cid, "expiresAt": time.time() + PAIR_TTL},
    )
    return code


def create_web_session(cid, username):
    _prune_dir(SESSIONS_DIR)
    token = secrets.token_hex(32)
    _atomic_write_json(
        os.path.join(SESSIONS_DIR, f"{token}.json"),
        {"cid": cid, "username": username or cid, "expiresAt": time.time() + SESSION_TTL},
    )
    return token


def claim_pair_code(code):
    norm = (code or "").strip().upper()
    if not CODE_RE.match(norm):
        return None
    path = os.path.join(PAIRS_DIR, f"{norm}.json")
    data = _read_json(path, None)
    _safe_remove(path)
    if not isinstance(data, dict) or float(data.get("expiresAt", 0)) <= time.time():
        return None
    cid = _clean_cid(data.get("cid"))
    if not cid:
        return None
    username = _clean_str(data.get("username") or cid, 64)
    token = create_web_session(cid, username)
    has_avatar = os.path.isfile(os.path.join(MANIFESTS_DIR, f"{cid}.bin"))
    return {"ok": True, "token": token, "cid": cid, "username": username, "hasAvatar": has_avatar}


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
    cid = _clean_cid(data.get("cid"))
    if not cid:
        return None
    username = _clean_str(data.get("username") or cid, 64)
    has_avatar = os.path.isfile(os.path.join(MANIFESTS_DIR, f"{cid}.bin"))
    sona = data.get("sona") if isinstance(data.get("sona"), dict) else None
    return {
        "token": token,
        "cid": cid,
        "username": username,
        "hasAvatar": has_avatar,
        "sonaLinked": bool(sona and sona.get("access")),
        "sonaUser": _clean_str((sona or {}).get("username") or "", 64),
        "sonaConfigured": bool(SONA_APP_ID),
        "_raw": data,
    }


def _session_public(sess):
    return {
        "ok": True,
        "cid": sess["cid"],
        "username": sess["username"],
        "hasAvatar": sess["hasAvatar"],
        "sonaLinked": sess["sonaLinked"],
        "sonaUser": sess["sonaUser"],
        "sonaConfigured": sess["sonaConfigured"],
    }


def _save_session_raw(token, data):
    _atomic_write_json(os.path.join(SESSIONS_DIR, f"{token}.json"), data)


def _sona_api(path, body=None, token=None):
    url = f"{SONA_API_BASE}/{path.lstrip('/')}"
    headers = {"User-Agent": ONELIVE_USER_AGENT, "Accept": "application/json"}
    data = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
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


def _default_sona_redirect(headers):
    if SONA_REDIRECT_URI:
        return SONA_REDIRECT_URI
    lower = {k.lower(): v for k, v in (headers or {}).items() if isinstance(v, str)}
    host = lower.get("x-forwarded-host", "").split(",")[0].strip() or lower.get("host", "").strip()
    proto = lower.get("x-forwarded-proto", "").split(",")[0].strip() or "https"
    if not host:
        return ""
    return f"{proto}://{host}/sona/callback"


def _start_sona_login(web_token, headers):
    if not SONA_APP_ID:
        return None, "not_configured"
    token = (web_token or "").strip().lower()
    if not TOKEN_RE.match(token):
        return None, "not_linked"
    sess_path = os.path.join(SESSIONS_DIR, f"{token}.json")
    data = _read_json(sess_path, None)
    if not isinstance(data, dict) or float(data.get("expiresAt", 0)) <= time.time():
        return None, "not_linked"
    redirect_uri = _default_sona_redirect(headers)
    if not redirect_uri:
        return None, "bad_redirect"

    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    state = _b64url(secrets.token_bytes(24))
    _atomic_write_json(
        os.path.join(PAIRS_DIR, f"sona_{state}.json"),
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
    if not SONA_APP_ID or not code or not state or not re.match(r"^[A-Za-z0-9_-]{16,128}$", state):
        return False
    state_path = os.path.join(PAIRS_DIR, f"sona_{state}.json")
    saved = _read_json(state_path, None)
    _safe_remove(state_path)
    if not isinstance(saved, dict) or float(saved.get("expiresAt", 0)) <= time.time():
        return False
    web_token = str(saved.get("session", "")).strip().lower()
    if not TOKEN_RE.match(web_token):
        return False
    sess_path = os.path.join(SESSIONS_DIR, f"{web_token}.json")
    sess_data = _read_json(sess_path, None)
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
    if not refresh or not SONA_APP_ID:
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


def delete_web_session(headers):
    lower = {k.lower(): v for k, v in (headers or {}).items() if isinstance(v, str)}
    token = lower.get("x-web-session", "").strip().lower()
    if TOKEN_RE.match(token):
        _safe_remove(os.path.join(SESSIONS_DIR, f"{token}.json"))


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
    except Exception:
        game_type = 0
    try:
        ach_earned = max(0, int(item.get("achievementsEarned", 0)))
        ach_total = max(0, int(item.get("totalAchievements", 0)))
        gs = max(0, int(item.get("gamerscore", 0)))
        gs_total = max(0, int(item.get("totalPossibleGamerscore", 0)))
    except Exception:
        ach_earned = ach_total = gs = gs_total = 0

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
    path = os.path.join(PROFILES_DIR, f"{cid}.json")
    stored = _read_json(path, {})
    if not isinstance(stored, dict):
        stored = {}
    games = _read_json(os.path.join(GAMES_DIR, f"{cid}.json"), [])
    if not isinstance(games, list):
        games = []
    gs, _ = _compute_games_totals(games)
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
    cleaned = []
    seen = set()
    for raw in payload["games"][:MAX_GAMES]:
        g = _sanitize_game(raw)
        if g and g["id"] not in seen:
            seen.add(g["id"])
            cleaned.append(g)
    _atomic_write_json(os.path.join(GAMES_DIR, f"{cid}.json"), cleaned)
    return get_games_data(cid)


def get_achievements_data(cid, title_id):
    items = _read_json(os.path.join(ACHIEVEMENTS_DIR, f"{cid}_{int(title_id)}.json"), [])
    if not isinstance(items, list):
        items = []
    gs = sum(max(0, int(a.get("gamerscore") or 0)) for a in items if a.get("isEarned"))
    possible = sum(max(0, int(a.get("gamerscore") or 0)) for a in items)
    return {
        "cid": cid,
        "titleId": int(title_id),
        "gamerscore": gs,
        "totalPossibleGamerscore": possible,
        "achievements": items,
    }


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


def get_spotlight_tiles():
    """Return custom spotlight.json tiles if present, else [] so WP8.1 uses stock wide-art Spotlight."""
    custom = _read_json(os.path.join(DATA_DIR, "spotlight.json"), None)
    if isinstance(custom, dict) and isinstance(custom.get("tiles"), list) and custom["tiles"]:
        return custom["tiles"]
    return []


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _oauth_enabled():
    return bool(ONELIVE_WEB_CLIENT_ID and ONELIVE_WEB_REDIRECT_URI)


def _start_oauth_redirect():
    state = _b64url(secrets.token_bytes(24))
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    _atomic_write_json(
        os.path.join(PAIRS_DIR, f"oauth_{state}.json"),
        {"verifier": verifier, "expiresAt": time.time() + 600},
    )
    params = urllib.parse.urlencode(
        {
            "client_id": ONELIVE_WEB_CLIENT_ID,
            "redirect_uri": ONELIVE_WEB_REDIRECT_URI,
            "response_type": "code",
            "state": state,
            "scope": "openid read_network",
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
    )
    return f"{ONELIVE_AUTH_URL}?{params}"


def _finish_oauth_callback(code, state):
    if not code or not state or not re.match(r"^[A-Za-z0-9_-]{16,128}$", state):
        return None
    state_path = os.path.join(PAIRS_DIR, f"oauth_{state}.json")
    saved = _read_json(state_path, None)
    _safe_remove(state_path)
    if not isinstance(saved, dict) or float(saved.get("expiresAt", 0)) <= time.time():
        return None

    form = {
        "grant_type": "authorization_code",
        "client_id": ONELIVE_WEB_CLIENT_ID,
        "redirect_uri": ONELIVE_WEB_REDIRECT_URI,
        "code": code,
        "code_verifier": saved.get("verifier", ""),
    }
    if ONELIVE_WEB_CLIENT_SECRET:
        form["client_secret"] = ONELIVE_WEB_CLIENT_SECRET

    req = urllib.request.Request(
        ONELIVE_TOKEN_URL,
        data=urllib.parse.urlencode(form).encode("utf-8"),
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": ONELIVE_USER_AGENT,
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            tok = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None

    access_token = tok.get("access_token", "")
    api_key = os.environ.get("ONELIVE_API_KEY", "").strip()
    if not access_token or not api_key:
        return None

    me_req = urllib.request.Request(
        ONELIVE_ME_URL,
        headers={
            "Authorization": f"Bearer {access_token}",
            "X-OneLive-Api-Key": api_key,
            "X-OneLive-Client-Id": ONELIVE_WEB_CLIENT_ID,
            "User-Agent": ONELIVE_USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(me_req, timeout=10) as resp:
            me = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None

    profile = me.get("profile") if isinstance(me, dict) else None
    cid = _clean_cid((profile or {}).get("cid") if isinstance(profile, dict) else "")
    if not cid:
        return None
    username = _clean_str(profile.get("username") or profile.get("displayName") or cid, 64)
    return create_web_session(cid, username)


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

    def _serve_public(filename, mimetype=None, fallback_html=None):
        full = os.path.join(PUBLIC_DIR, filename)
        if os.path.isfile(full):
            return send_from_directory(PUBLIC_DIR, filename, mimetype=mimetype)
        if fallback_html is not None:
            return Response(fallback_html, mimetype="text/html; charset=utf-8")
        return jsonify({"error": "Not found"}), 404

    @bp.route("/health", methods=["GET"])
    def health():
        return jsonify({"ok": True, "service": "games-backend", "version": 4, "sonaConfigured": bool(SONA_APP_ID)})

    @bp.route("/sona/login", methods=["GET"])
    def sona_login_route():
        url, err = _start_sona_login(request.args.get("session", ""), request.headers)
        if err:
            return redirect(f"/#sona_err={err}")
        return redirect(url)

    @bp.route("/sona/callback", methods=["GET"])
    def sona_callback_route():
        if request.args.get("error"):
            return redirect("/#sona_err=denied")
        ok = _finish_sona_callback(request.args.get("code", ""), request.args.get("state", ""))
        return redirect("/#sona_ok=1" if ok else "/#sona_err=1")

    @bp.route("/me/sona/slots", methods=["GET", "OPTIONS"])
    def me_sona_slots_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not linked"}), 401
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
            return jsonify({"error": "Not linked"}), 401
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
        raw = extract_manifest_bytes(manifest_str.encode("utf-8"), allow_shopping_list=False)
        if not raw:
            return jsonify({"error": "Invalid avatar manifest"}), 400
        _atomic_write_bytes(os.path.join(MANIFESTS_DIR, f"{sess['cid']}.bin"), raw)
        return jsonify({"ok": True, "cid": sess["cid"], "size": len(raw)})

    @bp.route("/me/sona/unlink", methods=["POST", "OPTIONS"])
    def me_sona_unlink_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not linked"}), 401
        _unlink_sona_for_session(sess)
        return jsonify({"ok": True})

    @bp.route("/auth/config", methods=["GET"])
    def auth_config():
        return jsonify({"oauthEnabled": _oauth_enabled()})

    @bp.route("/auth/login", methods=["GET"])
    def auth_login():
        if not _oauth_enabled():
            return jsonify({"error": "Web OAuth is not configured"}), 404
        return redirect(_start_oauth_redirect())

    @bp.route("/auth/callback", methods=["GET"])
    def auth_callback():
        token = _finish_oauth_callback(request.args.get("code", ""), request.args.get("state", ""))
        if not token:
            return redirect("/#auth_error=1")
        return redirect(f"/#session={token}")

    @bp.route("/send", methods=["GET"])
    def send_page():
        return _serve_public("send.html", mimetype="text/html; charset=utf-8", fallback_html=_SEND_FALLBACK_HTML)

    @bp.route("/publish.html", methods=["GET"])
    def publish_html():
        return _serve_public("publish.html", mimetype="text/html; charset=utf-8")

    @bp.route("/publish.js", methods=["GET"])
    def publish_js():
        return _serve_public("publish.js", mimetype="application/javascript; charset=utf-8")

    @bp.route("/pair/<cid>", methods=["POST", "OPTIONS"])
    def pair_create_route(cid):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        ok, username = verify_owner_profile(clean, request.headers)
        if not ok:
            return jsonify({"error": "Unauthorized"}), 401
        code = create_pair_code(clean, username)
        return jsonify({"ok": True, "code": code, "cid": clean, "username": username or clean, "expiresIn": PAIR_TTL})

    @bp.route("/pair/claim", methods=["POST", "OPTIONS"])
    def pair_claim_route():
        if request.method == "OPTIONS":
            return "", 204
        payload = request.get_json(silent=True) or {}
        claimed = claim_pair_code(payload.get("code", ""))
        if not claimed:
            return jsonify({"error": "Invalid or expired code"}), 404
        return jsonify(claimed)

    @bp.route("/me", methods=["GET", "OPTIONS"])
    def me_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not linked"}), 401
        return jsonify(_session_public(sess))

    @bp.route("/me/avatar", methods=["PUT", "DELETE", "OPTIONS"])
    def me_avatar_route():
        if request.method == "OPTIONS":
            return "", 204
        sess = get_web_session(request.headers)
        if not sess:
            return jsonify({"error": "Not linked"}), 401
        path = os.path.join(MANIFESTS_DIR, f"{sess['cid']}.bin")
        if request.method == "DELETE":
            _safe_remove(path)
            return jsonify({"ok": True})
        raw = extract_manifest_bytes(request.get_data(cache=False, as_text=False), allow_shopping_list=True)
        if not raw:
            return jsonify({"error": "Could not read a valid 360sona avatar or shopping list"}), 400
        _atomic_write_bytes(path, raw)
        return jsonify({"ok": True, "cid": sess["cid"], "size": len(raw)})

    @bp.route("/me/logout", methods=["POST", "OPTIONS"])
    def me_logout_route():
        if request.method == "OPTIONS":
            return "", 204
        delete_web_session(request.headers)
        return jsonify({"ok": True})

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

        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401

        if request.method == "PUT":
            raw = extract_manifest_bytes(request.get_data(cache=False, as_text=False), allow_shopping_list=True)
            if not raw:
                return jsonify({"error": "Invalid 360sona manifest"}), 400
            _atomic_write_bytes(path, raw)
            return jsonify({"ok": True, "cid": clean, "size": len(raw)})

        if not os.path.isfile(path):
            return jsonify({"error": "Not found"}), 404
        os.remove(path)
        return jsonify({"ok": True})

    @bp.route("/code", methods=["POST", "OPTIONS"])
    def create_code_route():
        if request.method == "OPTIONS":
            return "", 204
        raw = extract_manifest_bytes(request.get_data(cache=False, as_text=False), allow_shopping_list=True)
        if not raw:
            return jsonify({"error": "Could not read a valid 360sona avatar or shopping list"}), 400
        code = create_transfer_code(raw)
        return jsonify({"ok": True, "code": code, "expiresIn": CODE_TTL})

    @bp.route("/code/<code>", methods=["GET", "OPTIONS"])
    def get_code_route(code):
        if request.method == "OPTIONS":
            return "", 204
        data = lookup_transfer_code(code)
        if not data:
            return jsonify({"error": "Code not found or expired"}), 404
        resp = make_response(data)
        resp.headers["Content-Type"] = "application/octet-stream"
        resp.headers["Cache-Control"] = "no-store"
        return resp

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
        payload = request.get_json(silent=True)
        updated = update_profile_data(clean, payload)
        if updated is None:
            return jsonify({"error": "Invalid JSON payload"}), 400
        return jsonify(updated)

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
        payload = request.get_json(silent=True)
        updated = update_games_data(clean, payload)
        if updated is None:
            return jsonify({"error": "Invalid JSON payload"}), 400
        return jsonify(updated)

    @bp.route("/achievements/<cid>/<int:title_id>", methods=["GET", "PUT", "OPTIONS"])
    def achievements_route(cid, title_id):
        if request.method == "OPTIONS":
            return "", 204
        clean = _clean_cid(cid)
        if not clean:
            return jsonify({"error": "Invalid CID"}), 400
        if title_id <= 0 or title_id > 0xFFFFFFFF:
            return jsonify({"error": "Invalid title ID"}), 400
        if request.method == "GET":
            return jsonify(get_achievements_data(clean, title_id))
        if not verify_owner_headers(clean, request.headers):
            return jsonify({"error": "Unauthorized"}), 401
        payload = request.get_json(silent=True)
        updated = update_achievements_data(clean, title_id, payload)
        if updated is None:
            return jsonify({"error": "Invalid JSON payload"}), 400
        return jsonify(updated)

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
        payload = request.get_json(silent=True) or {}
        items = add_hidden_message(clean, payload.get("key", ""))
        if items is None:
            return jsonify({"error": "Missing message key"}), 400
        return jsonify({"ok": True, "count": len(items)})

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
        full = os.path.join(PUBLIC_DIR, "index.html")
        if os.path.isfile(full):
            return send_from_directory(PUBLIC_DIR, "index.html", mimetype="text/html; charset=utf-8")
        return jsonify({"ok": True, "service": "games-backend", "version": 3})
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

    def _send_bytes(self, code, data, content_type, cache="no-store"):
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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
            full = os.path.join(PUBLIC_DIR, "index.html")
            if os.path.isfile(full):
                return self._send_bytes(200, open(full, "rb").read(), "text/html; charset=utf-8")
            return self._send_json(200, {"ok": True, "service": "games-backend", "version": 3})

        if path == "/health" and method == "GET":
            return self._send_json(200, {"ok": True, "service": "games-backend", "version": 4, "sonaConfigured": bool(SONA_APP_ID)})

        if path == "/sona/login" and method == "GET":
            url, err = _start_sona_login((query.get("session") or [""])[0], hdrs)
            self.send_response(302)
            self.send_header("Location", f"/#sona_err={err}" if err else url)
            self.end_headers()
            return

        if path == "/sona/callback" and method == "GET":
            if (query.get("error") or [""])[0]:
                self.send_response(302)
                self.send_header("Location", "/#sona_err=denied")
                self.end_headers()
                return
            ok = _finish_sona_callback((query.get("code") or [""])[0], (query.get("state") or [""])[0])
            self.send_response(302)
            self.send_header("Location", "/#sona_ok=1" if ok else "/#sona_err=1")
            self.end_headers()
            return

        if path == "/me/sona/slots" and method == "GET":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not linked"})
            ok, uname, slots = _get_sona_slots_for_session(sess)
            if not ok:
                return self._send_json(401, {"error": "360sona session expired"})
            return self._send_json(200, {"ok": True, "sonaUser": uname, "slots": slots})

        if path == "/me/sona/use" and method == "POST":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not linked"})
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
            raw = extract_manifest_bytes(manifest_str.encode("utf-8"), allow_shopping_list=False)
            if not raw:
                return self._send_json(400, {"error": "Invalid avatar manifest"})
            _atomic_write_bytes(os.path.join(MANIFESTS_DIR, f"{sess['cid']}.bin"), raw)
            return self._send_json(200, {"ok": True, "cid": sess["cid"], "size": len(raw)})

        if path == "/me/sona/unlink" and method == "POST":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not linked"})
            _unlink_sona_for_session(sess)
            return self._send_json(200, {"ok": True})

        if path == "/auth/config" and method == "GET":
            return self._send_json(200, {"oauthEnabled": _oauth_enabled()})

        if path == "/auth/login" and method == "GET":
            if not _oauth_enabled():
                return self._send_json(404, {"error": "Web OAuth is not configured"})
            self.send_response(302)
            self.send_header("Location", _start_oauth_redirect())
            self.end_headers()
            return

        if path == "/auth/callback" and method == "GET":
            tok = _finish_oauth_callback((query.get("code") or [""])[0], (query.get("state") or [""])[0])
            self.send_response(302)
            self.send_header("Location", f"/#session={tok}" if tok else "/#auth_error=1")
            self.end_headers()
            return

        if path == "/spotlight" and method == "GET":
            return self._send_json(200, {"tiles": get_spotlight_tiles()})

        if path == "/send" and method == "GET":
            full = os.path.join(PUBLIC_DIR, "send.html")
            data = open(full, "rb").read() if os.path.isfile(full) else _SEND_FALLBACK_HTML.encode("utf-8")
            return self._send_bytes(200, data, "text/html; charset=utf-8")

        if path == "/publish.html" and method == "GET":
            full = os.path.join(PUBLIC_DIR, "publish.html")
            return self._send_bytes(200, open(full, "rb").read(), "text/html; charset=utf-8") if os.path.isfile(full) else self._send_json(404, {"error": "Not found"})

        if path == "/publish.js" and method == "GET":
            full = os.path.join(PUBLIC_DIR, "publish.js")
            return self._send_bytes(200, open(full, "rb").read(), "application/javascript; charset=utf-8") if os.path.isfile(full) else self._send_json(404, {"error": "Not found"})

        if path == "/pair/claim" and method == "POST":
            try:
                payload = json.loads(self._read_body().decode("utf-8"))
            except Exception:
                payload = {}
            claimed = claim_pair_code((payload or {}).get("code", ""))
            return self._send_json(200, claimed) if claimed else self._send_json(404, {"error": "Invalid or expired code"})

        m = re.match(r"^/pair/([0-9A-Fa-f]{16})$", path)
        if m and method == "POST":
            cid = m.group(1).upper()
            ok, username = verify_owner_profile(cid, hdrs)
            if not ok:
                return self._send_json(401, {"error": "Unauthorized"})
            code = create_pair_code(cid, username)
            return self._send_json(200, {"ok": True, "code": code, "cid": cid, "username": username or cid, "expiresIn": PAIR_TTL})

        if path == "/me" and method == "GET":
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not linked"})
            return self._send_json(200, _session_public(sess))

        if path == "/me/avatar" and method in ("PUT", "DELETE"):
            sess = get_web_session(hdrs)
            if not sess:
                return self._send_json(401, {"error": "Not linked"})
            fpath = os.path.join(MANIFESTS_DIR, f"{sess['cid']}.bin")
            if method == "DELETE":
                _safe_remove(fpath)
                return self._send_json(200, {"ok": True})
            raw = extract_manifest_bytes(self._read_body(), allow_shopping_list=True)
            if not raw:
                return self._send_json(400, {"error": "Could not read a valid 360sona avatar or shopping list"})
            _atomic_write_bytes(fpath, raw)
            return self._send_json(200, {"ok": True, "cid": sess["cid"], "size": len(raw)})

        if path == "/me/logout" and method == "POST":
            delete_web_session(hdrs)
            return self._send_json(200, {"ok": True})

        if path == "/code" and method == "POST":
            raw = extract_manifest_bytes(self._read_body(), allow_shopping_list=True)
            if not raw:
                return self._send_json(400, {"error": "Could not read a valid 360sona avatar or shopping list"})
            return self._send_json(200, {"ok": True, "code": create_transfer_code(raw), "expiresIn": CODE_TTL})

        m = re.match(r"^/code/([A-Za-z0-9]{6})$", path)
        if m and method == "GET":
            data = lookup_transfer_code(m.group(1))
            return self._send_bytes(200, data, "application/octet-stream") if data else self._send_json(404, {"error": "Not found"})

        m = re.match(r"^/(?:manifest|avatar)/([0-9A-Fa-f]{16})$", path)
        if m:
            cid = m.group(1).upper()
            fpath = os.path.join(MANIFESTS_DIR, f"{cid}.bin")
            if method == "GET":
                if not os.path.isfile(fpath):
                    return self._send_json(404, {"error": "Not found"})
                return self._send_bytes(200, open(fpath, "rb").read(), "application/octet-stream", "no-store")
            if not verify_owner_headers(cid, hdrs):
                return self._send_json(401, {"error": "Unauthorized"})
            if method == "PUT":
                raw = extract_manifest_bytes(self._read_body(), allow_shopping_list=True)
                if not raw:
                    return self._send_json(400, {"error": "Invalid 360sona manifest"})
                _atomic_write_bytes(fpath, raw)
                return self._send_json(200, {"ok": True, "cid": cid, "size": len(raw)})
            if method == "DELETE":
                if not os.path.isfile(fpath):
                    return self._send_json(404, {"error": "Not found"})
                os.remove(fpath)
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
