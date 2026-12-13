import json
from flask import Blueprint, current_app, g, jsonify, render_template, request
from database import get_db, log_audit, utc_now_iso
from routes.auth import login_required
from services.forecast import generate_forecasts_for_date

events_bp = Blueprint("events", __name__)

VALID_EVENT_TYPES = {"exam", "festival", "sports", "holiday", "special_program", "canteen_closure"}
VALID_SLOTS = {"all", "breakfast", "lunch", "snacks", "dinner"}

DEFAULT_EVENT_MULTIPLIERS = {
    "exam": 0.90,
    "festival": 1.30,
    "sports": 1.25,
    "holiday": 0.35,
    "special_program": 1.20,
    "canteen_closure": 0.0,
}


@events_bp.route("/events")
@login_required
def events_page():
    return render_template("events.html", active_page="events")


@events_bp.route("/api/events", methods=["GET", "POST"])
@login_required
def api_events():
    conn = get_db()
    if request.method == "GET":
        rows = [
            dict(r)
            for r in conn.execute("SELECT * FROM events ORDER BY event_date DESC, id DESC").fetchall()
        ]
        return jsonify({"events": rows})

    data = request.get_json(silent=True) or {}
    event_date = str(data.get("event_date", "")).strip()
    event_name = str(data.get("event_name", "")).strip()
    event_type = str(data.get("event_type", "special_program")).strip().lower()
    meal_slot = str(data.get("meal_slot", "all")).strip().lower()
    notes = str(data.get("notes", "")).strip()

    if not event_date or not event_name:
        return jsonify({"error": "event_date and event_name are required."}), 400
    if event_type not in VALID_EVENT_TYPES or meal_slot not in VALID_SLOTS:
        return jsonify({"error": "Invalid event_type or meal_slot."}), 400

    mult_raw = data.get("expected_attendance_multiplier")
    multiplier = (
        float(mult_raw)
        if mult_raw not in (None, "", "null")
        else DEFAULT_EVENT_MULTIPLIERS[event_type]
    )
    if event_type == "canteen_closure":
        multiplier = 0.0

    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO events
            (event_date, event_name, event_type, meal_slot, expected_attendance_multiplier,
             status, notes, created_by, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, 'active', ?, ?, ?, ?)
        """,
        (event_date, event_name, event_type, meal_slot, multiplier, notes, g.user["id"], now, now),
    )
    event_id = cur.lastrowid

    # Automatically regenerate demand forecasts and preparation recommendations for event_date
    regen = generate_forecasts_for_date(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        forecast_date=event_date,
        persist=True,
    )
    conn.execute(
        """
        INSERT INTO experiment_logs
            (experiment_type, model_version, dataset_source, parameters_json,
             metrics_summary_json, status, notes, run_by, created_at)
        VALUES ('event_recalc', ?, 'events_calendar', ?, '{}', 'completed', ?, ?, ?)
        """,
        (
            regen.get("model_version"),
            json.dumps({"event_id": event_id, "action": "added", "event_date": event_date, "event_type": event_type}),
            f"Regenerated forecasts after adding event '{event_name}'.",
            g.user["id"],
            now,
        ),
    )
    log_audit(conn, "create_event", "events", str(event_id), f"{event_date} {event_name} ({event_type})", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Event added and preparation recommendations regenerated.", "id": event_id, "regenerated_forecasts": regen}), 201


@events_bp.route("/api/events/<int:event_id>/cancel", methods=["POST"])
@login_required
def api_cancel_event(event_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not row:
        return jsonify({"error": "Event not found."}), 404

    now = utc_now_iso()
    conn.execute(
        "UPDATE events SET status = 'cancelled', updated_at = ? WHERE id = ?",
        (now, event_id),
    )
    regen = generate_forecasts_for_date(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        forecast_date=row["event_date"],
        persist=True,
    )
    conn.execute(
        """
        INSERT INTO experiment_logs
            (experiment_type, model_version, dataset_source, parameters_json,
             metrics_summary_json, status, notes, run_by, created_at)
        VALUES ('event_recalc', ?, 'events_calendar', ?, '{}', 'completed', ?, ?, ?)
        """,
        (
            regen.get("model_version"),
            json.dumps({"event_id": event_id, "action": "cancelled", "event_date": row["event_date"]}),
            f"Regenerated forecasts after cancelling event '{row['event_name']}'.",
            g.user["id"],
            now,
        ),
    )
    log_audit(conn, "cancel_event", "events", str(event_id), f"Cancelled {row['event_name']} on {row['event_date']}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Event cancelled and recommendations updated.", "regenerated_forecasts": regen})


@events_bp.route("/api/events/<int:event_id>/activate", methods=["POST"])
@login_required
def api_activate_event(event_id: int):
    conn = get_db()
    row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
    if not row:
        return jsonify({"error": "Event not found."}), 404

    now = utc_now_iso()
    conn.execute("UPDATE events SET status = 'active', updated_at = ? WHERE id = ?", (now, event_id))
    regen = generate_forecasts_for_date(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        forecast_date=row["event_date"],
        persist=True,
    )
    log_audit(conn, "activate_event", "events", str(event_id), f"Reactivated {row['event_name']}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Event reactivated and forecasts regenerated.", "regenerated_forecasts": regen})
