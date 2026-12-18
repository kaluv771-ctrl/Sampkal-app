import os
import sqlite3
from pathlib import Path
from functools import wraps

import click
from flask import Flask, render_template, jsonify, g, request, redirect, url_for, flash
from flask_login import LoginManager, UserMixin, current_user, login_user, logout_user, login_required
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import re
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "instance" / "smw_studio.db"
load_dotenv(BASE_DIR / ".env")

login_manager = LoginManager()
csrf = CSRFProtect()


def get_db():
    if "db" not in g:
        DATABASE.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def init_db():
    DATABASE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DATABASE)
    db.execute("PRAGMA foreign_keys = ON")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            account_type TEXT NOT NULL DEFAULT 'learner',
            admin_role TEXT,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            description TEXT NOT NULL DEFAULT '',
            level TEXT NOT NULL DEFAULT 'Beginner',
            price_kobo INTEGER NOT NULL DEFAULT 0,
            is_published INTEGER NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS lessons (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            position INTEGER NOT NULL DEFAULT 1,
            is_preview INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS purchases (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            course_id INTEGER NOT NULL REFERENCES courses(id),
            amount_kobo INTEGER NOT NULL,
            payment_reference TEXT UNIQUE,
            status TEXT NOT NULL DEFAULT 'pending',
            purchased_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );

        CREATE TABLE IF NOT EXISTS lesson_progress (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id),
            lesson_id INTEGER NOT NULL REFERENCES lessons(id),
            completed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(user_id, lesson_id)
        );

        CREATE TABLE IF NOT EXISTS admin_activity (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL REFERENCES users(id),
            action TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT '',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        );
    """)
    # Upgrade databases created by Stage 1 without deleting existing records.
    columns = {row[1] for row in db.execute("PRAGMA table_info(users)").fetchall()}
    migrations = {
        "account_type": "ALTER TABLE users ADD COLUMN account_type TEXT NOT NULL DEFAULT 'learner'",
        "admin_role": "ALTER TABLE users ADD COLUMN admin_role TEXT",
        "is_active": "ALTER TABLE users ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1",
    }
    for column, statement in migrations.items():
        if column not in columns:
            db.execute(statement)

    # Stage 3: course catalogue and lesson media fields.
    course_columns = {row[1] for row in db.execute("PRAGMA table_info(courses)").fetchall()}
    course_migrations = {
        "category": "ALTER TABLE courses ADD COLUMN category TEXT NOT NULL DEFAULT 'General'",
        "thumbnail": "ALTER TABLE courses ADD COLUMN thumbnail TEXT",
        "updated_at": "ALTER TABLE courses ADD COLUMN updated_at TIMESTAMP",
    }
    for column, statement in course_migrations.items():
        if column not in course_columns:
            db.execute(statement)

    lesson_columns = {row[1] for row in db.execute("PRAGMA table_info(lessons)").fetchall()}
    lesson_migrations = {
        "media_path": "ALTER TABLE lessons ADD COLUMN media_path TEXT",
        "media_type": "ALTER TABLE lessons ADD COLUMN media_type TEXT",
    }
    for column, statement in lesson_migrations.items():
        if column not in lesson_columns:
            db.execute(statement)
    db.commit()
    db.close()


class User(UserMixin):
    def __init__(self, row):
        self.id = str(row["id"])
        self.full_name = row["full_name"]
        self.email = row["email"]
        self.password_hash = row["password_hash"]
        self.account_type = row["account_type"]
        self.admin_role = row["admin_role"]
        self._is_active = bool(row["is_active"])

    @property
    def is_active(self):
        return self._is_active

    @property
    def is_admin(self):
        return self.account_type == "admin"


@login_manager.user_loader
def load_user(user_id):
    try:
        row = get_db().execute(
            "SELECT * FROM users WHERE id = ?", (int(user_id),)
        ).fetchone()
    except (ValueError, TypeError):
        return None
    return User(row) if row else None


def admin_required(role=None):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.is_admin:
                flash("Administrator access is required.", "error")
                return redirect(url_for("home"))
            if role and current_user.admin_role != role:
                flash("You do not have permission to access that area.", "error")
                return redirect(url_for("admin_dashboard"))
            return view(*args, **kwargs)
        return wrapped
    return decorator


def log_admin_action(action, details=""):
    if current_user.is_authenticated and current_user.is_admin:
        get_db().execute(
            "INSERT INTO admin_activity (admin_id, action, details) VALUES (?, ?, ?)",
            (int(current_user.id), action, details)
        )
        get_db().commit()


ALLOWED_UPLOADS = {
    "image": {"png", "jpg", "jpeg", "webp"},
    "video": {"mp4", "webm", "mov"},
    "audio": {"mp3", "wav", "ogg", "m4a"},
    "document": {"pdf", "doc", "docx", "ppt", "pptx"},
}


def make_slug(value):
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return value or "course"


def save_upload(file_storage, folder, allowed_extensions):
    if not file_storage or not file_storage.filename:
        return None
    original = secure_filename(file_storage.filename)
    if not original or "." not in original:
        raise ValueError("Choose a valid file.")
    extension = original.rsplit(".", 1)[1].lower()
    if extension not in allowed_extensions:
        raise ValueError("That file type is not allowed.")
    import uuid
    filename = f"{uuid.uuid4().hex}.{extension}"
    destination = Path(folder) / filename
    destination.parent.mkdir(parents=True, exist_ok=True)
    file_storage.save(destination)
    return f"uploads/{destination.parent.name}/{filename}"


def remove_upload(relative_path):
    if not relative_path:
        return
    root = (BASE_DIR / "static" / "uploads").resolve()
    target = (BASE_DIR / "static" / relative_path).resolve()
    if root in target.parents and target.is_file():
        target.unlink()


def create_app():
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY")
    if not app.config["SECRET_KEY"]:
        app.config["SECRET_KEY"] = "local-development-key-change-before-deployment"
    app.config["DATABASE"] = str(DATABASE)
    app.config["WTF_CSRF_TIME_LIMIT"] = 3600
    app.config["MAX_CONTENT_LENGTH"] = 500 * 1024 * 1024
    app.config["UPLOAD_FOLDER"] = str(BASE_DIR / "static" / "uploads")
    (BASE_DIR / "static" / "uploads" / "courses").mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "static" / "uploads" / "lessons").mkdir(parents=True, exist_ok=True)

    init_db()
    login_manager.init_app(app)
    login_manager.login_view = "login"
    login_manager.login_message = "Please sign in to continue."
    login_manager.login_message_category = "info"
    csrf.init_app(app)

    @app.teardown_appcontext
    def close_db(exception=None):
        db = g.pop("db", None)
        if db is not None:
            db.close()

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["Cache-Control"] = "no-store" if request.path.startswith("/admin") else response.headers.get("Cache-Control", "no-cache")
        return response

    @app.route("/")
    def home():
        return render_template("index.html")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        if current_user.is_authenticated:
            return redirect(url_for("admin_dashboard") if current_user.is_admin else url_for("home"))
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            confirm = request.form.get("confirm_password", "")
            if len(full_name) < 2:
                flash("Please enter your full name.", "error")
            elif "@" not in email or len(email) > 254:
                flash("Enter a valid email address.", "error")
            elif len(password) < 10:
                flash("Use a password with at least 10 characters.", "error")
            elif password != confirm:
                flash("Your passwords do not match.", "error")
            else:
                try:
                    cur = get_db().execute(
                        "INSERT INTO users (full_name, email, password_hash, account_type) VALUES (?, ?, ?, 'learner')",
                        (full_name, email, generate_password_hash(password))
                    )
                    get_db().commit()
                    row = get_db().execute("SELECT * FROM users WHERE id = ?", (cur.lastrowid,)).fetchone()
                    login_user(User(row))
                    flash("Your SMW Studio account is ready. Welcome!", "success")
                    return redirect(url_for("home"))
                except sqlite3.IntegrityError:
                    flash("An account with that email already exists.", "error")
        return render_template("auth.html", mode="register", title="Create your learner account")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if current_user.is_authenticated:
            return redirect(url_for("admin_dashboard") if current_user.is_admin else url_for("home"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            row = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if row and row["account_type"] == "learner" and row["is_active"] and check_password_hash(row["password_hash"], password):
                login_user(User(row), remember=False)
                flash("Welcome back!", "success")
                return redirect(url_for("home"))
            flash("The learner email or password is incorrect.", "error")
        return render_template("auth.html", mode="login", title="Welcome back")

    @app.route("/logout", methods=["POST"])
    @login_required
    def logout():
        logout_user()
        flash("You have been signed out.", "info")
        return redirect(url_for("home"))

    @app.route("/admin/login", methods=["GET", "POST"])
    def admin_login():
        if current_user.is_authenticated and current_user.is_admin:
            return redirect(url_for("admin_dashboard"))
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            row = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if row and row["account_type"] == "admin" and row["is_active"] and check_password_hash(row["password_hash"], password):
                login_user(User(row), remember=False)
                log_admin_action("admin_login", "Administrator signed in")
                return redirect(url_for("admin_dashboard"))
            flash("Administrator credentials are incorrect or the account is inactive.", "error")
        return render_template("auth.html", mode="admin_login", title="Administrator sign in")

    @app.route("/admin")
    @admin_required()
    def admin_dashboard():
        db = get_db()
        stats = {
            "learners": db.execute("SELECT COUNT(*) FROM users WHERE account_type='learner'").fetchone()[0],
            "admins": db.execute("SELECT COUNT(*) FROM users WHERE account_type='admin' AND is_active=1").fetchone()[0],
            "courses": db.execute("SELECT COUNT(*) FROM courses").fetchone()[0],
            "premium_courses": db.execute("SELECT COUNT(*) FROM courses WHERE price_kobo > 0").fetchone()[0],
        }
        recent_admins = db.execute(
            "SELECT id, full_name, email, admin_role, is_active, created_at FROM users "
            "WHERE account_type='admin' ORDER BY created_at DESC LIMIT 6"
        ).fetchall() if current_user.admin_role == "super_admin" else []
        return render_template("admin/dashboard.html", stats=stats, recent_admins=recent_admins)

    @app.route("/admin/admins", methods=["GET", "POST"])
    @admin_required(role="super_admin")
    def manage_admins():
        db = get_db()
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            role = request.form.get("admin_role", "")
            allowed_roles = {"admin", "content_manager"}
            if len(full_name) < 2:
                flash("Enter the administrator's full name.", "error")
            elif "@" not in email:
                flash("Enter a valid email address.", "error")
            elif role not in allowed_roles:
                flash("Choose a valid administrator role.", "error")
            elif len(password) < 12:
                flash("Administrator passwords must contain at least 12 characters.", "error")
            else:
                try:
                    db.execute(
                        "INSERT INTO users (full_name, email, password_hash, account_type, admin_role) "
                        "VALUES (?, ?, ?, 'admin', ?)",
                        (full_name, email, generate_password_hash(password), role)
                    )
                    db.commit()
                    log_admin_action("admin_created", f"Created {role} account for {email}")
                    flash(f"{role.replace('_', ' ').title()} account created successfully.", "success")
                    return redirect(url_for("manage_admins"))
                except sqlite3.IntegrityError:
                    flash("An account with that email already exists.", "error")

        admins = db.execute(
            "SELECT id, full_name, email, admin_role, is_active, created_at FROM users "
            "WHERE account_type='admin' ORDER BY created_at DESC"
        ).fetchall()
        return render_template("admin/admins.html", admins=admins)

    @app.route("/admin/admins/<int:admin_id>/toggle", methods=["POST"])
    @admin_required(role="super_admin")
    def toggle_admin(admin_id):
        db = get_db()
        target = db.execute(
            "SELECT id, full_name, admin_role, is_active FROM users WHERE id=? AND account_type='admin'",
            (admin_id,)
        ).fetchone()
        if not target:
            flash("Administrator account not found.", "error")
        elif target["id"] == int(current_user.id):
            flash("You cannot deactivate your own account.", "error")
        elif target["admin_role"] == "super_admin" and target["is_active"]:
            active_superadmins = db.execute(
                "SELECT COUNT(*) FROM users WHERE account_type='admin' AND admin_role='super_admin' AND is_active=1"
            ).fetchone()[0]
            if active_superadmins <= 1:
                flash("The last active Super Administrator cannot be deactivated.", "error")
            else:
                db.execute("UPDATE users SET is_active=0 WHERE id=?", (admin_id,))
                db.commit()
                log_admin_action("admin_deactivated", f"Deactivated administrator ID {admin_id}")
                flash("Administrator deactivated.", "success")
        else:
            new_status = 0 if target["is_active"] else 1
            db.execute("UPDATE users SET is_active=? WHERE id=?", (new_status, admin_id))
            db.commit()
            log_admin_action("admin_status_changed", f"Changed administrator ID {admin_id} active status to {new_status}")
            flash("Administrator status updated.", "success")
        return redirect(url_for("manage_admins"))


    @app.route("/admin/courses")
    @admin_required()
    def manage_courses():
        rows = get_db().execute(
            "SELECT c.*, (SELECT COUNT(*) FROM lessons l WHERE l.course_id=c.id) AS lesson_count "
            "FROM courses c ORDER BY c.created_at DESC"
        ).fetchall()
        return render_template("admin/courses.html", courses=rows)

    @app.route("/admin/courses/new", methods=["GET", "POST"])
    @admin_required()
    def create_course():
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            category = request.form.get("category", "General").strip() or "General"
            level = request.form.get("level", "Beginner")
            access = request.form.get("access", "free")
            price_text = request.form.get("price", "0").strip()
            published = 1 if request.form.get("is_published") == "on" else 0
            if len(title) < 3:
                flash("Course title must contain at least 3 characters.", "error")
                return render_template("admin/course_form.html", course=None)
            if level not in {"Beginner", "Intermediate", "Advanced", "All levels"}:
                flash("Choose a valid course level.", "error")
                return render_template("admin/course_form.html", course=None)
            try:
                price_naira = float(price_text or 0)
                if price_naira < 0 or price_naira > 100000000:
                    raise ValueError()
                price_kobo = int(round(price_naira * 100)) if access == "premium" else 0
                if access == "premium" and price_kobo <= 0:
                    raise ValueError()
            except ValueError:
                flash("Enter a valid price greater than zero for a premium course.", "error")
                return render_template("admin/course_form.html", course=None)
            slug = make_slug(title)
            base_slug, suffix = slug, 2
            while get_db().execute("SELECT 1 FROM courses WHERE slug=?", (slug,)).fetchone():
                slug = f"{base_slug}-{suffix}"
                suffix += 1
            thumbnail = None
            try:
                thumbnail = save_upload(request.files.get("thumbnail"),
                    BASE_DIR / "static" / "uploads" / "courses", ALLOWED_UPLOADS["image"])
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template("admin/course_form.html", course=None)
            cur = get_db().execute(
                "INSERT INTO courses (title,slug,description,level,price_kobo,is_published,category,thumbnail,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,CURRENT_TIMESTAMP)",
                (title, slug, description, level, price_kobo, published, category, thumbnail)
            )
            get_db().commit()
            log_admin_action("course_created", f"Created course: {title}")
            flash("Course created. You can now add lessons.", "success")
            return redirect(url_for("edit_course", course_id=cur.lastrowid))
        return render_template("admin/course_form.html", course=None)

    @app.route("/admin/courses/<int:course_id>/edit", methods=["GET", "POST"])
    @admin_required()
    def edit_course(course_id):
        db = get_db()
        course = db.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
        if not course:
            flash("Course not found.", "error")
            return redirect(url_for("manage_courses"))
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            description = request.form.get("description", "").strip()
            category = request.form.get("category", "General").strip() or "General"
            level = request.form.get("level", "Beginner")
            access = request.form.get("access", "free")
            try:
                price_naira = float(request.form.get("price", "0") or 0)
                if len(title) < 3 or level not in {"Beginner", "Intermediate", "Advanced", "All levels"}:
                    raise ValueError()
                price_kobo = int(round(price_naira * 100)) if access == "premium" else 0
                if price_naira < 0 or (access == "premium" and price_kobo <= 0):
                    raise ValueError()
            except ValueError:
                flash("Check the title, level and course price.", "error")
                lessons = db.execute("SELECT * FROM lessons WHERE course_id=? ORDER BY position,id", (course_id,)).fetchall()
                return render_template("admin/course_edit.html", course=course, lessons=lessons)
            new_thumbnail = course["thumbnail"]
            try:
                uploaded = save_upload(request.files.get("thumbnail"),
                    BASE_DIR / "static" / "uploads" / "courses", ALLOWED_UPLOADS["image"])
                if uploaded:
                    new_thumbnail = uploaded
                    remove_upload(course["thumbnail"])
            except ValueError as exc:
                flash(str(exc), "error")
                lessons = db.execute("SELECT * FROM lessons WHERE course_id=? ORDER BY position,id", (course_id,)).fetchall()
                return render_template("admin/course_edit.html", course=course, lessons=lessons)
            db.execute(
                "UPDATE courses SET title=?,description=?,category=?,level=?,price_kobo=?,is_published=?,thumbnail=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
                (title, description, category, level, price_kobo, 1 if request.form.get("is_published") == "on" else 0, new_thumbnail, course_id)
            )
            db.commit()
            log_admin_action("course_updated", f"Updated course: {title}")
            flash("Course details updated.", "success")
            return redirect(url_for("edit_course", course_id=course_id))
        lessons = db.execute("SELECT * FROM lessons WHERE course_id=? ORDER BY position,id", (course_id,)).fetchall()
        return render_template("admin/course_edit.html", course=course, lessons=lessons)

    @app.route("/admin/courses/<int:course_id>/lessons", methods=["POST"])
    @admin_required()
    def add_lesson(course_id):
        db = get_db()
        course = db.execute("SELECT id FROM courses WHERE id=?", (course_id,)).fetchone()
        if not course:
            flash("Course not found.", "error")
            return redirect(url_for("manage_courses"))
        title = request.form.get("title", "").strip()
        content = request.form.get("content", "").strip()
        if len(title) < 2:
            flash("Enter a lesson title.", "error")
            return redirect(url_for("edit_course", course_id=course_id))
        media = request.files.get("media")
        media_path = media_type = None
        try:
            if media and media.filename:
                ext = secure_filename(media.filename).rsplit(".", 1)[-1].lower()
                kind = next((k for k, exts in ALLOWED_UPLOADS.items() if ext in exts), None)
                if not kind:
                    raise ValueError("Upload a supported video, audio, image or document file.")
                media_path = save_upload(media, BASE_DIR / "static" / "uploads" / "lessons", ALLOWED_UPLOADS[kind])
                media_type = kind
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("edit_course", course_id=course_id))
        position = db.execute("SELECT COALESCE(MAX(position),0)+1 FROM lessons WHERE course_id=?", (course_id,)).fetchone()[0]
        db.execute(
            "INSERT INTO lessons (course_id,title,content,position,is_preview,media_path,media_type) VALUES (?,?,?,?,?,?,?)",
            (course_id, title, content, position, 1 if request.form.get("is_preview") == "on" else 0, media_path, media_type)
        )
        db.commit()
        log_admin_action("lesson_created", f"Added lesson '{title}' to course ID {course_id}")
        flash("Lesson added successfully.", "success")
        return redirect(url_for("edit_course", course_id=course_id))

    @app.route("/admin/lessons/<int:lesson_id>/edit", methods=["GET", "POST"])
    @admin_required()
    def edit_lesson(lesson_id):
        db = get_db()
        lesson = db.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
        if not lesson:
            flash("Lesson not found.", "error")
            return redirect(url_for("manage_courses"))
        if request.method == "POST":
            title = request.form.get("title", "").strip()
            content = request.form.get("content", "").strip()
            try:
                position = max(1, int(request.form.get("position", lesson["position"])))
            except (TypeError, ValueError):
                position = lesson["position"]
            media_path, media_type = lesson["media_path"], lesson["media_type"]
            try:
                media = request.files.get("media")
                if media and media.filename:
                    ext = secure_filename(media.filename).rsplit(".", 1)[-1].lower()
                    kind = next((k for k, exts in ALLOWED_UPLOADS.items() if ext in exts), None)
                    if not kind:
                        raise ValueError("Upload a supported video, audio, image or document file.")
                    new_path = save_upload(media, BASE_DIR / "static" / "uploads" / "lessons", ALLOWED_UPLOADS[kind])
                    remove_upload(media_path)
                    media_path, media_type = new_path, kind
            except ValueError as exc:
                flash(str(exc), "error")
                return render_template("admin/lesson_form.html", lesson=lesson)
            if len(title) < 2:
                flash("Lesson title must contain at least 2 characters.", "error")
                return render_template("admin/lesson_form.html", lesson=lesson)
            db.execute(
                "UPDATE lessons SET title=?,content=?,position=?,is_preview=?,media_path=?,media_type=? WHERE id=?",
                (title, content, position, 1 if request.form.get("is_preview") == "on" else 0, media_path, media_type, lesson_id)
            )
            db.commit()
            log_admin_action("lesson_updated", f"Updated lesson: {title}")
            flash("Lesson updated.", "success")
            return redirect(url_for("edit_course", course_id=lesson["course_id"]))
        return render_template("admin/lesson_form.html", lesson=lesson)

    @app.route("/admin/lessons/<int:lesson_id>/delete", methods=["POST"])
    @admin_required()
    def delete_lesson(lesson_id):
        db = get_db()
        lesson = db.execute("SELECT * FROM lessons WHERE id=?", (lesson_id,)).fetchone()
        if lesson:
            course_id = lesson["course_id"]
            remove_upload(lesson["media_path"])
            db.execute("DELETE FROM lesson_progress WHERE lesson_id=?", (lesson_id,))
            db.execute("DELETE FROM lessons WHERE id=?", (lesson_id,))
            db.commit()
            log_admin_action("lesson_deleted", f"Deleted lesson ID {lesson_id}")
            flash("Lesson deleted.", "success")
            return redirect(url_for("edit_course", course_id=course_id))
        flash("Lesson not found.", "error")
        return redirect(url_for("manage_courses"))

    @app.route("/admin/courses/<int:course_id>/delete", methods=["POST"])
    @admin_required()
    def delete_course(course_id):
        db = get_db()
        course = db.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
        if not course:
            flash("Course not found.", "error")
            return redirect(url_for("manage_courses"))
        purchases = db.execute("SELECT COUNT(*) FROM purchases WHERE course_id=?", (course_id,)).fetchone()[0]
        if purchases:
            flash("This course has purchase records and cannot be permanently deleted. Unpublish it instead to preserve transaction history.", "error")
            return redirect(url_for("manage_courses"))
        lessons = db.execute("SELECT media_path FROM lessons WHERE course_id=?", (course_id,)).fetchall()
        lesson_ids = [row[0] for row in db.execute("SELECT id FROM lessons WHERE course_id=?", (course_id,)).fetchall()]
        for lesson in lessons:
            remove_upload(lesson["media_path"])
        if lesson_ids:
            placeholders = ",".join("?" for _ in lesson_ids)
            db.execute(f"DELETE FROM lesson_progress WHERE lesson_id IN ({placeholders})", lesson_ids)
        remove_upload(course["thumbnail"])
        db.execute("DELETE FROM courses WHERE id=?", (course_id,))
        db.commit()
        log_admin_action("course_deleted", f"Deleted course: {course['title']}")
        flash("Course and its lessons deleted.", "success")
        return redirect(url_for("manage_courses"))

    @app.route("/courses")
    def public_courses():
        rows = get_db().execute(
            "SELECT id,title,slug,description,level,price_kobo,category,thumbnail FROM courses WHERE is_published=1 ORDER BY id DESC"
        ).fetchall()
        return render_template("courses.html", courses=rows)

    @app.route("/courses/<slug>")
    def public_course_detail(slug):
        course = get_db().execute("SELECT * FROM courses WHERE slug=? AND is_published=1", (slug,)).fetchone()
        if not course:
            return render_template("index.html"), 404
        lessons = get_db().execute(
            "SELECT id,title,content,position,is_preview,media_path,media_type FROM lessons WHERE course_id=? ORDER BY position,id",
            (course["id"],)
        ).fetchall()
        return render_template("course_detail.html", course=course, lessons=lessons)

    @app.route("/health")
    def health():
        return jsonify(status="ok", app="SMW Studio", stage=3)

    @app.route("/api/courses")
    def courses():
        rows = get_db().execute(
            "SELECT id, title, slug, description, level, price_kobo, category, thumbnail FROM courses "
            "WHERE is_published = 1 ORDER BY id DESC"
        ).fetchall()
        return jsonify([dict(row) for row in rows])

    @app.errorhandler(404)
    def not_found(error):
        return render_template("index.html"), 404

    @app.cli.command("create-superadmin")
    def create_superadmin():
        """Create the first Super Administrator from the terminal."""
        db = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
        existing = db.execute(
            "SELECT COUNT(*) FROM users WHERE account_type='admin' AND admin_role='super_admin'"
        ).fetchone()[0]
        if existing:
            click.echo("A Super Administrator already exists. Sign in through /admin/login.")
            db.close()
            return
        full_name = click.prompt("Super Admin full name")
        email = click.prompt("Super Admin email").strip().lower()
        password = click.prompt("Password (minimum 12 characters)", hide_input=True, confirmation_prompt=True)
        if len(password) < 12:
            click.echo("Password must contain at least 12 characters.")
            db.close()
            return
        try:
            db.execute(
                "INSERT INTO users (full_name,email,password_hash,account_type,admin_role) VALUES (?,?,?,'admin','super_admin')",
                (full_name, email, generate_password_hash(password))
            )
            db.commit()
            click.echo("Super Administrator created. Open /admin/login to sign in.")
        except sqlite3.IntegrityError:
            click.echo("That email address is already registered.")
        finally:
            db.close()

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG", "0") == "1")
