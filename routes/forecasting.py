import io
import json
from datetime import date, timedelta
import pandas as pd
from flask import Blueprint, current_app, g, jsonify, render_template, request

from database import get_db, log_audit, utc_now_iso
from models.database_models import (
    DailySalesModel,
    fetch_effective_cost_assumption,
    fetch_menu_items,
    log_data_cleaning,
    upsert_inventory_from_sale,
)
from routes.auth import login_required
from services.data_preprocessing import validate_and_clean_dataframe
from services.forecast import generate_forecasts_for_date
from services.sample_loader import seed_sample_menu_and_data
from services.train_model import train_and_evaluate_models

forecasting_bp = Blueprint("forecasting", __name__)


@forecasting_bp.route("/forecasting")
@login_required
def forecasting_page():
    conn = get_db()
    menu_items = fetch_menu_items(conn)
    default_date = (date.today() + timedelta(days=1)).isoformat()
    return render_template(
        "forecasting.html",
        menu_items=menu_items,
        default_date=default_date,
        active_page="forecasting",
    )


@forecasting_bp.route("/api/forecasting/generate", methods=["POST"])
@login_required
def api_generate_forecast():
    conn = get_db()
    data = request.get_json(silent=True) or {}
    forecast_date = str(data.get("forecast_date") or (date.today() + timedelta(days=1)).isoformat()).strip()
    weather = str(data.get("weather_condition", "sunny")).strip().lower()
    model_choice = data.get("model_name") or None
    meal_slot = data.get("meal_slot")
    slots = [meal_slot] if meal_slot and meal_slot != "all" else ["breakfast", "lunch", "snacks"]

    result = generate_forecasts_for_date(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        forecast_date=forecast_date,
        meal_slots=slots,
        weather_condition=weather,
        model_choice=model_choice,
        persist=True,
    )
    log_audit(conn, "generate_forecast", "forecasts", forecast_date, f"Model={result.get('model_name')}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify(result)


@forecasting_bp.route("/api/forecasting/latest", methods=["GET"])
@login_required
def api_latest_forecasts():
    conn = get_db()
    forecast_date = request.args.get("forecast_date", "").strip()
    if forecast_date:
        rows = conn.execute(
            """
            SELECT f.*, mi.item_name, mi.category, mi.selling_price, mi.unit_prep_cost,
                   mi.shelf_life_hours, mi.perishability_level, mi.min_prep_qty, mi.max_safe_prep_qty
            FROM forecasts f
            JOIN menu_items mi ON f.item_id = mi.item_id
            WHERE f.forecast_date = ?
            ORDER BY f.meal_slot, mi.item_name
            """,
            (forecast_date,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT f.*, mi.item_name, mi.category, mi.selling_price, mi.unit_prep_cost,
                   mi.shelf_life_hours, mi.perishability_level, mi.min_prep_qty, mi.max_safe_prep_qty
            FROM forecasts f
            JOIN menu_items mi ON f.item_id = mi.item_id
            ORDER BY f.forecast_date DESC, f.meal_slot, mi.item_name
            LIMIT 100
            """
        ).fetchall()

    out = []
    for r in rows:
        d = dict(r)
        try:
            d["explanation"] = json.loads(d.get("explanation_json") or "{}")
        except json.JSONDecodeError:
            d["explanation"] = {}
        out.append(d)
    return jsonify({"forecasts": out})


@forecasting_bp.route("/recommendations")
@login_required
def recommendations_page():
    conn = get_db()
    cost_row = fetch_effective_cost_assumption(conn, None)
    default_date = (date.today() + timedelta(days=1)).isoformat()
    return render_template(
        "recommendations.html",
        default_date=default_date,
        default_shortage_penalty=cost_row["shortage_penalty_per_unit"],
        active_page="recommendations",
    )


@forecasting_bp.route("/api/recommendations", methods=["GET", "POST"])
@login_required
def api_recommendations():
    conn = get_db()
    data = request.get_json(silent=True) or request.args
    forecast_date = str(data.get("forecast_date") or (date.today() + timedelta(days=1)).isoformat()).strip()
    weather = str(data.get("weather_condition", "sunny")).strip().lower()
    sp_raw = data.get("shortage_penalty")
    shortage_override = float(sp_raw) if sp_raw not in (None, "", "null") else None

    result = generate_forecasts_for_date(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        forecast_date=forecast_date,
        weather_condition=weather,
        shortage_penalty_override=shortage_override,
        persist=True,
    )
    return jsonify(result)


@forecasting_bp.route("/overrides")
@login_required
def overrides_page():
    conn = get_db()
    menu_items = fetch_menu_items(conn)
    default_date = (date.today() + timedelta(days=1)).isoformat()
    return render_template(
        "overrides.html",
        menu_items=menu_items,
        default_date=default_date,
        active_page="overrides",
    )


@forecasting_bp.route("/api/overrides", methods=["GET", "POST"])
@login_required
def api_overrides():
    conn = get_db()
    if request.method == "GET":
        rows = conn.execute(
            """
            SELECT mo.*, mi.item_name
            FROM manager_overrides mo
            JOIN menu_items mi ON mo.item_id = mi.item_id
            ORDER BY mo.created_at DESC
            LIMIT 200
            """
        ).fetchall()
        return jsonify({"overrides": [dict(r) for r in rows]})

    data = request.get_json(silent=True) or {}
    try:
        override_date = str(data["override_date"]).strip()
        meal_slot = str(data["meal_slot"]).strip().lower()
        item_id = str(data["item_id"]).strip()
        selected_policy = str(data.get("selected_policy", "balanced")).strip().lower()
        approved_qty = int(data["manager_approved_qty"])
        reason = str(data["override_reason"]).strip()
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "Missing or invalid override fields."}), 400

    if not reason or approved_qty < 0 or selected_policy not in ("conservative", "balanced", "availability"):
        return jsonify({"error": "Valid policy, non-negative quantity, and override reason are required."}), 400

    menu_item = conn.execute("SELECT * FROM menu_items WHERE item_id = ?", (item_id,)).fetchone()
    if not menu_item:
        return jsonify({"error": "Unknown menu item."}), 404
    if approved_qty > int(menu_item["max_safe_prep_qty"]):
        return jsonify(
            {
                "error": f"Approved quantity ({approved_qty}) exceeds food-safety max_safe_prep_qty ({menu_item['max_safe_prep_qty']})."
            }
        ), 400

    f_row = conn.execute(
        """
        SELECT * FROM forecasts
        WHERE forecast_date = ? AND meal_slot = ? AND item_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (override_date, meal_slot, item_id),
    ).fetchone()

    if f_row:
        forecast_id = f_row["id"]
        orig_pred = float(f_row["predicted_demand"])
        sys_rec = int(f_row[f"recommended_{selected_policy}"])
    else:
        forecast_id = None
        orig_pred = float(data.get("original_predicted_qty") or approved_qty)
        sys_rec = int(data.get("system_recommended_qty") or approved_qty)

    delta = approved_qty - sys_rec
    now = utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO manager_overrides
            (forecast_id, override_date, meal_slot, item_id, original_predicted_qty,
             system_recommended_qty, selected_policy, manager_approved_qty,
             delta_from_recommendation, override_reason, manager_id, manager_name, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            forecast_id, override_date, meal_slot, item_id, orig_pred,
            sys_rec, selected_policy, approved_qty, delta, reason,
            g.user["id"], g.user["full_name"] or g.user["username"], now,
        ),
    )
    log_audit(
        conn,
        "manager_override",
        "manager_overrides",
        str(cur.lastrowid),
        f"{override_date} {item_id} rec={sys_rec} -> approved={approved_qty} ({reason})",
        g.user["id"],
        g.user["username"],
    )
    conn.commit()
    return jsonify(
        {
            "message": "Manager override recorded in audit log.",
            "id": cur.lastrowid,
            "delta_from_recommendation": delta,
        }
    ), 201


@forecasting_bp.route("/model-performance")
@login_required
def model_performance_page():
    return render_template("model_performance.html", active_page="model_performance")


@forecasting_bp.route("/api/models/train", methods=["POST"])
@login_required
def api_train_models():
    conn = get_db()
    data = request.get_json(silent=True) or {}
    preferred = data.get("preferred_model") or None
    summary = train_and_evaluate_models(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        run_by=g.user["id"],
        preferred_model=preferred,
    )
    log_audit(
        conn,
        "train_models",
        "model_metrics",
        summary["model_version"],
        f"status={summary['status']}, best={summary['best_model_name']}",
        g.user["id"],
        g.user["username"],
    )
    conn.commit()
    return jsonify(summary)


@forecasting_bp.route("/api/models/metrics", methods=["GET"])
@login_required
def api_model_metrics():
    conn = get_db()
    latest_ver_row = conn.execute(
        "SELECT model_version FROM model_metrics ORDER BY id DESC LIMIT 1"
    ).fetchone()
    latest_version = latest_ver_row["model_version"] if latest_ver_row else None

    overall = []
    per_item = []
    if latest_version:
        overall = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM model_metrics WHERE model_version = ? AND eval_scope = 'overall' ORDER BY rmse ASC",
                (latest_version,),
            ).fetchall()
        ]
        per_item = [
            dict(r)
            for r in conn.execute(
                """
                SELECT mm.*, mi.item_name
                FROM model_metrics mm
                LEFT JOIN menu_items mi ON mm.item_id = mi.item_id
                WHERE mm.model_version = ? AND mm.eval_scope = 'per_item' AND mm.is_active = 1
                ORDER BY mm.rmse DESC
                """,
                (latest_version,),
            ).fetchall()
        ]

    experiments = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM experiment_logs ORDER BY id DESC LIMIT 25"
        ).fetchall()
    ]
    return jsonify(
        {
            "latest_version": latest_version,
            "overall_metrics": overall,
            "per_item_metrics": per_item,
            "experiment_logs": experiments,
        }
    )


@forecasting_bp.route("/dataset")
@login_required
def dataset_page():
    return render_template("dataset.html", active_page="dataset")


@forecasting_bp.route("/api/dataset/load-sample", methods=["POST"])
@login_required
def api_load_sample_dataset():
    conn = get_db()
    counts = seed_sample_menu_and_data(conn, current_app.config["DATA_DIR"], user_id=g.user["id"])
    now = utc_now_iso()
    conn.execute(
        """
        INSERT INTO experiment_logs
            (experiment_type, model_version, dataset_source, parameters_json,
             metrics_summary_json, status, notes, run_by, created_at)
        VALUES ('data_upload', NULL, 'synthetic_labelled + spot_count_observed', ?, '{}', 'completed',
                'Loaded 5-week labelled synthetic sample dataset and 2-day validation spot counts.', ?, ?)
        """,
        (json.dumps(counts), g.user["id"], now),
    )
    log_audit(conn, "load_sample_dataset", "daily_sales", "sample_data.csv", json.dumps(counts), g.user["id"], g.user["username"])
    conn.commit()
    # Train initial models immediately on sample load
    train_summary = train_and_evaluate_models(conn, current_app.config["SAVED_MODELS_DIR"], run_by=g.user["id"])
    return jsonify({"message": "Sample dataset loaded and initial models trained.", "counts": counts, "training": train_summary})


@forecasting_bp.route("/api/dataset/upload", methods=["POST"])
@login_required
def api_upload_dataset():
    conn = get_db()
    if "file" not in request.files:
        return jsonify({"error": "No CSV file uploaded."}), 400
    f = request.files["file"]
    if not f.filename or not f.filename.lower().endswith(".csv"):
        return jsonify({"error": "Please upload a valid .csv file."}), 400

    try:
        df = pd.read_csv(io.BytesIO(f.read()))
    except Exception as exc:
        return jsonify({"error": f"Failed to parse CSV: {exc}"}), 400

    valid_ids = {r["item_id"] for r in conn.execute("SELECT item_id FROM menu_items").fetchall()}
    z_row = conn.execute("SELECT value FROM app_settings WHERE key = 'outlier_z_threshold'").fetchone()
    z_thresh = float(z_row["value"]) if z_row else 3.0

    report = validate_and_clean_dataframe(df, valid_ids, z_threshold=z_thresh)
    if report["fatal_error"]:
        return jsonify({"error": report["fatal_error"], "report": report}), 400

    now = utc_now_iso()
    inserted = 0
    skipped_db_dup = 0
    menu_shelf = {r["item_id"]: float(r["shelf_life_hours"]) for r in conn.execute("SELECT item_id, shelf_life_hours FROM menu_items").fetchall()}

    for row in report["accepted_rows"]:
        exists = conn.execute(
            "SELECT id FROM daily_sales WHERE service_date = ? AND meal_slot = ? AND item_id = ?",
            (row["service_date"], row["meal_slot"], row["item_id"]),
        ).fetchone()
        if exists:
            skipped_db_dup += 1
            continue

        conn.execute(
            """
            INSERT INTO daily_sales
                (service_date, meal_slot, item_id, units_prepared, units_sold,
                 leftover_units, other_disposal_units, price_band, event_flag,
                 day_type, weather_condition, exam_schedule, special_event_name,
                 stock_out_indicator, data_source, validation_status, raw_payload_json,
                 created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row["service_date"], row["meal_slot"], row["item_id"],
                row["units_prepared"], row["units_sold"], row["leftover_units"],
                row["other_disposal_units"], row["price_band"], row["event_flag"],
                row["day_type"], row["weather_condition"], row["exam_schedule"],
                row["special_event_name"], row["stock_out_indicator"],
                row["data_source"], row["validation_status"],
                json.dumps(row["raw_payload"]), g.user["id"], now, now,
            ),
        )
        sale_obj = DailySalesModel(
            service_date=row["service_date"],
            meal_slot=row["meal_slot"],
            item_id=row["item_id"],
            units_prepared=row["units_prepared"],
            units_sold=row["units_sold"],
            leftover_units=row["leftover_units"],
            other_disposal_units=row["other_disposal_units"],
            data_source=row["data_source"],
        )
        upsert_inventory_from_sale(conn, sale_obj, menu_shelf.get(row["item_id"], 6.0), notes=f"CSV batch {report['batch_id']}")
        inserted += 1

    for cl in report["cleaning_logs"]:
        log_data_cleaning(
            conn=conn,
            batch_id=cl["batch_id"],
            source_table="daily_sales",
            record_ref=cl["record_ref"],
            issue_type=cl["issue_type"],
            original_data=cl["original_data"],
            corrected_data=cl["corrected_data"],
            action_taken=cl["action_taken"],
            performed_by=g.user["id"],
        )

    conn.execute(
        """
        INSERT INTO experiment_logs
            (experiment_type, model_version, dataset_source, parameters_json,
             metrics_summary_json, status, notes, run_by, created_at)
        VALUES ('data_upload', NULL, ?, ?, ?, 'completed', ?, ?, ?)
        """,
        (
            f.filename,
            json.dumps({"total_rows": report["total_rows"], "inserted": inserted, "skipped_existing": skipped_db_dup}),
            json.dumps(report["summary"]),
            f"Batch {report['batch_id']} uploaded.",
            g.user["id"],
            now,
        ),
    )
    log_audit(conn, "upload_dataset", "daily_sales", report["batch_id"], f"Inserted {inserted}/{report['total_rows']} rows", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify(
        {
            "message": f"Uploaded {inserted} new rows ({skipped_db_dup} already in DB).",
            "batch_id": report["batch_id"],
            "inserted": inserted,
            "skipped_existing": skipped_db_dup,
            "summary": report["summary"],
            "rejected_rows": report["rejected_rows"][:25],
        }
    )


@forecasting_bp.route("/api/dataset/cleaning-logs", methods=["GET"])
@login_required
def api_cleaning_logs():
    conn = get_db()
    logs = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM data_cleaning_logs ORDER BY id DESC LIMIT 100"
        ).fetchall()
    ]
    source_summary = [
        dict(r)
        for r in conn.execute(
            "SELECT data_source, COUNT(*) AS row_count, MIN(service_date) AS min_date, MAX(service_date) AS max_date FROM daily_sales GROUP BY data_source"
        ).fetchall()
    ]
    return jsonify({"cleaning_logs": logs, "source_summary": source_summary})
