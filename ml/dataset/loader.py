"""
CourtMind ML — dataset/loader.py
Loads and validates the historical Indian court cases CSV dataset.
"""

import os
import pandas as pd
import numpy as np

DATASET_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CSV = os.path.join(DATASET_DIR, "court_cases_large.csv")

REQUIRED_COLUMNS = [
    "case_id",
    "court_type",
    "case_type",
    "filing_date",
    "first_hearing_date",
    "elapsed_days",
    "number_of_hearings",
    "number_of_adjournments",
    "judge_transfer_count",
    "acts_sections",
    "total_duration_days",
    "remaining_duration_days",
    "target_delay_risk",
    "target_delay_label",
]


def load_dataset(csv_path: str = DEFAULT_CSV) -> pd.DataFrame:
    """
    Loads the historical court cases CSV into a DataFrame.

    Args:
        csv_path: Path to the CSV file. Defaults to dataset/court_cases_large.csv.

    Returns:
        Raw pandas DataFrame.

    Raises:
        FileNotFoundError: If the CSV is missing.
        ValueError: If required columns are absent.
    """
    if not os.path.exists(csv_path):
        raise FileNotFoundError(
            f"Dataset not found at: {csv_path}\n"
            "Run ml/data/generate_court_dataset.py to create it."
        )

    df = pd.read_csv(csv_path)

    missing = [c for c in REQUIRED_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"Dataset missing required columns: {missing}")

    print(f"[Dataset] Loaded {len(df):,} cases from {os.path.basename(csv_path)}")
    print(f"[Dataset] Columns ({len(df.columns)}): {list(df.columns)}")
    return df


def dataset_summary(df: pd.DataFrame) -> None:
    """Prints a quick statistical overview of the loaded dataset."""
    print("\n--- DATASET SUMMARY ---")
    print(f"Total Records:  {len(df):,}")
    print(f"Date Range:     {df['filing_date'].min()}  to  {df['filing_date'].max()}")
    print(f"\nDelay Risk Distribution:")
    dist = df["target_delay_label"].value_counts(normalize=True) * 100
    for label, pct in dist.items():
        print(f"  {label:6s}: {pct:.1f}%")
    print(f"\nRemaining Duration (days):")
    print(df["remaining_duration_days"].describe().round(1).to_string())
    print("-" * 25)
