import os
import sqlite3
from datetime import datetime, timezone
from flask import current_app, g
from werkzeug.security import generate_password_hash


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted in ISO-8601."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_connection(db_path: str | None = None) -> sqlite3.Connection:
    """Open a SQLite connection with row factory and foreign keys enabled."""
    target = db_path or current_app.config["DATABASE_PATH"]
    parent = os.path.dirname(os.path.abspath(target))
    if parent:
        os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(target, detect_types=sqlite3.PARSE_DECLTYPES)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def get_db() -> sqlite3.Connection:
    """Return the request-scoped database connection inside Flask app context."""
    if "db" not in g:
        g.db = get_connection()
    return g.db


def close_db(e=None) -> None:
    """Close request-scoped database connection if open."""
    db = g.pop("db", None)
    if db is not None:
        db.close()


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin', 'manager')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    last_login TEXT
);

CREATE TABLE IF NOT EXISTS menu_items (
    item_id TEXT PRIMARY KEY,
    item_name TEXT NOT NULL,
    category TEXT NOT NULL,
    selling_price REAL NOT NULL CHECK (selling_price >= 0),
    unit_prep_cost REAL NOT NULL CHECK (unit_prep_cost >= 0),
    shelf_life_hours REAL NOT NULL CHECK (shelf_life_hours > 0),
    perishability_level TEXT NOT NULL CHECK (perishability_level IN ('low', 'medium', 'high')),
    min_prep_qty INTEGER NOT NULL DEFAULT 0 CHECK (min_prep_qty >= 0),
    max_safe_prep_qty INTEGER NOT NULL CHECK (max_safe_prep_qty >= min_prep_qty),
    availability_status TEXT NOT NULL DEFAULT 'available' CHECK (availability_status IN ('available', 'unavailable', 'seasonal')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_sales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    service_date TEXT NOT NULL,
    meal_slot TEXT NOT NULL CHECK (meal_slot IN ('breakfast', 'lunch', 'snacks', 'dinner')),
    item_id TEXT NOT NULL,
    units_prepared INTEGER NOT NULL CHECK (units_prepared >= 0),
    units_sold INTEGER NOT NULL CHECK (units_sold >= 0),
    leftover_units INTEGER NOT NULL CHECK (leftover_units >= 0),
    other_disposal_units INTEGER NOT NULL DEFAULT 0 CHECK (other_disposal_units >= 0),
    price_band TEXT NOT NULL DEFAULT 'standard' CHECK (price_band IN ('budget', 'standard', 'premium')),
    event_flag INTEGER NOT NULL DEFAULT 0 CHECK (event_flag IN (0, 1)),
    day_type TEXT NOT NULL DEFAULT 'weekday' CHECK (day_type IN ('weekday', 'weekend', 'holiday', 'exam', 'event', 'closure')),
    weather_condition TEXT NOT NULL DEFAULT 'sunny' CHECK (weather_condition IN ('sunny', 'cloudy', 'rainy', 'hot', 'cold')),
    exam_schedule INTEGER NOT NULL DEFAULT 0 CHECK (exam_schedule IN (0, 1)),
    special_event_name TEXT NOT NULL DEFAULT '',
    stock_out_indicator INTEGER NOT NULL DEFAULT 0 CHECK (stock_out_indicator IN (0, 1)),
    data_source TEXT NOT NULL DEFAULT 'manual_approved' CHECK (data_source IN ('manual_approved', 'synthetic_labelled', 'spot_count_observed')),
    validation_status TEXT NOT NULL DEFAULT 'valid' CHECK (validation_status IN ('valid', 'mismatch_warning', 'corrected')),
    raw_payload_json TEXT NOT NULL,
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (item_id) REFERENCES menu_items(item_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_daily_sales_date_item_slot
    ON daily_sales(service_date, item_id, meal_slot);

CREATE TABLE IF NOT EXISTS inventory_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    record_date TEXT NOT NULL,
    meal_slot TEXT NOT NULL CHECK (meal_slot IN ('breakfast', 'lunch', 'snacks', 'dinner')),
    item_id TEXT NOT NULL,
    opening_stock INTEGER NOT NULL DEFAULT 0 CHECK (opening_stock >= 0),
    prepared_qty INTEGER NOT NULL CHECK (prepared_qty >= 0),
    sold_qty INTEGER NOT NULL CHECK (sold_qty >= 0),
    leftover_qty INTEGER NOT NULL CHECK (leftover_qty >= 0),
    disposal_qty INTEGER NOT NULL DEFAULT 0 CHECK (disposal_qty >= 0),
    closing_stock INTEGER NOT NULL DEFAULT 0 CHECK (closing_stock >= 0),
    shelf_life_status TEXT NOT NULL DEFAULT 'fresh' CHECK (shelf_life_status IN ('fresh', 'near_expiry', 'expired_disposed')),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (item_id) REFERENCES menu_items(item_id) ON UPDATE CASCADE ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_inventory_date_item
    ON inventory_records(record_date, item_id);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_date TEXT NOT NULL,
    event_name TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('exam', 'festival', 'sports', 'holiday', 'special_program', 'canteen_closure')),
    meal_slot TEXT NOT NULL DEFAULT 'all' CHECK (meal_slot IN ('all', 'breakfast', 'lunch', 'snacks', 'dinner')),
    expected_attendance_multiplier REAL NOT NULL DEFAULT 1.0 CHECK (expected_attendance_multiplier >= 0),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'cancelled')),
    notes TEXT NOT NULL DEFAULT '',
    created_by INTEGER,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (created_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_events_date_status
    ON events(event_date, status);

CREATE TABLE IF NOT EXISTS forecasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    forecast_date TEXT NOT NULL,
    meal_slot TEXT NOT NULL CHECK (meal_slot IN ('breakfast', 'lunch', 'snacks', 'dinner')),
    item_id TEXT NOT NULL,
    model_version TEXT NOT NULL,
    model_name TEXT NOT NULL,
    predicted_demand REAL NOT NULL CHECK (predicted_demand >= 0),
    lower_bound REAL NOT NULL CHECK (lower_bound >= 0),
    upper_bound REAL NOT NULL CHECK (upper_bound >= 0),
    confidence_level REAL NOT NULL DEFAULT 0.90,
    censored_adjusted INTEGER NOT NULL DEFAULT 0 CHECK (censored_adjusted IN (0, 1)),
    recommended_conservative INTEGER NOT NULL CHECK (recommended_conservative >= 0),
    recommended_balanced INTEGER NOT NULL CHECK (recommended_balanced >= 0),
    recommended_availability INTEGER NOT NULL CHECK (recommended_availability >= 0),
    explanation_json TEXT NOT NULL DEFAULT '{}',
    is_closure_day INTEGER NOT NULL DEFAULT 0 CHECK (is_closure_day IN (0, 1)),
    created_at TEXT NOT NULL,
    FOREIGN KEY (item_id) REFERENCES menu_items(item_id) ON UPDATE CASCADE ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_forecasts_date_item_slot
    ON forecasts(forecast_date, item_id, meal_slot);

CREATE TABLE IF NOT EXISTS model_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_version TEXT NOT NULL,
    model_name TEXT NOT NULL,
    eval_scope TEXT NOT NULL DEFAULT 'overall' CHECK (eval_scope IN ('overall', 'per_item')),
    item_id TEXT,
    mae REAL,
    rmse REAL,
    mape REAL,
    censoring_rate REAL,
    train_rows INTEGER NOT NULL DEFAULT 0,
    test_rows INTEGER NOT NULL DEFAULT 0,
    split_start_date TEXT,
    split_end_date TEXT,
    is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1)),
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (item_id) REFERENCES menu_items(item_id) ON UPDATE CASCADE ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS cost_assumptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT,
    shortage_penalty_per_unit REAL NOT NULL CHECK (shortage_penalty_per_unit >= 0),
    waste_cost_multiplier REAL NOT NULL DEFAULT 1.0 CHECK (waste_cost_multiplier >= 0),
    perishability_holding_factor REAL NOT NULL DEFAULT 1.0 CHECK (perishability_holding_factor >= 0),
    horizon_days INTEGER NOT NULL DEFAULT 7 CHECK (horizon_days >= 1),
    updated_by INTEGER,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (item_id) REFERENCES menu_items(item_id) ON UPDATE CASCADE ON DELETE CASCADE,
    FOREIGN KEY (updated_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS manager_overrides (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    forecast_id INTEGER,
    override_date TEXT NOT NULL,
    meal_slot TEXT NOT NULL CHECK (meal_slot IN ('breakfast', 'lunch', 'snacks', 'dinner')),
    item_id TEXT NOT NULL,
    original_predicted_qty REAL NOT NULL,
    system_recommended_qty INTEGER NOT NULL,
    selected_policy TEXT NOT NULL CHECK (selected_policy IN ('conservative', 'balanced', 'availability')),
    manager_approved_qty INTEGER NOT NULL CHECK (manager_approved_qty >= 0),
    delta_from_recommendation INTEGER NOT NULL,
    override_reason TEXT NOT NULL,
    manager_id INTEGER,
    manager_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (forecast_id) REFERENCES forecasts(id) ON DELETE SET NULL,
    FOREIGN KEY (item_id) REFERENCES menu_items(item_id) ON UPDATE CASCADE ON DELETE RESTRICT,
    FOREIGN KEY (manager_id) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS experiment_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    experiment_type TEXT NOT NULL,
    model_version TEXT,
    dataset_source TEXT,
    parameters_json TEXT NOT NULL DEFAULT '{}',
    metrics_summary_json TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    run_by INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (run_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS data_cleaning_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    source_table TEXT NOT NULL,
    record_ref TEXT,
    issue_type TEXT NOT NULL,
    original_data_json TEXT NOT NULL,
    corrected_data_json TEXT,
    action_taken TEXT NOT NULL,
    performed_by INTEGER,
    created_at TEXT NOT NULL,
    FOREIGN KEY (performed_by) REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    username TEXT NOT NULL DEFAULT 'system',
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL DEFAULT '',
    entity_id TEXT NOT NULL DEFAULT '',
    details TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
"""


def init_db(db_path: str | None = None) -> None:
    """Initialize SQLite schema and default non-secret configuration rows."""
    conn = get_connection(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        now = utc_now_iso()

        # Default global cost assumption if none exists
        existing_cost = conn.execute(
            "SELECT id FROM cost_assumptions WHERE item_id IS NULL LIMIT 1"
        ).fetchone()
        if not existing_cost:
            conn.execute(
                """
                INSERT INTO cost_assumptions
                    (item_id, shortage_penalty_per_unit, waste_cost_multiplier,
                     perishability_holding_factor, horizon_days, updated_at)
                VALUES (NULL, 25.0, 1.0, 1.0, 7, ?)
                """,
                (now,),
            )

        default_settings = [
            ("canteen_name", "College Central Canteen", "Display name of the canteen"),
            ("default_policy", "balanced", "Default recommendation policy"),
            ("confidence_level", "0.90", "Forecast prediction interval level"),
            ("outlier_z_threshold", "3.0", "Z-score threshold for outlier detection"),
        ]
        for key, val, desc in default_settings:
            conn.execute(
                """
                INSERT OR IGNORE INTO app_settings (key, value, description, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (key, val, desc, now),
            )

        # Optional environment-driven user bootstrap (no hardcoded passwords)
        user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        if user_count == 0:
            admin_user = os.environ.get("INITIAL_ADMIN_USERNAME", "").strip()
            admin_pass = os.environ.get("INITIAL_ADMIN_PASSWORD", "").strip()
            if admin_user and admin_pass:
                conn.execute(
                    """
                    INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
                    VALUES (?, ?, ?, ?, 'admin', 1, ?)
                    """,
                    (admin_user, "System Administrator", "", generate_password_hash(admin_pass), now),
                )
            mgr_user = os.environ.get("INITIAL_MANAGER_USERNAME", "").strip()
            mgr_pass = os.environ.get("INITIAL_MANAGER_PASSWORD", "").strip()
            if mgr_user and mgr_pass:
                conn.execute(
                    """
                    INSERT INTO users (username, full_name, email, password_hash, role, is_active, created_at)
                    VALUES (?, ?, ?, ?, 'manager', 1, ?)
                    """,
                    (mgr_user, "Canteen Manager", "", generate_password_hash(mgr_pass), now),
                )

        conn.commit()
    finally:
        conn.close()


def backup_database(db_path: str, backup_dir: str) -> str:
    """Create a consistent SQLite backup file and return its path."""
    os.makedirs(backup_dir, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest_path = os.path.join(backup_dir, f"smart_canteen_backup_{stamp}.db")
    src = sqlite3.connect(db_path)
    dst = sqlite3.connect(dest_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return dest_path


def log_audit(
    conn: sqlite3.Connection,
    action: str,
    entity_type: str = "",
    entity_id: str = "",
    details: str = "",
    user_id: int | None = None,
    username: str = "system",
) -> None:
    """Insert an audit log entry using an open connection."""
    conn.execute(
        """
        INSERT INTO audit_logs (user_id, username, action, entity_type, entity_id, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, username, action, entity_type, str(entity_id), details, utc_now_iso()),
    )
