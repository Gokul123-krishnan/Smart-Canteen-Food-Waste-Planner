# Smart Canteen Food Waste Planner

A complete, full-stack Python/Flask web application with SQLite persistence, censoring-aware machine learning demand forecasting, three-policy preparation optimization, cost simulation, manager overrides, and PDF/Excel/CSV reporting for college canteens.

## Key Features

- **Role-Based Authentication & Security**: PBKDF2/scrypt password hashing (`werkzeug.security`), HTTP-only session cookies, CSRF verification on all state-changing routes, parameterized SQLite queries, audit logging, and atomic SQLite backups. No hardcoded passwords or static secrets.
- **Executive Dashboard**: 9 real-time KPIs and 6 interactive Chart.js visualizations with date and menu-item filters plus clear data provenance badges (`synthetic_labelled`, `spot_count_observed`, `manual_approved`).
- **Menu Management**: Full CRUD with selling price, unit preparation cost, shelf-life hours, perishability level (`low`/`medium`/`high`), minimum prep batch, and hard food-safety `max_safe_prep_qty` bounds.
- **Daily Sales & Inventory Validation**: Enforces `Prepared = Sold + Leftover` when no other disposal is documented (`other_disposal_units == 0`). Never silently alters raw records; preserves original `raw_payload_json` and maintains an immutable `data_cleaning_logs` audit trail alongside date-wise `inventory_records`.
- **Censoring-Aware Demand Forecasting**:
  - Compares **Moving Average Baseline**, **Seasonal Rolling Baseline**, **Linear Regression**, and **Random Forest Regression** using **strict chronological train/test splitting** (never random splitting).
  - Treats stock-out days (`stock_out_indicator == 1` or `sold == prepared` with `leftover == 0`) as **right-censored lower bounds** and estimates unconstrained demand using truncated-normal conditional expectation.
  - Reports MAE, RMSE, MAPE, censoring rate, per-item error, and 90% prediction intervals.
- **Smart Preparation Recommendations & Cost Simulation**:
  - Computes **Conservative**, **Balanced** (Newsvendor critical fractile), and **Availability** preparation quantities bounded by food-safety limits and shelf-life perishability.
  - Compares expected Food Waste Cost (`Leftover × Unit Prep Cost`), Lost Sales Cost (`Unfulfilled Demand × Shortage Penalty`), Total Expected Cost, and savings vs. a naive +15% baseline over an explicit time horizon.
- **Events Calendar & Manager Overrides**: Adding or cancelling campus events (festivals, exams, sports, holidays, canteen closures) automatically regenerates demand forecasts and recommendations. Manager overrides are logged with original prediction, system recommendation, delta, reason, timestamp, and manager name.
- **Downloadable Reports**: Export formatted **PDF** (with embedded Matplotlib charts), multi-sheet **Excel (.xlsx)**, and **CSV** reports.

## Setup & Execution (VS Code / Local Windows & Linux)

1. **Navigate to the project folder**:
   ```powershell
   cd "d:\Smart Canteen Food Waste\smart_canteen_food_waste_planner"
   ```

2. **Create and activate virtual environment** (already created in `.venv`):
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```

3. **Configure environment variables (optional)**:
   Copy `.env.example` to `.env` and set a custom `SECRET_KEY` (if omitted, a cryptographically random key is generated at runtime in `logs/.runtime_secret_key`).

4. **Run the application**:
   ```powershell
   python app.py
   ```
   Open **http://127.0.0.1:5000** in your browser.
   - On first launch (when the `users` table is empty), you will be directed to `/setup` to create your initial Administrator (and optional Manager) account.
   - After signing in, open **Dataset Management** (`/dataset`) and click **Load 5-Week Sample Dataset + 2-Day Spot Counts** to populate clearly labelled synthetic training data + validation spot counts and train all 4 models.

## Running Automated & Acceptance Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests -v
```

Tests verify:
- **AT-01**: Stock-out censored demand is not treated as unconstrained demand.
- **AT-02**: Cancelling a planned event updates preparation recommendations.
- **AT-03**: Changing shortage penalty updates recommended quantities and simulated expected cost trade-offs.
- Daily sales `Prepared = Sold + Leftover` validation (with and without documented other disposal), raw record preservation, duplicate & missing-field detection, canteen closure days, food-safety limits, insufficient history fallback, RBAC, and PDF/XLSX/CSV report generation.
