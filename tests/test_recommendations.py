from services.recommendation_engine import recommend_preparation_quantities


def test_food_safety_and_shelf_life_constraints_never_violated():
    item_info = {
        "item_id": "ITM_HS",
        "selling_price": 60.0,
        "unit_prep_cost": 20.0,
        "shelf_life_hours": 3.0,
        "perishability_level": "high",
        "min_prep_qty": 20,
        "max_safe_prep_qty": 90,
        "availability_status": "available",
    }
    rec = recommend_preparation_quantities(
        predicted_demand=150.0,
        uncertainty_std=25.0,
        item_info=item_info,
        shortage_penalty=100.0,
    )
    assert rec["conservative"] <= rec["balanced"] <= rec["availability"]
    assert rec["availability"] <= 90
    assert rec["conservative"] >= 20
    assert rec["capped_by_safety"] is True


def test_closure_day_recommends_zero():
    item_info = {
        "item_id": "ITM_CL",
        "selling_price": 50.0,
        "unit_prep_cost": 20.0,
        "shelf_life_hours": 6.0,
        "perishability_level": "medium",
        "min_prep_qty": 25,
        "max_safe_prep_qty": 200,
        "availability_status": "available",
    }
    rec = recommend_preparation_quantities(
        predicted_demand=80.0,
        uncertainty_std=10.0,
        item_info=item_info,
        shortage_penalty=30.0,
        is_closure_day=True,
    )
    assert rec["conservative"] == 0
    assert rec["balanced"] == 0
    assert rec["availability"] == 0


def test_manager_override_and_reports(seeded_admin_client):
    # Train and generate forecast first
    seeded_admin_client.post("/api/models/train", json={})
    seeded_admin_client.post("/api/forecasting/generate", json={"forecast_date": "2026-12-22"})

    # Exceeding max_safe_prep_qty must be rejected (ITM004 max_safe=200)
    bad_ov = seeded_admin_client.post(
        "/api/overrides",
        json={
            "override_date": "2026-12-22",
            "meal_slot": "lunch",
            "item_id": "ITM004",
            "selected_policy": "balanced",
            "manager_approved_qty": 999,
            "override_reason": "Unsafe batch size",
        },
    )
    assert bad_ov.status_code == 400

    good_ov = seeded_admin_client.post(
        "/api/overrides",
        json={
            "override_date": "2026-12-22",
            "meal_slot": "lunch",
            "item_id": "ITM004",
            "selected_policy": "balanced",
            "manager_approved_qty": 160,
            "override_reason": "Guest lecture lunch crowd",
        },
    )
    assert good_ov.status_code == 201

    for fmt in ("csv", "xlsx", "pdf"):
        dl = seeded_admin_client.get(f"/reports/download/{fmt}")
        assert dl.status_code == 200
        assert len(dl.data) > 200
