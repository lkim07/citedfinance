// Shapes of the data exchanged with FastAPI (/ask, /docs/...). Pairs with ask() in backend/api/service.py.

// Empty value = the same origin as the UI (Phase 11-3). Development: Vite forwards API paths to 8000 (vite.config.ts).
// Deployment: FastAPI serves both the UI and the API. They must share an origin for the sign-in cookie to go with requests
export const API_URL = import.meta.env.VITE_API_URL ?? "";

// ---------- Sign-in (Phase 11-3, docs/design/auth.md) ----------

export type Quota = { used: number; limit: number | null; resets_at: string }; // limit null = unlimited
export type User = {
  id: number; email: string; name: string | null; plan: "free" | "unlimited"; is_admin: boolean;
  usage?: { question: Quota; upload: Quota }; // returned by GET /me (Phase 11-3 usage quotas)
};

/** Server error response -> ApiError. If detail is text, as is; if an object, its message (e.g. 429 quota exceeded) */
async function apiError(res: Response): Promise<ApiError> {
  const text = await res.text();
  let detail: unknown = text;
  try {
    detail = JSON.parse(text).detail ?? text;
  } catch {
    /* not JSON: use the text as is */
  }
  const message = typeof detail === "string" ? detail : ((detail as { message?: string }).message ?? text);
  return new ApiError(res.status, message || `${res.status} ${res.statusText}`);
}

// When the session ends (401), send the screen back to sign-in. Registered by AuthGate
let onUnauthorized: (() => void) | null = null;
export function setUnauthorizedHandler(handler: (() => void) | null) {
  onUnauthorized = handler;
}
function noteStatus(status: number) {
  if (status === 401 && onUnauthorized) onUnauthorized();
}

/** The user signed in now. null before sign-in (401 is not treated as an error). */
export async function getMe(): Promise<User | null> {
  const res = await fetch(`${API_URL}/me`);
  if (res.status === 401) return null;
  if (!res.ok) throw new ApiError(res.status, await res.text());
  return res.json();
}

async function authPost(path: string, body: object): Promise<User> {
  const res = await fetch(`${API_URL}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail = await res.text();
    try {
      detail = JSON.parse(detail).detail ?? detail;
    } catch {
      /* text as is */
    }
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.json();
}

export const login = (email: string, password: string) => authPost("/auth/login", { email, password });
export const signup = (email: string, password: string, inviteCode: string, name?: string) =>
  authPost("/auth/signup", { email, password, invite_code: inviteCode, name: name || null });
export async function logout(): Promise<void> {
  await fetch(`${API_URL}/auth/logout`, { method: "POST" });
}

export type Box = [number, number, number, number]; // [x0, y0, x1, y1], PDF points, origin at top left

export type Highlight = {
  page: number;
  bbox: Box;
  level: "block" | "exact"; // block: the whole chunk (light), exact: rows with numbers (strong)
};

export type Source = {
  // document: the cover (source of the period end), registry: this app's company list (source for 'not here', no PDF)
  kind: "chunk" | "computed" | "document" | "registry";
  doc_id: string;
  label: string; // "FY2025 10-K p47" or "COMPUTED from FY2025 10-K"
  page: number;
  heading: string;
  text?: string; // only when computed: the bridge table computed by code
  highlights: Highlight[];
};

export type Sentence = {
  text: string;
  inferred: boolean; // a sentence the model calculated/inferred rather than one the report states
  citations: string[];
};

export type AskResponse = {
  question: string;
  status: "answered" | "partial" | "no_evidence";
  missing: string;
  sentences: Sentence[];
  sources: Record<string, Source>;
  route: { docs: string[]; decomposed: boolean; drivers: string[] };
  problems: string[];
  answer_id?: number | null; // id of the answer the server saved (Phase 10-7)
};

export async function ask(question: string, companyId: string): Promise<AskResponse> {
  const res = await fetch(`${API_URL}/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, company_id: companyId }), // company boundary (decision 036)
  });
  if (!res.ok) {
    noteStatus(res.status);
    throw await apiError(res);
  }
  return res.json();
}

// ---------- Company comparison (POST /compare/stream, Phase 10-5) ----------

export type TraceStep = {
  step: number;
  tool: string;
  arguments: Record<string, unknown>;
  ms: number;
  error: string | null;
  repeated: boolean;
};

export type CompareResponse = {
  question: string;
  company_ids: string[];
  status: "answered" | "partial" | "no_evidence";
  missing: string;
  unavailable: string[]; // companies or metrics asked about that this app does not have
  notes: string[]; // checks added by code (e.g. different period ends)
  stopped: string | null; // the reason, if it hit the step limit or time budget
  problems: string[]; // what the code checks caught
  sentences: Sentence[];
  sources: Record<string, Source>;
  trace: TraceStep[];
  answer_id?: number | null;
};

export type AgentEvent =
  | { type: "start"; companies: string[] }
  | { type: "thinking"; step: number; stopped?: string | null }
  | { type: "tool_started"; step: number; tool: string; arguments: Record<string, unknown> }
  | ({ type: "tool_done" } & TraceStep)
  | { type: "answer"; answer: CompareResponse }
  | { type: "error"; message: string };

/** Pass events from the server to onEvent as they arrive. EventSource only supports GET, so read with fetch. */
export async function streamCompare(question: string, companyIds: string[], onEvent: (e: AgentEvent) => void,
                                    signal?: AbortSignal): Promise<void> {
  const res = await fetch(`${API_URL}/compare/stream`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, company_ids: companyIds }),
    signal,
  });
  if (!res.ok || !res.body) {
    noteStatus(res.status);
    throw await apiError(res);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    // An event ends with a blank line. Half an event can arrive at once, so take only finished ones and keep the rest
    let end: number;
    while ((end = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, end);
      buffer = buffer.slice(end + 2);
      for (const line of chunk.split("\n")) {
        if (line.startsWith("data: ")) onEvent(JSON.parse(line.slice(6)) as AgentEvent);
      }
    }
  }
}

/** Find companies in this app mentioned in a question (auto-checks the boxes). Name/ticker matching, not an LLM: fast and consistent.
 *  Case is ignored: users write 'lam', 'Lam' and 'LAM' interchangeably.
 *  - full name, ticker, first word of the name ('Lam', 'Valero')
 *  - but if the first word is a common English word ('Applied', 'General', 'First'), it is not matched in lowercase:
 *    the applied in 'applied force' is not a company. Capitalized, or with the full name or ticker, it is found */
const COMMON_WORDS = new Set([
  "applied", "general", "first", "american", "united", "national", "international", "global", "advanced",
  "best", "home", "target", "progressive", "ross", "public", "texas", "southern", "western", "eastern",
  "northern", "central", "capital", "digital", "energy", "health", "royal", "standard", "intel",
]);

export function detectCompanies(question: string, companies: Pick<Company, "company_id" | "name" | "ticker">[]): string[] {
  const escape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const has = (word: string, flags: string) => new RegExp(`(^|[^A-Za-z0-9])${escape(word)}($|[^A-Za-z0-9])`, flags).test(question);
  return companies.filter((c) => {
    const first = c.name.split(/\s+/)[0];
    const firstFlags = COMMON_WORDS.has(first.toLowerCase()) ? "" : "i"; // common words are case-sensitive
    return has(c.name, "i") || (c.ticker && has(c.ticker, "i")) || (first.length >= 3 && has(first, firstFlags));
  }).map((c) => c.company_id);
}

// ---------- Answer history (GET /answers, Phase 10-7) ----------

export type SavedAnswer = {
  id: number;
  kind: "ask" | "compare";
  company_ids: string[];
  question: string;
  status: "answered" | "partial" | "no_evidence";
  created_at: string;
  stale: boolean; // documents changed since (uploaded, deleted, reprocessed): ask again instead of showing the answer
};

export const listAnswers = (kind: "ask" | "compare", companyId?: string) =>
  getJson<SavedAnswer[]>(`/answers?kind=${kind}${companyId ? `&company_id=${encodeURIComponent(companyId)}` : ""}`);
export const getAnswer = <T,>(id: number) => getJson<SavedAnswer & { response: T }>(`/answers/${id}`);
/** Delete one of my records (the server answers 404 for someone else's) */
export const deleteAnswer = (id: number) => request<void>(`/answers/${id}`, { method: "DELETE" });
/** Delete all my records: ask only for that folder, compare all */
export const clearAnswers = (kind: "ask" | "compare", companyId?: string) =>
  request<{ deleted: number }>(`/answers?kind=${kind}${companyId ? `&company_id=${encodeURIComponent(companyId)}` : ""}`,
                               { method: "DELETE" });

// ---------- My account (Phase 11-3) ----------
export const updateMe = (name: string) => sendJson<User>("PATCH", "/me", { name });
export const changePassword = (currentPassword: string, newPassword: string) =>
  sendJson<User>("POST", "/me/password", { current_password: currentPassword, new_password: newPassword });

/** Is it the same question: ignore case, surrounding spaces and a trailing question mark */
export const sameQuestion = (a: string, b: string) => {
  const norm = (q: string) => q.trim().toLowerCase().replace(/[\s?]+$/, "").replace(/\s+/g, " ");
  return norm(a) === norm(b);
};

/** '2026-12-08T19:14:49+00:00' -> 'Dec 8, 11:14 AM' (in the user's time zone) */
export const whenText = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

export const pdfUrl = (docId: string) => `${API_URL}/docs/${docId}/pdf`;

/** The page and height to show first when opening a source: the first strong highlight if any, otherwise the first block. */
export function firstTarget(source: Source): { page: number; y: number } {
  const exact = source.highlights.find((h) => h.level === "exact");
  const first = exact ?? source.highlights[0];
  return first ? { page: first.page, y: first.bbox[1] } : { page: source.page, y: 0 };
}

// ---------- Dashboard (GET /reports/{doc_id}/summary) ----------

/** The unit that comes with numbers. Numbers arrive as printed in the PDF; only the screen converts them for display (decision 038). */
export type Unit = "USD_millions" | "USD_thousands" | "USD_per_share" | "percent" | string;

export type Kpi = {
  item: string;
  name: string;
  kind: "usd" | "pct" | "per_share";
  unit: Unit;
  current: number;
  prior: number;
  change: number;
  change_pct?: number | null;
  computed: boolean; // did code compute a value not on the income statement (gross margin)
  source: Source;
};

export type Bar = {
  item: string;
  label: string;
  kind: "total" | "up" | "down";
  start: number; // the bar's bottom (or top) end: where the previous bar ended
  end: number;
  value: number; // net income if total, otherwise the contribution
  question?: string; // the question the "Why?" button passes to the Ask tab
  source: Source;
};

export type Summary = {
  doc_id: string;
  label: string;
  year: number;
  kpis: Kpi[];
  waterfall: { year: number; prior_year: number; change: number; bars: Bar[]; unit: Unit };
};


/** Show the server's error message as is (FastAPI sends {"detail": ...}). */
async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, init);
  if (!res.ok) {
    noteStatus(res.status);
    throw await apiError(res);
  }
  if (res.status === 204) return undefined as T; // delete: nothing to return
  return res.json();
}

export class ApiError extends Error {
  status: number; // 422 = year not read from the cover, 409 = another file for the same year ...
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const getJson = <T,>(path: string) => request<T>(path);
const sendJson = <T,>(method: string, path: string, body: unknown) =>
  request<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

export const getSummary = (docId: string) => getJson<Summary>(`/reports/${docId}/summary`);

// ---------- Company folders and uploads (Phase 9, backend/api/uploads.py) ----------

export type Company = {
  company_id: string;
  name: string;
  ticker: string | null;
  documents: Record<string, number>; // document counts by status
  deleting?: number; // 1 while deleting: the worker deletes the folder once all its documents are gone
  shared?: boolean; // shared sample: visible to anyone signed in (Phase 11-3)
  read_only?: boolean; // this user cannot change it (only admins change shared samples): hide the upload, rename and delete buttons
  sample_of?: string | null; // for a sample copy, the original folder id (decision 060)
};

export const STEPS = ["uploaded", "parsing", "chunking", "indexing", "extracting", "ready"] as const;
export type Status = (typeof STEPS)[number] | "failed" | "deleting";

export type Doc = {
  doc_id: string;
  company_id: string;
  company: string;
  doc_type: string;
  fiscal_year: number | null;
  period_end: string | null;
  status: Status;
  error: string | null;
  warning: string | null;
  progress_done?: number | null; // amount done within the current step (indexing: chunks embedded)
  progress_total?: number | null;
  title: string | null; // name set by the user (default FY2025 10-K)
  replaces: string | null; // moving: the old document deleted when this one becomes ready
  file: string; // uploads/... means a file the user uploaded (can be deleted)
  updated_at: string;
};

export type Detected = {
  doc_type: string | null;
  fiscal_year: number | null;
  period_end: string | null;
  company_name: string | null;
  missing: string[];
};

export type UploadResult = { document: Doc; created: boolean; detected: Detected };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
/** Same rule as the server's registry.doc_label: 'FY2025 10-K', 'FY2026 10-Q (Sep 2026)' (three 10-Qs a year) */
export const docLabel = (d: Pick<Doc, "fiscal_year" | "doc_type"> & { title?: string | null; period_end?: string | null }) => {
  if (d.title) return d.title;
  const base = `FY${d.fiscal_year ?? "?"} ${d.doc_type}`;
  if (!d.doc_type.startsWith("10-Q") || !d.period_end) return base;
  return `${base} (${MONTHS[Number(d.period_end.slice(5, 7)) - 1]} ${d.period_end.slice(0, 4)})`;
};
// Built-in documents are never deleted. Documents in progress can be deleted = cancel the upload (decision 040)
export const canDelete = (d: Doc) => d.file.startsWith("uploads/") && d.status !== "deleting";
export const isWorking = (d: Doc) => d.status !== "ready" && d.status !== "failed";

export const listCompanies = () => getJson<Company[]>("/companies");
export const createCompany = (company_id: string, name: string, ticker?: string) =>
  sendJson<Company>("POST", "/companies", { company_id, name, ticker: ticker || null });
export const listCompanyDocs = (companyId: string) => getJson<Doc[]>(`/companies/${companyId}/documents`);
/** Admins only: turn my folder into a shared sample (shared=true), or back into my private folder */
export const shareCompany = (companyId: string, shared: boolean) =>
  sendJson<Company>("POST", `/companies/${companyId}/share`, { shared });
/** Restore deleted sample documents (decision 060). List of document ids received */
export const restoreSamples = () => sendJson<{ restored: string[] }>("POST", "/samples/restore", {});
export const renameCompany = (companyId: string, name: string, ticker: string) =>
  sendJson<Company>("PATCH", `/companies/${companyId}`, { name, ticker: ticker || null });
export const deleteCompany = (companyId: string) => request<unknown>(`/companies/${companyId}`, { method: "DELETE" });
export const renameDoc = (docId: string, title: string) => sendJson<Doc>("PATCH", `/documents/${docId}`, { title });
export const deleteDoc = (docId: string) => request<unknown>(`/documents/${docId}`, { method: "DELETE" });
export const moveDoc = (docId: string, companyId: string) =>
  sendJson<{ doc_id: string; company_id: string }>("POST", `/documents/${docId}/move`, { company_id: companyId });
export const retryDoc = (docId: string) => sendJson<unknown>("POST", `/documents/${docId}/retry`, {});
export const correctDoc = (docId: string, change: { fiscal_year?: number; period_end?: string }, note: string) =>
  sendJson<unknown>("PATCH", `/documents/${docId}`, { ...change, note });
export const sendFeedback = (kind: "answer" | "number" | "metadata" | "other", message: string,
                             docId: string | null, context: Record<string, unknown>) =>
  sendJson<{ id: number }>("POST", "/feedback", { kind, message, doc_id: docId, context });

export function uploadDoc(companyId: string, file: File, fiscalYear?: number): Promise<UploadResult> {
  const form = new FormData(); // multipart: files cannot be sent as JSON
  form.append("file", file);
  if (fiscalYear) form.append("fiscal_year", String(fiscalYear));
  return request<UploadResult>(`/companies/${companyId}/documents`, { method: "POST", body: form });
}

// ---------- Number formatting ----------

const SCALE: Record<string, number> = { USD_millions: 1e6, USD_thousands: 1e3 };

/** Convert amounts to actual dollars, then pick a unit for the size: $18.4B, $599.9M, $812K.
    Even when companies report in different units (AMAT millions, Lam thousands), the screen shows the same shape. */
export function formatMoney(value: number, unit: Unit): string {
  const dollars = Math.abs(value) * (SCALE[unit] ?? 1);
  const sign = value < 0 ? "-" : "";
  if (dollars >= 1e9) return `${sign}$${(dollars / 1e9).toFixed(dollars >= 1e11 ? 0 : 1)}B`;
  if (dollars >= 1e6) return `${sign}$${(dollars / 1e6).toFixed(dollars >= 1e8 ? 0 : 1)}M`;
  if (dollars >= 1e3) return `${sign}$${Math.round(dollars / 1e3)}K`;
  return `${sign}$${Math.round(dollars)}`;
}

/** Metric formatting: ratios as %, EPS to two decimals, amounts via formatMoney. The minus sign goes before the currency symbol. */
export function formatValue(value: number, kind: Kpi["kind"], unit: Unit): string {
  const sign = value < 0 ? "-" : "";
  const abs = Math.abs(value);
  if (kind === "pct") return `${sign}${abs.toFixed(1)}%`;
  if (kind === "per_share") return `${sign}$${abs.toFixed(2)}`;
  return formatMoney(value, unit);
}

/** Unit description used in axis titles */
export const unitName = (unit: Unit) =>
  unit === "USD_thousands" ? "USD thousands" : unit === "USD_millions" ? "USD millions" : unit;