"""
CourtMind ML — inference/category_mapper.py

Maps raw text strings extracted from PDFs to the exact categorical strings
used during model training.

Training strings are Title-Cased (applied by DataCleaner._normalize_categoricals).
This module applies the same normalization plus keyword-based fuzzy matching.

Mapping strategy (in order):
  1. Exact match (after title-casing)
  2. Alias table lookup
  3. Keyword matching
  4. "unmapped" with warning

Never silently maps unrelated categories — if no confident mapping exists,
returns ("unknown", "unmapped", False) so the caller can warn the user.
"""

from typing import Tuple

# ------------------------------------------------------------------ #
# Ground truth: exact strings used in training dummies
# ------------------------------------------------------------------ #

# Reference category for court_type (dropped by drop_first=True in get_dummies):
#   "Commercial Court"  (alphabetically first after Title-casing)
# These four appear as dummy columns in the trained model:
TRAINING_COURT_TYPES = {
    "District & Sessions Court",
    "Magistrate Court",
    "Subordinate Civil Court",
    "Commercial Court",           # reference category (drop_first), still valid input
}

# Reference category for case_type (dropped):
#   "Arbitration Section 34 / 9"  (alphabetically first)
TRAINING_CASE_TYPES = {
    "Original Suit (Civil Property)",
    "Criminal Case (Warrant/Trial)",
    "Bail Application (Crpc 439)",
    "Negotiable Instruments Act (Cheque Bounce S.138)",
    "Motor Accident Claims (Mact)",
    "Commercial Dispute (Commercial Courts Act)",
    "Family Court Matrimonial Petition",
    "Writ Petition (Constitutional / Hc)",
    "Arbitration Section 34 / 9",    # reference category, still valid
    "Summary Criminal Case",
    "Execution Petition",
    "Land Acquisition Reference",
}

# ------------------------------------------------------------------ #
# Alias tables  (lower-case key → canonical training string)
# ------------------------------------------------------------------ #

_COURT_ALIASES = {
    # District / Sessions
    "district & sessions court":    "District & Sessions Court",
    "district and sessions court":  "District & Sessions Court",
    "district session court":       "District & Sessions Court",
    "sessions court":               "District & Sessions Court",
    "district court":               "District & Sessions Court",
    "additional sessions court":    "District & Sessions Court",
    "additional district court":    "District & Sessions Court",
    "asc":                          "District & Sessions Court",

    # Magistrate
    "magistrate court":             "Magistrate Court",
    "chief judicial magistrate":    "Magistrate Court",
    "judicial magistrate":          "Magistrate Court",
    "jmfc":                         "Magistrate Court",
    "cjm":                          "Magistrate Court",
    "acjm":                         "Magistrate Court",
    "first class magistrate":       "Magistrate Court",

    # Subordinate Civil
    "subordinate civil court":      "Subordinate Civil Court",
    "civil court":                  "Subordinate Civil Court",
    "civil judge":                  "Subordinate Civil Court",
    "junior civil judge":           "Subordinate Civil Court",
    "senior civil judge":           "Subordinate Civil Court",
    "sub court":                    "Subordinate Civil Court",
    "sub-court":                    "Subordinate Civil Court",
    "munsiff court":                "Subordinate Civil Court",

    # Commercial
    "commercial court":             "Commercial Court",
    "commercial courts act":        "Commercial Court",

    # Unsupported but common — will warn
    "high court":                   "District & Sessions Court",   # not in training, closest approx
    "supreme court":                "District & Sessions Court",   # not in training
    "family court":                 "District & Sessions Court",   # family cases map via case_type
    "consumer court":               "District & Sessions Court",   # not in training
    "labour court":                 "District & Sessions Court",   # not in training
    "mact":                         "District & Sessions Court",   # MACT = sessions level
}

_CASE_ALIASES = {
    # Original suit
    "original suit":                        "Original Suit (Civil Property)",
    "original suit (civil property)":       "Original Suit (Civil Property)",
    "o.s.":                                 "Original Suit (Civil Property)",
    "civil suit":                           "Original Suit (Civil Property)",
    "civil property suit":                  "Original Suit (Civil Property)",

    # Criminal
    "criminal case (warrant/trial)":        "Criminal Case (Warrant/Trial)",
    "criminal case":                        "Criminal Case (Warrant/Trial)",
    "warrant case":                         "Criminal Case (Warrant/Trial)",
    "sessions case":                        "Criminal Case (Warrant/Trial)",
    "s.c.":                                 "Criminal Case (Warrant/Trial)",

    # Bail
    "bail application (crpc 439)":          "Bail Application (Crpc 439)",
    "bail application":                     "Bail Application (Crpc 439)",
    "bail":                                 "Bail Application (Crpc 439)",
    # BNSS 2023 equivalents (Bharatiya Nagarik Suraksha Sanhita — replaced CrPC)
    "section 483 bnss":                     "Bail Application (Crpc 439)",
    "483 bnss":                             "Bail Application (Crpc 439)",
    "bnss 483":                             "Bail Application (Crpc 439)",
    "section 528 bnss":                     "Bail Application (Crpc 439)",  # anticipatory bail
    "528 bnss":                             "Bail Application (Crpc 439)",
    "bnss 528":                             "Bail Application (Crpc 439)",
    "section 193 bnss":                     "Criminal Case (Warrant/Trial)",
    "193 bnss":                             "Criminal Case (Warrant/Trial)",
    # Money laundering / PMLA
    "pmla":                                 "Criminal Case (Warrant/Trial)",
    "money laundering":                     "Criminal Case (Warrant/Trial)",
    "prevention of money laundering":       "Criminal Case (Warrant/Trial)",

    # NI Act / Cheque bounce
    "negotiable instruments act (cheque bounce s.138)": "Negotiable Instruments Act (Cheque Bounce S.138)",
    "cheque bounce":                        "Negotiable Instruments Act (Cheque Bounce S.138)",
    "ni act":                               "Negotiable Instruments Act (Cheque Bounce S.138)",
    "section 138":                          "Negotiable Instruments Act (Cheque Bounce S.138)",
    "s.138":                                "Negotiable Instruments Act (Cheque Bounce S.138)",
    "n.i. act":                             "Negotiable Instruments Act (Cheque Bounce S.138)",
    "cheque dishonour":                     "Negotiable Instruments Act (Cheque Bounce S.138)",

    # MACT
    "motor accident claims (mact)":         "Motor Accident Claims (Mact)",
    "motor accident":                       "Motor Accident Claims (Mact)",
    "mact":                                 "Motor Accident Claims (Mact)",
    "mac petition":                         "Motor Accident Claims (Mact)",

    # Commercial
    "commercial dispute (commercial courts act)": "Commercial Dispute (Commercial Courts Act)",
    "commercial dispute":                   "Commercial Dispute (Commercial Courts Act)",
    "commercial suit":                      "Commercial Dispute (Commercial Courts Act)",

    # Family / Matrimonial
    "family court matrimonial petition":    "Family Court Matrimonial Petition",
    "matrimonial petition":                 "Family Court Matrimonial Petition",
    "divorce petition":                     "Family Court Matrimonial Petition",
    "matrimonial":                          "Family Court Matrimonial Petition",
    "family dispute":                       "Family Court Matrimonial Petition",

    # Writ
    "writ petition (constitutional / hc)":  "Writ Petition (Constitutional / Hc)",
    "writ petition":                        "Writ Petition (Constitutional / Hc)",
    "writ":                                 "Writ Petition (Constitutional / Hc)",
    "w.p.":                                 "Writ Petition (Constitutional / Hc)",

    # Arbitration
    "arbitration section 34 / 9":          "Arbitration Section 34 / 9",
    "arbitration":                          "Arbitration Section 34 / 9",
    "arb. petition":                        "Arbitration Section 34 / 9",

    # Summary criminal
    "summary criminal case":               "Summary Criminal Case",
    "summary trial":                       "Summary Criminal Case",
    "s.t.c.":                              "Summary Criminal Case",

    # Execution
    "execution petition":                  "Execution Petition",
    "execution application":               "Execution Petition",

    # Land acquisition
    "land acquisition reference":          "Land Acquisition Reference",
    "land acquisition":                    "Land Acquisition Reference",
    "l.a.r.":                              "Land Acquisition Reference",
}

# Court types not in training data — need explicit warning
_UNSUPPORTED_COURT_TYPES = {
    "High Court",
    "Supreme Court",
    "Family Court",
    "Consumer Court",
    "Labour Court",
}


# ------------------------------------------------------------------ #
# Mapping functions
# ------------------------------------------------------------------ #

def map_court_type(raw: str) -> Tuple[str, str, bool]:
    """
    Maps a raw court type string to the nearest training court type.

    Returns:
        (mapped_value, method, is_confident)
        method: "exact" / "alias" / "keyword" / "unmapped"
        is_confident: False if the mapping is approximate or unsupported
    """
    if not raw or not raw.strip():
        return ("unknown", "unmapped", False)

    normalized = raw.strip().title()

    # 1. Exact match against training set
    if normalized in TRAINING_COURT_TYPES:
        return (normalized, "exact", True)

    # 2. Alias table lookup (lower-case)
    lower = raw.strip().lower()
    if lower in _COURT_ALIASES:
        mapped = _COURT_ALIASES[lower]
        # Was it originally an unsupported type?
        is_confident = normalized not in _UNSUPPORTED_COURT_TYPES
        return (mapped, "alias", is_confident)

    # 3. Keyword matching
    lower_norm = normalized.lower()
    if "high court" in lower_norm or "circuit bench" in lower_norm:
        # High Court is NOT in training data — approximate to District & Sessions Court
        # but mark as not confident so the pipeline can warn the user.
        return ("District & Sessions Court", "keyword", False)
    if "district" in lower_norm or "sessions" in lower_norm:
        return ("District & Sessions Court", "keyword", True)
    if "magistrate" in lower_norm or "jmfc" in lower_norm or "cjm" in lower_norm:
        return ("Magistrate Court", "keyword", True)
    if "civil" in lower_norm and "sub" in lower_norm:
        return ("Subordinate Civil Court", "keyword", True)
    if "commercial" in lower_norm:
        return ("Commercial Court", "keyword", True)

    # 4. Unmapped
    return ("unknown", "unmapped", False)


def map_case_type(raw: str) -> Tuple[str, str, bool]:
    """
    Maps a raw case type string to the nearest training case type.

    Returns:
        (mapped_value, method, is_confident)
    """
    if not raw or not raw.strip():
        return ("unknown", "unmapped", False)

    normalized = raw.strip().title()

    # 1. Exact match — the pdf_extractor already maps to canonical strings
    if normalized in TRAINING_CASE_TYPES:
        return (normalized, "exact", True)

    # 2. Alias table lookup (lower-case)
    lower = raw.strip().lower()
    if lower in _CASE_ALIASES:
        return (_CASE_ALIASES[lower], "alias", True)

    # 3. Keyword matching
    lower_norm = normalized.lower()
    if "writ" in lower_norm:
        return ("Writ Petition (Constitutional / Hc)", "keyword", True)
    if "bail" in lower_norm:
        return ("Bail Application (Crpc 439)", "keyword", True)
    if "cheque" in lower_norm or "138" in lower_norm or "ni act" in lower_norm:
        return ("Negotiable Instruments Act (Cheque Bounce S.138)", "keyword", True)
    if "motor accident" in lower_norm or "mact" in lower_norm:
        return ("Motor Accident Claims (Mact)", "keyword", True)
    if "land acquisition" in lower_norm:
        return ("Land Acquisition Reference", "keyword", True)
    if "execution" in lower_norm:
        return ("Execution Petition", "keyword", True)
    if "matrimon" in lower_norm or "divorce" in lower_norm:
        return ("Family Court Matrimonial Petition", "keyword", True)
    if "arbitration" in lower_norm:
        return ("Arbitration Section 34 / 9", "keyword", True)
    if "commercial" in lower_norm:
        return ("Commercial Dispute (Commercial Courts Act)", "keyword", True)
    if "summary" in lower_norm and "criminal" in lower_norm:
        return ("Summary Criminal Case", "keyword", True)
    if "original suit" in lower_norm or "civil suit" in lower_norm:
        return ("Original Suit (Civil Property)", "keyword", True)
    if "criminal" in lower_norm or "warrant" in lower_norm or "sessions" in lower_norm:
        return ("Criminal Case (Warrant/Trial)", "keyword", True)

    # 4. Unmapped
    return ("unknown", "unmapped", False)

