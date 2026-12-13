import functools
import secrets
from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db, log_audit, utc_now_iso
from models.database_models import UserModel

auth_bp = Blueprint("auth", __name__)


def generate_csrf_token() -> str:
    """Return per-session CSRF token, creating one if absent."""
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(24)
    return session["_csrf_token"]


def verify_csrf_token() -> bool:
    """Validate CSRF token on state-changing requests when CSRF is enabled."""
    if not current_app.config.get("CSRF_ENABLED", True):
        return True
    if request.method in ("GET", "HEAD", "OPTIONS", "TRACE"):
        return True
    expected = session.get("_csrf_token")
    submitted = (
        request.headers.get("X-CSRFToken")
        or request.form.get("csrf_token")
        or (request.get_json(silent=True) or {}).get("csrf_token")
    )
    return bool(expected and submitted and secrets.compare_digest(str(expected), str(submitted)))


def load_logged_in_user() -> None:
    """Populate g.user from session on every request."""
    user_id = session.get("user_id")
    if user_id is None:
        g.user = None
        return
    conn = get_db()
    row = UserModel.get_by_id(conn, int(user_id))
    if row is None or int(row["is_active"]) != 1:
        session.clear()
        g.user = None
    else:
        g.user = dict(row)


def login_required(view):
    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if g.get("user") is None:
            if request.path.startswith("/api/"):
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("auth.login", next=request.path))
        return view(**kwargs)

    return wrapped_view


def roles_required(*roles: str):
    def decorator(view):
        @functools.wraps(view)
        def wrapped_view(**kwargs):
            if g.get("user") is None:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Authentication required."}), 401
                return redirect(url_for("auth.login"))
            if g.user["role"] not in roles:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Insufficient permissions for this action."}), 403
                abort(403)
            return view(**kwargs)

        return wrapped_view

    return decorator


@auth_bp.route("/setup", methods=["GET", "POST"])
def setup():
    """First-run interactive setup to create initial admin (and optional manager) without hardcoded passwords."""
    conn = get_db()
    if UserModel.count_users(conn) > 0:
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        admin_username = request.form.get("admin_username", "").strip()
        admin_name = request.form.get("admin_name", "System Administrator").strip()
        admin_email = request.form.get("admin_email", "").strip()
        admin_password = request.form.get("admin_password", "")

        mgr_username = request.form.get("manager_username", "").strip()
        mgr_name = request.form.get("manager_name", "Canteen Manager").strip()
        mgr_password = request.form.get("manager_password", "")

        if len(admin_username) < 3 or len(admin_password) < 8:
            flash("Admin username (>=3 chars) and password (>=8 chars) are required.", "danger")
            return render_template("login.html", needs_setup=True)

        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
            VALUES (?, ?, ?, ?, 'admin', 1, ?)
            """,
            (admin_username, admin_name, admin_email, generate_password_hash(admin_password), now),
        )
        if mgr_username and len(mgr_password) >= 8:
            conn.execute(
                """
                INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
                VALUES (?, ?, '', ?, 'manager', 1, ?)
                """,
                (mgr_username, mgr_name, generate_password_hash(mgr_password), now),
            )
        log_audit(conn, "initial_setup", "users", admin_username, "Initial user accounts configured.", username=admin_username)
        conn.commit()
        flash("Initial accounts created! Please sign in.", "success")
        return redirect(url_for("auth.login"))

    return render_template("login.html", needs_setup=True)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    conn = get_db()
    if UserModel.count_users(conn) == 0:
        return redirect(url_for("auth.setup"))

    if g.get("user") is not None:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = UserModel.get_by_username(conn, username)

        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Invalid username or password.", "danger")
            log_audit(conn, "login_failed", "auth", username, "Invalid credentials.", username=username or "unknown")
            conn.commit()
            return render_template("login.html", needs_setup=False), 401

        if int(user["is_active"]) != 1:
            flash("This account has been deactivated. Contact an administrator.", "warning")
            return render_template("login.html", needs_setup=False), 403

        session.clear()
        session["user_id"] = user["id"]
        session["role"] = user["role"]
        session.permanent = True
        generate_csrf_token()

        conn.execute("UPDATE users SET last_login = ? WHERE id = ?", (utc_now_iso(), user["id"]))
        log_audit(conn, "login_success", "users", str(user["id"]), f"Role: {user['role']}", user["id"], user["username"])
        conn.commit()

        next_url = request.args.get("next") or url_for("dashboard.index")
        if not next_url.startswith("/"):
            next_url = url_for("dashboard.index")
        return redirect(next_url)

    return render_template("login.html", needs_setup=False)


@auth_bp.route("/logout", methods=["POST", "GET"])
def logout():
    conn = get_db()
    if g.get("user") is not None:
        log_audit(conn, "logout", "users", str(g.user["id"]), "User logged out.", g.user["id"], g.user["username"])
        conn.commit()
    session.clear()
    flash("You have been logged out securely.", "info")
    return redirect(url_for("auth.login"))


@auth_bp.route("/users", methods=["GET"])
@roles_required("admin")
def users_page():
    conn = get_db()
    users = [
        dict(r)
        for r in conn.execute(
            "SELECT id, username, full_name, email, role, is_active, created_at, last_login FROM users ORDER BY id"
        ).fetchall()
    ]
    return render_template("users.html", users=users, active_page="users")


@auth_bp.route("/api/users", methods=["GET", "POST"])
@roles_required("admin")
def api_users():
    conn = get_db()
    if request.method == "GET":
        rows = conn.execute(
            "SELECT id, username, full_name, email, role, is_active, created_at, last_login FROM users ORDER BY id"
        ).fetchall()
        return jsonify({"users": [dict(r) for r in rows]})

    data = request.get_json(silent=True) or request.form
    username = str(data.get("username", "")).strip()
    full_name = str(data.get("full_name", "")).strip()
    email = str(data.get("email", "")).strip()
    role = str(data.get("role", "manager")).strip().lower()
    password = str(data.get("password", ""))

    if len(username) < 3 or not full_name or len(password) < 8 or role not in ("admin", "manager"):
        return jsonify({"error": "Valid username (>=3), full_name, role (admin/manager), and password (>=8) required."}), 400

    existing = UserModel.get_by_username(conn, username)
    if existing:
        return jsonify({"error": f"Username '{username}' already exists."}), 409

    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
        VALUES (?, ?, ?, ?, ?, 1, ?)
        """,
        (username, full_name, email, generate_password_hash(password), role, now),
    )
    log_audit(conn, "create_user", "users", str(cur.lastrowid), f"Created {role} '{username}'", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "User created.", "id": cur.lastrowid}), 201


@auth_bp.route("/api/users/<int:user_id>/toggle", methods=["POST"])
@roles_required("admin")
def api_toggle_user(user_id: int):
    conn = get_db()
    if user_id == g.user["id"]:
        return jsonify({"error": "You cannot deactivate your own active admin account."}), 400
    row = UserModel.get_by_id(conn, user_id)
    if not row:
        return jsonify({"error": "User not found."}), 404
    new_status = 0 if int(row["is_active"]) == 1 else 1
    conn.execute("UPDATE users SET is_active = ? WHERE id = ?", (new_status, user_id))
    log_audit(conn, "toggle_user", "users", str(user_id), f"is_active={new_status}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "User status updated.", "is_active": new_status})
