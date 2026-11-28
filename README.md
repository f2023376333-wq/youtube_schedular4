# ProductCast Scheduler — Automated Product Video Scheduling & YouTube Publishing

Flask web app: register/login → create product projects → upload multi-angle images and externally generated videos (stored in **Cloudflare R2**) →
connect YouTube via **Google OAuth 2.0** → schedule a date/time → a **background scheduler (APScheduler)** uploads via the **YouTube Data API v3** with no manual action.

## Architecture
Browser → Flask (`app.py`) → SQLite (users, projects, images, videos, posts) · R2 via boto3 (`services.py`) · APScheduler polls every 30 s for due posts → downloads from R2 → resumable upload to YouTube → stores link/status.
OAuth tokens are encrypted at rest (Fernet) and access tokens auto-refresh with the stored refresh token.

## Setup
1. `python -m venv venv && source venv/bin/activate && pip install -r requirements.txt`
2. `cp .env.example .env` and fill in values.
3. **R2**: Cloudflare dashboard → R2 → create bucket → Manage API tokens (Object Read & Write) → copy account ID, key ID, secret.
4. **Google**: console.cloud.google.com → new project → enable *YouTube Data API v3* → OAuth consent screen (External, add yourself as a Test user) →
   Credentials → OAuth client ID (Web) → authorized redirect URI `http://localhost:5000/youtube/callback` → copy ID/secret into `.env`.
5. `python app.py` → http://localhost:5000

## Notes
- Unverified Google projects: videos uploaded via API are forced **private** until the project passes YouTube's API audit. Fine for a demo; mention it in your report.
- Quota: default 10,000 units/day, one upload ≈ 1,600 units (~6 uploads/day).
- Scheduler runs inside the web process; run a single instance. Times are stored in UTC and shown in the browser's local time.
- Production: use gunicorn with 1 worker, HTTPS, remove `OAUTHLIB_INSECURE_TRANSPORT`.

## Status lifecycle
`scheduled → publishing → success | failed` (failed posts show the error and can be retried or edited).
