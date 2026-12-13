import json
import uuid
from flask import Blueprint, g, jsonify, render_template, request
from database import get_db, log_audit, utc_now_iso
from models.database_models import (
    DailySalesModel,
    fetch_menu_items,
    log_data_cleaning,
    upsert_inventory_from_sale,
)
from routes.auth import login_required
from services.data_preprocessing import validate_sales_record

sales_bp = Blueprint("sales", __name__)


@sales_bp.route("/sales")
@login_required
def sales_page():
    conn = get_db()
    menu_items = fetch_menu_items(conn)
    return render_template("sales.html", menu_items=menu_items, active_page="sales")


@sales_bp.route("/api/sales", methods=["GET", "POST"])
@login_required
def api_sales():
    conn = get_db()
    if request.method == "GET":
        start_date = request.args.get("start_date", "").strip()
        end_date = request.args.get("end_date", "").strip()
        item_id = request.args.get("item_id", "").strip()
        meal_slot = request.args.get("meal_slot", "").strip()

        where = []
        params = []
        if start_date:
            where.append("ds.service_date >= ?")
            params.append(start_date)
        if end_date:
            where.append("ds.service_date <= ?")
            params.append(end_date)
        if item_id:
            where.append("ds.item_id = ?")
            params.append(item_id)
        if meal_slot:
            where.append("ds.meal_slot = ?")
            params.append(meal_slot)
        where_sql = ("WHERE " + " AND ".join(where)) if where else ""

        rows = conn.execute(
            f"""
            SELECT ds.*, mi.item_name
            FROM daily_sales ds
            JOIN menu_items mi ON ds.item_id = mi.item_id
            {where_sql}
            ORDER BY ds.service_date DESC, ds.id DESC
            LIMIT 250
            """,
            params,
        ).fetchall()
        return jsonify({"sales": [dict(r) for r in rows]})

    data = request.get_json(silent=True) or request.form.to_dict()
    allow_warning = str(data.get("allow_warning", "false")).lower() in ("true", "1", "yes")

    item_id = str(data.get("item_id", "")).strip()
    menu_row = conn.execute("SELECT * FROM menu_items WHERE item_id = ?", (item_id,)).fetchone()
    if not menu_row:
        return jsonify({"error": f"Menu item '{item_id}' does not exist."}), 400

    validation = validate_sales_record(data)
    if not validation["is_valid"]:
        return jsonify({"error": "; ".join(validation["errors"]), "validation": validation}), 400

    if validation["validation_status"] == "mismatch_warning" and not allow_warning:
        return jsonify(
            {
                "requires_confirmation": True,
                "validation": validation,
                "message": "Quantity mismatch detected. Please correct the values or confirm saving raw entry with warning flag.",
            }
        ), 422

    # Check duplicate (service_date, meal_slot, item_id)
    dup = conn.execute(
        "SELECT id FROM daily_sales WHERE service_date = ? AND meal_slot = ? AND item_id = ?",
        (data["service_date"], str(data["meal_slot"]).lower(), item_id),
    ).fetchone()
    if dup:
        return jsonify(
            {"error": f"Duplicate record already exists for {data['service_date']} / {data['meal_slot']} / {item_id}."}
        ), 409

    prepared = int(data["units_prepared"])
    sold = int(data["units_sold"])
    leftover = int(data["leftover_units"])
    other_disp = int(data.get("other_disposal_units") or 0)
    stock_out = int(data.get("stock_out_indicator") or 0)
    if stock_out == 0 and prepared > 0 and sold >= prepared and leftover == 0:
        stock_out = 1

    sale = DailySalesModel(
        service_date=str(data["service_date"]).strip(),
        meal_slot=str(data["meal_slot"]).strip().lower(),
        item_id=item_id,
        units_prepared=prepared,
        units_sold=sold,
        leftover_units=leftover,
        other_disposal_units=other_disp,
        price_band=str(data.get("price_band") or "standard").strip().lower(),
        event_flag=1 if str(data.get("event_flag", "0")) in ("1", "true", "True") else 0,
        day_type=str(data.get("day_type") or "weekday").strip().lower(),
        weather_condition=str(data.get("weather_condition") or "sunny").strip().lower(),
        exam_schedule=1 if str(data.get("exam_schedule", "0")) in ("1", "true", "True") else 0,
        special_event_name=str(data.get("special_event_name") or "").strip(),
        stock_out_indicator=stock_out,
        data_source=str(data.get("data_source") or "manual_approved").strip().lower(),
    )

    now = utc_now_iso()
    raw_json = json.dumps(data)
    cur = conn.execute(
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
            sale.service_date, sale.meal_slot, sale.item_id, sale.units_prepared,
            sale.units_sold, sale.leftover_units, sale.other_disposal_units,
            sale.price_band, sale.event_flag, sale.day_type, sale.weather_condition,
            sale.exam_schedule, sale.special_event_name, sale.stock_out_indicator,
            sale.data_source, validation["validation_status"], raw_json,
            g.user["id"], now, now,
        ),
    )

    if validation["validation_status"] == "mismatch_warning":
        log_data_cleaning(
            conn=conn,
            batch_id=f"manual_{uuid.uuid4().hex[:8]}",
            source_table="daily_sales",
            record_ref=f"sale_{cur.lastrowid}",
            issue_type="quantity_mismatch",
            original_data=data,
            corrected_data=None,
            action_taken="; ".join(validation["warnings"]) + " Saved with mismatch_warning (raw preserved).",
            performed_by=g.user["id"],
        )

    upsert_inventory_from_sale(
        conn, sale, float(menu_row["shelf_life_hours"]), notes=f"From daily sale #{cur.lastrowid}"
    )
    log_audit(conn, "create_daily_sale", "daily_sales", str(cur.lastrowid), f"{sale.service_date} {sale.item_id}", g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Daily sales record saved.", "id": cur.lastrowid, "validation": validation}), 201


@sales_bp.route("/api/sales/<int:sale_id>/correct", methods=["POST"])
@login_required
def api_correct_sale(sale_id: int):
    """Correct a flagged sales record while preserving original raw payload and cleaning audit trail."""
    conn = get_db()
    existing = conn.execute("SELECT * FROM daily_sales WHERE id = ?", (sale_id,)).fetchone()
    if not existing:
        return jsonify({"error": "Sales record not found."}), 404

    data = request.get_json(silent=True) or {}
    merged = dict(existing)
    for field in ("units_prepared", "units_sold", "leftover_units", "other_disposal_units", "stock_out_indicator"):
        if field in data:
            merged[field] = int(data[field])

    validation = validate_sales_record(merged)
    if not validation["is_valid"]:
        return jsonify({"error": "; ".join(validation["errors"])}), 400
    if validation["validation_status"] == "mismatch_warning":
        return jsonify({"error": "; ".join(validation["warnings"])}), 422

    # Never erase raw_payload_json! Keep original raw payload intact and log correction
    original_snapshot = {
        "units_prepared": existing["units_prepared"],
        "units_sold": existing["units_sold"],
        "leftover_units": existing["leftover_units"],
        "other_disposal_units": existing["other_disposal_units"],
        "validation_status": existing["validation_status"],
    }
    corrected_snapshot = {
        "units_prepared": merged["units_prepared"],
        "units_sold": merged["units_sold"],
        "leftover_units": merged["leftover_units"],
        "other_disposal_units": merged["other_disposal_units"],
        "reason": str(data.get("correction_reason", "Manager correction")),
    }

    conn.execute(
        """
        UPDATE daily_sales
        SET units_prepared = ?, units_sold = ?, leftover_units = ?,
            other_disposal_units = ?, stock_out_indicator = ?,
            validation_status = 'corrected', updated_at = ?
        WHERE id = ?
        """,
        (
            merged["units_prepared"],
            merged["units_sold"],
            merged["leftover_units"],
            merged["other_disposal_units"],
            merged["stock_out_indicator"],
            utc_now_iso(),
            sale_id,
        ),
    )

    log_data_cleaning(
        conn=conn,
        batch_id=f"corr_{uuid.uuid4().hex[:8]}",
        source_table="daily_sales",
        record_ref=f"sale_{sale_id}",
        issue_type="manual_correction",
        original_data=original_snapshot,
        corrected_data=corrected_snapshot,
        action_taken=f"Corrected by {g.user['username']}: {corrected_snapshot['reason']}",
        performed_by=g.user["id"],
    )

    menu_row = conn.execute("SELECT shelf_life_hours FROM menu_items WHERE item_id = ?", (existing["item_id"],)).fetchone()
    sale_obj = DailySalesModel(
        service_date=existing["service_date"],
        meal_slot=existing["meal_slot"],
        item_id=existing["item_id"],
        units_prepared=merged["units_prepared"],
        units_sold=merged["units_sold"],
        leftover_units=merged["leftover_units"],
        other_disposal_units=merged["other_disposal_units"],
    )
    upsert_inventory_from_sale(conn, sale_obj, float(menu_row["shelf_life_hours"] if menu_row else 6.0), notes=f"Corrected sale #{sale_id}")
    log_audit(conn, "correct_daily_sale", "daily_sales", str(sale_id), corrected_snapshot["reason"], g.user["id"], g.user["username"])
    conn.commit()
    return jsonify({"message": "Record corrected and cleaning history logged."})
