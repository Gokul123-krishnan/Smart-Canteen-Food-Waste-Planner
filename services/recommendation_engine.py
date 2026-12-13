import math
from typing import Any


def _norm_ppf(p: float) -> float:
    """Inverse standard normal CDF (Acklam's rational approximation)."""
    p = min(max(p, 1e-4), 1.0 - 1e-4)
    a = [
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    ]
    b = [
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    ]
    c = [
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    ]
    d = [
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    ]
    p_low = 0.02425
    p_high = 1.0 - p_low
    if p < p_low:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )
    if p <= p_high:
        q = p - 0.5
        r = q * q
        return (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
        ) / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    q = math.sqrt(-2.0 * math.log(1.0 - p))
    return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
        (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
    )


PERISHABILITY_DAMPING = {"low": 1.0, "medium": 0.92, "high": 0.80}


def recommend_preparation_quantities(
    predicted_demand: float,
    uncertainty_std: float,
    item_info: dict[str, Any],
    shortage_penalty: float,
    waste_cost_multiplier: float = 1.0,
    perishability_holding_factor: float = 1.0,
    is_closure_day: bool = False,
    active_events: list[str] | None = None,
    censored_adjusted: bool = False,
) -> dict[str, Any]:
    """Compute Conservative, Balanced, and Availability preparation quantities.

    Respects food-safety maximum limits, shelf-life perishability, minimum batch size,
    and canteen closures.
    """
    min_qty = int(item_info.get("min_prep_qty", 0))
    max_safe = int(item_info.get("max_safe_prep_qty", 500))
    availability_status = str(item_info.get("availability_status", "available")).lower()
    perishability = str(item_info.get("perishability_level", "medium")).lower()
    shelf_life = float(item_info.get("shelf_life_hours", 6.0))
    unit_prep_cost = max(0.01, float(item_info.get("unit_prep_cost", 15.0)) * waste_cost_multiplier)

    if is_closure_day or availability_status != "available":
        reason = (
            "Canteen closure event scheduled on this date — preparation set to 0."
            if is_closure_day
            else f"Item status is '{availability_status}' — preparation set to 0."
        )
        return {
            "conservative": 0,
            "balanced": 0,
            "availability": 0,
            "critical_fractile": 0.0,
            "capped_by_safety": False,
            "explanations": {
                "conservative": reason,
                "balanced": reason,
                "availability": reason,
            },
        }

    # Effective waste cost increases with high perishability & short shelf life
    shelf_penalty_factor = 1.25 if shelf_life <= 4.0 else (1.10 if shelf_life <= 8.0 else 1.0)
    effective_waste_cost = unit_prep_cost * shelf_penalty_factor * perishability_holding_factor
    eff_shortage = max(0.0, float(shortage_penalty))

    # Newsvendor critical fractile: Cs / (Cs + Cw)
    raw_fractile = eff_shortage / max(eff_shortage + effective_waste_cost, 1e-6)
    damping = PERISHABILITY_DAMPING.get(perishability, 0.92)
    adj_fractile = min(max(raw_fractile * damping, 0.12), 0.94)

    # Three distinct service-level quantiles anchored around critical fractile
    cons_quantile = min(max(adj_fractile * 0.65, 0.15), 0.48)
    bal_quantile = adj_fractile
    avail_quantile = min(max(adj_fractile + 0.22, 0.72), 0.96)
    if perishability == "high" or shelf_life <= 4.0:
        avail_quantile = min(avail_quantile, 0.86)

    sigma = max(1.0, float(uncertainty_std))
    raw_cons = predicted_demand + _norm_ppf(cons_quantile) * sigma
    raw_bal = predicted_demand + _norm_ppf(bal_quantile) * sigma
    raw_avail = predicted_demand + _norm_ppf(avail_quantile) * sigma

    def _clamp(val: float) -> tuple[int, bool]:
        rounded = int(round(max(0.0, val)))
        capped = rounded > max_safe
        clamped = max(min_qty, min(max_safe, rounded))
        return clamped, capped

    qty_cons, cap_c = _clamp(raw_cons)
    qty_bal, cap_b = _clamp(raw_bal)
    qty_avail, cap_a = _clamp(raw_avail)

    # Enforce monotonic ordering conservative <= balanced <= availability
    qty_bal = max(qty_cons, qty_bal)
    qty_avail = max(qty_bal, qty_avail)

    event_note = (
        f" Event context: {', '.join(active_events)}."
        if active_events
        else " Normal operating day (no active special events)."
    )
    cens_note = " Censoring uplift applied for prior stock-out days." if censored_adjusted else ""
    safety_note = f" Bounded by food-safety limit [{min_qty}, {max_safe}] and {shelf_life:.1f}h shelf life."

    explanations = {
        "conservative": (
            f"Conservative ({qty_cons} units): Targets {cons_quantile*100:.0f}th demand percentile "
            f"below forecast ({predicted_demand:.1f}) to minimize leftover waste under {perishability} perishability."
            + safety_note
            + event_note
        ),
        "balanced": (
            f"Balanced ({qty_bal} units): Optimizes waste vs. shortage trade-off using critical fractile "
            f"p*={adj_fractile:.2f} (shortage penalty {eff_shortage:.1f} vs. effective waste cost {effective_waste_cost:.1f})."
            + cens_note
            + safety_note
            + event_note
        ),
        "availability": (
            f"Availability ({qty_avail} units): Buffers +{max(0, qty_avail - int(round(predicted_demand)))} units "
            f"at {avail_quantile*100:.0f}th percentile to prevent stock-outs."
            + (" Safety-capped at max_safe_prep_qty." if cap_a else "")
            + safety_note
            + event_note
        ),
    }

    return {
        "conservative": qty_cons,
        "balanced": qty_bal,
        "availability": qty_avail,
        "critical_fractile": round(adj_fractile, 4),
        "capped_by_safety": bool(cap_c or cap_b or cap_a),
        "explanations": explanations,
    }
