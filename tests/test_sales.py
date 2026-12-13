import io
from database import get_connection
from services.data_preprocessing import validate_sales_record


def test_prepared_equals_sold_plus_leftover_no_other_disposal():
    ok = validate_sales_record(
        {
            "service_date": "2026-12-01",
            "meal_slot": "lunch",
            "item_id": "ITM001",
            "units_prepared": 100,
            "units_sold": 85,
            "leftover_units": 15,
            "other_disposal_units": 0,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
        }
    )
    assert ok["is_valid"] is True
    assert ok["validation_status"] == "valid"

    mismatch = validate_sales_record(
        {
            "service_date": "2026-12-01",
            "meal_slot": "lunch",
            "item_id": "ITM001",
            "units_prepared": 100,
            "units_sold": 80,
            "leftover_units": 10,
            "other_disposal_units": 0,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
        }
    )
    assert mismatch["validation_status"] == "mismatch_warning"

    # When other_disposal_units is documented, Prepared = Sold + Leftover + Disposal is valid
    with_disposal = validate_sales_record(
        {
            "service_date": "2026-12-01",
            "meal_slot": "lunch",
            "item_id": "ITM001",
            "units_prepared": 100,
            "units_sold": 80,
            "leftover_units": 12,
            "other_disposal_units": 8,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
        }
    )
    assert with_disposal["validation_status"] == "valid"


def test_invalid_quantities_and_raw_preservation(seeded_admin_client, app_ctx):
    # Negative quantity rejected
    neg_resp = seeded_admin_client.post(
        "/api/sales",
        json={
            "service_date": "2027-01-15",
            "meal_slot": "lunch",
            "item_id": "ITM003",
            "units_prepared": -5,
            "units_sold": 10,
            "leftover_units": 0,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
        },
    )
    assert neg_resp.status_code == 400

    # Mismatch requires confirmation first (422)
    warn_resp = seeded_admin_client.post(
        "/api/sales",
        json={
            "service_date": "2027-01-15",
            "meal_slot": "lunch",
            "item_id": "ITM003",
            "units_prepared": 100,
            "units_sold": 82,
            "leftover_units": 10,
            "other_disposal_units": 0,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
            "allow_warning": False,
        },
    )
    assert warn_resp.status_code == 422

    # Save with warning preserved, then correct without destroying raw payload
    save_resp = seeded_admin_client.post(
        "/api/sales",
        json={
            "service_date": "2027-01-15",
            "meal_slot": "lunch",
            "item_id": "ITM003",
            "units_prepared": 100,
            "units_sold": 82,
            "leftover_units": 10,
            "other_disposal_units": 0,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
            "allow_warning": True,
        },
    )
    assert save_resp.status_code == 201
    sale_id = save_resp.get_json()["id"]

    # Duplicate record on same date/slot/item must be rejected (409)
    dup_resp = seeded_admin_client.post(
        "/api/sales",
        json={
            "service_date": "2027-01-15",
            "meal_slot": "lunch",
            "item_id": "ITM003",
            "units_prepared": 100,
            "units_sold": 90,
            "leftover_units": 10,
            "price_band": "standard",
            "event_flag": 0,
            "day_type": "weekday",
        },
    )
    assert dup_resp.status_code == 409

    # Correct record (including resetting other_disposal_units) and verify raw_payload_json still holds original 82/10
    corr_resp = seeded_admin_client.post(
        f"/api/sales/{sale_id}/correct",
        json={
            "units_prepared": 100,
            "units_sold": 90,
            "leftover_units": 10,
            "other_disposal_units": 0,
            "correction_reason": "Recounted leftover trays",
        },
    )
    assert corr_resp.status_code == 200

    conn = get_connection(app_ctx.config["DATABASE_PATH"])
    row = conn.execute("SELECT * FROM daily_sales WHERE id = ?", (sale_id,)).fetchone()
    logs = conn.execute("SELECT * FROM data_cleaning_logs WHERE record_ref = ?", (f"sale_{sale_id}",)).fetchall()
    conn.close()
    assert row["validation_status"] == "corrected"
    assert '"units_sold": 82' in row["raw_payload_json"]
    assert len(logs) >= 2


def test_csv_upload_missing_fields_and_duplicates(seeded_admin_client):
    # Missing required column
    bad_csv = b"service_date,meal_slot,item_id\n2026-12-01,lunch,ITM003\n"
    r1 = seeded_admin_client.post(
        "/api/dataset/upload",
        data={"file": (io.BytesIO(bad_csv), "bad.csv")},
        content_type="multipart/form-data",
    )
    assert r1.status_code == 400

    # Valid CSV with duplicate row inside file
    dup_csv = (
        b"service_date,meal_slot,item_id,units_prepared,units_sold,leftover_units,price_band,event_flag,day_type\n"
        b"2027-01-16,lunch,ITM003,120,100,20,standard,0,weekday\n"
        b"2027-01-16,lunch,ITM003,120,100,20,standard,0,weekday\n"
    )
    r2 = seeded_admin_client.post(
        "/api/dataset/upload",
        data={"file": (io.BytesIO(dup_csv), "dup.csv")},
        content_type="multipart/form-data",
    )
    assert r2.status_code == 200
    body = r2.get_json()
    assert body["inserted"] == 1
    assert body["summary"]["duplicates"] == 1
