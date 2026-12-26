# WP8.1 Xbox Games Hub Backend (`rewired.ws` / Railway)

Flask Blueprint + Gunicorn server for Windows Phone 8.1 Xbox Games Hub:

- **3D Avatar Sync**: `GET` / `PUT` / `DELETE /manifest/<cid>` (and `/avatar/<cid>`)
- **6-Char Transfer Codes**: `POST /code`, `GET /code/<code>`, and `/send` web helper
- **Editable Profile Extras**: `GET` / `PUT /profile/<cid>` (`name`, `motto`, `bio`, `location`, plus computed `gamerscore`)
- **Games & Achievements**: `GET` / `PUT /games/<cid>` and `GET` / `PUT /achievements/<cid>/<title_id>` (auto-computes Gamerscore)
- **Hidden Messages & Block List**: `GET` / `POST /hidden-messages/<cid>` and `GET` / `POST` / `DELETE /blocks/<cid>`
- **Live Store Spotlight**: `GET /spotlight` (reads `DATA_DIR/spotlight.json`, optional Zinc API via `ZINC_API_KEY`, live `https://store.live.net.co/games`, or built-in Live Store fallback)

## Deploy on Railway

1. Push this folder to a GitHub repo (or run `railway up` in this folder).
2. Railway automatically builds using `Dockerfile` + `railway.json` (with `/health` check and `$PORT` binding via Gunicorn).
3. Attach a **Volume** mounted at `/data` so avatars, profiles, games, achievements, hidden messages, and blocks persist across redeploys.
4. Optional env vars: `ZINC_API_KEY`, `ONELIVE_CLIENT_ID`, `ONELIVE_ME_URL`, `ONELIVE_USER_AGENT`, `DATA_DIR`.
5. To point the WP8.1 app at your Railway URL (instead of the default `https://rewired.ws`), open **Games** → **Customize Avatar** (or `...` → **360sona**) → **server** → enter your Railway URL → **save**.

## Add to an existing Flask app (`rewired.ws`)

Copy [games_backend.py](games_backend.py) into the Flask project and register the blueprint in 2 lines (does **not** override `/`):

```python
from games_backend import bp as games_bp
app.register_blueprint(games_bp)
```

Dependencies: `flask` only (no `requests` needed).

## Auth Header Note

All write routes and private reads (`PUT`/`DELETE /manifest`, `PUT /profile`, `PUT /games`, `PUT /achievements`, `/hidden-messages`, `/blocks`) verify ownership against `https://sup.live.net.co/api/me` with:
- `Authorization: Bearer <access_token>`
- `X-OneLive-Api-Key: <api_key>`
- `X-OneLive-Client-Id: <client_id>` (defaults to `oli_851c2b210e8ae5ca14464d49056f5841`)
- `User-Agent: OneLiveGames/1.0`
