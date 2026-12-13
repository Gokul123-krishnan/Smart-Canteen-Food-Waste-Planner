from routes.auth import auth_bp
from routes.dashboard import dashboard_bp
from routes.menu import menu_bp
from routes.sales import sales_bp
from routes.inventory import inventory_bp
from routes.forecasting import forecasting_bp
from routes.analytics import analytics_bp
from routes.events import events_bp
from routes.reports import reports_bp
from routes.settings import settings_bp

ALL_BLUEPRINTS = [
    auth_bp,
    dashboard_bp,
    menu_bp,
    sales_bp,
    inventory_bp,
    forecasting_bp,
    analytics_bp,
    events_bp,
    reports_bp,
    settings_bp,
]
