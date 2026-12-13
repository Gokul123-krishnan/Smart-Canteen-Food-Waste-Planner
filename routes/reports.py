import io
from flask import Blueprint, current_app, g, jsonify, render_template, request, send_file
from database import get_db, log_audit
from routes.auth import login_required
from services.report_generator import (
    collect_report_bundle,
    export_csv_report,
    export_excel_report,
    export_pdf_report,
)

reports_bp = Blueprint("reports", __name__)


@reports_bp.route("/reports")
@login_required
def reports_page():
    return render_template("reports.html", active_page="reports")


@reports_bp.route("/api/reports/preview")
@login_required
def api_report_preview():
    conn = get_db()
    start_date = request.args.get("start_date", "").strip() or None
    end_date = request.args.get("end_date", "").strip() or None
    bundle = collect_report_bundle(
        conn, current_app.config["SAVED_MODELS_DIR"], start_date, end_date
    )
    return jsonify(
        {
            "generated_at": bundle["generated_at"],
            "kpis": bundle["kpis"],
            "sales_count": len(bundle["sales"]),
            "forecasts_count": len(bundle["forecasts"]),
            "overrides_count": len(bundle["overrides"]),
            "simulation": bundle["simulation"],
            "metrics": bundle["metrics"][:4],
        }
    )


@reports_bp.route("/reports/download/<fmt>")
@login_required
def download_report(fmt: str):
    conn = get_db()
    start_date = request.args.get("start_date", "").strip() or None
    end_date = request.args.get("end_date", "").strip() or None
    bundle = collect_report_bundle(
        conn, current_app.config["SAVED_MODELS_DIR"], start_date, end_date
    )
    fmt_lower = fmt.lower()

    if fmt_lower == "csv":
        payload = export_csv_report(bundle)
        mimetype = "text/csv"
        filename = "smart_canteen_report.csv"
    elif fmt_lower in ("xlsx", "excel"):
        payload = export_excel_report(bundle)
        mimetype = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = "smart_canteen_report.xlsx"
    elif fmt_lower == "pdf":
        payload = export_pdf_report(bundle, current_app.config["REPORTS_DIR"])
        mimetype = "application/pdf"
        filename = "smart_canteen_report.pdf"
    else:
        return jsonify({"error": "Unsupported format. Choose pdf, xlsx, or csv."}), 400

    log_audit(conn, "download_report", "reports", fmt_lower, f"range={start_date}..{end_date}", g.user["id"], g.user["username"])
    conn.commit()
    return send_file(
        io.BytesIO(payload),
        mimetype=mimetype,
        as_attachment=True,
        download_name=filename,
    )
