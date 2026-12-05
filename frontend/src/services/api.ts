import type {
  BackendHealth,
  CourtCase,
  PaginatedResponse,
  DelayPrediction,
  LegalQuery,
  Lawyer,
  ConsultationRequest,
  RAGHealthResponse,
  DocumentsListResponse,
  UploadResponse,
  AskRequest,
  AskResponse,
  SummarizeRequest,
  SummarizeResponse,
} from '../types';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || '/api';

// ─── Generic fetch helper ─────────────────────────────────────────────────────

async function apiFetch<T>(path: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE_URL}${path}`, {
    headers: { 'Content-Type': 'application/json', ...options?.headers },
    ...options,
  });
  if (!res.ok) {
    let errorMsg = `HTTP ${res.status}`;
    try {
      const rawText = await res.text();
      try {
        const errJson = JSON.parse(rawText);
        if (typeof errJson.detail === 'string') {
          errorMsg = errJson.detail;
        } else if (Array.isArray(errJson.detail)) {
          errorMsg = errJson.detail.map((e: { msg?: string }) => e.msg || JSON.stringify(e)).join(', ');
        } else if (errJson.message) {
          errorMsg = errJson.message;
        } else if (rawText) {
          errorMsg = rawText;
        }
      } catch {
        if (rawText) errorMsg = rawText;
      }
    } catch {
      // Fallback to HTTP status
    }
    throw new Error(errorMsg);
  }
  return res.json() as Promise<T>;
}

// ─── Health ───────────────────────────────────────────────────────────────────

export const healthApi = {
  check: () => apiFetch<BackendHealth>('/health'),
};

// ─── Cases ────────────────────────────────────────────────────────────────────

export const casesApi = {
  list: (params?: { page?: number; status?: string; search?: string }) => {
    const query = new URLSearchParams();
    if (params?.page) query.set('page', String(params.page));
    if (params?.status) query.set('status', params.status);
    if (params?.search) query.set('search', params.search);
    return apiFetch<PaginatedResponse<CourtCase>>(`/v1/cases?${query}`);
  },
  get: (id: string) => apiFetch<CourtCase>(`/v1/cases/${id}`),
  create: (data: Partial<CourtCase>) =>
    apiFetch<CourtCase>('/v1/cases', { method: 'POST', body: JSON.stringify(data) }),
};

// ─── Delay Prediction (legacy stub) ───────────────────────────────────────────

export const predictionApi = {
  predict: (caseId: string) =>
    apiFetch<DelayPrediction>(`/v1/prediction/${caseId}`),
};

// ─── ML Intelligence API ──────────────────────────────────────────────────────

export interface MLPredictPayload {
  court_type: string;
  case_type: string;
  elapsed_days?: number;
  number_of_hearings?: number;
  number_of_adjournments?: number;
  judge_transfer_count?: number;
  filing_date?: string;
  first_hearing_date?: string;
  acts_sections?: string;
  female_petitioner?: number;
  female_defendant?: number;
}

export interface MLClassProbabilities {
  low: number;
  medium: number;
  high: number;
}

export interface MLDelayRiskResult {
  risk_tier: number;
  risk_label: 'Low' | 'Medium' | 'High';
  confidence_pct: number;
  probabilities: MLClassProbabilities;
}

export interface MLDurationResult {
  remaining_days: number;
  remaining_months: number;
  expected_disposal_date: string;
  confidence_range_days: [number, number];
}

export interface MLPredictResult {
  delay_risk: MLDelayRiskResult;
  duration: MLDurationResult;
  shap_contributions: Record<string, number>;
  classifier_model: string;
  regressor_model: string;
  warnings: string[];
}

export interface MLExtractedCaseFields {
  case_id: string | null;
  court_type_raw: string | null;
  court_type_mapped: string | null;
  court_type_display: string | null;      // human-readable label for UI (e.g. "High Court at Calcutta")
  case_type_raw: string | null;
  case_type_mapped: string | null;
  case_type_display: string | null;       // user-facing label (e.g. "Bail Application (Section 483 BNSS, 2023)")
  actual_case_type_key: string | null;    // SHAP key for the mapped case type (for filtering)
  filing_date: string | null;
  elapsed_days: number | null;
  number_of_hearings: number | null;
  number_of_adjournments: number | null;
  judge_transfer_count: number | null;
  reliability: string;
  is_scanned: boolean;
  provenance: {
    extracted: string[];
    derived: string[];
    imputed: string[];
    unavailable: string[];
    approximated?: string[];
  };
  unsupported_categories?: Record<string, string>;
}

export interface MLPredictPDFResult {
  delay_risk: MLDelayRiskResult | null;
  duration: MLDurationResult | null;
  shap_contributions: Record<string, number>;
  classifier_model: string;
  regressor_model: string;
  warnings: string[];
  extracted_fields: MLExtractedCaseFields;
}

export interface MLStatusResult {
  status: 'ready' | 'unavailable';
  classifier_model: string;
  regressor_model: string;
  feature_count: number;
  shap_background_rows: number;
  artifacts_path: string;
  message: string;
}

export const mlApi = {
  predict: (payload: MLPredictPayload) =>
    apiFetch<MLPredictResult>('/ml/predict', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),

  /** Upload PDF and predict immediately. Also stores PDF on backend for future auto-predict. */
  predictPdf: async (file: File, caseId?: string): Promise<MLPredictPDFResult> => {
    const formData = new FormData();
    formData.append('file', file);
    const res = await fetch(`${API_BASE_URL}/ml/predict-pdf`, {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || `HTTP ${res.status}`);
    }
    const result = await res.json() as MLPredictPDFResult;

    // After prediction succeeds, also store the file on the backend so
    // the detail page can auto-predict using /predict-stored without re-upload.
    if (caseId) {
      try {
        const storeForm = new FormData();
        storeForm.append('file', file);
        await fetch(`${API_BASE_URL}/ml/store-pdf/${encodeURIComponent(caseId)}`, {
          method: 'POST',
          body: storeForm,
        });
      } catch {
        // Non-critical — prediction already succeeded
      }
    }

    return result;
  },

  /** Store PDF on backend without predicting (call after predictPdf to persist the file). */
  storePdf: async (caseId: string, file: File): Promise<void> => {
    const formData = new FormData();
    formData.append('file', file);
    await fetch(`${API_BASE_URL}/ml/store-pdf/${encodeURIComponent(caseId)}`, {
      method: 'POST',
      body: formData,
    });
  },

  /** Predict from a previously stored PDF — no file upload needed. Returns 404 if not stored. */
  predictStored: async (caseId: string): Promise<MLPredictPDFResult> => {
    const res = await fetch(`${API_BASE_URL}/ml/predict-stored/${encodeURIComponent(caseId)}`, {
      method: 'POST',
    });
    if (!res.ok) {
      const text = await res.text();
      throw new Error(text || `HTTP ${res.status}`);
    }
    return res.json() as Promise<MLPredictPDFResult>;
  },

  status: () => apiFetch<MLStatusResult>('/ml/status'),
};

// ─── Legal Q&A (RAG) ──────────────────────────────────────────────────────────

export const ragApi = {
  health: () => apiFetch<RAGHealthResponse>('/rag/health'),
  listDocuments: () => apiFetch<DocumentsListResponse>('/rag/documents'),
  uploadPdf: async (file: File): Promise<UploadResponse> => {
    const formData = new FormData();
    formData.append('file', file);
    // Let browser set multipart/form-data boundary automatically
    const res = await fetch(`${API_BASE_URL}/rag/upload`, {
      method: 'POST',
      body: formData,
    });
    if (!res.ok) {
      let errorMsg = `HTTP ${res.status}`;
      try {
        const errJson = await res.json();
        errorMsg = errJson.detail || errorMsg;
      } catch {
        const text = await res.text();
        if (text) errorMsg = text;
      }
      throw new Error(errorMsg);
    }
    return res.json() as Promise<UploadResponse>;
  },
  ask: (payload: AskRequest) =>
    apiFetch<AskResponse>('/rag/ask', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  summarize: (payload: SummarizeRequest | string) => {
    const body: SummarizeRequest = typeof payload === 'string' ? { doc_id: payload } : payload;
    return apiFetch<SummarizeResponse>('/rag/summarize', {
      method: 'POST',
      body: JSON.stringify(body),
    });
  },
  query: (payload: LegalQuery) =>
    apiFetch<AskResponse>('/rag/ask', {
      method: 'POST',
      body: JSON.stringify({
        question: payload.question,
        doc_id: payload.caseId,
        mode: payload.caseId ? 'document' : 'general',
      }),
    }),
};

// ─── Lawyers ──────────────────────────────────────────────────────────────────

export const lawyersApi = {
  list: (params?: { specialization?: string; location?: string }) => {
    const query = new URLSearchParams();
    if (params?.specialization) query.set('specialization', params.specialization);
    if (params?.location) query.set('location', params.location);
    return apiFetch<PaginatedResponse<Lawyer>>(`/v1/lawyers?${query}`);
  },
  get: (id: string) => apiFetch<Lawyer>(`/v1/lawyers/${id}`),
};

// ─── Consultations ────────────────────────────────────────────────────────────

export const consultationsApi = {
  list: () => apiFetch<ConsultationRequest[]>('/v1/consultations'),
  request: (data: Partial<ConsultationRequest>) =>
    apiFetch<ConsultationRequest>('/v1/consultations', {
      method: 'POST',
      body: JSON.stringify(data),
    }),
  updateStatus: (id: string, status: string) =>
    apiFetch<ConsultationRequest>(`/v1/consultations/${id}`, {
      method: 'PATCH',
      body: JSON.stringify({ status }),
    }),
};
