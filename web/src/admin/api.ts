/** Calls to /admin/* with the admin token (docs/api.md). */
import { API_URL } from "../chat/api";
import type { CheckResult, GroupSource, QuestionGroup, ReviewList } from "./types";

export class AdminApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly body: unknown = null,
  ) {
    super(message);
  }
}

/** A literal live value the API refused in an answer template (422 literal_live_values). */
export interface TemplateIssue {
  text: string;
  start: number;
  end: number;
  kind: string;
  suggestion: string | null;
  message: string;
}

export class TemplateIssuesError extends Error {
  constructor(readonly issues: TemplateIssue[]) {
    super("The answer has live values written as text.");
  }
}

function detail(body: unknown, status: number): string {
  if (body && typeof body === "object" && "detail" in body) {
    const d = (body as { detail: unknown }).detail;
    if (typeof d === "string") return d;
    if (Array.isArray(d)) return "The request wasn't valid.";
  }
  return status === 503 ? "The server isn't set up for this yet." : `Request failed (${status}).`;
}

/** `token` null: a signed-out read, allowed when the API has ADMIN_PUBLIC_READ on (ADR-0011). */
export async function adminFetch<T>(token: string | null, path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      ...init,
      headers: {
        // A FormData body (file upload) sets its own multipart Content-Type.
        ...(init.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...init.headers,
      },
    });
  } catch {
    throw new AdminApiError(0, "Can't reach the server. Is the API running?");
  }
  const body: unknown = await response.json().catch(() => null);
  if (response.ok) return body as T;
  if (response.status === 422 && body && typeof body === "object" && (body as { error?: string }).error === "literal_live_values") {
    throw new TemplateIssuesError((body as { items: TemplateIssue[] }).items);
  }
  if (response.status === 401) throw new AdminApiError(401, token ? "Your session has expired. Sign in again." : "Sign in to do this.");
  throw new AdminApiError(response.status, detail(body, response.status), body);
}

/** A GET whose body is text (CSV export). */
export async function adminFetchText(token: string | null, path: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  } catch {
    throw new AdminApiError(0, "Can't reach the server. Is the API running?");
  }
  if (response.ok) return response.text();
  const body: unknown = await response.json().catch(() => null);
  if (response.status === 401) throw new AdminApiError(401, token ? "Your session has expired. Sign in again." : "Sign in to do this.");
  throw new AdminApiError(response.status, detail(body, response.status), body);
}

// --- Shapes of the API responses --------------------------------------------------------------

export interface QueueItemOut {
  id: string;
  canonical_question: string;
  topic: string | null;
  ask_count: number;
  first_asked: string;
  last_asked: string;
  review_status: string;
  flags: string[];
  admin_note: string | null;
  latest_confidence: number | null;
  latest_outcome: string | null;
  fallback_reason: string | null;
}

export interface RecheckItemOut {
  verified_answer_id: string;
  question: string;
  version: number;
  group_id: string | null;
  reason: string;
  review_by: string | null;
}

export interface ReviewPage<T> {
  list: ReviewList;
  page: number;
  page_size: number;
  total: number;
  items: T[];
}

interface LatestOut {
  asked_at: string;
  answer: string | null;
  outcome: string;
  llm_confidence: number | null;
  confidence: number | null;
  reason: string | null;
  checks: CheckResult[];
  sources: Record<string, unknown>[];
  live_facts_used: string[];
  fallback_reason: string | null;
  model: string | null;
  stale: boolean;
}

export interface GroupOut {
  id: string;
  canonical_question: string;
  topic: string | null;
  ask_count: number;
  first_asked: string;
  last_asked: string;
  review_status: QuestionGroup["review_status"];
  flags: string[];
  admin_note: string | null;
  verified_answer_id: string | null;
  latest: LatestOut | null;
  recent_questions: { asked_at: string; question: string; outcome: string; confidence: number | null }[];
}

export interface ApproveOut {
  verified_answer_id: string;
  version: number;
  answer_template: string;
  converted: { literal: string; placeholder: string }[];
}

/** A logged source ({id, kind, title, page_from, dataset, key, ...}) as the page shows it. */
export function sourceFromLog(s: Record<string, unknown>): GroupSource {
  const kind = s.kind === "verified" || s.kind === "live" ? s.kind : "document";
  const label =
    kind === "document"
      ? String(s.title ?? "Document")
      : kind === "verified"
        ? "Verified answer"
        : `Live data: ${String(s.dataset ?? "")} ${String(s.key ?? "")}`.trim();
  return { kind, label, ...(typeof s.page_from === "number" ? { page: s.page_from } : {}) };
}

export function groupFromApi(g: GroupOut): QuestionGroup {
  return {
    id: g.id,
    canonical_question: g.canonical_question,
    topic: g.topic,
    ask_count: g.ask_count,
    first_asked: g.first_asked,
    last_asked: g.last_asked,
    review_status: g.review_status,
    flags: g.flags,
    admin_note: g.admin_note,
    latest_outcome: g.latest?.outcome ?? "",
    latest_confidence: g.latest?.confidence ?? null,
    latest_answer: g.latest?.answer ?? null,
    reason: g.latest?.reason ?? null,
    fallback_reason: g.latest?.fallback_reason ?? null,
    checks: g.latest?.checks ?? [],
    sources: (g.latest?.sources ?? []).map(sourceFromLog),
    recent_questions: g.recent_questions,
    verified_answer_id: g.verified_answer_id,
  };
}

export interface VerifiedOut {
  id: string;
  question: string;
  answer_template: string;
  version: number;
  status: "active" | "superseded" | "retired";
  group_id: string | null;
  review_by: string | null;
  needs_recheck: boolean;
  recheck_reason: string | null;
  approved_by: string | null;
  approved_at: string;
}

export interface VerifiedDetailOut {
  current: VerifiedOut;
  versions: VerifiedOut[];
  preview: { text: string; unresolved: string[] };
}

// --- Documents (#24) --------------------------------------------------------------------------

export interface DocumentOut {
  id: string;
  slug: string;
  title: string;
  filename: string | null;
  version: number;
  status: "active" | "superseded" | "retired";
  effective_date: string;
  valid_until: string | null;
  expired: boolean;
  uploaded_at: string | null;
  chunks: number;
}

export interface UploadOut {
  outcome: "created" | "updated" | "unchanged";
  version: number;
  chunks: number;
  rechecked: number;
  document: DocumentOut;
}

export interface RetireDocumentOut {
  rechecked: number;
  document: DocumentOut;
}

// --- Live data (#25) --------------------------------------------------------------------------

type LiveValue = string | number;

export interface LiveDatasetOut {
  name: string;
  title: string;
  description: string | null;
  key_field: string;
  fields: { name: string; type: "text" | "int" | "number" | "date" | "money"; required: boolean; unit: string | null }[];
  source: "manual" | "sheet";
  rows: number;
  updated_at: string;
  data_as_of: string;
  stale: boolean;
  last_synced_at: string | null;
  last_sync_status: string | null;
  sheet: { sheet_url: string; sheet_range: string; column_map: Record<string, string> } | null;
}

export interface LiveRowOut {
  key: string;
  values: Record<string, LiveValue>;
  updated_at: string;
  updated_by: string | null;
}

export interface LiveHistoryOut {
  key: string;
  old_values: Record<string, LiveValue> | null;
  new_values: Record<string, LiveValue> | null;
  changed_by: string | null;
  changed_at: string;
}

export interface ImportOut {
  dry_run: boolean;
  applied: boolean;
  counts: { added: number; changed: number; unchanged: number };
  rows: { line: number; key: string; change: "added" | "changed" | "unchanged" }[];
  problems: { line: number; column: string | null; message: string }[];
}

// --- Google Sheet link (#26) ------------------------------------------------------------------

export interface SheetProblemOut {
  row: number | null;
  column: string | null;
  message: string;
}

export interface SheetPreviewOut {
  header: string[];
  column_map: Record<string, string>;
  counts: { added: number; changed: number; unchanged: number; removed: number };
  problems: SheetProblemOut[];
  error: string | null; // read, but can't be synced as mapped: fix the map and test again
}

export interface SyncOut {
  status: "ok" | "partial" | "failed";
  added: number;
  changed: number;
  unchanged: number;
  removed: number;
  problems: SheetProblemOut[];
}

export interface SyncRunOut {
  id: number;
  started_at: string;
  finished_at: string | null;
  status: "ok" | "partial" | "failed" | null;
  added: number | null;
  changed: number | null;
  removed: number | null;
  errors: SheetProblemOut[];
}
