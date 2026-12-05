import React, { useEffect, useRef, useState, useCallback } from 'react';
import { useParams, useNavigate, Link } from 'react-router-dom';
import {
  ArrowLeft, FileText, Clock, Scale, AlertCircle,
  Info, ChevronDown, ChevronUp, TrendingUp, Upload,
  Loader2, CheckCircle, AlertTriangle, Calendar,
  RefreshCw, Lightbulb,
} from 'lucide-react';
import { Button } from '../../components/common';
import {
  uploadStore, fileCache, getDocTypeLabel, formatFileSize,
  type UploadedCase, type AnalysisStatus,
} from '../../services/uploadStore';
import { mlApi, type MLPredictPDFResult } from '../../services/api';
import { fileStore } from '../../services/fileStore';

// ── Status config ──────────────────────────────────────────────────────────────

const STATUS_CFG: Record<AnalysisStatus, { label: string; dot: string; text: string; bg: string; border: string }> = {
  pending:    { label: 'Analysis Pending',  dot: '#B5ADA3', text: '#716B63', bg: '#F5F0E7', border: '#DED6C9' },
  processing: { label: 'Processing…',       dot: '#d97706', text: '#d97706', bg: '#fffbeb', border: '#fed7aa' },
  complete:   { label: 'Analysis Complete', dot: '#16a34a', text: '#16a34a', bg: '#f0fdf4', border: '#bbf7d0' },
  failed:     { label: 'Processing Failed', dot: '#dc2626', text: '#dc2626', bg: '#fef2f2', border: '#fecaca' },
};

// ── Risk config ────────────────────────────────────────────────────────────────

const RISK_CFG = {
  High:   { label: 'HIGH RISK',   accent: '#dc2626', dimAccent: '#fee2e2' },
  Medium: { label: 'MEDIUM RISK', accent: '#d97706', dimAccent: '#fef3c7' },
  Low:    { label: 'LOW RISK',    accent: '#16a34a', dimAccent: '#dcfce7' },
};

// ── SHAP → plain-English ───────────────────────────────────────────────────────

interface InsightRule {
  match: (key: string) => boolean;
  threshold: number;
  positive: (key: string) => string;
  negative: (key: string) => string;
}

const INSIGHT_RULES: InsightRule[] = [
  {
    match: k => k === 'elapsed_days',
    threshold: 0.08,
    positive: () => 'The case has been pending for a long period — longer cases tend to have higher delay risk.',
    negative: () => 'The case is at an early stage — less elapsed time is associated with lower delay risk.',
  },
  {
    match: k => k === 'number_of_hearings',
    threshold: 0.08,
    positive: () => 'A high number of hearings has been recorded, which is associated with complex or contested matters.',
    negative: () => 'The hearing count is low, suggesting the case is in its early stages.',
  },
  {
    match: k => k === 'adjournment_rate',
    threshold: 0.06,
    positive: () => 'The adjournment rate relative to hearings is high — frequent adjournments are strongly linked to case delays.',
    negative: () => 'Adjournments are proportionally low relative to hearings, indicating efficient case progress.',
  },
  {
    match: k => k === 'number_of_adjournments',
    threshold: 0.06,
    positive: () => 'Multiple adjournments have been granted. Each adjournment typically adds weeks to the case timeline.',
    negative: () => 'Very few adjournments have been granted, keeping the case on a more efficient track.',
  },
  {
    match: k => k === 'judge_transfer_count',
    threshold: 0.06,
    positive: () => 'One or more judge or bench transfers have occurred. Transfers generally reset case familiarity and add delay.',
    negative: () => 'No judge transfers detected. Continuity of the bench supports faster resolution.',
  },
  {
    match: k => k === 'hearing_cadence_days',
    threshold: 0.05,
    positive: () => 'Hearings are spaced far apart. A slow hearing cadence is a key driver of extended case duration.',
    negative: () => 'Hearings are scheduled at close intervals, contributing to faster progression.',
  },
  {
    match: k => k === 'acts_complexity',
    threshold: 0.05,
    positive: () => 'The legal provisions cited (e.g. PMLA, serious criminal offences) indicate a more complex matter that may take longer to resolve.',
    negative: () => 'The legal provisions cited are associated with relatively straightforward proceedings.',
  },
  {
    match: k => k === 'days_to_first_hearing',
    threshold: 0.05,
    positive: () => 'A long gap between filing and the first hearing suggests procedural delays at the outset.',
    negative: () => 'The first hearing was scheduled promptly after filing, indicating efficient initial processing.',
  },
  {
    match: k => k.startsWith('court_type_'),
    threshold: 0.05,
    positive: (k) => {
      const c = k.replace('court_type_', '').replace(/_/g, ' ');
      return `Cases in ${c} courts show a higher statistical delay risk in the training data.`;
    },
    negative: (k) => {
      const c = k.replace('court_type_', '').replace(/_/g, ' ');
      return `Cases in ${c} courts show a lower statistical delay risk in the training data.`;
    },
  },
  {
    match: k => k.startsWith('case_type_'),
    threshold: 0.05,
    positive: (k) => {
      const c = k.replace('case_type_', '').replace(/_/g, ' ');
      return `This category of case (${c}) is statistically associated with longer resolution times.`;
    },
    negative: (k) => {
      const c = k.replace('case_type_', '').replace(/_/g, ' ');
      return `This case category (${c}) tends to resolve faster than average in similar courts.`;
    },
  },
];

function shapToInsights(
  shap: Record<string, number>,
  actualCaseTypeKey: string | null | undefined,
): { increases: string[]; reduces: string[] } {
  const increases: string[] = [];
  const reduces: string[] = [];

  // ── Filter case_type_ entries to ONLY the actually-matched case type ──
  // The model one-hot encodes all 12 case types. Every dummy gets a SHAP value,
  // even ones that are 0 (they carry reference-category direction effects).
  // We must show ONLY the entry for the case type that was actually used.
  // If actualCaseTypeKey is known use it; otherwise fall back to highest-magnitude.
  const dominantCaseTypeKey = actualCaseTypeKey
    ?? (Object.entries(shap)
        .filter(([k]) => k.startsWith('case_type_'))
        .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))[0]?.[0]);

  const filteredShap: Record<string, number> = {};
  for (const [k, v] of Object.entries(shap)) {
    if (k.startsWith('case_type_')) {
      // Only keep the actual matched case type's SHAP entry
      if (dominantCaseTypeKey && k === dominantCaseTypeKey) {
        filteredShap[k] = v;
      }
      // Skip all other case_type_ dummies
    } else {
      filteredShap[k] = v;
    }
  }

  const sorted = Object.entries(filteredShap).sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]));
  for (const [key, val] of sorted) {
    const rule = INSIGHT_RULES.find(r => r.match(key));
    if (!rule || Math.abs(val) < rule.threshold) continue;
    if (val > 0) increases.push(rule.positive(key));
    else reduces.push(rule.negative(key));
    if (increases.length >= 3 && reduces.length >= 3) break;
  }
  if (increases.length === 0 && reduces.length === 0) {
    reduces.push('Multiple case factors combine to suggest a manageable timeline based on historical patterns.');
  }
  return { increases, reduces };
}

// ── Collapsible section ────────────────────────────────────────────────────────

const Section: React.FC<{
  id: string; title: string; icon: React.ReactNode;
  defaultOpen?: boolean; children: React.ReactNode;
}> = ({ id, title, icon, defaultOpen = true, children }) => {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="bg-white rounded-2xl border border-[#DED6C9] overflow-hidden">
      <button
        id={`section-toggle-${id}`}
        onClick={() => setOpen(o => !o)}
        className="w-full flex items-center justify-between px-5 py-4 text-left hover:bg-[#FAFAF8] transition-colors"
        style={{ borderBottom: open ? '1px solid #DED6C9' : 'none' }}
      >
        <div className="flex items-center gap-2.5">
          <span className="text-[#111111]">{icon}</span>
          <p className="text-sm font-bold text-[#111111]">{title}</p>
        </div>
        {open ? <ChevronUp className="w-4 h-4 text-[#B5ADA3]" /> : <ChevronDown className="w-4 h-4 text-[#B5ADA3]" />}
      </button>
      {open && <div className="px-5 py-5">{children}</div>}
    </div>
  );
};

const InfoRow: React.FC<{ label: string; value: React.ReactNode }> = ({ label, value }) => (
  <div className="flex items-start gap-4 py-2.5 border-b border-[#F0EAE0] last:border-0">
    <p className="text-xs font-bold uppercase tracking-wide text-[#B5ADA3] w-36 shrink-0 pt-0.5">{label}</p>
    <div className="text-sm text-[#111111] font-medium">{value}</div>
  </div>
);

// ── Probability bar ────────────────────────────────────────────────────────────

const ProbBar: React.FC<{ label: string; value: number; isWinner: boolean }> = ({ label, value, isWinner }) => (
  <div className="flex items-center gap-3">
    <span className="text-xs text-[#B5ADA3] w-20 shrink-0">{label}</span>
    <div className="flex-1 h-2 rounded-full overflow-hidden bg-[#EDE8DF]">
      <div
        className="h-full rounded-full transition-all duration-700"
        style={{
          width: `${Math.min(value, 100)}%`,
          background: isWinner ? '#111111' : '#B5ADA3',
        }}
      />
    </div>
    <span className={`text-xs font-bold w-10 text-right ${isWinner ? 'text-[#111111]' : 'text-[#B5ADA3]'}`}>
      {value.toFixed(1)}%
    </span>
  </div>
);

// ── Extracted row ──────────────────────────────────────────────────────────────

const ExtractedRow: React.FC<{
  label: string;
  value: string | number | null | undefined;
  source?: 'extracted' | 'derived' | 'imputed';
  icon?: React.ReactNode;
}> = ({ label, value, source = 'extracted', icon }) => {
  if (value === null || value === undefined) return null;
  const sourceColor = source === 'extracted' ? '#16a34a' : source === 'derived' ? '#1d4ed8' : '#d97706';
  return (
    <div className="flex items-center justify-between py-2.5 border-b border-[#F5F0E7] last:border-0">
      <span className="flex items-center gap-1.5 text-xs text-[#716B63]">
        {icon && <span className="text-[#B5ADA3]">{icon}</span>}
        {label}
      </span>
      <div className="flex items-center gap-2">
        <span className="text-xs font-semibold text-[#111111]">{String(value)}</span>
        <span className="w-1.5 h-1.5 rounded-full" style={{ background: sourceColor }} title={source} />
      </div>
    </div>
  );
};

// ── Main ML Result Panel ───────────────────────────────────────────────────────

const MLResultPanel: React.FC<{ result: MLPredictPDFResult; onReset: () => void }> = ({ result, onReset }) => {
  // delay_risk / risk_label may be null when reliability = "insufficient" (High Court / no hearings)
  const riskKey = (result.delay_risk?.risk_label ?? null) as 'Low' | 'Medium' | 'High' | null;
  const rc = riskKey ? RISK_CFG[riskKey] : null;
  const probabilities = result.delay_risk?.probabilities ?? null;
  const { duration } = result;
  const ef = result.extracted_fields;

  const reliability = ef?.reliability ?? 'low';
  const isInsufficient = reliability === 'insufficient' || !result.delay_risk;
  const isLowReliability = reliability === 'low';
  const isMediumReliability = reliability === 'medium';

  // Use actual_case_type_key from backend for precise SHAP filtering
  const { increases, reduces } = shapToInsights(result.shap_contributions, ef?.actual_case_type_key);

  const elapsedDays = ef?.elapsed_days ? Math.round(ef.elapsed_days) : null;
  const elapsedLabel = elapsedDays
    ? elapsedDays > 500
      ? `~${Math.floor(elapsedDays / 365)}y ${Math.floor((elapsedDays % 365) / 30)}m (${elapsedDays} days)`
      : `${elapsedDays} days`
    : null;

  const getTag = (key: string): 'extracted' | 'derived' | 'imputed' => {
    if (!ef) return 'imputed';
    if (ef.provenance.extracted.includes(key)) return 'extracted';
    if (ef.provenance.derived.includes(key)) return 'derived';
    return 'imputed';
  };

  // Human-readable labels — prefer display fields, fall back to raw, then mapped
  const courtLabel = ef?.court_type_display ?? ef?.court_type_raw ?? ef?.court_type_mapped ?? '—';
  const caseLabel  = ef?.case_type_display  ?? ef?.case_type_raw  ?? ef?.case_type_mapped  ?? '—';

  // Show "not determined" state when prediction was withheld (isInsufficient) OR
  // when most ML inputs were defaults rather than verified from the PDF.
  const imputed = ef?.provenance?.imputed ?? [];
  const hasImputedHearings = imputed.includes('number_of_hearings') || (ef?.provenance?.unavailable ?? []).includes('number_of_hearings');
  const hasImputedElapsed  = !ef?.elapsed_days;
  const isProxyFilingDate  =
    (ef?.provenance?.approximated ?? []).includes('filing_date') ||
    (result.warnings ?? []).some(w =>
      w.includes('order/judgment date') || w.includes('anchor for elapsed') || w.includes('using order')
    );
  // elapsed < 7 days strongly suggests the filing_date was derived from the order date (not actual filing)
  const elapsedIsSuspect = !ef?.elapsed_days || ef.elapsed_days < 7;
  const mostlyImputed = isInsufficient || (hasImputedHearings && (hasImputedElapsed || isProxyFilingDate || elapsedIsSuspect));

  const hasUnsupportedCourt =
    Boolean(ef?.unsupported_categories?.court_type) ||
    (ef?.provenance?.approximated ?? []).includes('court_type');

  return (
    <div className="space-y-5 animate-fade-in">

      {/* ── Top status bar ── */}
      <div className="flex items-center justify-between flex-wrap gap-2">
        <p className="text-xs text-[#716B63]">AI-powered analysis based on your uploaded court document</p>
        <span className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-xs font-bold bg-[#F5F0E7] text-[#111111] border border-[#DED6C9]">
          {isInsufficient
            ? <><AlertTriangle className="w-3 h-3 text-amber-600" /> Insufficient Verified Data</>
            : <><CheckCircle className="w-3 h-3 text-[#16a34a]" /> Analysis Complete</>}
        </span>
      </div>

      {/* ── Insufficient / Low-reliability banner ── */}
      {isInsufficient ? (
        <div className="rounded-xl border border-amber-300 bg-amber-50 p-4 flex items-start gap-3">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-700" />
          <div>
            <p className="text-xs font-bold text-amber-900">
              Delay risk not determined — insufficient verified inputs
            </p>
            <p className="text-xs mt-0.5 leading-relaxed text-amber-800">
              {hasUnsupportedCourt
                ? `${courtLabel} is outside the ML model's training domain (District & Sessions, Magistrate, Civil, and Commercial courts), and hearing history could not be extracted from this order document. No unverified percentages or disposal estimates are displayed.`
                : 'Required case details (court type, case type, filing date, or hearing history) could not be extracted from this document. No unverified prediction is displayed.'}
            </p>
          </div>
        </div>
      ) : (isLowReliability || isMediumReliability) && (
        <div className={`rounded-xl border p-4 flex items-start gap-3 ${
          isLowReliability ? 'border-amber-300 bg-amber-50' : 'border-[#DED6C9] bg-[#F5F0E7]'
        }`}>
          <AlertTriangle className={`w-4 h-4 shrink-0 mt-0.5 ${isLowReliability ? 'text-amber-600' : 'text-[#716B63]'}`} />
          <div>
            <p className={`text-xs font-bold ${isLowReliability ? 'text-amber-800' : 'text-[#111111]'}`}>
              {isLowReliability ? 'Limited data — prediction based on defaults' : 'Some features estimated from defaults'}
            </p>
            <p className={`text-xs mt-0.5 leading-relaxed ${isLowReliability ? 'text-amber-700' : 'text-[#716B63]'}`}>
              {isLowReliability
                ? 'This PDF did not contain hearing history, filing date, or adjournment data. ' +
                  'The model used training-time defaults for missing inputs. ' +
                  'Numbers shown are indicative estimates only — not verified from your document.'
                : 'Filing date was used to derive elapsed days, but some other features were estimated.'}
            </p>
          </div>
        </div>
      )}

      {/* ── Risk card (dark) ── */}
      <div className={`rounded-2xl border border-[#DED6C9] p-6 text-white ${(isLowReliability || isInsufficient) ? 'bg-[#2a2a2a]' : 'bg-[#111111]'}`}>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-6 items-center">
          <div>
            <p className="text-xs font-bold uppercase tracking-widest text-[#B5ADA3] mb-1">Case Delay Risk</p>
            {/* Show "Not Determined" when: (a) reliability=insufficient (riskKey null) OR (b) mostlyImputed */}
            {(!riskKey || mostlyImputed) ? (
              <>
                <p className="text-xl font-extrabold text-[#B5ADA3] mb-1">Not Determined</p>
                <p className="text-xs text-[#B5ADA3]">
                  {hasUnsupportedCourt
                    ? 'Court type outside training domain & missing hearing history'
                    : 'Insufficient verified inputs from PDF'}
                </p>
              </>
            ) : (
              <>
                <div className="flex items-center gap-2 mb-2">
                  {riskKey === 'High'
                    ? <AlertTriangle className="w-6 h-6" style={{ color: rc!.accent }} />
                    : riskKey === 'Medium'
                    ? <AlertCircle className="w-6 h-6" style={{ color: rc!.accent }} />
                    : <CheckCircle className="w-6 h-6" style={{ color: rc!.accent }} />}
                  <p className="text-2xl font-black" style={{ color: rc!.accent }}>{rc!.label}</p>
                </div>
                <p className="text-5xl font-black text-white mb-1">
                  {result.delay_risk!.confidence_pct.toFixed(1)}%
                </p>
                <p className="text-xs text-[#B5ADA3]">
                  Model confidence · {isLowReliability ? 'Based on defaults — not verified' : 'Indicative only'}
                </p>
              </>
            )}
          </div>
          <div className="space-y-2.5">
            {(!riskKey || mostlyImputed) ? (
              <p className="text-xs text-[#B5ADA3] italic leading-relaxed">
                Probabilities not shown — verified hearing history and supported court-domain inputs were not found in this document.
                Upload a full case history document for a verified prediction.
              </p>
            ) : (
              <>
                {probabilities && (
                  <>
                    <ProbBar label="High Risk"   value={probabilities.high}   isWinner={riskKey === 'High'} />
                    <ProbBar label="Medium Risk" value={probabilities.medium} isWinner={riskKey === 'Medium'} />
                    <ProbBar label="Low Risk"    value={probabilities.low}    isWinner={riskKey === 'Low'} />
                  </>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      {/* ── Duration cards ── */}
      <div className="grid grid-cols-2 gap-3">
        <div className="rounded-xl border border-[#DED6C9] bg-[#F5F0E7] p-4">
          <div className="flex items-center gap-2 mb-1.5">
            <Clock className="w-4 h-4 text-[#716B63]" />
            <p className="text-xs text-[#716B63] font-semibold">Estimated Remaining Time</p>
          </div>
          {(!duration || mostlyImputed) ? (
            <p className="text-sm font-semibold text-[#B5ADA3] italic">Not determined</p>
          ) : (
            <>
              <p className="text-2xl font-extrabold text-[#111111]">{duration.remaining_days} Days</p>
              <p className="text-xs text-[#B5ADA3]">≈ {duration.remaining_months} months</p>
              {isLowReliability && <p className="text-[10px] text-amber-600 mt-1">Based on estimated inputs</p>}
            </>
          )}
        </div>
        <div className="rounded-xl border border-[#DED6C9] bg-[#F5F0E7] p-4">
          <div className="flex items-center gap-2 mb-1.5">
            <Calendar className="w-4 h-4 text-[#716B63]" />
            <p className="text-xs text-[#716B63] font-semibold">Expected Disposal</p>
          </div>
          {(!duration || mostlyImputed) ? (
            <p className="text-sm font-semibold text-[#B5ADA3] italic">Not determined</p>
          ) : (
            <>
              <p className="text-xl font-extrabold text-[#111111]">
                {new Date(duration.expected_disposal_date).toLocaleDateString('en-IN', {
                  day: 'numeric', month: 'short', year: 'numeric',
                })}
              </p>
              <p className="text-xs text-[#B5ADA3]">ML Model Estimate · Not from PDF</p>
              {isLowReliability && <p className="text-[10px] text-amber-600 mt-1">Based on estimated inputs</p>}
            </>
          )}
        </div>
      </div>

      {/* ── Why This Prediction? ── */}
      <div className="rounded-2xl border border-[#DED6C9] bg-[#FFFCF7] p-5">
        <div className="flex items-center gap-2 mb-4">
          <Lightbulb className="w-4 h-4 text-[#111111]" />
          <p className="text-sm font-extrabold text-[#111111]">Why This Prediction?</p>
        </div>

        {mostlyImputed ? (
          <p className="text-xs text-[#B5ADA3] italic leading-relaxed">
            SHAP explanations are not shown when most features were not extracted from the PDF.
            The model relied on training-time defaults, so individual factor explanations would not
            reflect the actual characteristics of this case.
          </p>
        ) : (
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            {increases.length > 0 && (
              <div className="rounded-xl bg-[#111111] p-4">
                <p className="text-xs font-bold text-[#B5ADA3] uppercase tracking-widest mb-3 flex items-center gap-1.5">
                  <span className="w-2 h-2 rounded-full bg-red-400 inline-block" />
                  Factors increasing delay risk
                </p>
                <ul className="space-y-2.5">
                  {increases.map((msg, i) => (
                    <li key={i} className="flex items-start gap-2.5">
                      <span className="mt-1 w-4 h-4 rounded-full bg-[#DED6C9] flex items-center justify-center shrink-0 text-[#111111] text-[9px] font-black">{i + 1}</span>
                      <span className="text-xs text-[#F5F0E7] leading-relaxed">{msg}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {reduces.length > 0 && (
              <div className="rounded-xl border border-[#DED6C9] bg-[#F5F0E7] p-4">
                <p className="text-xs font-bold text-[#716B63] uppercase tracking-widest mb-3 flex items-center gap-1.5">
                  <span className="w-2 h-2 rounded-full bg-green-500 inline-block" />
                  Factors reducing delay risk
                </p>
                <ul className="space-y-2.5">
                  {reduces.map((msg, i) => (
                    <li key={i} className="flex items-start gap-2.5">
                      <span className="mt-1 w-4 h-4 rounded-full bg-[#DED6C9] flex items-center justify-center shrink-0 text-[#111111] text-[9px] font-black">{i + 1}</span>
                      <span className="text-xs text-[#716B63] leading-relaxed">{msg}</span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
            {increases.length === 0 && reduces.length === 0 && (
              <p className="text-xs text-[#B5ADA3] italic col-span-2">
                The model's prediction is based on a combination of case features with no single dominant factor.
              </p>
            )}
          </div>
        )}
      </div>

      {/* ── Case Information Extracted ── */}
      {ef && (
        <div className="rounded-2xl border border-[#DED6C9] bg-white p-5">
          <div className="flex items-center justify-between mb-4">
            <div className="flex items-center gap-2">
              <FileText className="w-4 h-4 text-[#716B63]" />
              <p className="text-sm font-bold text-[#111111]">Case Information Extracted</p>
            </div>
            <div className="flex items-center gap-3 text-[10px] text-[#B5ADA3]">
              <span className="flex items-center gap-1"><span className="w-1.5 h-1.5 rounded-full bg-green-500" />extracted</span>
              <span className="flex items-center gap-1"><span className="w-1.5 h-1.5 rounded-full bg-blue-500" />derived</span>
              <span className="flex items-center gap-1"><span className="w-1.5 h-1.5 rounded-full bg-amber-500" />estimated</span>
            </div>
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-x-6">
            <div>
              {/* Show human-readable display label for case type (e.g. BNSS provision) */}
              <ExtractedRow label="Case Type"    value={caseLabel}   source={getTag('case_type')} />
              {/* Show raw court name from PDF (e.g. "High Court at Calcutta"), not ML-mapped label */}
              <ExtractedRow label="Court"        value={courtLabel}  source={hasUnsupportedCourt ? 'derived' : getTag('court_type')} />
              <ExtractedRow
                label={isProxyFilingDate ? 'Order Date (Anchor)' : 'Filing Date'}
                value={ef.filing_date}
                source={isProxyFilingDate ? 'derived' : 'extracted'}
              />
              {!(isProxyFilingDate && elapsedIsSuspect) && (
                <ExtractedRow label="Elapsed Days" value={elapsedLabel} source={getTag('elapsed_days')} />
              )}
              {ef.case_id && <ExtractedRow label="Case ID" value={ef.case_id} source="extracted" />}
            </div>
            <div>
              {ef.number_of_hearings !== null && ef.number_of_hearings !== undefined && (
                <ExtractedRow label="Hearing Count"   value={Math.round(ef.number_of_hearings)}    source={getTag('number_of_hearings')} />
              )}
              {ef.number_of_adjournments !== null && ef.number_of_adjournments !== undefined && (
                <ExtractedRow label="Adjournments"    value={Math.round(ef.number_of_adjournments)} source={getTag('number_of_adjournments')} />
              )}
              {ef.judge_transfer_count !== null && ef.judge_transfer_count !== undefined && (
                <ExtractedRow label="Judge Transfers" value={Math.round(ef.judge_transfer_count)}  source={getTag('judge_transfer_count')} />
              )}
            </div>
          </div>

          {/* Court approximation note */}
          {(hasUnsupportedCourt || (ef.court_type_mapped && ef.court_type_raw &&
           ef.court_type_mapped.toLowerCase() !== ef.court_type_raw.toLowerCase())) && (
            <div className="mt-3 pt-3 border-t border-[#F0EAE0]">
              <p className="text-[10px] text-amber-700 flex items-start gap-1.5 leading-relaxed">
                <AlertTriangle className="w-3 h-3 shrink-0 mt-0.5" />
                <span>
                  <strong>{courtLabel}</strong> is not in the model's training data (which covers only District &amp; Sessions,
                  Magistrate, Civil, and Commercial courts).{isInsufficient
                    ? ' Because verified hearing history is also absent, no ML prediction was generated.'
                    : ' The prediction used the nearest available category as an approximation — accuracy for High Court cases is reduced.'}
                </span>
              </p>
            </div>
          )}

          <div className="mt-3 pt-3 border-t border-[#F0EAE0] flex items-center justify-between flex-wrap gap-2">
            <span className="text-[10px] text-[#B5ADA3]">
              Extraction reliability:{' '}
              <span className={`font-bold uppercase ${(isLowReliability || isInsufficient) ? 'text-amber-600' : 'text-[#716B63]'}`}>
                {ef.reliability}
              </span>
            </span>
            {ef.provenance.unavailable.length > 0 && (
              <span className="text-[10px] text-[#B5ADA3]">
                Not found: {ef.provenance.unavailable.join(', ')}
              </span>
            )}
          </div>
        </div>
      )}

      {/* ── Disclaimer ── */}
      <div className="rounded-xl border border-[#DED6C9] bg-[#F5F0E7] p-4 flex items-start gap-3">
        <Info className="w-4 h-4 text-[#716B63] shrink-0 mt-0.5" />
        <p className="text-xs text-[#716B63] leading-relaxed">
          This prediction is based on the information available in your uploaded document and is trained on
          synthetic data. It is <strong className="text-[#111111]">indicative only</strong> and not a
          guarantee of case disposal. The expected disposal date is a <strong className="text-[#111111]">model estimate</strong> —
          it is not extracted from the PDF.
        </p>
      </div>

      <button
        onClick={onReset}
        className="text-xs text-[#B5ADA3] hover:text-[#716B63] transition-colors flex items-center gap-1.5"
      >
        <RefreshCw className="w-3 h-3" /> Re-upload PDF to refresh prediction
      </button>
    </div>
  );
};

// ── Delay Risk Widget ──────────────────────────────────────────────────────────
// Auto-trigger order:
//   1. record.mlResult from localStorage → instant, no network
//   2. localResult set by handleFileSelect → after user picks file
//   3. predictStored (backend) → auto, needs backend running
//   4. fileCache (in-memory) → auto, same tab session
//   5. IndexedDB → auto, same browser
//   6. If nothing → show clean file-picker button

const DelayRiskWidget: React.FC<{ record: UploadedCase }> = ({ record }) => {
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [loading,     setLoading]     = useState(false);
  const [checkingAuto, setCheckingAuto] = useState(false); // true while checking IDB/backend
  const [error,       setError]       = useState('');
  const [localResult, setLocalResult] = useState<MLPredictPDFResult | null>(null);
  const [backendOk,   setBackendOk]   = useState<boolean | null>(null);

  useEffect(() => {
    mlApi.status().then(() => setBackendOk(true)).catch(() => setBackendOk(false));
  }, []);

  const storedResult: MLPredictPDFResult | null = record.mlResult ?? null;
  const result = localResult ?? storedResult;

  const handleFileSelect = useCallback(async (file: File | null) => {
    if (!file) return;
    if (!file.name.toLowerCase().endsWith('.pdf')) { setError('Please select a PDF file.'); return; }
    setLoading(true); setError('');
    try {
      const res = await mlApi.predictPdf(file, record.id);
      setLocalResult(res);
      uploadStore.update(record.id, {
        status:    'complete',
        delayRisk: res.delay_risk?.risk_label
          ? (res.delay_risk.risk_label.toLowerCase() as 'low' | 'medium' | 'high')
          : null,
        mlResult:  res,
      });
      uploadStore.notify();
      void fileStore.save(record.id, file);
    } catch (err: unknown) {
      const raw = err instanceof Error ? err.message : String(err);
      let detail = '';
      try {
        const parsed = JSON.parse(raw) as { detail?: string };
        if (parsed?.detail) detail = parsed.detail;
      } catch {
        // non-JSON error
      }
      setError(
        raw.includes('fetch') || raw.includes('NetworkError') || raw.includes('Failed to fetch')
          ? 'Cannot reach the analysis server. Make sure the backend is running and try again.'
          : detail || 'PDF analysis failed. Ensure the document is a text-based PDF (not a scan).',
      );
    } finally { setLoading(false); }
  }, [record.id]);

  // ── Auto-trigger once backend status is known ──
  useEffect(() => {
    if (result || loading) return;
    // Wait until backend status is resolved (null = still checking)
    if (backendOk === null) return;

    setCheckingAuto(true);

    const tryAutoAnalyse = async () => {
      // 1. Try backend-stored PDF
      if (backendOk === true) {
        try {
          const res = await mlApi.predictStored(record.id);
          setLocalResult(res);
          uploadStore.update(record.id, {
            status:    'complete',
            delayRisk: res.delay_risk?.risk_label
              ? (res.delay_risk.risk_label.toLowerCase() as 'low' | 'medium' | 'high')
              : null,
            mlResult:  res,
          });
          uploadStore.notify();
          setCheckingAuto(false);
          return;
        } catch {
          // Not stored on backend — try local caches
        }
      }

      // 2. Try in-memory file cache (same tab session)
      const memFile = fileCache.get(record.id);
      if (memFile) {
        setCheckingAuto(false);
        await handleFileSelect(memFile);
        return;
      }

      // 3. Try IndexedDB
      const idbFile = await fileStore.get(record.id);
      setCheckingAuto(false);
      if (idbFile) {
        await handleFileSelect(idbFile);
        return;
      }

      // 4. Nothing found — stop spinner and show file picker UI
      setCheckingAuto(false);
    };

    tryAutoAnalyse();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [record.id, backendOk, handleFileSelect]);

  // ── Show result immediately if available ──
  if (result) {
    return <MLResultPanel result={result} onReset={() => { setLocalResult(null); setError(''); }} />;
  }

  // ── Loading / auto-checking spinner ──
  if (loading || checkingAuto || backendOk === null) {
    return (
      <div className="flex flex-col items-center justify-center gap-3 py-10">
        <Loader2 className="w-8 h-8 animate-spin text-[#111111]" />
        <p className="text-sm font-semibold text-[#111111]">
          {loading ? 'Analysing document…' : 'Checking for saved document…'}
        </p>
        <p className="text-xs text-[#B5ADA3]">
          {loading ? 'Extracting case details and running delay risk model' : 'Looking for previously analysed PDF'}
        </p>
      </div>
    );
  }

  // ── File picker UI (clean, single button) ──
  return (
    <div className="space-y-4">

      {/* Backend status indicator */}
      <div className="flex items-center gap-2">
        <span
          className="w-2 h-2 rounded-full"
          style={{ background: backendOk === true ? '#16a34a' : '#dc2626' }}
        />
        <span className="text-xs font-semibold text-[#716B63]">
          {backendOk === true ? 'ML engine ready' : 'Backend not running — start it and return here'}
        </span>
      </div>

      {/* Main card */}
      <div className="rounded-2xl border border-[#DED6C9] bg-[#F5F0E7] p-6">
        <div className="flex items-start gap-4">
          <div className="w-12 h-12 rounded-xl bg-[#111111] flex items-center justify-center shrink-0">
            <TrendingUp className="w-5 h-5 text-white" />
          </div>
          <div className="flex-1">
            <p className="text-sm font-bold text-[#111111]">Analyse Delay Risk</p>
            <p className="text-xs text-[#716B63] mt-1">
              Select <strong>{record.fileName}</strong> from your device.
              The AI will extract case details and predict delay risk automatically.
            </p>
            <p className="text-xs text-[#B5ADA3] mt-1">
              Once analysed, results will appear instantly next time — no re-upload needed.
            </p>
          </div>
        </div>

        <div className="mt-5">
          <button
            disabled={backendOk !== true}
            onClick={() => fileInputRef.current?.click()}
            className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl text-sm font-bold
                       bg-[#111111] text-white hover:bg-[#333333] disabled:opacity-40
                       disabled:cursor-not-allowed transition-colors"
          >
            <Upload className="w-4 h-4" />
            Select {record.fileName} &amp; Analyse
          </button>
          <input
            ref={fileInputRef}
            type="file"
            accept=".pdf,application/pdf"
            className="hidden"
            onChange={e => handleFileSelect(e.target.files?.[0] ?? null)}
          />
        </div>
      </div>

      {/* Error message */}
      {error && (
        <div className="flex items-start gap-2 px-4 py-3 rounded-xl bg-red-50 border border-red-200">
          <AlertCircle className="w-4 h-4 text-red-500 shrink-0 mt-0.5" />
          <p className="text-xs text-red-700">{error}</p>
        </div>
      )}

      {backendOk === false && (
        <div className="rounded-xl border border-[#DED6C9] bg-[#111111] p-4 flex items-start gap-3">
          <AlertCircle className="w-4 h-4 text-[#DED6C9] shrink-0 mt-0.5" />
          <div>
            <p className="text-xs font-bold text-white">Backend not running</p>
            <p className="text-xs text-[#B5ADA3] mt-1">
              Start the ML backend then refresh this page — analysis will run automatically.
            </p>
            <code className="block mt-2 text-[10px] text-[#B5ADA3] bg-black/40 rounded px-2 py-1">
              cd court-mind/backend &amp;&amp; uvicorn app.main:app --reload
            </code>
          </div>
        </div>
      )}
    </div>
  );
};

// ── Page ───────────────────────────────────────────────────────────────────────

const AiAnalysisDetailPage: React.FC = () => {
  const { caseId } = useParams<{ caseId: string }>();
  const navigate   = useNavigate();
  const [record, setRecord] = useState<UploadedCase | null | undefined>(undefined);

  useEffect(() => {
    if (!caseId) { setRecord(null); return; }
    setRecord(uploadStore.get(caseId) ?? null);
    const unsub = uploadStore.onChange(() => setRecord(uploadStore.get(caseId) ?? null));
    return unsub;
  }, [caseId]);

  if (record === undefined) {
    return (
      <div className="p-6 lg:p-8 flex items-center justify-center min-h-64">
        <div className="w-5 h-5 border-2 border-[#DED6C9] border-t-[#111111] rounded-full animate-spin" />
      </div>
    );
  }

  if (record === null) {
    return (
      <div className="p-6 lg:p-8 max-w-3xl animate-fade-in">
        <button onClick={() => navigate('/user/ai-analysis')}
          className="flex items-center gap-2 text-sm font-semibold text-[#716B63] hover:text-[#111111] transition-colors mb-6">
          <ArrowLeft className="w-4 h-4" /> Back to AI Analysis
        </button>
        <div className="bg-white rounded-2xl border border-[#DED6C9] p-10 flex flex-col items-center text-center">
          <AlertCircle className="w-8 h-8 text-[#DED6C9] mb-3" />
          <p className="text-sm font-bold text-[#111111] mb-5">Document not found</p>
          <Button variant="primary" onClick={() => navigate('/user/ai-analysis')} id="detail-back-btn">
            Back to AI Analysis
          </Button>
        </div>
      </div>
    );
  }

  const sc = STATUS_CFG[record.status];
  const uploadDate = new Date(record.uploadedAt).toLocaleDateString('en-IN', {
    day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit',
  });

  return (
    <div className="p-6 lg:p-8 animate-fade-in max-w-3xl">
      <button onClick={() => navigate('/user/ai-analysis')}
        className="flex items-center gap-2 text-sm font-semibold text-[#716B63] hover:text-[#111111] transition-colors mb-6"
        id="detail-back-link">
        <ArrowLeft className="w-4 h-4" /> Back to AI Analysis
      </button>

      <div className="mb-6">
        <p className="text-xs text-[#B5ADA3] mb-1 font-medium">Citizen / AI Analysis / Document Detail</p>
        <h1 className="text-2xl font-extrabold text-[#111111] leading-tight break-all">{record.fileName}</h1>
        <div className="flex items-center gap-1.5 mt-2">
          <span className="w-2 h-2 rounded-full" style={{ background: sc.dot }} />
          <span className="text-sm font-semibold" style={{ color: sc.text }}>{sc.label}</span>
        </div>
      </div>

      <div className="space-y-4">
        {/* Document Details */}
        <Section id="doc" title="Document Details" icon={<FileText className="w-4 h-4" />} defaultOpen={false}>
          <div className="divide-y divide-[#F0EAE0]">
            <InfoRow label="Filename"      value={record.fileName} />
            <InfoRow label="Case Number"   value={record.caseNumber ?? <span className="text-[#B5ADA3] italic font-normal">Not provided</span>} />
            <InfoRow label="Document Type" value={getDocTypeLabel(record.docType)} />
            <InfoRow label="Court"         value={record.court ?? <span className="text-[#B5ADA3] italic font-normal">Not provided</span>} />
            <InfoRow label="File Size"     value={formatFileSize(record.fileSizeBytes)} />
            <InfoRow label="Upload Date"   value={<span className="flex items-center gap-1.5"><Clock className="w-3.5 h-3.5 text-[#B5ADA3]" />{uploadDate}</span>} />
          </div>
        </Section>

        {/* RAG Analysis */}
        <Section id="rag" title="AI Document Analysis" icon={<Scale className="w-4 h-4" />} defaultOpen={false}>
          <div className="flex items-start gap-3 px-4 py-4 rounded-xl bg-[#F5F0E7] border border-[#DED6C9]">
            <Info className="w-4 h-4 text-[#716B63] shrink-0 mt-0.5" />
            <p className="text-xs text-[#716B63]">
              Full document analysis (RAG pipeline) will appear here once connected.
            </p>
          </div>
        </Section>

        {/* Delay Risk Assessment */}
        <Section id="delay-risk" title="Delay Risk Assessment" icon={<TrendingUp className="w-4 h-4" />} defaultOpen>
          <DelayRiskWidget record={record} />
          <div className="mt-5 rounded-xl p-4 flex items-center justify-between bg-[#111111]">
            <div>
              <p className="text-sm font-bold text-white">Need legal help?</p>
              <p className="text-xs text-[#B5ADA3] mt-0.5">Connect with a Bar Council verified lawyer.</p>
            </div>
            <Link to="/user/lawyers">
              <Button variant="secondary" size="sm" id="detail-find-lawyer">Find Lawyer</Button>
            </Link>
          </div>
        </Section>

        <div className="flex flex-wrap gap-3 pt-2">
          <Button variant="outline" size="sm" onClick={() => navigate('/user/ai-analysis')}
            leftIcon={<ArrowLeft className="w-3.5 h-3.5" />} id="detail-back-btn-bottom">
            All Documents
          </Button>
          <Link to="/user/upload">
            <Button variant="outline" size="sm" leftIcon={<Upload className="w-3.5 h-3.5" />} id="detail-upload-more">
              Upload Another
            </Button>
          </Link>
        </div>
      </div>
    </div>
  );
};

export default AiAnalysisDetailPage;
