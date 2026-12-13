from typing import Any
import numpy as np
import pandas as pd


class MovingAverageBaseline:
    """Rolling moving average baseline grouped by (item_id, meal_slot)."""

    def __init__(self, window: int = 7):
        self.window = window
        self.item_slot_means: dict[tuple[str, str], float] = {}
        self.item_means: dict[str, float] = {}
        self.global_mean: float = 20.0

    def fit(self, train_df: pd.DataFrame, target_col: str = "unconstrained_demand") -> "MovingAverageBaseline":
        if train_df.empty:
            return self
        non_closure = train_df[train_df["day_type"] != "closure"]
        src = non_closure if not non_closure.empty else train_df
        self.global_mean = float(src[target_col].mean())

        for item_id, grp in src.groupby("item_id"):
            self.item_means[str(item_id)] = float(grp[target_col].tail(self.window).mean())

        for (item_id, slot), grp in src.groupby(["item_id", "meal_slot"]):
            self.item_slot_means[(str(item_id), str(slot))] = float(
                grp[target_col].tail(self.window).mean()
            )
        return self

    def predict_one(self, item_id: str, meal_slot: str, is_closure: int = 0) -> float:
        if is_closure == 1:
            return 0.0
        if (item_id, meal_slot) in self.item_slot_means:
            return max(0.0, self.item_slot_means[(item_id, meal_slot)])
        if item_id in self.item_means:
            return max(0.0, self.item_means[item_id])
        return max(0.0, self.global_mean)

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        preds = [
            self.predict_one(
                str(r["item_id"]),
                str(r["meal_slot"]),
                1 if str(r.get("day_type", "")) == "closure" else 0,
            )
            for _, r in df.iterrows()
        ]
        return np.array(preds, dtype=float)


class SeasonalRollingBaseline:
    """Day-of-week + meal-slot seasonal baseline with recency-weighted fallback."""

    def __init__(self):
        self.dow_means: dict[tuple[str, str, int], float] = {}
        self.slot_means: dict[tuple[str, str], float] = {}
        self.event_uplift: float = 1.15
        self.global_mean: float = 20.0

    def fit(self, train_df: pd.DataFrame, target_col: str = "unconstrained_demand") -> "SeasonalRollingBaseline":
        if train_df.empty:
            return self
        work = train_df.copy()
        work["_dow"] = pd.to_datetime(work["service_date"]).dt.day_of_week
        non_closure = work[work["day_type"] != "closure"]
        src = non_closure if not non_closure.empty else work

        self.global_mean = float(src[target_col].mean())
        for (item_id, slot), grp in src.groupby(["item_id", "meal_slot"]):
            self.slot_means[(str(item_id), str(slot))] = float(grp[target_col].tail(14).mean())
        for (item_id, slot, dow), grp in src.groupby(["item_id", "meal_slot", "_dow"]):
            self.dow_means[(str(item_id), str(slot), int(dow))] = float(grp[target_col].mean())

        normal_mean = src[src["event_flag"] == 0][target_col].mean()
        event_mean = src[src["event_flag"] == 1][target_col].mean()
        if pd.notna(normal_mean) and pd.notna(event_mean) and normal_mean > 0:
            self.event_uplift = float(np.clip(event_mean / normal_mean, 0.85, 1.80))
        return self

    def predict_one(
        self,
        item_id: str,
        meal_slot: str,
        day_of_week: int,
        event_flag: int = 0,
        is_closure: int = 0,
    ) -> float:
        if is_closure == 1:
            return 0.0
        base = self.dow_means.get(
            (item_id, meal_slot, int(day_of_week)),
            self.slot_means.get((item_id, meal_slot), self.global_mean),
        )
        if event_flag == 1:
            base *= self.event_uplift
        return max(0.0, float(base))

    def predict(self, df: pd.DataFrame) -> np.ndarray:
        dows = pd.to_datetime(df["service_date"]).dt.day_of_week
        preds = [
            self.predict_one(
                str(r["item_id"]),
                str(r["meal_slot"]),
                int(dow),
                int(r.get("event_flag", 0) or 0),
                1 if str(r.get("day_type", "")) == "closure" else 0,
            )
            for (_, r), dow in zip(df.iterrows(), dows)
        ]
        return np.array(preds, dtype=float)
