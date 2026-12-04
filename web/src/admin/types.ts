/** Admin data, shaped like the /admin/* responses in docs/api.md. Times are UTC ISO strings. */

export type ReviewStatus = "needs_review" | "approved" | "out_of_scope" | "no_action";
export type ReviewList = "unanswered" | "thumbs_down" | "recheck";

export interface CheckResult {
  name: string;
  passed: boolean;
  cap: number | null;
  detail: string | null;
}

export interface GroupSource {
  kind: "document" | "verified" | "live";
  label: string;
  page?: number;
  snippet?: string;
}

export interface AskedQuestion {
  asked_at: string;
  question: string; // masked before storage (app/privacy.py)
  outcome: string;
  confidence: number | null;
}

export interface QuestionGroup {
  id: string;
  canonical_question: string;
  topic: string | null;
  ask_count: number;
  first_asked: string;
  last_asked: string;
  review_status: ReviewStatus;
  flags: string[];
  admin_note: string | null;
  latest_outcome: string;
  latest_confidence: number | null;
  latest_answer: string | null; // the draft (or the answer shown)
  reason: string | null; // the LLM's reason for its confidence
  fallback_reason: string | null;
  checks: CheckResult[];
  sources: GroupSource[];
  recent_questions: AskedQuestion[];
  verified_answer_id: string | null;
}

export type VerifiedStatus = "active" | "superseded" | "retired";

export interface VerifiedVersion {
  version: number;
  question: string;
  answer_template: string;
  status: VerifiedStatus;
  needs_recheck: string | null; // why, e.g. "missing_live_field: trek_prices:manaslu"
  created_at: string;
  review_by: string | null;
}

export interface VerifiedAnswer {
  id: string;
  group_id: string | null;
  versions: VerifiedVersion[]; // oldest first; the last one is current
}

export type FieldType = "text" | "int" | "number" | "date" | "money";

export interface LiveField {
  name: string;
  type: FieldType;
  required: boolean;
  unit?: string;
}

export type LiveRow = Record<string, string>; // raw values as in the CSV / admin table

export interface LiveChange {
  at: string;
  key: string;
  action: "upsert" | "delete";
  before: LiveRow | null;
  after: LiveRow | null;
}

export interface LiveDataset {
  name: string;
  title: string;
  description: string;
  key_field: string;
  fields: LiveField[];
  source: "manual" | "sheet";
  updated_at: string;
  rows: LiveRow[];
  history: LiveChange[];
}

export interface DocumentInfo {
  slug: string;
  title: string;
  version: number;
  effective_date: string;
  valid_until: string | null;
  sections: number;
  words: number;
}
