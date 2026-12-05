import React, { useState, useEffect, useCallback } from 'react';
import { Link } from 'react-router-dom';
import {
  TrendingUp, AlertCircle, ChevronRight, Upload, Info,
  FileText, Zap, BarChart2, Clock, Calendar, AlertTriangle,
  CheckCircle, Loader2, ChevronDown, ChevronUp,
} from 'lucide-react';
import { PageHeader, Button } from '../../components/common';
import { uploadStore, type UploadedCase } from '../../services/uploadStore';
import { mlApi, type MLPredictPayload, type MLPredictResult } from '../../services/api';

// ─── Risk config ─────────────────────────────────────────────────────────────

const RISK_CFG = {
  High:   { label: 'High Risk',   bg: '#fef2f2', border: '#fecaca', text: '#dc2626', dot: '#ef4444', bar: '#ef4444', badge: 'bg-red-100 text-red-700 border-red-200' },
  Medium: { label: 'Medium Risk', bg: '#fffbeb', border: '#fed7aa', text: '#d97706', dot: '#f59e0b', bar: '#f59e0b', badge: 'bg-amber-100 text-amber-700 border-amber-200' },
  Low:    { label: 'Low Risk',    bg: '#f0fdf4', border: '#bbf7d0', text: '#16a34a', dot: '#22c55e', bar: '#22c55e', badge: 'bg-green-100 text-green-700 border-green-200' },
};

// Legacy uploadStore risk keys
const LEGACY_RISK_CFG = {
  high:   RISK_CFG.High,
  medium: RISK_CFG.Medium,
  low:    RISK_CFG.Low,
};

// ─── Court / case type options ────────────────────────────────────────────────

// Court types that the ML model was trained on (exact strings)
const COURT_TYPES = [
  'District & Sessions Court',
  'Magistrate Court',
  'Subordinate Civil Court',
  'Commercial Court',
];

// Case types that the ML model was trained on (exact strings, Title-cased)
const CASE_TYPES = [
  'Original Suit (Civil Property)',
  'Criminal Case (Warrant/Trial)',
  'Bail Application (Crpc 439)',
  'Family Court Matrimonial Petition',
  'Motor Accident Claims (Mact)',
  'Negotiable Instruments Act (Cheque Bounce S.138)',
  'Writ Petition (Constitutional / Hc)',
  'Execution Petition',
  'Land Acquisition Reference',
  'Summary Criminal Case',
  'Commercial Dispute (Commercial Courts Act)',
  'Arbitration Section 34 / 9',
];

const ACTS_OPTIONS = [
  'Code of Civil Procedure 1908',
  'Indian Penal Code 1860',
  'Hindu Marriage Act 1955',
  'Consumer Protection Act 2019',
  'Industrial Disputes Act 1947',
  'Constitution of India',
  'Code of Criminal Procedure 1973',
  'Transfer of Property Act 1882',
];

// ─── Helper: format feature name ──────────────────────────────────────────────

function formatFeatureName(key: string): string {
  return key
    .replace(/_/g, ' ')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .split(' ')
    .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
    .join(' ');
}

// ─── Sub-components ───────────────────────────────────────────────────────────

interface ProbBarProps {
  label: string;
  value: number;
  color: string;
}
const ProbBar: React.FC<ProbBarProps> = ({ label, value, color }) => (
  <div className="mb-2">
    <div className="flex justify-between mb-1">
      <span className="text-xs font-semibold text-[#111111]">{label}</span>
      {/* value is already a percentage (0–100) from backend */}
      <span className="text-xs text-[#716B63]">{value.toFixed(1)}%</span>
    </div>
    <div className="h-2 rounded-full overflow-hidden bg-[#F5F0E7] border border-[#DED6C9]">
      <div
        className="h-full rounded-full transition-all duration-700"
        style={{ width: `${Math.min(value, 100)}%`, background: color }}
      />
    </div>
  </div>
);

// SHAP row
interface ShapRowProps { name: string; value: number; }
const ShapRow: React.FC<ShapRowProps> = ({ name, value }) => {
  const positive = value > 0;
  const absVal = Math.abs(value);
  const maxBar = 0.5; // normalise bar width
  const pct = Math.min((absVal / maxBar) * 100, 100);
  return (
    <div className="flex items-center gap-3 py-1.5">
      <span className="text-xs text-[#716B63] w-44 shrink-0 truncate">{formatFeatureName(name)}</span>
      <div className="flex-1 flex items-center gap-1.5">
        <div className="flex-1 h-1.5 rounded-full bg-[#F5F0E7] overflow-hidden">
          <div
            className="h-full rounded-full"
            style={{
              width: `${pct}%`,
              background: positive ? '#ef4444' : '#22c55e',
            }}
          />
        </div>
        <span
          className="text-xs font-semibold w-14 text-right"
          style={{ color: positive ? '#dc2626' : '#16a34a' }}
        >
          {positive ? '+' : ''}{value.toFixed(3)}
        </span>
      </div>
    </div>
  );
};

// Overview card
function computeStats(cases: UploadedCase[]) {
  const analysed = cases.filter((c) => c.status === 'complete' && c.delayRisk);
  const pending  = cases.filter((c) => c.status === 'pending' || c.status === 'processing');
  const high     = analysed.filter((c) => c.delayRisk === 'high').length;
  const medium   = analysed.filter((c) => c.delayRisk === 'medium').length;
  const low      = analysed.filter((c) => c.delayRisk === 'low').length;
  return { total: cases.length, analysed: analysed.length, pending: pending.length, high, medium, low };
}

const CaseRiskRow: React.FC<{ record: UploadedCase }> = ({ record }) => {
  const rc = record.delayRisk ? LEGACY_RISK_CFG[record.delayRisk] : null;
  return (
    <div className="flex items-center gap-4 py-3 border-b border-[#DED6C9] last:border-0">
      <div className="w-8 h-8 rounded-lg flex items-center justify-center shrink-0 bg-[#F5F0E7] border border-[#DED6C9]">
        <FileText className="w-3.5 h-3.5 text-[#111111]" />
      </div>
      <div className="flex-1 min-w-0">
        <p className="text-sm font-semibold text-[#111111] truncate">{record.fileName}</p>
        <p className="text-xs text-[#716B63]">
          {record.caseNumber ? `Case ${record.caseNumber}` : 'Case number not provided'}
        </p>
      </div>
      {rc ? (
        <span
          className="px-2.5 py-1 rounded-full text-xs font-bold shrink-0"
          style={{ background: rc.bg, color: rc.text, border: `1px solid ${rc.border}` }}
        >
          {rc.label}
        </span>
      ) : (
        <span className="px-2.5 py-1 rounded-full text-xs font-semibold shrink-0 bg-[#F5F0E7] text-[#716B63] border border-[#DED6C9]">
          {record.status === 'processing' ? 'Processing…' : 'Pending'}
        </span>
      )}
    </div>
  );
};

// ─── Prediction result panel ──────────────────────────────────────────────────

interface ResultPanelProps { result: MLPredictResult; }
const ResultPanel: React.FC<ResultPanelProps> = ({ result }) => {
  const [showShap, setShowShap] = useState(false);
  const riskKey = result.delay_risk.risk_label; // 'Low' | 'Medium' | 'High'
  const rc = RISK_CFG[riskKey];
  const { probabilities } = result.delay_risk;
  const { duration } = result;

  // Sort SHAP by absolute value descending, take top 10
  const shapEntries = Object.entries(result.shap_contributions)
    .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
    .slice(0, 10);

  return (
    <div className="animate-fade-in space-y-4">
      {/* Risk badge + confidence */}
      <div
        className="rounded-2xl p-5 border"
        style={{ background: rc.bg, borderColor: rc.border }}
      >
        <div className="flex items-center gap-3 mb-3">
          <div
            className="w-10 h-10 rounded-xl flex items-center justify-center"
            style={{ background: rc.text + '22', border: `1.5px solid ${rc.border}` }}
          >
            {riskKey === 'High' ? (
              <AlertTriangle className="w-5 h-5" style={{ color: rc.text }} />
            ) : riskKey === 'Medium' ? (
              <AlertCircle className="w-5 h-5" style={{ color: rc.text }} />
            ) : (
              <CheckCircle className="w-5 h-5" style={{ color: rc.text }} />
            )}
          </div>
          <div>
            <p className="text-lg font-extrabold" style={{ color: rc.text }}>{rc.label}</p>
            <p className="text-xs" style={{ color: rc.text + 'bb' }}>
              Confidence: {result.delay_risk.confidence_pct.toFixed(1)}%
            </p>
          </div>
        </div>

        {/* Probability bars */}
        <div className="mt-4">
          <p className="text-xs font-bold text-[#111111] mb-2">Class Probabilities</p>
          <ProbBar label="High Risk"   value={probabilities.high}   color={RISK_CFG.High.bar} />
          <ProbBar label="Medium Risk" value={probabilities.medium} color={RISK_CFG.Medium.bar} />
          <ProbBar label="Low Risk"    value={probabilities.low}    color={RISK_CFG.Low.bar} />
        </div>
      </div>

      {/* Duration card */}
      <div className="bg-white rounded-2xl border border-[#DED6C9] p-5">
        <div className="flex items-center gap-2 mb-4">
          <Clock className="w-4 h-4 text-[#716B63]" />
          <p className="text-sm font-bold text-[#111111]">Estimated Remaining Duration</p>
        </div>
        <div className="grid grid-cols-2 gap-4">
          <div className="rounded-xl bg-[#F5F0E7] border border-[#DED6C9] p-3 text-center">
            <p className="text-2xl font-extrabold text-[#111111]">{duration.remaining_days}</p>
            <p className="text-xs text-[#716B63] mt-0.5">Days</p>
          </div>
          <div className="rounded-xl bg-[#F5F0E7] border border-[#DED6C9] p-3 text-center">
            <p className="text-2xl font-extrabold text-[#111111]">{duration.remaining_months}</p>
            <p className="text-xs text-[#716B63] mt-0.5">Months</p>
          </div>
        </div>
        <div className="mt-3 flex items-center gap-2 text-xs text-[#716B63]">
          <Calendar className="w-3.5 h-3.5 shrink-0" />
          <span>
            Expected disposal: <strong className="text-[#111111]">{duration.expected_disposal_date}</strong>
          </span>
        </div>
        <div className="mt-1 text-xs text-[#716B63]">
          Confidence range: {duration.confidence_range_days[0]}–{duration.confidence_range_days[1]} days
        </div>
      </div>

      {/* SHAP explanations */}
      {shapEntries.length > 0 && (
        <div className="bg-white rounded-2xl border border-[#DED6C9] p-5">
          <button
            className="w-full flex items-center justify-between"
            onClick={() => setShowShap((v) => !v)}
            aria-expanded={showShap}
          >
            <div className="flex items-center gap-2">
              <BarChart2 className="w-4 h-4 text-[#716B63]" />
              <p className="text-sm font-bold text-[#111111]">SHAP Feature Explanations</p>
            </div>
            {showShap
              ? <ChevronUp className="w-4 h-4 text-[#716B63]" />
              : <ChevronDown className="w-4 h-4 text-[#716B63]" />}
          </button>
          {showShap && (
            <div className="mt-4">
              <p className="text-xs text-[#716B63] mb-3">
                <span className="text-red-500 font-semibold">Red bars</span> increase delay risk ·{' '}
                <span className="text-green-600 font-semibold">Green bars</span> reduce delay risk
              </p>
              {shapEntries.map(([k, v]) => (
                <ShapRow key={k} name={k} value={v} />
              ))}
            </div>
          )}
        </div>
      )}

      {/* Warnings */}
      {result.warnings.length > 0 && (
        <div className="flex items-start gap-3 px-4 py-3 rounded-xl bg-amber-50 border border-amber-200">
          <AlertCircle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
          <div>
            {result.warnings.map((w, i) => (
              <p key={i} className="text-xs text-amber-700">{w}</p>
            ))}
          </div>
        </div>
      )}

      {/* Model info */}
      <p className="text-xs text-[#B5ADA3] text-center">
        Classifier: {result.classifier_model} · Regressor: {result.regressor_model}
      </p>

      {/* Disclaimer */}
      <div className="flex items-start gap-3 px-4 py-3 rounded-xl bg-[#F5F0E7] border border-[#DED6C9]">
        <Info className="w-4 h-4 text-[#716B63] shrink-0 mt-0.5" />
        <p className="text-xs text-[#716B63]">
          Predictions are generated by an AI model trained on synthetic court data.
          Results are <strong>indicative only</strong> and not legally binding.
          Consult a qualified lawyer for case-specific advice.
        </p>
      </div>
    </div>
  );
};

// ─── Prediction form ──────────────────────────────────────────────────────────

interface PredictFormProps {
  onResult: (r: MLPredictResult) => void;
  onError: (e: string) => void;
}

const PredictForm: React.FC<PredictFormProps> = ({ onResult, onError }) => {
  const [loading, setLoading] = useState(false);
  const [form, setForm] = useState<Partial<MLPredictPayload>>({
    court_type: '',
    case_type: '',
  });

  const set = (key: keyof MLPredictPayload, value: string | number) =>
    setForm((f) => ({ ...f, [key]: value }));

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!form.court_type || !form.case_type) {
      onError('Court type and case type are required.');
      return;
    }
    setLoading(true);
    onError('');
    try {
      const result = await mlApi.predict(form as MLPredictPayload);
      onResult(result);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : 'Prediction failed. Is the backend running?';
      onError(msg);
    } finally {
      setLoading(false);
    }
  };

  const labelClass = 'block text-xs font-semibold text-[#111111] mb-1.5';
  const inputClass =
    'w-full text-sm text-[#111111] bg-white border border-[#DED6C9] rounded-xl px-3 py-2.5 ' +
    'focus:outline-none focus:ring-2 focus:ring-black/10 focus:border-[#111111] transition';
  const selectClass = inputClass;

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      {/* Required fields */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div>
          <label className={labelClass}>Court Type <span className="text-red-500">*</span></label>
          <select
            className={selectClass}
            value={form.court_type ?? ''}
            onChange={(e) => set('court_type', e.target.value)}
            required
          >
            <option value="">Select court type…</option>
            {COURT_TYPES.map((c) => <option key={c}>{c}</option>)}
          </select>
        </div>
        <div>
          <label className={labelClass}>Case Type <span className="text-red-500">*</span></label>
          <select
            className={selectClass}
            value={form.case_type ?? ''}
            onChange={(e) => set('case_type', e.target.value)}
            required
          >
            <option value="">Select case type…</option>
            {CASE_TYPES.map((c) => <option key={c}>{c}</option>)}
          </select>
        </div>
      </div>

      {/* Optional numeric fields */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
        <div>
          <label className={labelClass}>Total Hearings</label>
          <input
            type="number"
            className={inputClass}
            min={0}
            placeholder="e.g. 8"
            value={form.number_of_hearings ?? ''}
            onChange={(e) => set('number_of_hearings', Number(e.target.value))}
          />
        </div>
        <div>
          <label className={labelClass}>Adjournments</label>
          <input
            type="number"
            className={inputClass}
            min={0}
            placeholder="e.g. 4"
            value={form.number_of_adjournments ?? ''}
            onChange={(e) => set('number_of_adjournments', Number(e.target.value))}
          />
        </div>
        <div>
          <label className={labelClass}>Judge Transfers</label>
          <input
            type="number"
            className={inputClass}
            min={0}
            placeholder="e.g. 1"
            value={form.judge_transfer_count ?? ''}
            onChange={(e) => set('judge_transfer_count', Number(e.target.value))}
          />
        </div>
      </div>

      {/* Date fields */}
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
        <div>
          <label className={labelClass}>Filing Date</label>
          <input
            type="date"
            className={inputClass}
            value={form.filing_date ?? ''}
            onChange={(e) => set('filing_date', e.target.value)}
          />
        </div>
        <div>
          <label className={labelClass}>First Hearing Date</label>
          <input
            type="date"
            className={inputClass}
            value={form.first_hearing_date ?? ''}
            onChange={(e) => set('first_hearing_date', e.target.value)}
          />
        </div>
      </div>

      {/* Acts/Sections */}
      <div>
        <label className={labelClass}>Applicable Act / Section</label>
        <select
          className={selectClass}
          value={form.acts_sections ?? ''}
          onChange={(e) => set('acts_sections', e.target.value)}
        >
          <option value="">Select act (optional)…</option>
          {ACTS_OPTIONS.map((a) => <option key={a}>{a}</option>)}
        </select>
      </div>

      {/* Gender flags */}
      <div className="grid grid-cols-2 gap-4">
        <div>
          <label className={labelClass}>Female Petitioner</label>
          <select
            className={selectClass}
            value={form.female_petitioner ?? ''}
            onChange={(e) => set('female_petitioner', Number(e.target.value))}
          >
            <option value="">Unknown</option>
            <option value="1">Yes</option>
            <option value="0">No</option>
          </select>
        </div>
        <div>
          <label className={labelClass}>Female Defendant</label>
          <select
            className={selectClass}
            value={form.female_defendant ?? ''}
            onChange={(e) => set('female_defendant', Number(e.target.value))}
          >
            <option value="">Unknown</option>
            <option value="1">Yes</option>
            <option value="0">No</option>
          </select>
        </div>
      </div>

      <Button
        type="submit"
        variant="primary"
        disabled={loading}
        leftIcon={loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Zap className="w-4 h-4" />}
        id="ml-predict-btn"
      >
        {loading ? 'Predicting…' : 'Predict Delay Risk'}
      </Button>
    </form>
  );
};

// ─── Main page ────────────────────────────────────────────────────────────────

const DelayRiskPage: React.FC = () => {
  const [cases, setCases] = useState<UploadedCase[]>([]);
  const [result, setResult] = useState<MLPredictResult | null>(null);
  const [error, setError] = useState('');
  const [mlReady, setMlReady] = useState<boolean | null>(null);

  const refresh = useCallback(() => { setCases(uploadStore.getAll()); }, []);
  useEffect(() => { refresh(); return uploadStore.onChange(refresh); }, [refresh]);

  // Check ML status on mount
  useEffect(() => {
    mlApi.status()
      .then((s) => setMlReady(s.status === 'ready'))
      .catch(() => setMlReady(false));
  }, []);

  const stats = computeStats(cases);

  return (
    <div className="p-6 lg:p-8 max-w-4xl animate-fade-in">
      <PageHeader
        breadcrumb="Citizen / Delay risk"
        section="CITIZEN WORKSPACE"
        title="Delay Risk"
        subtitle="Predict court case delay risk and remaining duration using the CourtMind XGBoost model."
      />

      {/* ML Status banner */}
      {mlReady === false && (
        <div className="flex items-start gap-3 px-4 py-3 rounded-xl bg-amber-50 border border-amber-200 mb-6">
          <AlertCircle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
          <div>
            <p className="text-sm font-semibold text-amber-800">ML engine not reachable</p>
            <p className="text-xs text-amber-700 mt-0.5">
              Start the backend: <code className="bg-amber-100 px-1 rounded">python -m uvicorn app.main:app --reload --port 8000</code> inside <code>court-mind/backend/</code>.
            </p>
          </div>
        </div>
      )}

      {mlReady === true && (
        <div className="flex items-center gap-2 px-4 py-2.5 rounded-xl bg-green-50 border border-green-200 mb-6">
          <CheckCircle className="w-4 h-4 text-green-600 shrink-0" />
          <p className="text-sm text-green-700 font-semibold">ML engine ready — XGBoost model loaded</p>
        </div>
      )}

      {/* Two-column layout: form | result */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6 mb-8">
        {/* Predict form */}
        <div className="bg-white rounded-2xl border border-[#DED6C9] p-6">
          <div className="flex items-center gap-2 mb-5">
            <Zap className="w-4 h-4 text-[#111111]" />
            <p className="text-sm font-bold text-[#111111]">New Prediction</p>
          </div>

          <PredictForm
            onResult={(r) => { setResult(r); setError(''); }}
            onError={setError}
          />

          {error && (
            <div className="mt-4 flex items-start gap-2 px-3 py-2.5 rounded-xl bg-red-50 border border-red-200">
              <AlertCircle className="w-4 h-4 text-red-500 shrink-0 mt-0.5" />
              <p className="text-xs text-red-700">{error}</p>
            </div>
          )}
        </div>

        {/* Result panel */}
        <div>
          {result ? (
            <ResultPanel result={result} />
          ) : (
            <div className="bg-[#F5F0E7] rounded-2xl border border-[#DED6C9] p-8 h-full flex flex-col items-center justify-center text-center">
              <TrendingUp className="w-10 h-10 text-[#DED6C9] mb-3" />
              <p className="text-sm font-semibold text-[#716B63]">Fill the form and click Predict</p>
              <p className="text-xs text-[#B5ADA3] mt-1 max-w-xs">
                Results will appear here: risk label, confidence, estimated duration and SHAP explanations.
              </p>
            </div>
          )}
        </div>
      </div>

      {/* Overview stats from uploaded documents */}
      {cases.length > 0 && (
        <>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 mb-6">
            {[
              { label: 'Total Documents',  value: stats.total,   color: '#111111', bg: '#F5F0E7', border: '#DED6C9' },
              { label: 'Pending Analysis', value: stats.pending, color: '#716B63', bg: '#F5F0E7', border: '#DED6C9' },
              { label: 'High Risk',        value: stats.high,    color: '#dc2626', bg: '#fef2f2', border: '#fecaca' },
              { label: 'Low Risk',         value: stats.low,     color: '#16a34a', bg: '#f0fdf4', border: '#bbf7d0' },
            ].map((s, i) => (
              <div
                key={i}
                className="rounded-2xl p-4 animate-slide-in-up"
                style={{ background: s.bg, border: `1px solid ${s.border}`, animationDelay: `${i * 0.05}s` }}
              >
                <p className="text-2xl font-extrabold" style={{ color: s.color }}>{s.value}</p>
                <p className="text-xs font-semibold text-[#716B63] mt-0.5">{s.label}</p>
              </div>
            ))}
          </div>

          <div className="bg-white rounded-2xl border border-[#DED6C9] mb-6">
            <div className="px-5 py-4 border-b border-[#DED6C9]">
              <p className="text-sm font-bold text-[#111111]">Document Risk Status</p>
              <p className="text-xs text-[#716B63] mt-0.5">
                Documents processed by the backend prediction model will show a risk level.
              </p>
            </div>
            <div className="px-5 py-1">
              {cases.map((c) => <CaseRiskRow key={c.id} record={c} />)}
            </div>
          </div>
        </>
      )}

      {/* Upload CTA when no documents */}
      {cases.length === 0 && (
        <div className="bg-white rounded-2xl border border-[#DED6C9] p-8 text-center mb-6">
          <Upload className="w-10 h-10 text-[#DED6C9] mx-auto mb-3" />
          <p className="text-sm font-semibold text-[#111111] mb-1">No documents yet</p>
          <p className="text-xs text-[#716B63] mb-4 max-w-xs mx-auto">
            Upload a court document to track it here alongside manual predictions.
          </p>
          <Link to="/user/upload">
            <Button variant="primary" leftIcon={<Upload className="w-4 h-4" />} id="delay-upload-btn">
              Upload a Document
            </Button>
          </Link>
        </div>
      )}

      {/* Find lawyer CTA */}
      <div
        className="rounded-2xl p-5 flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4"
        style={{ background: '#111111' }}
      >
        <div>
          <p className="text-sm font-bold text-white">Need legal help?</p>
          <p className="text-xs text-gray-400 mt-0.5">Connect with a Bar Council verified lawyer.</p>
        </div>
        <Link to="/user/lawyers">
          <Button variant="secondary" id="delay-find-lawyer" leftIcon={<ChevronRight className="w-4 h-4" />}>
            Find a Lawyer
          </Button>
        </Link>
      </div>
    </div>
  );
};

export default DelayRiskPage;
