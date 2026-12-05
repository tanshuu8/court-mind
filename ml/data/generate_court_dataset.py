"""
CourtMind Dual-Target Dataset Generator.
Synthesizes 60,000 realistic Indian Court Cases aligned with:
- Priority 1: Case Delay Risk (Low, Medium, High)
- Priority 2: Remaining Duration (Days & Months remaining)
"""

import os
import random
from datetime import datetime, timedelta
import pandas as pd
import numpy as np

RAW_DIR = os.path.dirname(os.path.abspath(__file__))
RAW_DATA_PATH = os.path.join(RAW_DIR, "raw")
OUTPUT_FILE = os.path.join(RAW_DATA_PATH, "court_cases_large.csv")


def load_keys():
    """Load authentic Indian court metadata keys provided by user."""
    court_key_path = os.path.join(RAW_DATA_PATH, "cases_court_key.csv")

    courts = []
    if os.path.exists(court_key_path):
        df_court = pd.read_csv(court_key_path, nrows=5000)
        for _, row in df_court.iterrows():
            courts.append({
                "state_name": str(row.get("state_name", "Maharashtra")).strip(),
                "district_name": str(row.get("district_name", "Mumbai")).strip(),
                "court_name": str(row.get("court_name", "District Court")).strip(),
            })

    if not courts:
        courts = [
            {"state_name": "Telangana", "district_name": "Hyderabad", "court_name": "City Civil Court Hyderabad"},
            {"state_name": "Andhra Pradesh", "district_name": "Visakhapatnam", "court_name": "District Court Visakhapatnam"},
            {"state_name": "Maharashtra", "district_name": "Mumbai", "court_name": "City Sessions Court Mumbai"},
            {"state_name": "Delhi", "district_name": "New Delhi", "court_name": "Patiala House Court"},
            {"state_name": "Karnataka", "district_name": "Bengaluru", "court_name": "City Civil Court Bengaluru"},
        ]

    # Authentic Indian Case Types
    case_types = [
        {"name": "Original Suit (Civil Property)", "base_pace": 42, "base_hearings": 16, "risk_bias": 1.2},
        {"name": "Criminal Case (Warrant/Trial)", "base_pace": 35, "base_hearings": 20, "risk_bias": 1.3},
        {"name": "Bail Application (CrPC 439)", "base_pace": 12, "base_hearings": 4, "risk_bias": 0.4},
        {"name": "Negotiable Instruments Act (Cheque Bounce s.138)", "base_pace": 30, "base_hearings": 10, "risk_bias": 0.8},
        {"name": "Motor Accident Claims (MACT)", "base_pace": 36, "base_hearings": 12, "risk_bias": 0.9},
        {"name": "Commercial Dispute (Commercial Courts Act)", "base_pace": 28, "base_hearings": 14, "risk_bias": 1.0},
        {"name": "Family Court Matrimonial Petition", "base_pace": 34, "base_hearings": 13, "risk_bias": 1.0},
        {"name": "Writ Petition (Constitutional / HC)", "base_pace": 45, "base_hearings": 8, "risk_bias": 1.1},
        {"name": "Arbitration Section 34 / 9", "base_pace": 30, "base_hearings": 9, "risk_bias": 0.9},
        {"name": "Summary Criminal Case", "base_pace": 22, "base_hearings": 6, "risk_bias": 0.5},
        {"name": "Execution Petition", "base_pace": 40, "base_hearings": 15, "risk_bias": 1.2},
        {"name": "Land Acquisition Reference", "base_pace": 48, "base_hearings": 22, "risk_bias": 1.5},
    ]

    acts_sections_list = [
        "IPC Section 420 (Cheating), Section 120B (Conspiracy)",
        "Negotiable Instruments Act 1881 Section 138",
        "Motor Vehicles Act 1988 Section 166",
        "Code of Civil Procedure 1908 Order 39 Rule 1 & 2",
        "Code of Criminal Procedure 1973 Section 437/439 (Bail)",
        "IPC Section 302 (Murder), Section 34 (Common Intention)",
        "IPC Section 376 (Rape), POCSO Act Section 4",
        "IPC Section 498A (Dowry Harassment), DP Act 3/4",
        "Arbitration & Conciliation Act 1996 Section 9 & 34",
        "Prevention of Corruption Act 1988 Section 7 & 13",
        "Specific Relief Act 1963 Section 10",
        "Commercial Courts Act 2015 Section 12A",
    ]

    return courts, case_types, acts_sections_list


def generate_dataset(num_records: int = 60000):
    np.random.seed(42)
    random.seed(42)

    courts, case_types, acts_sections = load_keys()
    print(f"Generating {num_records:,} cases with dual-target ground truth...")

    start_date = datetime(2018, 1, 1)
    end_date = datetime(2024, 6, 30)
    total_span_days = (end_date - start_date).days

    records = []

    for i in range(1, num_records + 1):
        court_info = random.choice(courts)
        state = court_info["state_name"]
        district = court_info["district_name"]
        court_name = court_info["court_name"]

        # Court Type hierarchy
        c_lower = court_name.lower()
        if "high court" in c_lower:
            court_type = "High Court"
            court_speed_mult = 1.15
        elif "district" in c_lower or "sessions" in c_lower:
            court_type = "District & Sessions Court"
            court_speed_mult = 1.0
        elif "magistrate" in c_lower or "jmfc" in c_lower:
            court_type = "Magistrate Court"
            court_speed_mult = 0.85
        elif "commercial" in c_lower:
            court_type = "Commercial Court"
            court_speed_mult = 0.90
        else:
            court_type = "Subordinate Civil Court"
            court_speed_mult = 1.05

        ct_info = random.choice(case_types)
        case_type_name = ct_info["name"]
        acts = random.choice(acts_sections)

        # Filing Date
        filing_offset = random.randint(0, total_span_days - 180)
        filing_dt = start_date + timedelta(days=filing_offset)

        # Days to first hearing (10 to 60 days)
        days_to_first_hearing = int(np.random.gamma(shape=3.0, scale=8)) + 7
        first_hearing_dt = filing_dt + timedelta(days=days_to_first_hearing)

        # Total planned hearings for case lifetime
        base_h = ct_info["base_hearings"]
        noise_h = int(np.random.normal(loc=0, scale=3))
        total_hearings = max(3, base_h + noise_h)

        # Judge transfers during life of case
        judge_transfers = int(np.random.choice([0, 1, 2, 3], p=[0.60, 0.25, 0.11, 0.04]))

        # Pace in days per hearing
        avg_pace = ct_info["base_pace"] * court_speed_mult + (judge_transfers * 6)
        noise_pace = np.random.normal(loc=0, scale=4)
        pace_per_hearing = max(14, int(avg_pace + noise_pace))

        # Total duration of case from filing to final disposal
        total_duration_days = days_to_first_hearing + (total_hearings * pace_per_hearing) + (judge_transfers * 45)

        # Simulation snapshot: where the case is currently observed
        # progress_ratio between 0.15 (early stage) and 0.90 (mature stage)
        progress_ratio = np.random.uniform(0.15, 0.90)
        hearings_so_far = max(1, int(total_hearings * progress_ratio))
        elapsed_days = min(int(total_duration_days * progress_ratio), total_duration_days - 10)
        elapsed_days = max(elapsed_days, days_to_first_hearing + 5)

        # Number of adjournments granted so far
        adjournment_prob = np.random.beta(a=2.0, b=3.5)
        adjournments_so_far = min(int(hearings_so_far * adjournment_prob), hearings_so_far - 1)
        adjournments_so_far = max(0, adjournments_so_far)

        # True remaining duration to predict (Priority 2 Target)
        remaining_duration_days = max(10, total_duration_days - elapsed_days)
        remaining_duration_months = round(remaining_duration_days / 30.4, 1)

        # Priority 1 Target: Overall Case Delay Risk
        # Statutory Benchmark in Indian Courts:
        # Low Delay Risk: Total resolution <= 365 days (~1 year)
        # Medium Delay Risk: Total resolution 366 - 1095 days (1 to 3 years)
        # High Delay Risk: Total resolution > 1095 days (> 3 years)
        if total_duration_days <= 365:
            target_delay_risk = 0
            risk_label = "Low"
        elif total_duration_days <= 1095:
            target_delay_risk = 1
            risk_label = "Medium"
        else:
            target_delay_risk = 2
            risk_label = "High"

        # Unique Case ID
        st_prefix = state[:2].upper()
        case_id = f"{st_prefix}/{filing_dt.year}/{i:06d}"

        records.append({
            "case_id": case_id,
            "court_type": court_type,
            "court_name": court_name,
            "state_name": state,
            "district_name": district,
            "case_type": case_type_name,
            "filing_date": filing_dt.strftime("%Y-%m-%d"),
            "first_hearing_date": first_hearing_dt.strftime("%Y-%m-%d"),
            "elapsed_days": elapsed_days,
            "number_of_hearings": hearings_so_far,
            "number_of_adjournments": adjournments_so_far,
            "judge_transfer_count": judge_transfers,
            "acts_sections": acts,
            "total_duration_days": total_duration_days,
            "remaining_duration_days": remaining_duration_days,
            "remaining_duration_months": remaining_duration_months,
            "target_delay_risk": target_delay_risk,
            "target_delay_label": risk_label,
            "female_petitioner": int(random.random() < 0.28),
            "female_defendant": int(random.random() < 0.22),
        })

    df = pd.DataFrame(records)
    print(f"Saving dataset to: {OUTPUT_FILE}")
    df.to_csv(OUTPUT_FILE, index=False)
    print(f"Generated {len(df):,} cases successfully!")
    print("\nPriority 1 - Delay Risk Class Distribution:")
    print(df["target_delay_label"].value_counts(normalize=True) * 100)
    print("\nPriority 2 - Remaining Duration Stats (Days):")
    print(df["remaining_duration_days"].describe().round(1))


if __name__ == "__main__":
    generate_dataset(num_records=60000)
