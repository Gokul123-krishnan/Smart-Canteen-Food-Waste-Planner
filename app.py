import os
import logging
import threading
import webbrowser
from flask import Flask, g, jsonify, render_template, request

from config import Config
from database import close_db, get_db, init_db
from routes import ALL_BLUEPRINTS
from routes.auth import generate_csrf_token, load_logged_in_user, verify_csrf_token


def create_app(config_class=Config) -> Flask:
    """Create and configure the Smart Canteen Food Waste Planner Flask app."""
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config.from_object(config_class)

    for folder in (
        app.config["DATA_DIR"],
        app.config["SAVED_MODELS_DIR"],
        app.config["REPORTS_DIR"],
        app.config["LOGS_DIR"],
    ):
        os.makedirs(folder, exist_ok=True)

    # Configure file logging
    log_path = os.path.join(app.config["LOGS_DIR"], "app.log")
    if not app.logger.handlers:
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        app.logger.addHandler(handler)
        app.logger.setLevel(logging.INFO)

    init_db(app.config["DATABASE_PATH"])
    app.teardown_appcontext(close_db)

    @app.before_request
    def before_request_security():
        load_logged_in_user()
        if not verify_csrf_token():
            if request.path.startswith("/api/"):
                return jsonify({"error": "Invalid or missing CSRF token."}), 403
            return render_template("login.html", needs_setup=False), 403

    @app.context_processor
    def inject_globals():
        canteen_name = "College Central Canteen"
        try:
            conn = get_db()
            row = conn.execute(
                "SELECT value FROM app_settings WHERE key = 'canteen_name'"
            ).fetchone()
            if row:
                canteen_name = row["value"]
        except Exception:
            pass
        return {
            "csrf_token": generate_csrf_token,
            "current_user": g.get("user"),
            "canteen_name": canteen_name,
        }

    for bp in ALL_BLUEPRINTS:
        app.register_blueprint(bp)

    @app.errorhandler(403)
    def forbidden(_e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Forbidden: insufficient role permissions."}), 403
        return "<h3>403 Forbidden</h3><p>You do not have permission to access this resource.</p>", 403

    @app.errorhandler(404)
    def not_found(_e):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Endpoint not found."}), 404
        return "<h3>404 Not Found</h3><p>The requested page was not found.</p>", 404

    return app


app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    url = f"http://127.0.0.1:{port}"
    if os.environ.get("NO_BROWSER", "").lower() != "true":
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False)
