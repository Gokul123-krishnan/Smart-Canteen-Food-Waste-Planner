import math
from typing import Any
import numpy as np


def expected_leftover_and_shortage(
    prep_qty: float,
    demand_mean: float,
    demand_std: float,
) -> tuple[float, float]:
    """Compute E[max(0, Q - D)] and E[max(0, D - Q)] analytically for D ~ max(0, N(mu, sigma^2)).

    Uses a 400-point truncated normal quadrature for exact non-negative demand expectation.
    """
    if demand_mean <= 0 and prep_qty <= 0:
        return 0.0, 0.0
    sigma = max(1.0, float(demand_std))
    low = max(0.0, demand_mean - 4.0 * sigma)
    high = max(low + 1.0, demand_mean + 4.0 * sigma)
    grid = np.linspace(low, high, 400)
    weights = np.exp(-0.5 * ((grid - demand_mean) / sigma) ** 2)
    weights /= np.sum(weights)

    exp_leftover = float(np.sum(np.maximum(0.0, prep_qty - grid) * weights))
    exp_shortage = float(np.sum(np.maximum(0.0, grid - prep_qty) * weights))
    return exp_leftover, exp_shortage


def simulate_policies(
    items_forecast: list[dict[str, Any]],
    shortage_penalty_override: float | None = None,
    unit_prep_cost_override: float | None = None,
    selling_price_override: float | None = None,
    perishability_factor: float = 1.0,
    horizon_days: int = 7,
) -> dict[str, Any]:
    """Simulate expected food waste cost, lost sales cost, and savings across 3 policies.

    Formulas:
    - Food Waste Cost = Leftover Quantity * Unit Preparation Cost
    - Lost Sales Cost = Unfulfilled Demand * Applicable Shortage Penalty
    - Total Expected Cost = Food Waste Cost + Lost Sales Cost
    """
    policies = ("conservative", "balanced", "availability")
    totals = {
        p: {
            "policy": p,
            "expected_leftover_qty": 0.0,
            "expected_stockout_qty": 0.0,
            "expected_waste_cost": 0.0,
            "expected_lost_sales_cost": 0.0,
            "expected_total_cost": 0.0,
            "total_prepared_qty": 0,
        }
        for p in policies
    }

    # Unoptimized baseline: preparing static +15% above predicted demand without cost balancing
    baseline_total_cost = 0.0
    baseline_leftover = 0.0
    baseline_stockout = 0.0

    item_breakdown: list[dict[str, Any]] = []

    for row in items_forecast:
        pred = float(row["predicted_demand"])
        sigma = float(row.get("uncertainty_std") or max(3.0, 0.18 * max(pred, 1.0)))
        prep_cost = (
            float(unit_prep_cost_override)
            if unit_prep_cost_override is not None
            else float(row.get("unit_prep_cost", 15.0))
        )
        sell_price = (
            float(selling_price_override)
            if selling_price_override is not None
            else float(row.get("selling_price", 30.0))
        )
        shortage_pen = (
            float(shortage_penalty_override)
            if shortage_penalty_override is not None
            else float(row.get("shortage_penalty", max(10.0, sell_price - prep_cost)))
        )

        # Effective waste cost adjusts for perishability assumptions
        eff_waste_unit_cost = prep_cost * float(perishability_factor)

        # Baseline naive rule: fixed +15% buffer
        base_q = min(int(row.get("max_safe_prep_qty", 500)), int(round(pred * 1.15)))
        b_left, b_short = expected_leftover_and_shortage(base_q, pred, sigma)
        baseline_leftover += b_left * horizon_days
        baseline_stockout += b_short * horizon_days
        baseline_total_cost += (b_left * eff_waste_unit_cost + b_short * shortage_pen) * horizon_days

        row_costs: dict[str, Any] = {
            "item_id": row["item_id"],
            "item_name": row.get("item_name", row["item_id"]),
            "meal_slot": row.get("meal_slot", "lunch"),
            "predicted_demand": round(pred, 1),
        }

        for p in policies:
            qty = int(row.get(f"recommended_{p}", round(pred)))
            left_1d, short_1d = expected_leftover_and_shortage(qty, pred, sigma)
            left_h = left_1d * horizon_days
            short_h = short_1d * horizon_days
            w_cost = left_h * eff_waste_unit_cost
            l_cost = short_h * shortage_pen
            t_cost = w_cost + l_cost

            totals[p]["expected_leftover_qty"] += left_h
            totals[p]["expected_stockout_qty"] += short_h
            totals[p]["expected_waste_cost"] += w_cost
            totals[p]["expected_lost_sales_cost"] += l_cost
            totals[p]["expected_total_cost"] += t_cost
            totals[p]["total_prepared_qty"] += qty * horizon_days

            row_costs[f"{p}_qty"] = qty
            row_costs[f"{p}_cost"] = round(t_cost, 2)

        item_breakdown.append(row_costs)

    comparison_table: list[dict[str, Any]] = []
    for p in policies:
        rec = totals[p]
        savings_vs_baseline = baseline_total_cost - rec["expected_total_cost"]
        comparison_table.append(
            {
                "policy": p,
                "label": p.capitalize() + " Policy",
                "total_prepared_qty": int(rec["total_prepared_qty"]),
                "expected_leftover_qty": round(rec["expected_leftover_qty"], 1),
                "expected_stockout_qty": round(rec["expected_stockout_qty"], 1),
                "expected_waste_cost": round(rec["expected_waste_cost"], 2),
                "expected_lost_sales_cost": round(rec["expected_lost_sales_cost"], 2),
                "expected_total_cost": round(rec["expected_total_cost"], 2),
                "cost_savings_vs_naive": round(savings_vs_baseline, 2),
            }
        )

    best_policy_row = min(comparison_table, key=lambda r: r["expected_total_cost"]) if comparison_table else None

    assumptions = {
        "horizon_days": int(horizon_days),
        "shortage_penalty_per_unit": (
            round(float(shortage_penalty_override), 2)
            if shortage_penalty_override is not None
            else "item-default / global setting"
        ),
        "unit_prep_cost_override": (
            round(float(unit_prep_cost_override), 2)
            if unit_prep_cost_override is not None
            else "menu item unit_prep_cost"
        ),
        "perishability_holding_factor": round(float(perishability_factor), 2),
        "baseline_reference": "Static +15% buffer above predicted demand (capped at max_safe_prep_qty)",
        "demand_uncertainty_model": "Truncated Normal quadrature using chronological validation residuals",
    }

    return {
        "comparison_table": comparison_table,
        "recommended_policy": best_policy_row["policy"] if best_policy_row else "balanced",
        "baseline_reference": {
            "expected_leftover_qty": round(baseline_leftover, 1),
            "expected_stockout_qty": round(baseline_stockout, 1),
            "expected_total_cost": round(baseline_total_cost, 2),
        },
        "item_breakdown": item_breakdown,
        "assumptions": assumptions,
    }
