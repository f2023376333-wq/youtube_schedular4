"""Cloudflare R2 storage + YouTube Data API helpers."""
import os, json, uuid
import boto3
from botocore.client import Config
from cryptography.fernet import Fernet
from google_auth_oauthlib.flow import Flow
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

SCOPES = ["https://www.googleapis.com/auth/youtube.upload",
          "https://www.googleapis.com/auth/youtube.readonly"]

# ---------- R2 ----------
def r2():
    return boto3.client(
        "s3", endpoint_url=f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com",
        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        config=Config(signature_version="s3v4"), region_name="auto")

BUCKET = lambda: os.environ["R2_BUCKET"]

def r2_upload(fileobj, user_id, kind, filename, content_type):
    key = f"u{user_id}/{kind}/{uuid.uuid4().hex}_{os.path.basename(filename)}"
    r2().upload_fileobj(fileobj, BUCKET(), key, ExtraArgs={"ContentType": content_type or "application/octet-stream"})
    return key

def r2_url(key, expires=3600):
    return r2().generate_presigned_url("get_object", Params={"Bucket": BUCKET(), "Key": key}, ExpiresIn=expires)

def r2_delete(key):
    r2().delete_object(Bucket=BUCKET(), Key=key)

def r2_download(key, path):
    r2().download_file(BUCKET(), key, path)

# ---------- Token encryption ----------
def _fernet(): return Fernet(os.environ["TOKEN_KEY"].encode())
def encrypt(d): return _fernet().encrypt(json.dumps(d).encode()).decode()
def decrypt(s): return json.loads(_fernet().decrypt(s.encode()))

# ---------- Google OAuth ----------
def make_flow(state=None):
    cfg = {"web": {"client_id": os.environ["GOOGLE_CLIENT_ID"], "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
                   "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                   "token_uri": "https://oauth2.googleapis.com/token"}}
    f = Flow.from_client_config(cfg, scopes=SCOPES, state=state)
    f.redirect_uri = os.environ.get("BASE_URL", "http://localhost:5000") + "/youtube/callback"
    return f

def creds_to_dict(c):
    return {"token": c.token, "refresh_token": c.refresh_token, "token_uri": c.token_uri,
            "client_id": c.client_id, "client_secret": c.client_secret, "scopes": list(c.scopes or SCOPES)}

def youtube_client(token_blob):
    """Returns (youtube_service, refreshed_token_dict). Refreshes access token automatically."""
    c = Credentials(**decrypt(token_blob))
    if not c.valid:
        c.refresh(Request())
    return build("youtube", "v3", credentials=c, cache_discovery=False), creds_to_dict(c)

def channel_title(yt):
    items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    return items[0]["snippet"]["title"] if items else "Unknown channel"

def upload_video(yt, path, title, description, tags, privacy, thumb_path=None):
    body = {"snippet": {"title": title[:100], "description": description[:5000], "tags": tags, "categoryId": "22"},
            "status": {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}}
    media = MediaFileUpload(path, chunksize=8 * 1024 * 1024, resumable=True)
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp["id"]
    if thumb_path:
        try: yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(thumb_path)).execute()
        except Exception: pass  # thumbnails need a verified channel; don't fail the whole post
    return vid
