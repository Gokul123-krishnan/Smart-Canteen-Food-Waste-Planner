from flask import Blueprint, current_app, g, jsonify, render_template, request, send_file
from database import backup_database, get_db, log_audit, utc_now_iso
from models.database_models import fetch_effective_cost_assumption
from routes.auth import login_required, roles_required

settings_bp = Blueprint("settings", __name__)


@settings_bp.route("/settings")
@login_required
def settings_page():
    conn = get_db()
    settings_rows = {
        r["key"]: r["value"]
        for r in conn.execute("SELECT key, value FROM app_settings").fetchall()
    }
    cost_row = fetch_effective_cost_assumption(conn, None)
    audit_rows = [
        dict(r)
        for r in conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT 40").fetchall()
    ]
    return render_template(
        "settings.html",
        settings=settings_rows,
        cost_assumptions=cost_row,
        audit_logs=audit_rows,
        active_page="settings",
    )


@settings_bp.route("/api/settings", methods=["POST"])
@roles_required("admin", "manager")
def api_update_settings():
    conn = get_db()
    data = request.get_json(silent=True) or {}
    now = utc_now_iso()

    for key in ("canteen_name", "default_policy", "confidence_level", "outlier_z_threshold"):
        if key in data:
            conn.execute(
                """
                INSERT INTO app_settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, str(data[key]).strip(), now),
            )

    if "shortage_penalty_per_unit" in data or "horizon_days" in data:
        curr = fetch_effective_cost_assumption(conn, None)
        sp = float(data.get("shortage_penalty_per_unit", curr["shortage_penalty_per_unit"]))
        hd = int(data.get("horizon_days", curr["horizon_days"]))
        pf = float(data.get("perishability_holding_factor", curr["perishability_holding_factor"]))
        conn.execute(
            """
            INSERT INTO cost_assumptions
                (item_id, shortage_penalty_per_unit, waste_cost_multiplier,
                 perishability_holding_factor, horizon_days, updated_by, updated_at)
            VALUES (NULL, ?, 1.0, ?, ?, ?, ?)
            """,
            (sp, pf, hd, g.user["id"], now),
        )

    log_audit(conn, "update_settings", "app_settings", "global", "Updated application settings", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Settings updated successfully."})


@settings_bp.route("/api/settings/backup", methods=["GET", "POST"])
@roles_required("admin")
def api_backup_db():
    conn = get_db()
    backup_path = backup_database(
        current_app.config["DATABASE_PATH"],
        current_app.config["LOGS_DIR"],
    )
    log_audit(conn, "database_backup", "database", backup_path, "SQLite atomic backup created", g.user["id"], g.user["username"])
    conn.commit()
    return send_file(backup_path, as_attachment=True)
