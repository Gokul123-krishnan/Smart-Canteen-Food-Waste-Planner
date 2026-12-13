from datetime import date, timedelta
from flask import Blueprint, current_app, g, jsonify, render_template, request
from database import get_db, log_audit, utc_now_iso
from models.database_models import fetch_effective_cost_assumption, fetch_menu_items
from routes.auth import login_required
from services.cost_simulator import simulate_policies
from services.forecast import generate_forecasts_for_date

analytics_bp = Blueprint("analytics", __name__)


@analytics_bp.route("/analytics")
@login_required
def analytics_page():
    conn = get_db()
    menu_items = fetch_menu_items(conn)
    return render_template("analytics.html", menu_items=menu_items, active_page="analytics")


@analytics_bp.route("/api/analytics/waste")
@login_required
def api_waste_analytics():
    conn = get_db()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    meal_slot = request.args.get("meal_slot", "").strip()
    item_id = request.args.get("item_id", "").strip()

    where = []
    params = []
    if start_date:
        where.append("ds.service_date >= ?")
        params.append(start_date)
    if end_date:
        where.append("ds.service_date <= ?")
        params.append(end_date)
    if meal_slot:
        where.append("ds.meal_slot = ?")
        params.append(meal_slot)
    if item_id:
        where.append("ds.item_id = ?")
        params.append(item_id)
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT ds.*, mi.item_name, mi.category, mi.unit_prep_cost, mi.selling_price
            FROM daily_sales ds
            JOIN menu_items mi ON ds.item_id = mi.item_id
            {where_sql}
            ORDER BY ds.service_date ASC
            """,
            params,
        ).fetchall()
    ]

    total_prepared = sum(int(r["units_prepared"]) for r in rows)
    total_sold = sum(int(r["units_sold"]) for r in rows)
    total_leftover = sum(int(r["leftover_units"]) for r in rows)
    waste_pct = round((total_leftover / total_prepared) * 100.0, 2) if total_prepared > 0 else 0.0
    waste_cost = round(sum(int(r["leftover_units"]) * float(r["unit_prep_cost"]) for r in rows), 2)

    by_item = {}
    by_day = {}
    by_week = {}
    by_month = {}

    for r in rows:
        iid = r["item_id"]
        it = by_item.setdefault(
            iid,
            {
                "item_id": iid,
                "item_name": r["item_name"],
                "prepared": 0,
                "sold": 0,
                "leftover": 0,
                "waste_cost": 0.0,
            },
        )
        it["prepared"] += int(r["units_prepared"])
        it["sold"] += int(r["units_sold"])
        it["leftover"] += int(r["leftover_units"])
        it["waste_cost"] += int(r["leftover_units"]) * float(r["unit_prep_cost"])

        d = r["service_date"]
        dm = by_day.setdefault(d, {"date": d, "prepared": 0, "leftover": 0, "waste_cost": 0.0})
        dm["prepared"] += int(r["units_prepared"])
        dm["leftover"] += int(r["leftover_units"])
        dm["waste_cost"] += int(r["leftover_units"]) * float(r["unit_prep_cost"])

        dt = date.fromisoformat(d)
        wk = f"{dt.isocalendar()[0]}-W{dt.isocalendar()[1]:02d}"
        wm = by_week.setdefault(wk, {"week": wk, "prepared": 0, "leftover": 0, "waste_cost": 0.0})
        wm["prepared"] += int(r["units_prepared"])
        wm["leftover"] += int(r["leftover_units"])
        wm["waste_cost"] += int(r["leftover_units"]) * float(r["unit_prep_cost"])

        mo = d[:7]
        mm = by_month.setdefault(mo, {"month": mo, "prepared": 0, "leftover": 0, "waste_cost": 0.0})
        mm["prepared"] += int(r["units_prepared"])
        mm["leftover"] += int(r["leftover_units"])
        mm["waste_cost"] += int(r["leftover_units"]) * float(r["unit_prep_cost"])

    item_wise = []
    for it in by_item.values():
        it["waste_pct"] = round((it["leftover"] / it["prepared"]) * 100.0, 2) if it["prepared"] > 0 else 0.0
        it["waste_cost"] = round(it["waste_cost"], 2)
        item_wise.append(it)
    item_wise.sort(key=lambda x: x["waste_cost"], reverse=True)

    daily_list = []
    for d in sorted(by_day.keys()):
        dm = by_day[d]
        dm["waste_pct"] = round((dm["leftover"] / dm["prepared"]) * 100.0, 2) if dm["prepared"] > 0 else 0.0
        dm["waste_cost"] = round(dm["waste_cost"], 2)
        daily_list.append(dm)

    weekly_list = [dict(by_week[k], waste_cost=round(by_week[k]["waste_cost"], 2)) for k in sorted(by_week.keys())]
    monthly_list = [dict(by_month[k], waste_cost=round(by_month[k]["waste_cost"], 2)) for k in sorted(by_month.keys())]

    return jsonify(
        {
            "summary": {
                "total_prepared": total_prepared,
                "total_sold": total_sold,
                "total_leftover": total_leftover,
                "waste_pct": waste_pct,
                "waste_cost": waste_cost,
            },
            "item_wise": item_wise,
            "daily": daily_list,
            "weekly": weekly_list,
            "monthly": monthly_list,
        }
    )


@analytics_bp.route("/simulation")
@login_required
def simulation_page():
    conn = get_db()
    cost_row = fetch_effective_cost_assumption(conn, None)
    menu_items = fetch_menu_items(conn)
    default_date = (date.today() + timedelta(days=1)).isoformat()
    return render_template(
        "simulation.html",
        cost_assumptions=cost_row,
        menu_items=menu_items,
        default_date=default_date,
        active_page="simulation",
    )


@analytics_bp.route("/api/simulation/run", methods=["GET", "POST"])
@login_required
def api_run_simulation():
    conn = get_db()
    data = request.get_json(silent=True) or request.args
    forecast_date = str(data.get("forecast_date") or (date.today() + timedelta(days=1)).isoformat()).strip()
    item_id = str(data.get("item_id", "")).strip() or None

    cost_row = fetch_effective_cost_assumption(conn, item_id)

    def _opt_float(key: str):
        v = data.get(key)
        return float(v) if v not in (None, "", "null") else None

    shortage_penalty = _opt_float("shortage_penalty")
    if shortage_penalty is None:
        shortage_penalty = float(cost_row["shortage_penalty_per_unit"])
    unit_prep_cost_override = _opt_float("unit_prep_cost")
    selling_price_override = _opt_float("selling_price")
    perishability_factor = _opt_float("perishability_factor")
    if perishability_factor is None:
        perishability_factor = float(cost_row["perishability_holding_factor"])
    horizon_days = int(data.get("horizon_days") or cost_row["horizon_days"] or 7)
    save_assumptions = str(data.get("save_assumptions", "false")).lower() in ("true", "1")

    if save_assumptions:
        conn.execute(
            """
            INSERT INTO cost_assumptions
                (item_id, shortage_penalty_per_unit, waste_cost_multiplier,
                 perishability_holding_factor, horizon_days, updated_by, updated_at)
            VALUES (?, ?, 1.0, ?, ?, ?, ?)
            """,
            (item_id, shortage_penalty, perishability_factor, horizon_days, g.user["id"], utc_now_iso()),
        )
        log_audit(
            conn,
            "update_cost_assumptions",
            "cost_assumptions",
            item_id or "global",
            f"shortage_penalty={shortage_penalty}, horizon={horizon_days}",
            g.user["id"],
            g.user["username"],
        )
        conn.commit()

    # Generate forecasts incorporating the exact shortage_penalty & perishability assumptions
    forecast_res = generate_forecasts_for_date(
        conn=conn,
        saved_models_dir=current_app.config["SAVED_MODELS_DIR"],
        forecast_date=forecast_date,
        shortage_penalty_override=shortage_penalty,
        perishability_factor_override=perishability_factor,
        persist=False,
    )
    items_fc = forecast_res.get("forecasts", [])
    if item_id:
        items_fc = [f for f in items_fc if f["item_id"] == item_id]

    sim = simulate_policies(
        items_forecast=items_fc,
        shortage_penalty_override=shortage_penalty,
        unit_prep_cost_override=unit_prep_cost_override,
        selling_price_override=selling_price_override,
        perishability_factor=perishability_factor,
        horizon_days=horizon_days,
    )
    sim["forecast_date"] = forecast_date
    sim["item_count"] = len(items_fc)
    return jsonify(sim)
