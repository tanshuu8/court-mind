"""
CourtMind ML — preprocessing/cleaner.py
Cleans and validates raw court case DataFrames using Pandas + NumPy.
"""

import os
from typing import Any, Dict, Optional
import numpy as np
import pandas as pd


class DataCleaner:
    """
    Preprocesses raw court case records for CourtMind dual-task ML.

    Pipeline:
    1. Parse date columns with pandas
    2. Clip & impute numeric fields using NumPy statistics
    3. Normalize categorical strings
    4. Derive computed columns (adjournment_rate, case_age_years)
    5. Drop duplicates and validate targets
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self.config = config or {}

    def clean(self, raw_data: pd.DataFrame) -> pd.DataFrame:
        """Full cleaning pipeline. Returns a clean DataFrame."""
        df = raw_data.copy()
        df = self._parse_dates(df)
        df = self._impute_numerics(df)
        df = self._normalize_categoricals(df)
        df = self._derive_columns(df)
        df = self._validate_targets(df)
        df = df.drop_duplicates(subset=["case_id"], keep="first") if "case_id" in df.columns else df
        print(f"[Cleaner] Done — {len(df):,} clean records, {df.shape[1]} columns.")
        return df

    # ------------------------------------------------------------------ #
    # Private helpers
    # ------------------------------------------------------------------ #

    def _parse_dates(self, df: pd.DataFrame) -> pd.DataFrame:
        for col in ["filing_date", "first_hearing_date", "disposal_date"]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce")
        return df

    def _impute_numerics(self, df: pd.DataFrame) -> pd.DataFrame:
        """Use NumPy median/zero imputation for each numeric field."""
        defaults: Dict[str, Any] = {
            "elapsed_days": 90,
            "number_of_hearings": 1,
            "number_of_adjournments": 0,
            "judge_transfer_count": 0,
            "total_duration_days": 365,
            "remaining_duration_days": 180,
            "female_petitioner": 0,
            "female_defendant": 0,
        }
        for col, fallback in defaults.items():
            if col in df.columns:
                series = pd.to_numeric(df[col], errors="coerce")
                # Use column median if available, else fallback
                median_val = float(np.nanmedian(series.dropna())) if series.notna().any() else fallback
                df[col] = series.fillna(median_val).clip(lower=0)
        return df

    def _normalize_categoricals(self, df: pd.DataFrame) -> pd.DataFrame:
        for col in ["court_type", "state_name", "district_name", "case_type", "acts_sections"]:
            if col in df.columns:
                df[col] = df[col].astype(str).str.strip().str.title().fillna("Unknown")
        return df

    def _derive_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        """Compute derived / enriched columns."""
        hearings = df["number_of_hearings"].clip(lower=1) if "number_of_hearings" in df.columns else 1
        adjournments = df["number_of_adjournments"] if "number_of_adjournments" in df.columns else 0
        df["adjournment_rate"] = (adjournments / hearings).clip(0.0, 1.0)

        if "total_duration_days" in df.columns:
            df["case_age_years"] = (df["total_duration_days"] / 365.25).round(2)
        return df

    def _validate_targets(self, df: pd.DataFrame) -> pd.DataFrame:
        if "target_delay_risk" in df.columns:
            df["target_delay_risk"] = (
                pd.to_numeric(df["target_delay_risk"], errors="coerce")
                .fillna(1)
                .astype(int)
                .clip(0, 2)
            )
        if "remaining_duration_days" in df.columns:
            df["remaining_duration_days"] = (
                pd.to_numeric(df["remaining_duration_days"], errors="coerce")
                .fillna(120.0)
                .clip(lower=1.0)
            )
        return df

    def save(self, df: pd.DataFrame, output_path: str) -> None:
        """Saves processed DataFrame to CSV."""
        os.makedirs(os.path.dirname(output_path), exist_ok=True)
        df.to_csv(output_path, index=False)
        print(f"[Cleaner] Saved processed data -> {output_path}")
