import os
import tempfile
import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from config import TestingConfig
from database import get_connection, utc_now_iso
from services.sample_loader import seed_sample_menu_and_data


@pytest.fixture
def app_ctx():
    with tempfile.TemporaryDirectory() as tmpdir:
        class LocalTestConfig(TestingConfig):
            DATABASE_PATH = os.path.join(tmpdir, "test_canteen.db")
            SAVED_MODELS_DIR = os.path.join(tmpdir, "saved_models")
            REPORTS_DIR = os.path.join(tmpdir, "reports")
            LOGS_DIR = os.path.join(tmpdir, "logs")
            DATA_DIR = os.path.join(tmpdir, "data")

        app = create_app(LocalTestConfig)

        conn = get_connection(LocalTestConfig.DATABASE_PATH)
        now = utc_now_iso()
        conn.execute(
            """
            INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
            VALUES ('test_admin', 'Test Admin', 'admin@test.edu', ?, 'admin', 1, ?)
            """,
            (generate_password_hash("AdminPass#123"), now),
        )
        conn.execute(
            """
            INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
            VALUES ('test_mgr', 'Test Manager', 'mgr@test.edu', ?, 'manager', 1, ?)
            """,
            (generate_password_hash("ManagerPass#123"), now),
        )
        conn.commit()
        conn.close()

        yield app


@pytest.fixture
def admin_client(app_ctx):
    client = app_ctx.test_client()
    resp = client.post(
        "/login",
        data={"username": "test_admin", "password": "AdminPass#123"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    return client


@pytest.fixture
def manager_client(app_ctx):
    client = app_ctx.test_client()
    resp = client.post(
        "/login",
        data={"username": "test_mgr", "password": "ManagerPass#123"},
        follow_redirects=False,
    )
    assert resp.status_code == 302
    return client


@pytest.fixture
def seeded_admin_client(app_ctx, admin_client):
    conn = get_connection(app_ctx.config["DATABASE_PATH"])
    seed_sample_menu_and_data(conn, app_ctx.config["DATA_DIR"], user_id=1)
    conn.close()
    return admin_client
