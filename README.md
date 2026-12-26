# Xbox Games Hub Backend (`xbx.up.railway.app`)

Simple Flask + Gunicorn backend for Windows Phone 8.1 Xbox Games Hub — **no pairing codes needed**.

1. Users visit `https://xbx.up.railway.app`, click **Sign in with One Live**, then **Sign in with 360sona**, preview their saved avatars, and click **Save avatar**.
2. On Windows Phone 8.1, install `Games-ARM.xap` and sign into One Live — the avatar (and friends' avatars) load automatically by CID or username.

## Railway Setup

1. Upload/push these 7 flat files and attach a **Volume** at `/data`.
2. Register a **One Live ID** client in the Developer Centre (`https://dev.live.net.co`):
   - **Redirect URI:** `https://xbx.up.railway.app/auth/callback`
   - **Scopes:** `openid`, `profile`, `read_profile` (add `read_network` only if you also set `ONELIVE_API_KEY`)
3. Set in Railway → **Variables**:
   - `ONELIVE_WEB_CLIENT_ID` = `<your oli_... client id>`
   - `ONELIVE_WEB_CLIENT_SECRET` = `<your client secret>` *(only if Confidential client)*
   - *(Optional)* `ONELIVE_API_KEY` = `<your app API key>` *(also binds by 16-hex CID directly)*
   - `SONA_APP_ID` already defaults to **`xbxavatars`**.
