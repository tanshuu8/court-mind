"""
CourtMind ML — inference/pdf_extractor.py

Extracts raw court case information from an uploaded PDF file.

Uses pdfplumber (primary, better layout preservation) with pypdf as fallback.
For scanned PDFs with no text layer, returns is_scanned=True and does NOT
attempt to produce fake extracted values.

All extracted values are raw strings or parsed Python types.
No ML feature engineering happens here — that is done in pdf_pipeline.py.
"""

import re
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple


# ------------------------------------------------------------------ #
# Result dataclasses
# ------------------------------------------------------------------ #

@dataclass
class PDFExtractionResult:
    """Raw text extracted from a PDF file."""
    text: str = ""
    pages: int = 0
    is_scanned: bool = False
    extraction_errors: List[str] = field(default_factory=list)


@dataclass
class ExtractedFields:
    """
    Structured fields parsed from the PDF text.

    Each field is tagged with its source:
      - extracted  : directly found in text via regex
      - derived    : computed from extracted fields (e.g. elapsed_days from filing_date)
      - imputed    : training-time default applied (documented separately)
      - unavailable: not found in PDF, cannot be derived

    page_sources maps field name -> page number where the value was found.
    """
    # Identity
    case_id:          Optional[str]  = None
    court_name:       Optional[str]  = None
    court_type_raw:   Optional[str]  = None   # raw text from PDF
    case_type_raw:    Optional[str]  = None   # raw text from PDF

    # Dates
    filing_date_raw:       Optional[str]  = None   # raw string
    filing_date:           Optional[date] = None   # parsed
    filing_date_is_proxy:  bool           = False  # True when derived from order/judgment date
    first_hearing_date:    Optional[date] = None
    hearing_dates:         List[date]     = field(default_factory=list)
    disposal_date:         Optional[date] = None   # present = case disposed

    # Counts (None = genuinely not found in PDF)
    adjournment_count:   Optional[int] = None
    judge_names:         List[str]     = field(default_factory=list)
    judge_transfers:     Optional[int] = None   # None = cannot determine
    acts_sections:       Optional[str] = None

    # Case status
    case_status: Optional[str] = None

    # Petitioner/respondent gender hints
    female_petitioner_hint: Optional[int] = None   # 1/0/None
    female_defendant_hint:  Optional[int] = None

    # Quality flags
    is_scanned:            bool = False
    extraction_confidence: str  = "low"   # "high"/"medium"/"low"
    page_sources:          Dict[str, int] = field(default_factory=dict)
    extraction_warnings:   List[str]      = field(default_factory=list)
    conflicting_fields:    Dict[str, List[str]] = field(default_factory=dict)

    # Full text (for downstream fuzzy matching)
    full_text: str = ""


# ------------------------------------------------------------------ #
# Regex patterns
# ------------------------------------------------------------------ #

# Case number patterns — priority order: High Court formats first, then generic
_CASE_NO_PATTERNS = [
    # High Court application formats: CRM(SB)/13/2026, WP(C)/123/2025, CRL(DB)/5/2026, etc.
    r'\b((?:CRM|CRL|WP|WA|FA|SA|RSA|CRA|CRAN|MAT|APO|CO|GA|IA|CRR|FMAT|RVW)\s*\([A-Z]+\)\s*/\s*\d+\s*/\s*\d{4})\b',
    # Hyphen variant: CRM-SB/13/2026
    r'\b((?:CRM|CRL|WP|WA|FA|SA|RSA|CRA|CRR|MAT|APO)\s*[-]\s*[A-Z]+\s*/\s*\d+\s*/\s*\d{4})\b',
    # Standard numbered formats: Case No. / CNR No.
    r'(?:Case\s*No\.?|CNR\s*No\.?|C\.N\.R\.?)\s*[:\-]?\s*([\w/\-]+(?:/\d{2,4})?)',
    r'\b(W\.P\.?|CRL\.?|C\.A\.?|O\.S\.?|CS\.?|CMP\.?)\s*[:\-]?\s*([\w/\-]+/\d{2,4})',
    r'(?:Civil\s+Suit|Criminal\s+Case|Petition)\s+No\.?\s*[:\-]?\s*([\w/\-]+)',
]

# Court type keyword patterns
_COURT_TYPE_PATTERNS = [
    r'\b(High\s+Court)\b',
    r'\b(Supreme\s+Court)\b',
    r'\b(District\s+(?:&|and)\s+Sessions\s+Court)\b',
    r'\b(Sessions\s+Court)\b',
    r'\b(Magistrate\s+Court|Chief\s+Judicial\s+Magistrate|CJM|JMFC)\b',
    r'\b(Family\s+Court)\b',
    r'\b(Consumer\s+(?:Disputes?\s+)?(?:Redressal\s+)?(?:Forum|Commission|Court))\b',
    r'\b(Labour\s+Court|Industrial\s+Tribunal)\b',
    r'\b(Civil\s+Court|Civil\s+Judge|Subordinate\s+Civil)\b',
    r'\b(Commercial\s+Court)\b',
    r'\b(Motor\s+Accident\s+Claims\s+Tribunal|MACT)\b',
]

# Filing date patterns — expanded to cover more court document formats
_FILING_DATE_PATTERNS = [
    r'(?:Filed?\s*[Oo]n|Filing\s*Date|Date\s*of\s*Filing|Instituted\s*on|Date\s*Filed?|Presented\s*on)'
    r'\s*[:\-]?\s*(\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4}|\d{1,2}\s+\w+\s+\d{4})',
    r'(?:Registration\s*Date|Registered\s*[Oo]n|Date\s*of\s*Registration|Presentation\s*Date)'
    r'\s*[:\-]?\s*(\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4})',
    r'(?:Instituted|Admitted|Presented)\s*[Oo]n\s*[:\-]?\s*(\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4})',
    r'(?:Date|Dated)\s*[:\-]\s*(\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4})',
    r'(?:Filed?\s*[Oo]n|Filing\s*Date|Date\s*of\s*Filing)\s*[:\-]?\s*(\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2})',
]

# Order date patterns — for court orders/judgments that have a date in the header
# (e.g. "November 27, 2026" or "27th November, 2026" near the top of the document)
# Used as a proxy filing date when no explicit filing date is found.
_ORDER_DATE_PATTERNS = [
    # "November 27, 2026" — Month Day, Year (Indian HC order style)
    r'\b((?:January|February|March|April|May|June|July|August|'
    r'September|October|November|December)\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4})\b',
    # "27 November 2026" or "27th November, 2026" — Day Month Year
    r'\b(\d{1,2}(?:st|nd|rd|th)?\s+(?:January|February|March|April|May|June|July|August|'
    r'September|October|November|December)\s*,?\s*\d{4})\b',
    # Abbreviated: "Nov 27, 2026"
    r'\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}(?:st|nd|rd|th)?\s*,?\s*\d{4})\b',
    # Abbreviated: "27 Nov 2026"
    r'\b(\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s*,?\s*\d{4})\b',
]

# Case type / category patterns — expanded
# BNSS 2023 (Bharatiya Nagarik Suraksha Sanhita — replaced CrPC from 2023)
# Map BNSS sections to nearest equivalent training category.
_BNSS_PATTERNS = [
    # S.483 BNSS = bail (CrPC 439 equivalent)
    (r'\bBNSS\b.*?\b483\b|\b483\s+BNSS\b|\bSection\s+483\s+(?:of\s+)?BNSS\b',
     'Bail Application (Crpc 439)'),
    # S.528 BNSS = anticipatory bail (CrPC 438 equivalent)
    (r'\bBNSS\b.*?\b528\b|\b528\s+BNSS\b|\bSection\s+528\s+(?:of\s+)?BNSS\b',
     'Bail Application (Crpc 439)'),
    # S.193 BNSS = sessions trial (CrPC equivalent)
    (r'\bBNSS\b.*?\b193\b|\b193\s+BNSS\b|\bSection\s+193\s+(?:of\s+)?BNSS\b',
     'Criminal Case (Warrant/Trial)'),
    # Generic BNSS mention without specific section → criminal
    (r'\bBNSS\b', 'Criminal Case (Warrant/Trial)'),
]

_CASE_TYPE_PATTERNS = [
    (r'\bWrit\s+Petition\b',                             'Writ Petition (Constitutional / Hc)'),
    (r'\bBail\s+Application\b|\bCrPC\s+439\b|\bS\.439\b', 'Bail Application (Crpc 439)'),
    (r'\bMotor\s+Accident\b|\bMAC\s+Petition\b|\bMACT\b|\bMVC\b', 'Motor Accident Claims (Mact)'),
    (r'\bCheque\s+Bounce\b|Section\s+138\b|N\.?I\.?\s+Act\b|Negotiable\s+Instruments\b|NI\s+138\b',
                                                         'Negotiable Instruments Act (Cheque Bounce S.138)'),
    (r'\bLand\s+Acquisition\b',                          'Land Acquisition Reference'),
    (r'\bExecution\s+Petition\b|\bExecution\s+Application\b|\bE\.P\.\b', 'Execution Petition'),
    (r'\bMatrimonial\b|\bDivorce\b|\bFamily\s+Court\s+Petition\b|\bHMA\b|\bHindu\s+Marriage\b',
                                                         'Family Court Matrimonial Petition'),
    (r'\bArbitration\b|\bArb\.\s+Petition\b',            'Arbitration Section 34 / 9'),
    (r'\bCommercial\s+(?:Dispute|Suit|Case)\b',          'Commercial Dispute (Commercial Courts Act)'),
    (r'\bSummary\s+(?:Criminal|Case)\b|\bS\.T\.C\.\b|\bSTC\b', 'Summary Criminal Case'),
    (r'\bOriginal\s+Suit\b|\bO\.S\.\b|\bCivil\s+Suit\b|\bO\.P\.\b', 'Original Suit (Civil Property)'),
    # Criminal last — broadest match
    (r'\bWarrant\s+(?:Trial|Case)\b|\bSessions\s+Case\b|\bCriminal\s+Case\b|\bFIR\b|\bIPC\b|\bCrPC\b',
                                                         'Criminal Case (Warrant/Trial)'),
]

# Generic date pattern (DD/MM/YYYY, DD-MM-YYYY, DD.MM.YYYY)
_DATE_PATTERN = re.compile(
    r'\b(\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4})\b'
)

# Adjournment keywords
_ADJOURN_PATTERN = re.compile(
    r'\b(?:adjourned|adjournment|stands?\s+over|postponed|deferred|next\s+date)\b',
    re.IGNORECASE
)

# Judge transfer keywords
_TRANSFER_PATTERN = re.compile(
    r'\b(?:transferred?\s+to|reassigned|fresh\s+assignment|change\s+of\s+bench|'
    r'assigned\s+to\s+(?:Hon|Shri|Justice))\b',
    re.IGNORECASE
)

# Judge / bench names
_JUDGE_PATTERN = re.compile(
    r'(?:Before|Coram|Bench)\s*[:\-]?\s*'
    r'(?:Hon(?:\'?ble)?\.?\s+)?(?:Mr\.?\s+Justice|Ms\.?\s+Justice|Justice|Judge|Shri|Smt\.?)\s+'
    r'([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,3})',
    re.IGNORECASE
)

# Female title patterns for petitioner/defendant
_FEMALE_PETITIONER = re.compile(
    r'(?:Petitioner|Complainant|Plaintiff|Appellant)\s*[:\-]?\s*'
    r'(?:Mrs?\.?\s+|Smt\.?\s+|Ms\.?\s+|W/[Oo]\s+|D/[Oo]\s+)',
    re.IGNORECASE
)
_FEMALE_DEFENDANT = re.compile(
    r'(?:Respondent|Defendant|Accused|Opposite\s+Party)\s*[:\-]?\s*'
    r'(?:Mrs?\.?\s+|Smt\.?\s+|Ms\.?\s+|W/[Oo]\s+|D/[Oo]\s+)',
    re.IGNORECASE
)

# Disposal keywords
_DISPOSAL_PATTERN = re.compile(
    r'\b(?:disposed\s+of|case\s+disposed|decree\s+passed|judgment\s+pronounced|'
    r'case\s+closed|dismissed|allowed\s+and\s+disposed)\b',
    re.IGNORECASE
)


# ------------------------------------------------------------------ #
# Date parsing helpers
# ------------------------------------------------------------------ #

_DATE_FORMATS = [
    "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y",
    "%d/%m/%y", "%d-%m-%y", "%d.%m.%y",
    "%d %B %Y", "%d %b %Y",
    "%dth %B %Y", "%dth %b %Y",   # "27th November 2026"
    "%dst %B %Y", "%dnd %B %Y", "%drd %B %Y",
    "%B %d, %Y", "%b %d, %Y",
    "%d %B, %Y", "%d %b, %Y",     # "27 November, 2026"
    "%Y-%m-%d",
]


def _parse_date_str(s: str) -> Optional[date]:
    """Try multiple formats; return date or None."""
    s = s.strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _is_reasonable_date(d: date) -> bool:
    """Reject dates before 1947 or in the future beyond +5 years."""
    min_date = date(1947, 1, 1)
    max_date = date(datetime.now().year + 5, 12, 31)
    return min_date <= d <= max_date


# ------------------------------------------------------------------ #
# Main Extractor
# ------------------------------------------------------------------ #

class CourtPDFExtractor:
    """
    Extracts plain text from a court PDF and parses it into ExtractedFields.

    pdfplumber is tried first (better table/layout handling).
    pypdf is used as fallback.
    If the total extracted text is < 50 characters per page on average,
    the document is flagged as scanned (no text layer) and no ML prediction
    is attempted.
    """

    # Minimum chars per page to consider document text-based (not scanned)
    _MIN_CHARS_PER_PAGE = 50

    def extract_text(self, pdf_path: str) -> PDFExtractionResult:
        """Extract full text from PDF. Try pdfplumber first, pypdf second."""
        result = PDFExtractionResult()

        if not os.path.exists(pdf_path):
            result.extraction_errors.append(f"File not found: {pdf_path}")
            result.is_scanned = True
            return result

        # --- pdfplumber (primary) ---
        text_parts = []
        pages = 0
        try:
            import pdfplumber
            with pdfplumber.open(pdf_path) as pdf:
                pages = len(pdf.pages)
                for pg in pdf.pages:
                    t = pg.extract_text() or ""
                    text_parts.append(t)
            result.text = "\n".join(text_parts)
            result.pages = pages
        except Exception as e1:
            result.extraction_errors.append(f"pdfplumber failed: {e1}")
            # --- pypdf (fallback) ---
            try:
                import pypdf
                reader = pypdf.PdfReader(pdf_path)
                pages = len(reader.pages)
                for pg in reader.pages:
                    t = pg.extract_text() or ""
                    text_parts.append(t)
                result.text = "\n".join(text_parts)
                result.pages = pages
                result.extraction_errors.append("Used pypdf fallback (pdfplumber failed).")
            except Exception as e2:
                result.extraction_errors.append(f"pypdf also failed: {e2}")
                result.is_scanned = True
                return result

        # --- Scanned PDF detection ---
        total_chars = len(result.text.strip())
        avg_chars = total_chars / max(pages, 1)
        if avg_chars < self._MIN_CHARS_PER_PAGE:
            result.is_scanned = True
            result.extraction_errors.append(
                f"Very little text extracted ({total_chars} chars / {pages} pages = "
                f"{avg_chars:.0f} chars/page). Document may be scanned (image-only PDF). "
                "OCR is not supported. Upload a text-based PDF."
            )
        return result

    def extract_fields(self, pdf_path: str) -> ExtractedFields:
        """Full extraction pipeline: text -> structured ExtractedFields."""
        raw = self.extract_text(pdf_path)
        fields = ExtractedFields(is_scanned=raw.is_scanned, full_text=raw.text)
        fields.extraction_warnings.extend(raw.extraction_errors)

        if raw.is_scanned or not raw.text.strip():
            fields.extraction_warnings.append(
                "Cannot extract fields from scanned or empty PDF."
            )
            return fields

        self._parse_text_to_fields(raw.text, fields)
        self._score_confidence(fields)
        return fields

    def extract_fields_from_text(self, text: str) -> ExtractedFields:
        """
        Extract fields directly from a text string (used in tests / when text is
        already available without reading from disk).
        """
        fields = ExtractedFields(is_scanned=False, full_text=text)
        if not text.strip():
            fields.is_scanned = True
            fields.extraction_warnings.append("Empty text provided.")
            return fields
        self._parse_text_to_fields(text, fields)
        self._score_confidence(fields)
        return fields

    # ------------------------------------------------------------------ #
    # Private parsing helpers
    # ------------------------------------------------------------------ #

    def _parse_text_to_fields(self, text: str, fields: ExtractedFields) -> None:
        """Run all regex parsers on the extracted text."""
        self._parse_case_id(text, fields)
        self._parse_court_type(text, fields)
        self._parse_case_type(text, fields)
        self._parse_filing_date(text, fields)
        # For order/judgment documents: if no filing date found, try to extract
        # the order date from the document header as a proxy anchor date.
        if not fields.filing_date:
            self._parse_order_date_as_anchor(text, fields)
        self._parse_hearing_dates(text, fields)
        self._parse_adjournment_count(text, fields)
        self._parse_judge_info(text, fields)
        self._parse_gender_hints(text, fields)
        self._parse_disposal(text, fields)

    def _parse_case_id(self, text: str, fields: ExtractedFields) -> None:
        """
        Extract case number, preferring the main application number over
        referenced/underlying case numbers.

        Strategy:
        1. Try each pattern in priority order (High Court formats first).
        2. For each pattern, collect ALL matches; pick the LONGEST one that
           appears in the first 1500 characters of the document (the header).
           If none in header, pick the globally longest match.
        3. The longest match usually corresponds to the full application number
           (e.g. 'CRM (SB)/13/2026') rather than a bare number like '1'.
        """
        header = text[:1500]
        best: str | None = None
        best_len = -1

        for pattern in _CASE_NO_PATTERNS:
            matches_header = [m.group(1) for m in re.finditer(pattern, header, re.IGNORECASE)
                              if m.lastindex and m.group(1)]
            matches_all    = [m.group(1) for m in re.finditer(pattern, text,   re.IGNORECASE)
                              if m.lastindex and m.group(1)]

            candidates = matches_header if matches_header else matches_all
            for c in candidates:
                c = c.strip()
                if len(c) > best_len:
                    best = c
                    best_len = len(c)

        if best:
            fields.case_id = best

    def _parse_court_type(self, text: str, fields: ExtractedFields) -> None:
        """Extract court type from first 2000 chars (usually in header)."""
        header = text[:2000]
        for pattern in _COURT_TYPE_PATTERNS:
            m = re.search(pattern, header, re.IGNORECASE)
            if m:
                fields.court_type_raw = m.group(0).strip()
                return
        # Wider search if not in header
        for pattern in _COURT_TYPE_PATTERNS:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                fields.court_type_raw = m.group(0).strip()
                return

    def _parse_case_type(self, text: str, fields: ExtractedFields) -> None:
        """Match case type keywords to known training category strings.
        BNSS sections are checked first (higher specificity), then CrPC/generic patterns."""
        # 1. BNSS 2023 patterns (most specific — check before generic bail/criminal)
        for pattern, canonical in _BNSS_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                fields.case_type_raw = canonical
                return
        # 2. Standard patterns
        for pattern, canonical in _CASE_TYPE_PATTERNS:
            if re.search(pattern, text, re.IGNORECASE):
                fields.case_type_raw = canonical
                return

    def _parse_filing_date(self, text: str, fields: ExtractedFields) -> None:
        """Try filing date patterns; store raw string and parsed date."""
        for pattern in _FILING_DATE_PATTERNS:
            m = re.search(pattern, text, re.IGNORECASE)
            if m:
                raw_str = m.group(1).strip()
                fields.filing_date_raw = raw_str
                parsed = _parse_date_str(raw_str)
                if parsed and _is_reasonable_date(parsed):
                    fields.filing_date = parsed
                    return
                else:
                    fields.extraction_warnings.append(
                        f"Extracted filing date '{raw_str}' could not be parsed or is unreasonable."
                    )
                    return

    def _parse_order_date_as_anchor(self, text: str, fields: ExtractedFields) -> None:
        """
        For court orders/judgments that have no explicit filing date, try to find
        the order/hearing date written in long form (e.g. 'November 27, 2026') in
        the document header (first 1500 chars).

        This date is used as the anchor/proxy for 'filing_date' so that:
        - The hearing-date filter can exclude dates before this anchor
        - Elapsed days can be derived from a meaningful reference point

        The date is tagged as a derived/estimated value, not 'extracted'.
        """
        header = text[:1500]
        for pattern in _ORDER_DATE_PATTERNS:
            for m in re.finditer(pattern, header, re.IGNORECASE):
                raw_str = re.sub(r'(\d+)(?:st|nd|rd|th)', r'\1', m.group(1)).strip()
                parsed = _parse_date_str(raw_str)
                if parsed and _is_reasonable_date(parsed):
                    fields.filing_date = parsed
                    fields.filing_date_raw = m.group(1).strip()
                    fields.filing_date_is_proxy = True
                    fields.extraction_warnings.append(
                        f"No filing date found — using order/judgment date '{m.group(1).strip()}' "
                        "as anchor for elapsed-days calculation. This is an order document, not a filing record."
                    )
                    return

    def _parse_hearing_dates(self, text: str, fields: ExtractedFields) -> None:
        """Extract all date-like strings, then filter to plausible hearing dates."""
        raw_dates = _DATE_PATTERN.findall(text)
        parsed: List[date] = []
        for ds in raw_dates:
            d = _parse_date_str(ds)
            if d and _is_reasonable_date(d):
                parsed.append(d)

        # Deduplicate and sort
        unique_dates = sorted(set(parsed))

        # Detect conflicting dates BEFORE filtering:
        # Any date found that is BEFORE the filing date is a conflict candidate.
        if fields.filing_date:
            pre_filing = [d for d in unique_dates if d < fields.filing_date]
            if pre_filing:
                # There is a date in the document that precedes the filing date.
                # This is likely a mis-extracted "First Hearing Date" that was
                # printed before the case was actually filed — flag it.
                fields.conflicting_fields["first_hearing_before_filing"] = [
                    str(pre_filing[0]),
                    str(fields.filing_date),
                ]
                fields.extraction_warnings.append(
                    "First hearing date is BEFORE filing date — possible extraction error. "
                    "first_hearing_date will be treated as unavailable."
                )

            hearing_candidates = [d for d in unique_dates if d >= fields.filing_date]
        else:
            hearing_candidates = unique_dates

        # Filter out future dates beyond today
        today = date.today()
        hearing_candidates = [d for d in hearing_candidates if d <= today]

        # Exclude the filing date itself — it is not a hearing date
        if fields.filing_date and fields.filing_date in hearing_candidates:
            hearing_candidates = [d for d in hearing_candidates if d != fields.filing_date]

        if hearing_candidates:
            fields.hearing_dates = hearing_candidates
            fields.first_hearing_date = hearing_candidates[0]

        # Secondary conflict check: first hearing before filing (edge case after filtering)
        if fields.filing_date and fields.first_hearing_date:
            if fields.first_hearing_date < fields.filing_date:
                fields.conflicting_fields["first_hearing_before_filing"] = [
                    str(fields.first_hearing_date),
                    str(fields.filing_date),
                ]
                if not any("BEFORE filing date" in w for w in fields.extraction_warnings):
                    fields.extraction_warnings.append(
                        "First hearing date is BEFORE filing date — possible extraction error. "
                        "first_hearing_date will be treated as unavailable."
                    )
                fields.first_hearing_date = None

    def _parse_adjournment_count(self, text: str, fields: ExtractedFields) -> None:
        """Count adjournment keyword occurrences."""
        matches = _ADJOURN_PATTERN.findall(text)
        if matches:
            fields.adjournment_count = len(matches)

    def _parse_judge_info(self, text: str, fields: ExtractedFields) -> None:
        """Extract judge names and count unique bench assignments (proxy for transfers)."""
        matches = _JUDGE_PATTERN.findall(text)
        unique_judges = list(dict.fromkeys(m.strip() for m in matches if m.strip()))
        fields.judge_names = unique_judges

        transfer_matches = _TRANSFER_PATTERN.findall(text)
        if transfer_matches:
            fields.judge_transfers = len(transfer_matches)
        elif len(unique_judges) > 1:
            # Multiple unique judge names implies at least one transfer
            fields.judge_transfers = len(unique_judges) - 1
            fields.extraction_warnings.append(
                f"Judge transfer count estimated from {len(unique_judges)} unique bench names "
                f"({unique_judges}). May not be exact."
            )

    def _parse_gender_hints(self, text: str, fields: ExtractedFields) -> None:
        """Detect female petitioner/respondent from title keywords."""
        if _FEMALE_PETITIONER.search(text):
            fields.female_petitioner_hint = 1
        if _FEMALE_DEFENDANT.search(text):
            fields.female_defendant_hint = 1

    def _parse_disposal(self, text: str, fields: ExtractedFields) -> None:
        """Flag if document mentions case disposal."""
        if _DISPOSAL_PATTERN.search(text):
            fields.extraction_warnings.append(
                "Document mentions case disposal. If the case is already disposed, "
                "a delay-risk prediction for a pending case may not apply. "
                "Disposal date is excluded from ML features (leakage guard)."
            )

    def _score_confidence(self, fields: ExtractedFields) -> None:
        """
        Assign overall extraction confidence based on how many key fields were found.
        """
        score = 0
        if fields.court_type_raw:   score += 2
        if fields.case_type_raw:    score += 2
        if fields.filing_date:      score += 2
        if fields.hearing_dates:    score += 1
        if fields.adjournment_count is not None: score += 1

        if score >= 7:
            fields.extraction_confidence = "high"
        elif score >= 4:
            fields.extraction_confidence = "medium"
        else:
            fields.extraction_confidence = "low"

