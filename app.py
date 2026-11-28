import os, tempfile, datetime as dt, traceback
from dotenv import load_dotenv
load_dotenv()
from flask import Flask, render_template, request, redirect, url_for, flash, session, abort
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from apscheduler.schedulers.background import BackgroundScheduler
import services as S

app = Flask(__name__)
app.config.update(SECRET_KEY=os.environ.get("SECRET_KEY", "dev"),
                  SQLALCHEMY_DATABASE_URI="sqlite:///app.db", MAX_CONTENT_LENGTH=2 * 1024**3)
db = SQLAlchemy(app)
login = LoginManager(app); login.login_view = "login_page"
now = lambda: dt.datetime.utcnow()

# ---------------- Models ----------------
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(200), unique=True, nullable=False)
    pw = db.Column(db.String(255), nullable=False)
    yt_token = db.Column(db.Text)            # Fernet-encrypted OAuth credentials
    yt_channel = db.Column(db.String(200))
class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    name = db.Column(db.String(200), nullable=False)
    title = db.Column(db.String(200)); description = db.Column(db.Text); tags = db.Column(db.String(500))
    images = db.relationship("Image", backref="project", cascade="all,delete")
    videos = db.relationship("Video", backref="project", cascade="all,delete")
class Image(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    key = db.Column(db.String(500)); angle = db.Column(db.String(100))
class Video(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(db.Integer, db.ForeignKey("project.id"), nullable=False)
    key = db.Column(db.String(500)); filename = db.Column(db.String(300))
    posts = db.relationship("Post", backref="video", cascade="all,delete")
class Post(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    video_id = db.Column(db.Integer, db.ForeignKey("video.id"), nullable=False)
    thumb_image_id = db.Column(db.Integer)
    title = db.Column(db.String(100)); description = db.Column(db.Text); tags = db.Column(db.String(500))
    privacy = db.Column(db.String(20), default="public")
    publish_at = db.Column(db.DateTime, nullable=False)       # stored in UTC
    status = db.Column(db.String(20), default="scheduled")    # scheduled|publishing|success|failed
    youtube_url = db.Column(db.String(300)); error = db.Column(db.Text)

@login.user_loader
def load_user(i): return db.session.get(User, int(i))

def owned(model, id):
    o = db.get_or_404(model, id)
    uid = o.user_id if hasattr(o, "user_id") else (o.project.user_id if hasattr(o, "project") else None)
    if uid != current_user.id: abort(404)
    return o

# ---------------- Auth ----------------
@app.route("/")
def index(): return redirect(url_for("dashboard"))

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        e, p = request.form["email"].strip().lower(), request.form["password"]
        if len(p) < 8: flash("Password must be at least 8 characters.")
        elif User.query.filter_by(email=e).first(): flash("Email already registered.")
        else:
            u = User(email=e, pw=generate_password_hash(p)); db.session.add(u); db.session.commit()
            login_user(u); return redirect(url_for("dashboard"))
    return render_template("auth.html", mode="register")

@app.route("/login", methods=["GET", "POST"])
def login_page():
    if request.method == "POST":
        u = User.query.filter_by(email=request.form["email"].strip().lower()).first()
        if u and check_password_hash(u.pw, request.form["password"]):
            login_user(u); return redirect(url_for("dashboard"))
        flash("Invalid email or password.")
    return render_template("auth.html", mode="login")

@app.route("/logout")
def logout(): logout_user(); return redirect(url_for("login_page"))

# ---------------- YouTube OAuth ----------------
@app.route("/youtube/connect")
@login_required
def yt_connect():
    flow = S.make_flow()
    url, state = flow.authorization_url(access_type="offline", prompt="consent", include_granted_scopes="true")
    session["oauth_state"] = state
    return redirect(url)

@app.route("/youtube/callback")
@login_required
def yt_callback():
    if request.args.get("state") != session.get("oauth_state") or "error" in request.args:
        flash("YouTube authorization failed or was cancelled."); return redirect(url_for("dashboard"))
    flow = S.make_flow(state=session["oauth_state"])
    flow.fetch_token(authorization_response=request.url)
    d = S.creds_to_dict(flow.credentials)
    yt, d = S.youtube_client(S.encrypt(d))
    current_user.yt_token = S.encrypt(d); current_user.yt_channel = S.channel_title(yt)
    db.session.commit(); flash(f"Connected to channel: {current_user.yt_channel}")
    return redirect(url_for("dashboard"))

@app.route("/youtube/disconnect", methods=["POST"])
@login_required
def yt_disconnect():
    current_user.yt_token = current_user.yt_channel = None; db.session.commit()
    return redirect(url_for("dashboard"))

# ---------------- Dashboard ----------------
@app.route("/dashboard")
@login_required
def dashboard():
    posts = Post.query.filter_by(user_id=current_user.id).order_by(Post.publish_at.desc()).all()
    counts = {s: sum(p.status == s for p in posts) for s in ("scheduled", "publishing", "success", "failed")}
    return render_template("dashboard.html", posts=posts, counts=counts)

# ---------------- Projects / media ----------------
@app.route("/projects", methods=["GET", "POST"])
@login_required
def projects():
    if request.method == "POST":
        p = Project(user_id=current_user.id, name=request.form["name"], title=request.form.get("title"),
                    description=request.form.get("description"), tags=request.form.get("tags"))
        db.session.add(p); db.session.commit(); return redirect(url_for("project", id=p.id))
    return render_template("projects.html", projects=Project.query.filter_by(user_id=current_user.id).all())

@app.route("/projects/<int:id>", methods=["GET", "POST"])
@login_required
def project(id):
    p = owned(Project, id)
    if request.method == "POST":
        p.name, p.title = request.form["name"], request.form.get("title")
        p.description, p.tags = request.form.get("description"), request.form.get("tags"); db.session.commit()
        flash("Saved.")
    return render_template("project.html", p=p, url=S.r2_url)

@app.route("/projects/<int:id>/images", methods=["POST"])
@login_required
def add_images(id):
    p = owned(Project, id)
    for f, angle in zip(request.files.getlist("images"), request.form.getlist("angle") or [""] * 99):
        if f.filename and (f.mimetype or "").startswith("image/"):
            db.session.add(Image(project_id=p.id, angle=angle, key=S.r2_upload(f.stream, current_user.id, "images", f.filename, f.mimetype)))
    db.session.commit(); return redirect(url_for("project", id=id))

@app.route("/projects/<int:id>/videos", methods=["POST"])
@login_required
def add_video(id):
    p = owned(Project, id); f = request.files.get("video")
    if f and f.filename and (f.mimetype or "").startswith("video/"):
        db.session.add(Video(project_id=p.id, filename=f.filename, key=S.r2_upload(f.stream, current_user.id, "videos", f.filename, f.mimetype)))
        db.session.commit()
    else: flash("Please choose a video file.")
    return redirect(url_for("project", id=id))

@app.route("/<kind>/<int:id>/delete", methods=["POST"])
@login_required
def delete_media(kind, id):
    m = {"images": Image, "videos": Video}.get(kind) or abort(404)
    o = owned(m, id); pid = o.project_id
    if kind == "videos" and any(x.status in ("scheduled", "publishing") for x in o.posts):
        flash("Delete or edit its scheduled posts first."); return redirect(url_for("project", id=pid))
    S.r2_delete(o.key); db.session.delete(o); db.session.commit()
    return redirect(url_for("project", id=pid))

@app.route("/videos/<int:id>/preview")
@login_required
def preview(id): return redirect(S.r2_url(owned(Video, id).key))

@app.route("/projects/<int:id>/delete", methods=["POST"])
@login_required
def delete_project(id):
    p = owned(Project, id)
    for m in p.images + p.videos: S.r2_delete(m.key)
    db.session.delete(p); db.session.commit(); return redirect(url_for("projects"))

# ---------------- Scheduling ----------------
def _form_to_post(post):
    local = dt.datetime.fromisoformat(request.form["publish_at"])
    utc = local + dt.timedelta(minutes=int(request.form.get("tz", 0)))   # JS getTimezoneOffset()
    if utc <= now() + dt.timedelta(seconds=30): flash("Choose a time in the future."); return False
    post.title, post.description, post.tags = request.form["title"][:100], request.form.get("description", ""), request.form.get("tags", "")
    post.privacy, post.publish_at = request.form.get("privacy", "public"), utc
    post.thumb_image_id = int(request.form["thumb"]) if request.form.get("thumb") else None
    post.status, post.error = "scheduled", None
    return True

@app.route("/schedule/new", methods=["GET", "POST"])
@login_required
def schedule_new():
    videos = Video.query.join(Project).filter(Project.user_id == current_user.id).all()
    v = db.session.get(Video, request.args.get("video_id", type=int) or (videos[0].id if videos else 0))
    if request.method == "POST":
        v = owned(Video, int(request.form["video_id"])); post = Post(user_id=current_user.id, video_id=v.id)
        if _form_to_post(post):
            db.session.add(post); db.session.commit(); flash("Scheduled."); return redirect(url_for("dashboard"))
    return render_template("schedule.html", post=None, videos=videos, v=v)

@app.route("/posts/<int:id>/edit", methods=["GET", "POST"])
@login_required
def post_edit(id):
    post = owned(Post, id)
    if post.status not in ("scheduled", "failed"): flash("Only scheduled or failed posts can be edited."); return redirect(url_for("dashboard"))
    if request.method == "POST" and _form_to_post(post):
        db.session.commit(); flash("Updated."); return redirect(url_for("dashboard"))
    return render_template("schedule.html", post=post, videos=[post.video], v=post.video)

@app.route("/posts/<int:id>/delete", methods=["POST"])
@login_required
def post_delete(id):
    p = owned(Post, id); db.session.delete(p); db.session.commit(); return redirect(url_for("dashboard"))

# ---------------- Background publisher ----------------
def publish_post(post):
    u = db.session.get(User, post.user_id)
    if not u.yt_token: raise RuntimeError("YouTube account not connected")
    yt, fresh = S.youtube_client(u.yt_token); u.yt_token = S.encrypt(fresh)
    with tempfile.TemporaryDirectory() as d:
        vp = os.path.join(d, "video.mp4"); S.r2_download(post.video.key, vp); tp = None
        img = db.session.get(Image, post.thumb_image_id) if post.thumb_image_id else None
        if img: tp = os.path.join(d, "thumb.jpg"); S.r2_download(img.key, tp)
        tags = [t.strip() for t in (post.tags or "").split(",") if t.strip()]
        vid = S.upload_video(yt, vp, post.title, post.description or "", tags, post.privacy, tp)
    post.youtube_url, post.status = f"https://www.youtube.com/watch?v={vid}", "success"

def run_due_posts():
    with app.app_context():
        due = Post.query.filter(Post.status == "scheduled", Post.publish_at <= now()).all()
        for p in due: p.status = "publishing"
        db.session.commit()                       # claim first so overlapping runs can't double-upload
        for p in due:
            try: publish_post(p)
            except Exception as e:
                p.status, p.error = "failed", f"{type(e).__name__}: {e}"[:1000]; traceback.print_exc()
            db.session.commit()

@app.route("/posts/<int:id>/retry", methods=["POST"])
@login_required
def post_retry(id):
    p = owned(Post, id)
    if p.status == "failed": p.status, p.publish_at = "scheduled", now(); db.session.commit()
    return redirect(url_for("dashboard"))

with app.app_context(): db.create_all()

if __name__ == "__main__":
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug:
        sch = BackgroundScheduler(daemon=True)
        sch.add_job(run_due_posts, "interval", seconds=30, max_instances=1, coalesce=True); sch.start()
    app.run(debug=False, port=5000)
