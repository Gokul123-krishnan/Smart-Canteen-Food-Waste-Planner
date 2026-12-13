from database import get_connection
from services.train_model import train_and_evaluate_models
from services.forecast import generate_forecasts_for_date


def test_insufficient_data_graceful_handling(admin_client, app_ctx):
    # Add 1 menu item and zero sales -> must not crash or fabricate accuracy metrics
    admin_client.post(
        "/api/menu",
        json={
            "item_id": "ITM901",
            "item_name": "Poha",
            "category": "Breakfast",
            "selling_price": 25,
            "unit_prep_cost": 10,
            "shelf_life_hours": 3,
            "perishability_level": "high",
            "min_prep_qty": 15,
            "max_safe_prep_qty": 100,
            "availability_status": "available",
        },
    )

    conn = get_connection(app_ctx.config["DATABASE_PATH"])
    try:
        train_res = train_and_evaluate_models(conn, app_ctx.config["SAVED_MODELS_DIR"], run_by=1)
        assert train_res["status"] == "insufficient_history"
        assert train_res["metrics"] == {}

        fc = generate_forecasts_for_date(
            conn, app_ctx.config["SAVED_MODELS_DIR"], "2026-12-20", meal_slots=["breakfast"], persist=True
        )
    finally:
        conn.close()
    assert len(fc["forecasts"]) == 1
    assert fc["forecasts"][0]["recommended_balanced"] >= 15


def test_chronological_training_and_all_four_models(seeded_admin_client, app_ctx):
    res = seeded_admin_client.post("/api/models/train", json={})
    assert res.status_code == 200
    body = res.get_json()
    assert body["status"] == "ready"
    for m_name in ("moving_average", "seasonal_baseline", "linear_regression", "random_forest"):
        assert m_name in body["metrics"]
        assert body["metrics"][m_name]["mae"] is not None
        assert body["metrics"][m_name]["rmse"] is not None
    assert body["split_start_date"] <= body["split_end_date"]
