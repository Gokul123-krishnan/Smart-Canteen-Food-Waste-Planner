import csv
import io
import os
import sqlite3
from datetime import datetime, timezone
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Image as RLImage, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from services.cost_simulator import simulate_policies
from services.forecast import generate_forecasts_for_date


def collect_report_bundle(
    conn: sqlite3.Connection,
    saved_models_dir: str,
    start_date: str | None = None,
    end_date: str | None = None,
) -> dict[str, Any]:
    """Assemble sales, waste, forecasts, model metrics, cost simulation, and overrides."""
    where_clauses = []
    params: list[Any] = []
    if start_date:
        where_clauses.append("ds.service_date >= ?")
        params.append(start_date)
    if end_date:
        where_clauses.append("ds.service_date <= ?")
        params.append(end_date)
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    sales_rows = [
        dict(r)
        for r in conn.execute(
            f"""
            SELECT ds.*, mi.item_name, mi.category, mi.selling_price, mi.unit_prep_cost,
                   (ds.leftover_units * mi.unit_prep_cost) AS waste_cost
            FROM daily_sales ds
            JOIN menu_items mi ON ds.item_id = mi.item_id
            {where_sql}
            ORDER BY ds.service_date DESC, ds.meal_slot, ds.item_id
            """,
            params,
        ).fetchall()
    ]

    forecasts_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT f.*, mi.item_name, mi.selling_price, mi.unit_prep_cost, mi.max_safe_prep_qty
            FROM forecasts f
            JOIN menu_items mi ON f.item_id = mi.item_id
            ORDER BY f.forecast_date DESC, f.meal_slot, f.item_id
            LIMIT 200
            """
        ).fetchall()
    ]

    if not forecasts_rows:
        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        gen = generate_forecasts_for_date(conn, saved_models_dir, today_str, persist=False)
        forecasts_rows = gen.get("forecasts", [])

    metrics_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM model_metrics
            WHERE eval_scope = 'overall'
            ORDER BY created_at DESC LIMIT 20
            """
        ).fetchall()
    ]

    overrides_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT mo.*, mi.item_name
            FROM manager_overrides mo
            JOIN menu_items mi ON mo.item_id = mi.item_id
            ORDER BY mo.created_at DESC LIMIT 100
            """
        ).fetchall()
    ]

    total_prepared = sum(int(r["units_prepared"]) for r in sales_rows)
    total_sold = sum(int(r["units_sold"]) for r in sales_rows)
    total_leftover = sum(int(r["leftover_units"]) for r in sales_rows)
    total_waste_cost = round(sum(float(r["waste_cost"]) for r in sales_rows), 2)
    waste_pct = round((total_leftover / total_prepared) * 100.0, 2) if total_prepared > 0 else 0.0
    stockout_days = sum(1 for r in sales_rows if int(r["stock_out_indicator"]) == 1)

    sim_result = simulate_policies(forecasts_rows[:30], horizon_days=7) if forecasts_rows else {
        "comparison_table": [],
        "recommended_policy": "balanced",
        "assumptions": {},
    }

    return {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "start_date": start_date or "All",
        "end_date": end_date or "All",
        "kpis": {
            "total_records": len(sales_rows),
            "total_prepared": total_prepared,
            "total_sold": total_sold,
            "total_leftover": total_leftover,
            "waste_percentage": waste_pct,
            "total_waste_cost": total_waste_cost,
            "stockout_records": stockout_days,
        },
        "sales": sales_rows,
        "forecasts": forecasts_rows,
        "metrics": metrics_rows,
        "overrides": overrides_rows,
        "simulation": sim_result,
    }


def export_csv_report(bundle: dict[str, Any]) -> bytes:
    """Export comprehensive CSV report combining sales, waste, and forecasts."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Smart Canteen Food Waste Planner - Summary Report", bundle["generated_at"]])
    writer.writerow(["Date Range", f"{bundle['start_date']} to {bundle['end_date']}"])
    writer.writerow([])
    writer.writerow(["KPI", "Value"])
    for k, v in bundle["kpis"].items():
        writer.writerow([k, v])

    writer.writerow([])
    writer.writerow([
        "service_date", "meal_slot", "item_id", "item_name", "units_prepared",
        "units_sold", "leftover_units", "waste_cost", "stock_out_indicator",
        "day_type", "event_flag", "data_source", "validation_status",
    ])
    for r in bundle["sales"]:
        writer.writerow([
            r["service_date"], r["meal_slot"], r["item_id"], r["item_name"],
            r["units_prepared"], r["units_sold"], r["leftover_units"],
            round(float(r["waste_cost"]), 2), r["stock_out_indicator"],
            r["day_type"], r["event_flag"], r["data_source"], r["validation_status"],
        ])

    writer.writerow([])
    writer.writerow([
        "forecast_date", "meal_slot", "item_id", "item_name", "model_name",
        "predicted_demand", "lower_bound", "upper_bound",
        "recommended_conservative", "recommended_balanced", "recommended_availability",
    ])
    for f in bundle["forecasts"]:
        writer.writerow([
            f.get("forecast_date"), f.get("meal_slot"), f.get("item_id"), f.get("item_name"),
            f.get("model_name"), f.get("predicted_demand"), f.get("lower_bound"), f.get("upper_bound"),
            f.get("recommended_conservative"), f.get("recommended_balanced"), f.get("recommended_availability"),
        ])

    writer.writerow([])
    writer.writerow([
        "override_date", "meal_slot", "item_id", "item_name", "original_predicted_qty",
        "system_recommended_qty", "selected_policy", "manager_approved_qty",
        "delta_from_recommendation", "override_reason", "manager_name",
    ])
    for o in bundle["overrides"]:
        writer.writerow([
            o["override_date"], o["meal_slot"], o["item_id"], o["item_name"],
            o["original_predicted_qty"], o["system_recommended_qty"], o["selected_policy"],
            o["manager_approved_qty"], o["delta_from_recommendation"],
            o["override_reason"], o["manager_name"],
        ])

    return buf.getvalue().encode("utf-8")


def export_excel_report(bundle: dict[str, Any]) -> bytes:
    """Export multi-sheet formatted Excel workbook."""
    wb = Workbook()
    header_fill = PatternFill(start_color="0F172A", end_color="0F172A", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)

    def _style_header(ws):
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal="center")

    # Sheet 1: Summary KPIs
    ws1 = wb.active
    ws1.title = "Summary KPIs"
    ws1.append(["Metric", "Value"])
    _style_header(ws1)
    ws1.append(["Generated At", bundle["generated_at"]])
    ws1.append(["Filter Range", f"{bundle['start_date']} to {bundle['end_date']}"])
    for k, v in bundle["kpis"].items():
        ws1.append([k.replace("_", " ").title(), v])

    # Sheet 2: Daily Sales & Waste
    ws2 = wb.create_sheet("Daily Sales & Waste")
    ws2.append([
        "Date", "Slot", "Item ID", "Item Name", "Prepared", "Sold",
        "Leftover", "Waste Cost", "Stock-Out", "Day Type", "Source",
    ])
    _style_header(ws2)
    for r in bundle["sales"]:
        ws2.append([
            r["service_date"], r["meal_slot"], r["item_id"], r["item_name"],
            r["units_prepared"], r["units_sold"], r["leftover_units"],
            round(float(r["waste_cost"]), 2), r["stock_out_indicator"],
            r["day_type"], r["data_source"],
        ])

    # Sheet 3: Forecasts
    ws3 = wb.create_sheet("Demand Forecasts")
    ws3.append([
        "Forecast Date", "Slot", "Item ID", "Item Name", "Model",
        "Predicted", "Lower", "Upper", "Conservative", "Balanced", "Availability",
    ])
    _style_header(ws3)
    for f in bundle["forecasts"]:
        ws3.append([
            f.get("forecast_date"), f.get("meal_slot"), f.get("item_id"), f.get("item_name"),
            f.get("model_name"), f.get("predicted_demand"), f.get("lower_bound"), f.get("upper_bound"),
            f.get("recommended_conservative"), f.get("recommended_balanced"), f.get("recommended_availability"),
        ])

    # Sheet 4: Cost Simulation
    ws4 = wb.create_sheet("Cost Comparison")
    ws4.append([
        "Policy", "Total Prepared", "Exp Leftover", "Exp Stockouts",
        "Waste Cost", "Lost Sales Cost", "Total Expected Cost", "Savings vs Naive",
    ])
    _style_header(ws4)
    for c in bundle["simulation"].get("comparison_table", []):
        ws4.append([
            c["label"], c["total_prepared_qty"], c["expected_leftover_qty"],
            c["expected_stockout_qty"], c["expected_waste_cost"],
            c["expected_lost_sales_cost"], c["expected_total_cost"], c["cost_savings_vs_naive"],
        ])

    # Sheet 5: Model Accuracy & Overrides
    ws5 = wb.create_sheet("Model Metrics")
    ws5.append(["Version", "Model", "MAE", "RMSE", "MAPE (%)", "Censoring Rate", "Active"])
    _style_header(ws5)
    for m in bundle["metrics"]:
        ws5.append([
            m["model_version"], m["model_name"], m["mae"], m["rmse"],
            m["mape"], m["censoring_rate"], "Yes" if m["is_active"] else "No",
        ])

    ws6 = wb.create_sheet("Manager Overrides")
    ws6.append([
        "Date", "Slot", "Item", "Predicted", "Recommended", "Policy",
        "Approved", "Delta", "Reason", "Manager",
    ])
    _style_header(ws6)
    for o in bundle["overrides"]:
        ws6.append([
            o["override_date"], o["meal_slot"], o["item_name"],
            o["original_predicted_qty"], o["system_recommended_qty"], o["selected_policy"],
            o["manager_approved_qty"], o["delta_from_recommendation"],
            o["override_reason"], o["manager_name"],
        ])

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_pdf_report(bundle: dict[str, Any], charts_dir: str) -> bytes:
    """Generate a PDF executive report with embedded Matplotlib charts and tables."""
    os.makedirs(charts_dir, exist_ok=True)
    chart_buf = io.BytesIO()

    # Build a 2-panel Matplotlib summary figure (daily waste trend + top wasted items)
    fig, axes = plt.subplots(1, 2, figsize=(9.5, 3.6), dpi=130)
    sales = bundle["sales"]

    if sales:
        by_date: dict[str, int] = {}
        by_item: dict[str, float] = {}
        for r in sales:
            by_date[r["service_date"]] = by_date.get(r["service_date"], 0) + int(r["leftover_units"])
            by_item[r["item_name"]] = by_item.get(r["item_name"], 0.0) + float(r["waste_cost"])

        dates_sorted = sorted(by_date.keys())[-14:]
        axes[0].plot(dates_sorted, [by_date[d] for d in dates_sorted], marker="o", color="#06b6d4", linewidth=2)
        axes[0].set_title("Recent Daily Leftover Units", fontsize=10, fontweight="bold", color="#0f172a")
        axes[0].tick_params(axis="x", rotation=45, labelsize=7)
        axes[0].grid(alpha=0.25)

        top_items = sorted(by_item.items(), key=lambda x: x[1], reverse=True)[:6]
        axes[1].barh([x[0][:18] for x in reversed(top_items)], [x[1] for x in reversed(top_items)], color="#0f172a")
        axes[1].set_title("Top Waste Cost by Item", fontsize=10, fontweight="bold", color="#0f172a")
        axes[1].tick_params(axis="y", labelsize=8)
        axes[1].grid(axis="x", alpha=0.25)
    else:
        axes[0].text(0.5, 0.5, "No Sales Data", ha="center", va="center")
        axes[1].text(0.5, 0.5, "No Waste Data", ha="center", va="center")

    plt.tight_layout()
    fig.savefig(chart_buf, format="png")
    plt.close(fig)
    chart_buf.seek(0)

    pdf_buf = io.BytesIO()
    doc = SimpleDocTemplate(pdf_buf, pagesize=letter, topMargin=36, bottomMargin=36)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("Smart Canteen Food Waste Planner - Executive Report", styles["Title"]),
        Paragraph(
            f"Generated: {bundle['generated_at']} | Date Filter: {bundle['start_date']} to {bundle['end_date']}",
            styles["Normal"],
        ),
        Spacer(1, 12),
    ]

    kpis = bundle["kpis"]
    kpi_data = [
        ["Metric", "Value", "Metric", "Value"],
        ["Total Prepared Units", str(kpis["total_prepared"]), "Total Sold Units", str(kpis["total_sold"])],
        ["Total Leftover Units", str(kpis["total_leftover"]), "Waste Percentage", f"{kpis['waste_percentage']}%"],
        ["Estimated Waste Cost", f"{kpis['total_waste_cost']:.2f}", "Stock-Out Records", str(kpis["stockout_records"])],
    ]
    kpi_table = Table(kpi_data, colWidths=[140, 100, 140, 100])
    kpi_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
    ]))
    story.append(kpi_table)
    story.append(Spacer(1, 14))

    story.append(RLImage(chart_buf, width=520, height=195))
    story.append(Spacer(1, 14))

    sim_rows = bundle["simulation"].get("comparison_table", [])
    if sim_rows:
        story.append(Paragraph("Three-Policy Cost Simulation (7-Day Horizon)", styles["Heading2"]))
        sim_data = [["Policy", "Exp Leftover", "Exp Stockout", "Waste Cost", "Lost Sales", "Total Cost"]]
        for c in sim_rows:
            sim_data.append([
                c["label"],
                str(c["expected_leftover_qty"]),
                str(c["expected_stockout_qty"]),
                f"{c['expected_waste_cost']:.2f}",
                f"{c['expected_lost_sales_cost']:.2f}",
                f"{c['expected_total_cost']:.2f}",
            ])
        t_sim = Table(sim_data, colWidths=[110, 75, 75, 80, 80, 80])
        t_sim.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0891b2")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ]))
        story.append(t_sim)
        story.append(Spacer(1, 12))

    if bundle["metrics"]:
        story.append(Paragraph("Chronological Model Performance", styles["Heading2"]))
        m_data = [["Model", "MAE", "RMSE", "MAPE %", "Censoring %", "Active"]]
        for m in bundle["metrics"][:4]:
            m_data.append([
                m["model_name"],
                str(m["mae"] if m["mae"] is not None else "N/A"),
                str(m["rmse"] if m["rmse"] is not None else "N/A"),
                str(m["mape"] if m["mape"] is not None else "N/A"),
                f"{(m['censoring_rate'] or 0) * 100:.1f}%",
                "Yes" if m["is_active"] else "No",
            ])
        t_m = Table(m_data, colWidths=[130, 70, 70, 75, 85, 70])
        t_m.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ]))
        story.append(t_m)
        story.append(Spacer(1, 12))

    if bundle["overrides"]:
        story.append(Paragraph("Recent Manager Overrides", styles["Heading2"]))
        o_data = [["Date", "Item", "Recommended", "Approved", "Delta", "Reason"]]
        for o in bundle["overrides"][:10]:
            o_data.append([
                o["override_date"],
                o["item_name"][:20],
                str(o["system_recommended_qty"]),
                str(o["manager_approved_qty"]),
                str(o["delta_from_recommendation"]),
                o["override_reason"][:28],
            ])
        t_o = Table(o_data, colWidths=[70, 100, 75, 65, 50, 140])
        t_o.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ]))
        story.append(t_o)

    doc.build(story)
    return pdf_buf.getvalue()
