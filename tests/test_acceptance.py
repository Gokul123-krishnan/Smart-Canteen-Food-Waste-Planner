from database import get_connection, utc_now_iso
from services.data_preprocessing import prepare_training_dataframe
from services.forecast import generate_forecasts_for_date
from services.train_model import train_and_evaluate_models


def test_at01_stock_out_censored_demand_not_treated_as_unconstrained(admin_client, app_ctx):
    """AT-01: A best-selling food item sells out early.

    Expected result: The model must not assume observed sales equal unconstrained demand.
    """
    admin_client.post(
        "/api/menu",
        json={
            "item_id": "ITM_BEST",
            "item_name": "Special Chicken Biryani",
            "category": "Main Course",
            "selling_price": 120.0,
            "unit_prep_cost": 55.0,
            "shelf_life_hours": 5.0,
            "perishability_level": "high",
            "min_prep_qty": 30,
            "max_safe_prep_qty": 250,
            "availability_status": "available",
        },
    )

    # Log 10 days where prepared=100, sold=100, leftover=0, stock_out=1 (sold out early every day)
    for d in range(1, 11):
        resp = admin_client.post(
            "/api/sales",
            json={
                "service_date": f"2026-11-{d:02d}",
                "meal_slot": "lunch",
                "item_id": "ITM_BEST",
                "units_prepared": 100,
                "units_sold": 100,
                "leftover_units": 0,
                "price_band": "premium",
                "event_flag": 0,
                "day_type": "weekday",
                "stock_out_indicator": 1,
            },
        )
        assert resp.status_code == 201

    conn = get_connection(app_ctx.config["DATABASE_PATH"])
    sales_rows = [dict(r) for r in conn.execute("SELECT * FROM daily_sales WHERE item_id = 'ITM_BEST'").fetchall()]
    menu_rows = [dict(r) for r in conn.execute("SELECT * FROM menu_items WHERE item_id = 'ITM_BEST'").fetchall()]
    prep_df = prepare_training_dataframe(sales_rows, {m["item_id"]: m for m in menu_rows})

    assert all(prep_df["is_censored"] == 1)
    assert all(prep_df["observed_lower_bound"] == 100.0)
    # Unconstrained demand imputed strictly above censored observed sales of 100
    assert all(prep_df["unconstrained_demand"] > 100.0)

    train_and_evaluate_models(conn, app_ctx.config["SAVED_MODELS_DIR"], run_by=1)
    fc = generate_forecasts_for_date(
        conn, app_ctx.config["SAVED_MODELS_DIR"], "2026-11-12", meal_slots=["lunch"], persist=True
    )
    conn.close()

    item_fc = fc["forecasts"][0]
    assert item_fc["censored_adjusted"] is True
    assert item_fc["predicted_demand"] > 100.0


def test_at02_event_cancelled_updates_preparation_recommendations(seeded_admin_client):
    """AT-02: One planned event is cancelled.

    Expected result: The preparation recommendation must respond to the changed event information.
    """
    seeded_admin_client.post("/api/models/train", json={})
    target_date = "2026-12-28"

    add_ev = seeded_admin_client.post(
        "/api/events",
        json={
            "event_date": target_date,
            "event_name": "Mega Annual Fest",
            "event_type": "festival",
            "meal_slot": "all",
            "expected_attendance_multiplier": 1.40,
        },
    )
    assert add_ev.status_code == 201
    ev_id = add_ev.get_json()["id"]
    with_event_fc = add_ev.get_json()["regenerated_forecasts"]["forecasts"]
    total_bal_with_event = sum(f["recommended_balanced"] for f in with_event_fc)

    cancel_ev = seeded_admin_client.post(f"/api/events/{ev_id}/cancel")
    assert cancel_ev.status_code == 200
    cancelled_fc = cancel_ev.get_json()["regenerated_forecasts"]["forecasts"]
    total_bal_after_cancel = sum(f["recommended_balanced"] for f in cancelled_fc)

    assert total_bal_after_cancel < total_bal_with_event


def test_at03_shortage_penalty_change_updates_recommendations_and_costs(seeded_admin_client):
    """AT-03: The manager changes the shortage penalty.

    Expected result: Display the impact on recommended preparation quantities and expected cost trade-offs.
    """
    seeded_admin_client.post("/api/models/train", json={})
    target_date = "2026-12-29"

    low_rec = seeded_admin_client.post(
        "/api/recommendations",
        json={"forecast_date": target_date, "shortage_penalty": 5.0},
    ).get_json()["forecasts"]

    high_rec = seeded_admin_client.post(
        "/api/recommendations",
        json={"forecast_date": target_date, "shortage_penalty": 120.0},
    ).get_json()["forecasts"]

    sum_bal_low = sum(f["recommended_balanced"] for f in low_rec)
    sum_bal_high = sum(f["recommended_balanced"] for f in high_rec)
    assert sum_bal_high > sum_bal_low

    sim_low = seeded_admin_client.post(
        "/api/simulation/run",
        json={"forecast_date": target_date, "shortage_penalty": 5.0, "horizon_days": 7},
    ).get_json()
    sim_high = seeded_admin_client.post(
        "/api/simulation/run",
        json={"forecast_date": target_date, "shortage_penalty": 120.0, "horizon_days": 7},
    ).get_json()

    low_bal_cost = next(r for r in sim_low["comparison_table"] if r["policy"] == "balanced")["expected_total_cost"]
    high_bal_cost = next(r for r in sim_high["comparison_table"] if r["policy"] == "balanced")["expected_total_cost"]
    assert high_bal_cost != low_bal_cost


def test_unusual_canteen_closure_day_via_events(seeded_admin_client):
    seeded_admin_client.post("/api/models/train", json={})
    closure_date = "2026-12-30"
    resp = seeded_admin_client.post(
        "/api/events",
        json={
            "event_date": closure_date,
            "event_name": "Emergency Power Shutdown",
            "event_type": "canteen_closure",
            "meal_slot": "all",
        },
    )
    assert resp.status_code == 201
    fc = resp.get_json()["regenerated_forecasts"]["forecasts"]
    assert len(fc) > 0
    assert all(f["predicted_demand"] == 0 for f in fc)
    assert all(f["recommended_balanced"] == 0 for f in fc)


def test_rbac_manager_cannot_access_admin_users(manager_client):
    resp = manager_client.get("/users")
    assert resp.status_code == 403
    api_resp = manager_client.get("/api/users")
    assert api_resp.status_code == 403


def test_all_16_ui_pages_render_and_api_dashboard_works(seeded_admin_client):
    pages = [
        "/dashboard",
        "/menu",
        "/sales",
        "/inventory",
        "/forecasting",
        "/recommendations",
        "/analytics",
        "/simulation",
        "/events",
        "/overrides",
        "/reports",
        "/dataset",
        "/model-performance",
        "/users",
        "/settings",
    ]
    for path in pages:
        r = seeded_admin_client.get(path)
        assert r.status_code == 200, f"Page {path} returned {r.status_code}"

    # Verify login page renders for unauthenticated client
    anon = seeded_admin_client.application.test_client()
    r_login = anon.get("/login")
    assert r_login.status_code == 200

    # Verify dashboard API returns all KPIs & charts
    r_dash = seeded_admin_client.get("/api/dashboard")
    assert r_dash.status_code == 200
    dash_json = r_dash.get_json()
    assert "kpis" in dash_json and "charts" in dash_json
    assert dash_json["kpis"]["total_menu_items"] >= 8

