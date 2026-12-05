"""
CourtMind ML — features/engineer.py
Builds the numerical feature matrix (X) used by both the classifier and regressor.
Uses Pandas + NumPy; produces one-hot encoded categoricals.

IMPORTANT — Feature naming conventions (must stay consistent with saved models):
  - adjournment_rate  : ratio of adjournments to hearings (key name, never change)
  - Categorical dummies use pd.get_dummies which inherits the exact string values
    from the dataset. The DataCleaner normalises strings with .title(), so all
    categorical values are Title-Cased before dummies are created. This ensures
    the saved FeatureEngineer columns_ match what the model was trained on.
"""

from typing import List, Optional, Tuple
import numpy as np
import pandas as pd


class FeatureEngineer:
    """
    Transforms cleaned court case records into a numerical feature matrix.

    Engineered Features (24 total after one-hot expansion):
    - elapsed_days           : Days elapsed since filing (snapshot)
    - number_of_hearings     : Hearings held so far
    - number_of_adjournments : Adjournments granted so far
    - adjournment_rate       : adjournments / hearings  (computed, clipped 0-1)
    - hearing_cadence_days   : elapsed_days / hearings  (avg days per hearing)
    - days_to_first_hearing  : filing_date -> first_hearing_date delta
    - judge_transfer_count   : Bench reassignments
    - female_petitioner      : Binary gender flag (0/1)
    - female_defendant       : Binary gender flag (0/1)
    - acts_complexity        : 1.0 / 2.0 / 3.0 based on cited laws
    - court_type_*           : One-hot encoded court hierarchy (drop_first=True)
    - case_type_*            : One-hot encoded case category (drop_first=True)
    """

    def __init__(self, feature_list: Optional[List[str]] = None) -> None:
        self.feature_list = feature_list or []
        self.columns_: List[str] = []
        self.fitted_: bool = False

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def fit_transform(
        self, df: pd.DataFrame
    ) -> Tuple[pd.DataFrame, pd.Series, pd.Series]:
        """
        Fits the feature schema on df and returns (X, y_class, y_reg).

        y_class  -> target_delay_risk       (Priority 1: 0=Low, 1=Medium, 2=High)
        y_reg    -> remaining_duration_days  (Priority 2: continuous days)
        """
        X = self._build(df)
        self.columns_ = list(X.columns)
        self.fitted_ = True

        y_class = df["target_delay_risk"] if "target_delay_risk" in df.columns else None
        y_reg = df["remaining_duration_days"] if "remaining_duration_days" in df.columns else None

        print(
            f"[FeatureEngineer] Built {X.shape[0]:,} x {X.shape[1]} feature matrix."
        )
        print(f"[FeatureEngineer] Columns: {self.columns_}")
        return X, y_class, y_reg

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        """
        Transforms new unseen records using the fitted column schema.
        Unknown categorical values are safely mapped to all-zeros (via reindex).
        """
        if not self.fitted_:
            raise RuntimeError("Call fit_transform() before transform().")
        X = self._build(df)
        # reindex ensures exact column match to training schema;
        # any unseen one-hot dummy columns are filled with 0
        return X.reindex(columns=self.columns_, fill_value=0)

    # ------------------------------------------------------------------ #
    # Private builder
    # ------------------------------------------------------------------ #

    def _build(self, df: pd.DataFrame) -> pd.DataFrame:
        f = pd.DataFrame(index=df.index)

        # 1. Elapsed days since filing
        elapsed = pd.to_numeric(df.get("elapsed_days", 90), errors="coerce").fillna(90)
        f["elapsed_days"] = elapsed

        # 2. Number of hearings (clipped >= 1 to avoid division by zero)
        hearings = pd.to_numeric(
            df.get("number_of_hearings", 1), errors="coerce"
        ).fillna(1).clip(lower=1)
        f["number_of_hearings"] = hearings

        # 3. Adjournments + derived rate (always named "adjournment_rate")
        adj = pd.to_numeric(
            df.get("number_of_adjournments", 0), errors="coerce"
        ).fillna(0).clip(lower=0)
        f["number_of_adjournments"] = adj
        f["adjournment_rate"] = (adj / hearings).clip(0.0, 1.0)

        # 4. Hearing cadence: average days between hearings
        f["hearing_cadence_days"] = (elapsed / hearings).clip(7.0, 180.0)

        # 5. Days from filing to first hearing
        if "filing_date" in df.columns and "first_hearing_date" in df.columns:
            fd = pd.to_datetime(df["filing_date"], errors="coerce")
            fh = pd.to_datetime(df["first_hearing_date"], errors="coerce")
            f["days_to_first_hearing"] = (fh - fd).dt.days.fillna(21).clip(lower=1)
        else:
            f["days_to_first_hearing"] = 21

        # 6. Judge bench transfers
        f["judge_transfer_count"] = (
            pd.to_numeric(df.get("judge_transfer_count", 0), errors="coerce")
            .fillna(0)
            .clip(lower=0)
        )

        # 7. Gender flags
        f["female_petitioner"] = (
            pd.to_numeric(df.get("female_petitioner", 0), errors="coerce").fillna(0)
        )
        f["female_defendant"] = (
            pd.to_numeric(df.get("female_defendant", 0), errors="coerce").fillna(0)
        )

        # 8. Acts complexity score
        if "acts_sections" in df.columns:
            f["acts_complexity"] = df["acts_sections"].apply(self._complexity_score)
        else:
            f["acts_complexity"] = 1.0

        # 9. One-hot encode court_type and case_type
        # The DataCleaner applies .title() before this, so dummy names are Title-Cased.
        for cat in ["court_type", "case_type"]:
            if cat in df.columns:
                dummies = pd.get_dummies(df[cat], prefix=cat, drop_first=True, dtype=float)
                f = pd.concat([f, dummies], axis=1)

        return f

    @staticmethod
    def _complexity_score(text: str) -> float:
        """
        Scores the legal complexity of cited acts/sections.
        Returns 3.0 (high), 2.0 (medium), or 1.0 (low).

        3.0: Serious criminal offences, PMLA/money laundering, corruption, POCSO
        2.0: Commercial disputes, arbitration, negotiable instruments, writ/injunction, land
        1.0: Default / other civil/criminal matters
        """
        t = str(text).lower()
        if any(k in t for k in [
            "302", "murder", "corruption", "pocso", "376", "rape",
            "pmla", "money laundering", "prevention of money laundering",
            "bnss", "bharatiya nagarik",
        ]):
            return 3.0
        if any(k in t for k in [
            "arbitration", "commercial", "138", "injunction", "land",
            "ni act", "negotiable",
        ]):
            return 2.0
        return 1.0
