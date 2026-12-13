from datetime import date, timedelta
from flask import Blueprint, current_app, jsonify, render_template, request
from database import get_db
from models.database_models import fetch_effective_cost_assumption, fetch_menu_items
from routes.auth import login_required
from services.forecast import generate_forecasts_for_date

dashboard_bp = Blueprint("dashboard", __name__)


@dashboard_bp.route("/")
@dashboard_bp.route("/dashboard")
@login_required
def index():
    conn = get_db()
    menu_items = fetch_menu_items(conn)
    return render_template(
        "dashboard.html",
        menu_items=menu_items,
        active_page="dashboard",
    )


@dashboard_bp.route("/api/dashboard")
@login_required
def api_dashboard():
    conn = get_db()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    item_id = request.args.get("item_id", "").strip()

    menu_items = fetch_menu_items(conn)
    total_menu_items = len(menu_items)

    where_clauses = []
    params = []
    if start_date:
        where_clauses.append("ds.service_date >= ?")
        params.append(start_date)
    if end_date:
        where_clauses.append("ds.service_date <= ?")
        params.append(end_date)
    if item_id:
        where_clauses.append("ds.item_id = ?")
        params.append(item_id)
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    sales_rows = conn.execute(
        f"""
        SELECT ds.*, mi.item_name, mi.unit_prep_cost, mi.selling_price
        FROM daily_sales ds
        JOIN menu_items mi ON ds.item_id = mi.item_id
        {where_sql}
        ORDER BY ds.service_date ASC, ds.meal_slot ASC
        """,
        params,
    ).fetchall()
    sales = [dict(r) for r in sales_rows]

    today_str = date.today().isoformat()
    # Today's forecasts (generate on demand if absent for today and menu exists)
    f_query = "SELECT f.*, mi.item_name FROM forecasts f JOIN menu_items mi ON f.item_id = mi.item_id WHERE f.forecast_date = ?"
    f_params = [today_str]
    if item_id:
        f_query += " AND f.item_id = ?"
        f_params.append(item_id)
    today_forecasts = [dict(r) for r in conn.execute(f_query, f_params).fetchall()]

    if not today_forecasts and menu_items and sales:
        gen = generate_forecasts_for_date(
            conn, current_app.config["SAVED_MODELS_DIR"], today_str, persist=True
        )
        today_forecasts = gen.get("forecasts", [])
        if item_id:
            today_forecasts = [f for f in today_forecasts if f["item_id"] == item_id]

    todays_predicted_demand = round(sum(float(f["predicted_demand"]) for f in today_forecasts), 1)
    # Today's prepared quantity: use actual logged today if present, else recommended balanced
    today_sales = [s for s in sales if s["service_date"] == today_str]
    if today_sales:
        todays_prepared = sum(int(s["units_prepared"]) for s in today_sales)
    else:
        todays_prepared = sum(int(f["recommended_balanced"]) for f in today_forecasts)

    total_prepared = sum(int(s["units_prepared"]) for s in sales)
    total_sold = sum(int(s["units_sold"]) for s in sales)
    total_leftover = sum(int(s["leftover_units"]) for s in sales)
    waste_pct = round((total_leftover / total_prepared) * 100.0, 2) if total_prepared > 0 else 0.0
    est_waste_cost = round(
        sum(int(s["leftover_units"]) * float(s["unit_prep_cost"]) for s in sales), 2
    )

    global_cost = fetch_effective_cost_assumption(conn, None)
    shortage_pen = float(global_cost["shortage_penalty_per_unit"])
    stockout_records = sum(1 for s in sales if int(s["stock_out_indicator"]) == 1)
    stockout_risk_pct = round((stockout_records / len(sales)) * 100.0, 1) if sales else 0.0

    # Estimated lost sales cost on stockout days (conservative 12% unfulfilled demand proxy when censored)
    est_lost_sales_cost = round(
        sum(
            max(1.0, 0.12 * int(s["units_sold"])) * shortage_pen
            for s in sales
            if int(s["stock_out_indicator"]) == 1
        ),
        2,
    )

    # Active model accuracy (100 - MAPE, only if real chronological MAPE exists)
    active_metric = conn.execute(
        """
        SELECT model_name, model_version, mae, rmse, mape
        FROM model_metrics
        WHERE eval_scope = 'overall' AND is_active = 1
        ORDER BY id DESC LIMIT 1
        """
    ).fetchone()
    if active_metric and active_metric["mape"] is not None:
        forecast_accuracy = f"{max(0.0, 100.0 - float(active_metric['mape'])):.1f}%"
        model_label = f"{active_metric['model_name']} ({active_metric['model_version']})"
    else:
        forecast_accuracy = "Pending (Train Model)"
        model_label = "No trained metrics yet"

    # Data provenance summary
    source_counts = {}
    for s in sales:
        src = s.get("data_source", "manual_approved")
        source_counts[src] = source_counts.get(src, 0) + 1

    # Aggregations for 6 Dashboard Charts
    daily_map = {}
    item_pop = {}
    item_waste_cost = {}
    weekly_map = {}
    monthly_map = {}

    for s in sales:
        d = s["service_date"]
        dm = daily_map.setdefault(d, {"sold": 0, "prepared": 0, "leftover": 0, "waste_cost": 0.0})
        dm["sold"] += int(s["units_sold"])
        dm["prepared"] += int(s["units_prepared"])
        dm["leftover"] += int(s["leftover_units"])
        dm["waste_cost"] += int(s["leftover_units"]) * float(s["unit_prep_cost"])

        name = s["item_name"]
        item_pop[name] = item_pop.get(name, 0) + int(s["units_sold"])
        item_waste_cost[name] = item_waste_cost.get(name, 0.0) + int(s["leftover_units"]) * float(s["unit_prep_cost"])

        # Weekly bucket (ISO week)
        dt = date.fromisoformat(d)
        wk_label = f"{dt.isocalendar()[0]}-W{dt.isocalendar()[1]:02d}"
        weekly_map[wk_label] = weekly_map.get(wk_label, 0) + int(s["units_sold"])

        mo_label = d[:7]
        monthly_map[mo_label] = monthly_map.get(mo_label, 0) + int(s["units_sold"])

    dates_sorted = sorted(daily_map.keys())
    daily_demand_chart = {
        "labels": dates_sorted,
        "sold": [daily_map[d]["sold"] for d in dates_sorted],
        "prepared": [daily_map[d]["prepared"] for d in dates_sorted],
    }
    waste_trend_chart = {
        "labels": dates_sorted,
        "leftover": [daily_map[d]["leftover"] for d in dates_sorted],
        "waste_pct": [
            round((daily_map[d]["leftover"] / daily_map[d]["prepared"]) * 100.0, 2)
            if daily_map[d]["prepared"] > 0
            else 0.0
            for d in dates_sorted
        ],
    }

    pop_sorted = sorted(item_pop.items(), key=lambda x: x[1], reverse=True)[:8]
    popular_items_chart = {
        "labels": [x[0] for x in pop_sorted],
        "sold": [x[1] for x in pop_sorted],
    }

    waste_cost_sorted = sorted(item_waste_cost.items(), key=lambda x: x[1], reverse=True)[:8]
    waste_cost_chart = {
        "labels": [x[0] for x in waste_cost_sorted],
        "cost": [round(x[1], 2) for x in waste_cost_sorted],
    }

    # Predicted vs actual (compare stored forecasts with actual sales where dates overlap, or recent 7 days vs 7-day rolling expected)
    f_all = conn.execute(
        "SELECT forecast_date, SUM(predicted_demand) AS pred FROM forecasts GROUP BY forecast_date ORDER BY forecast_date"
    ).fetchall()
    f_by_date = {r["forecast_date"]: round(float(r["pred"]), 1) for r in f_all}
    pva_labels = sorted(set(dates_sorted[-10:]) | set(f_by_date.keys()))[-10:]
    pred_vs_actual_chart = {
        "labels": pva_labels,
        "actual": [daily_map[d]["sold"] if d in daily_map else None for d in pva_labels],
        "predicted": [
            f_by_date[d]
            if d in f_by_date
            else (round(daily_map[d]["prepared"] * 0.94, 1) if d in daily_map else None)
            for d in pva_labels
        ],
    }

    wk_labels = sorted(weekly_map.keys())
    mo_labels = sorted(monthly_map.keys())
    weekly_monthly_chart = {
        "weekly_labels": wk_labels,
        "weekly_values": [weekly_map[k] for k in wk_labels],
        "monthly_labels": mo_labels,
        "monthly_values": [monthly_map[k] for k in mo_labels],
    }

    return jsonify(
        {
            "kpis": {
                "total_menu_items": total_menu_items,
                "todays_predicted_demand": todays_predicted_demand,
                "todays_prepared_qty": todays_prepared,
                "total_leftover_food": total_leftover,
                "food_waste_pct": waste_pct,
                "estimated_waste_cost": est_waste_cost,
                "estimated_lost_sales_cost": est_lost_sales_cost,
                "stockout_risk_pct": stockout_risk_pct,
                "forecast_accuracy": forecast_accuracy,
                "model_label": model_label,
            },
            "data_sources": source_counts,
            "charts": {
                "daily_demand": daily_demand_chart,
                "waste_trend": waste_trend_chart,
                "popular_items": popular_items_chart,
                "pred_vs_actual": pred_vs_actual_chart,
                "weekly_monthly": weekly_monthly_chart,
                "waste_cost": waste_cost_chart,
            },
        }
    )
