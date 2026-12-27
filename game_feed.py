"""Optional, owner-reviewed WP8.1 game submissions. No dependency on Flask."""

import hashlib
import http.client
import json
import logging
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from contextlib import closing, contextmanager
from datetime import datetime, timezone

TARGET = "rewiredlive.up.railway.app"
OPERATIONS = {"GrantAchievements", "GameResult"}
LOG = logging.getLogger("game_feed")


def enabled():
    return len(os.getenv("GAME_FEED_TOKEN", "").strip()) >= 32


@contextmanager
def database(folder):
    os.makedirs(folder, exist_ok=True)
    with closing(
        sqlite3.connect(os.path.join(folder, "game_feed.db"), timeout=0.5)
    ) as con:
        with con:
            con.execute("""CREATE TABLE IF NOT EXISTS pending(
                cid TEXT, event TEXT, received INTEGER, operation TEXT, payload TEXT,
                PRIMARY KEY(cid,event))""")
            con.execute("CREATE INDEX IF NOT EXISTS received_idx ON pending(received)")
            con.execute(
                "DELETE FROM pending WHERE received < ?", (time.time() - 7 * 86400,)
            )
            yield con


def field(node, name, default=None):
    match = [n for n in node if n.tag.rsplit("}", 1)[-1] == name]
    if not match and default is not None:
        return default
    if len(match) != 1 or len(match[0]) or not match[0].text:
        raise ValueError(name)
    return match[0].text.strip()


def number(text, lower=-(2**63), upper=2**63 - 1):
    if not re.fullmatch(r"-?[0-9]{1,20}", text) or not lower <= int(text) <= upper:
        raise ValueError("integer")
    return str(int(text))


def timestamp(text):
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("missing time zone")
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize(operation, raw, lookup):
    # Construct a new message from allowed values only. No credentials, free-form
    # headers, client-supplied points, opaque blobs or caller-selected identities.
    if operation not in OPERATIONS or not raw or len(raw) > 65536:
        raise ValueError("unsupported body")
    text = raw.decode("utf-8-sig")
    if "<!" in text or "\x00" in text:
        raise ValueError("unsupported XML")
    root = ET.fromstring(text)
    if root.tag.rsplit("}", 1)[-1] != operation:
        raise ValueError("wrong operation")
    game = number(field(root, "GameId"), 1, 2**32 - 1)
    result = {"GameId": game}
    if operation == "GrantAchievements":
        entry = lookup(title_id=int(game))
        points = {}
        for definition in (entry or {}).get("achievements", []):
            for key in (definition.get("key"), definition.get("xblId")):
                if key is not None:
                    points[str(key)] = int(definition.get("gamerscore") or 0)
        items = []
        for node in root.iter():
            if node.tag.rsplit("}", 1)[-1] != "AchievementEarned":
                continue
            key = field(node, "Key")
            online = field(node, "EarnedOnline", "false").lower()
            if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", key) or online not in (
                "true",
                "false",
                "1",
                "0",
            ):
                raise ValueError("achievement")
            item = {
                "Key": key,
                "EarnedDateTime": timestamp(field(node, "EarnedDateTime")),
                "EarnedOnline": "true" if online in ("true", "1") else "false",
            }
            if key in points:
                item["Gamerscore"] = str(points[key])
            items.append(item)
        if not 1 <= len(items) <= 100:
            raise ValueError("achievement count")
        result["Achievements"] = items
    else:
        result_id = field(root, "GameResultId").strip("{}")
        if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", result_id):
            raise ValueError("result id")
        result.update(
            Variant=number(field(root, "Variant")),
            GameResultId=result_id,
            TimeStamp=timestamp(field(root, "TimeStamp")),
        )
        for name in ("Score", "Time"):
            value = field(root, name, "")
            if value:
                result[name] = number(value)
        outcome = field(root, "Outcome", "")
        if re.fullmatch("[a-zA-Z0-9_-]{1,32}", outcome):
            result["Outcome"] = outcome
    return result


def stage(folder, resolve, lookup, user, operation, raw):
    """A path is only a routing hint. Owner confirmation is required to send."""
    if not enabled():
        return
    try:
        cid = resolve(user)
        if not cid or not re.fullmatch("[A-Fa-f0-9]{16}", cid):
            return
        data = normalize(operation, raw, lookup)
        payload = json.dumps(data, sort_keys=True, separators=(",", ":"))
        event = hashlib.sha256((operation + payload).encode()).hexdigest()
        with database(folder) as con:
            if (
                con.execute(
                    "SELECT count(*) FROM pending WHERE cid=?", (cid,)
                ).fetchone()[0]
                >= 100
            ):
                return
            if con.execute("SELECT count(*) FROM pending").fetchone()[0] >= 5000:
                return
            con.execute(
                "INSERT OR IGNORE INTO pending VALUES(?,?,?,?,?)",
                (cid, event, int(time.time()), operation, payload),
            )
    except (ValueError, OverflowError, ET.ParseError):
        LOG.info("Skipped unsupported WP8.1 submission")
    except Exception:
        # Never affect the original game response or log submitted data.
        LOG.warning("Game review queue unavailable")


def send(cid, operation, data):
    if operation not in OPERATIONS:
        raise ValueError("unsupported operation")
    root = ET.Element(operation)
    for name, value in data.items():
        child = ET.SubElement(root, name)
        if name == "Achievements":
            for item in value:
                earned = ET.SubElement(child, "AchievementEarned")
                for key, text in item.items():
                    ET.SubElement(earned, key).text = text
        else:
            child.text = value
    headers = {
        "Content-Type": "application/xml",
        "Authorization": "Bearer " + os.environ["GAME_FEED_TOKEN"].strip(),
        "X-OneLive-CID": cid,
    }
    # HTTPSConnection verifies the certificate and never follows redirects.
    with closing(http.client.HTTPSConnection(TARGET, timeout=6)) as conn:
        conn.request(
            "POST",
            "/bridge/wp81/" + operation,
            ET.tostring(root, encoding="utf-8"),
            headers,
        )
        response = conn.getresponse()
        if response.status != 200:
            return response.status
        body = response.read(8192)
        if operation == "GrantAchievements":
            result = json.loads(body)
            if not isinstance(result, dict) or type(result.get("Added")) is not int:
                return 502
        elif ET.fromstring(body).findtext("Added") not in ("0", "1"):
            return 502
    return 200


def review(folder, session, method, raw=b""):
    if not enabled():
        return 503, {"error": "Game feed is disabled."}
    cid = (session or {}).get("cid") or ""
    if not re.fullmatch("[0-9A-Fa-f]{16}", cid):
        return 401, {
            "error": "Sign in on this server with One Live Network access, then reload."
        }
    try:
        with database(folder) as con:
            if method == "GET":
                rows = con.execute(
                    """SELECT event,operation,payload FROM pending
                    WHERE cid=? ORDER BY received DESC""",
                    (cid,),
                ).fetchall()
                return 200, {
                    "pending": [
                        {"event": e, "operation": op, "data": json.loads(p)}
                        for e, op, p in rows
                    ]
                }
            if method != "POST" or len(raw) > 1024:
                return 400, {"error": "Invalid request."}
            body = json.loads(raw)
            if not isinstance(body, dict) or body.get("action") not in (
                "approve",
                "dismiss",
            ):
                return 400, {"error": "Choose approve or dismiss."}
            event = body.get("event")
            if not isinstance(event, str) or not re.fullmatch("[a-f0-9]{64}", event):
                return 400, {"error": "Invalid event."}
            row = con.execute(
                "SELECT operation,payload FROM pending WHERE cid=? AND event=?",
                (cid, event),
            ).fetchone()
            if not row:
                return 404, {"error": "Submission unavailable."}
            if body["action"] == "dismiss":
                con.execute("DELETE FROM pending WHERE cid=? AND event=?", (cid, event))
                return 200, {"ok": True}
        # Release SQLite before doing network I/O. The receiver deduplicates retries.
        try:
            status = send(cid, row[0], json.loads(row[1]))
        except (OSError, http.client.HTTPException, ValueError, ET.ParseError):
            status = 502
        if status != 200:
            return 502, {"error": f"RewiredLive returned {status}. Kept for retry."}
        with database(folder) as con:
            con.execute("DELETE FROM pending WHERE cid=? AND event=?", (cid, event))
        return 200, {"ok": True}
    except (ValueError, RecursionError):
        return 400, {"error": "Invalid request."}
    except (sqlite3.Error, OSError):
        return 503, {"error": "Queue unavailable. Try again."}


PAGE = b"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Review game submissions</title>
<style>body{font:17px/1.5 system-ui,sans-serif;color:#effff7;background:#09251f;
max-width:44rem;margin:4rem auto;padding:0 1rem}button,a{color:#bbffb8}
button{padding:.6rem 1rem;background:#184337;border:1px solid #65a088;cursor:pointer;
margin:0 .6rem .6rem 0;border-radius:.4rem}article{padding:1rem 0;border-top:1px solid #498571}
pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.9rem}</style>
<h1>Review game submissions</h1>
<p>Legacy games send a username without proof of identity. Only approve results you recognize.
Approval sends the data shown below and your One Live CID to rewiredlive.up.railway.app.
Dismiss removes the copy here. Neither action changes your Games Hub records.</p>
<p><a href="/">Account and sign-in</a></p>
<button id="reload">Refresh</button><p id="status" role="status"></p><main></main>
<script>
const statusLine=document.getElementById("status"), list=document.querySelector("main");
async function refresh(action,event){
  statusLine.textContent="Working...";
  try {
    const headers={"X-Web-Session":localStorage.getItem("xbx_web_session")||""};
    const opts=action?{method:"POST",headers,body:JSON.stringify({action,event})}:{headers};
    const response=await fetch("/me/game-feed",opts);
    const result=await response.json();
    if(!response.ok){statusLine.textContent=result.error;return;}
    if(action){return refresh();}
    list.textContent="";
    statusLine.textContent=result.pending.length+" pending";
    for(const item of result.pending){
      const article=document.createElement("article"), title=document.createElement("strong");
      title.textContent=item.operation+" / Game "+item.data.GameId; article.appendChild(title);
      const pre=document.createElement("pre"); pre.textContent=JSON.stringify(item.data,null,2);
      article.appendChild(pre);
      for(const action of ["approve","dismiss"]){
        const button=document.createElement("button");
        button.textContent=action==="approve"?"Send to RewiredLive":"Dismiss";
        button.onclick=()=>refresh(action,item.event);article.appendChild(button);
      }
      list.appendChild(article);
    }
  } catch(e){statusLine.textContent="Unable to contact the game server. Refresh to retry.";}
}
document.getElementById("reload").onclick=()=>refresh();refresh();
</script></html>"""
