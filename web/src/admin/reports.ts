/**
 * Reports (#30): the live report (GET /admin/reports/live) and the published evaluation runs
 * (GET /admin/reports/eval). Shapes of the API responses, the sample data of the view-only
 * demo (ADR-0010) and small formatting helpers.
 */
import { demoGroups } from "./demo";
import type { QuestionGroup } from "./types";

export interface Share {
  name: string;
  count: number;
  rate: number | null;
}

export interface TopGroup {
  group_id: string;
  question: string;
  asked: number;
  ask_count: number;
  review_status: string;
}

export interface LiveReportOut {
  generated_at: string;
  timezone: string;
  period: {
    kind: "range" | "last_n";
    start: string;
    end: string;
    from_day: string | null;
    to_day: string | null;
    last_n: number | null;
  };
  volume: { questions: number; sessions: number; per_day: { day: string; questions: number }[] };
  outcomes: Share[];
  confidence: { buckets: Share[]; llm_100: number; lowered: number; lowered_rate: number | null };
  feedback: { shown: number; up: number; down: number; down_rate: number | null };
  review: {
    groups_reviewed: number;
    approved: number;
    approved_as_is: number;
    edited: number;
    out_of_scope: number;
    docs_missing: number;
    as_is_rate: number | null;
  };
  top_asked: TopGroup[];
  top_unanswered: TopGroup[];
  freshness: {
    stale_days: number;
    stale_datasets: { name: string; title: string; as_of: string; days_old: number }[];
    stale_group_answers: number;
    verified_to_recheck: number;
  };
  latency: { outcome: string; count: number; p50_ms: number | null; p95_ms: number | null }[];
}

/** What to report on: whole days (inclusive) or the newest N questions. */
export type LiveQuery = { kind: "range"; from: string; to: string } | { kind: "last_n"; n: number };

export function liveQueryString(q: LiveQuery): string {
  return q.kind === "range" ? `from=${q.from}&to=${q.to}` : `last_n=${q.n}`;
}

export interface EvalRunSummary {
  id: string;
  started_at: string;
  finished_at: string | null;
  model: string | null;
  embedding_model: string | null;
  git_sha: string | null;
  cases: number | null;
  correct: number | null;
  safe_fallback: number | null;
  wrong: number | null;
  correct_rate: number | null;
  safe_fallback_rate: number | null;
  wrong_rate: number | null;
  answer_rate: number | null;
  calibration_final: number | null;
  calibration_llm: number | null;
  checks_saved: number | null;
}

export interface EvalRunPage {
  page: number;
  page_size: number;
  total: number;
  items: EvalRunSummary[];
}

export interface EvalResultOut {
  case_id: string;
  case: string;
  question: string;
  category: string | null;
  expected_outcome: string;
  outcome: string | null;
  verdict: "correct" | "safe_fallback" | "wrong" | string;
  llm_confidence: number | null;
  final_confidence: number | null;
  answer: string | null;
  notes: string | null;
}

export interface EvalRunDetail {
  run: EvalRunSummary;
  settings: Record<string, unknown>;
  totals: Record<string, unknown> | null;
  previous: EvalRunSummary | null;
  changes: { key: string; label: string; current: number | null; previous: number | null; delta: number | null }[];
  results: EvalResultOut[];
}

export const NONE = "–";

export function pct(rate: number | null | undefined): string {
  return rate === null || rate === undefined ? NONE : `${(rate * 100).toFixed(1)}%`;
}

export function num(value: number | null | undefined): string {
  return value === null || value === undefined ? NONE : String(value);
}

/** Today in the business time zone as YYYY-MM-DD. */
export function businessDay(iso: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone, year: "numeric", month: "2-digit", day: "2-digit" }).format(
    new Date(iso),
  );
}

export function addDays(day: string, days: number): string {
  const d = new Date(`${day}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

// --- Demo (view-only, ADR-0010): fictional numbers, never real questions ----------------------

const DEMO_DAYS = [9, 12, 7, 15, 11, 6, 10, 14, 13, 8, 9, 16, 12, 10];

/** A sample live report for the demo. The numbers are made up and don't follow the range. */
export function demoLiveReport(query: LiveQuery, now: string, timeZone: string): LiveReportOut {
  const to = businessDay(now, timeZone);
  const from = addDays(to, -(DEMO_DAYS.length - 1));
  const perDay = DEMO_DAYS.map((questions, i) => ({ day: addDays(from, i), questions }));
  const total = DEMO_DAYS.reduce((a, b) => a + b, 0); // 152
  const share = (name: string, count: number): Share => ({ name, count, rate: Math.round((count / total) * 10000) / 10000 });
  return {
    generated_at: now,
    timezone: timeZone,
    period:
      query.kind === "range"
        ? { kind: "range", start: `${from}T00:00:00`, end: `${addDays(to, 1)}T00:00:00`, from_day: from, to_day: to, last_n: null }
        : { kind: "last_n", start: `${from}T00:00:00`, end: now, from_day: null, to_day: null, last_n: query.n },
    volume: { questions: total, sessions: 61, per_day: perDay },
    outcomes: [
      share("answered", 71),
      share("verified", 29),
      share("clarified", 9),
      share("fallback", 39),
      share("error", 1),
      share("rate_limited", 3),
    ],
    confidence: {
      buckets: [share("100", 78), share("90-99", 14), share("70-89", 17), share("50-69", 6), share("0-49", 4), share("none", 33)],
      llm_100: 92,
      lowered: 14,
      lowered_rate: 0.1522,
    },
    feedback: { shown: 100, up: 23, down: 3, down_rate: 0.03 },
    review: { groups_reviewed: 11, approved: 7, approved_as_is: 5, edited: 2, out_of_scope: 3, docs_missing: 1, as_is_rate: 0.7143 },
    // From the demo's question groups, so the links open them.
    top_asked: [...demoGroups]
      .sort((a, b) => b.ask_count - a.ask_count)
      .slice(0, 10)
      .map((g) => ({
        group_id: g.id,
        question: g.canonical_question,
        asked: Math.ceil(g.ask_count / 2),
        ask_count: g.ask_count,
        review_status: g.review_status,
      })),
    top_unanswered: demoGroups
      .filter((g) => g.review_status === "needs_review")
      .sort((a, b) => b.ask_count - a.ask_count)
      .slice(0, 10)
      .map((g) => ({
        group_id: g.id,
        question: g.canonical_question,
        asked: g.ask_count,
        ask_count: g.ask_count,
        review_status: g.review_status,
      })),
    freshness: {
      stale_days: 14,
      stale_datasets: [],
      stale_group_answers: 2,
      verified_to_recheck: 1,
    },
    latency: [
      { outcome: "answered", count: 71, p50_ms: 2100, p95_ms: 4300 },
      { outcome: "verified", count: 29, p50_ms: 380, p95_ms: 720 },
      { outcome: "clarified", count: 9, p50_ms: 1900, p95_ms: 3100 },
      { outcome: "fallback", count: 39, p50_ms: 2400, p95_ms: 5200 },
      { outcome: "error", count: 1, p50_ms: 8000, p95_ms: 8000 },
      { outcome: "rate_limited", count: 3, p50_ms: 12, p95_ms: 15 },
      { outcome: "all", count: 152, p50_ms: 1900, p95_ms: 4600 },
    ],
  };
}

const demoRun = (id: string, started: string, correct: number, safe: number, wrong: number, sha: string): EvalRunSummary => {
  const cases = correct + safe + wrong;
  const r = (n: number) => Math.round((n / cases) * 10000) / 10000;
  return {
    id,
    started_at: started,
    finished_at: started.replace(/T(\d\d):(\d\d)/, (_, h: string, m: string) => `T${h}:${String(Number(m) + 6).padStart(2, "0")}`),
    model: "groq:openai/gpt-oss-120b",
    embedding_model: "gemini-embedding-001",
    git_sha: sha,
    cases,
    correct,
    safe_fallback: safe,
    wrong,
    correct_rate: r(correct),
    safe_fallback_rate: r(safe),
    wrong_rate: r(wrong),
    answer_rate: 0.6667,
    calibration_final: wrong === 0 ? 1 : 0.9787,
    calibration_llm: 0.8846,
    checks_saved: 4,
  };
};

export const demoEvalRuns: EvalRunSummary[] = [
  demoRun("demo-run-2", "2026-11-30T02:00:00Z", 58, 13, 0, "8d1cfa0"),
  demoRun("demo-run-1", "2026-11-23T02:00:00Z", 55, 15, 1, "6aa7d95"),
];

export function demoEvalDetail(id: string): EvalRunDetail | null {
  const index = demoEvalRuns.findIndex((r) => r.id === id);
  if (index < 0) return null;
  const run = demoEvalRuns[index]!;
  const previous = demoEvalRuns[index + 1] ?? null;
  const wrong: EvalResultOut[] =
    run.wrong === 1
      ? [
          {
            case_id: "c-1",
            case: "abc-max-altitude",
            question: "How high does the Annapurna Base Camp trek go?",
            category: "docs_fact",
            expected_outcome: "answer",
            outcome: "answered",
            verdict: "wrong",
            llm_confidence: 100,
            final_confidence: 100,
            answer: "The trek reaches about 4,000 m at base camp.",
            notes: "missing: 4,130",
          },
        ]
      : [];
  return {
    run,
    settings: { verified_direct_threshold: 0.8, retrieval_min_similarity: 0.3, pipeline_now: "2027-01-09T10:00:00+05:45" },
    totals: null,
    previous,
    changes:
      previous === null
        ? []
        : [
            { key: "correct_rate", label: "Correct", current: run.correct_rate, previous: previous.correct_rate, delta: 4.2 },
            { key: "wrong_rate", label: "Wrong", current: run.wrong_rate, previous: previous.wrong_rate, delta: -1.4 },
          ],
    results: [
      ...wrong,
      {
        case_id: "c-2",
        case: "k2-out-of-scope",
        question: "Do you organise K2 expeditions?",
        category: "out_of_scope",
        expected_outcome: "fallback",
        outcome: "fallback",
        verdict: "correct",
        llm_confidence: 20,
        final_confidence: 20,
        answer: null,
        notes: null,
      },
      {
        case_id: "c-3",
        case: "travel-insurance",
        question: "Do I need travel insurance for the trek?",
        category: "verified",
        expected_outcome: "answer",
        outcome: "verified",
        verdict: "correct",
        llm_confidence: null,
        final_confidence: null,
        answer:
          "Yes, it's required. Your travel insurance must cover emergency helicopter evacuation and medical treatment at altitudes up to 6,000 m.",
        notes: null,
      },
    ],
  };
}

// --- Business insights (#31): GET /admin/insights ---------------------------------------------

export type Trend = "new" | "up" | "down" | "same";

export interface TopQuestion {
  group_id: string;
  question: string;
  topic: string | null;
  review_status: string;
  ask_count: number;
  recent: number;
  previous: number;
  trend: Trend;
}

export interface InsightsOut {
  generated_at: string;
  timezone: string;
  days: number;
  start: string;
  end: string;
  log_retention_days: number;
  top_all_time: TopQuestion[];
  top_recent: TopQuestion[];
  unmet_demand: {
    group_id: string;
    question: string;
    kind: "out_of_scope" | "docs_missing";
    note: string | null;
    ask_count: number;
    recent: number;
  }[];
  topics: { topic: string | null; groups: number; questions: number; previous: number; trend: Trend }[];
  weeks: {
    week_start: string;
    questions: number;
    fallback: number;
    fallback_rate: number | null;
    by_topic: { topic: string | null; questions: number }[];
  }[];
  busiest_hours: { hour: number; questions: number }[];
}

/** Sample unmet demand in the demo: not real groups, so the page shows them without links. */
export const SAMPLE_PREFIX = "sample-";

const DEMO_HOURS = [0, 0, 0, 0, 1, 2, 4, 7, 9, 11, 12, 10, 8, 9, 10, 12, 14, 15, 13, 11, 8, 5, 3, 1];

function demoTrend(recent: number, previous: number): Trend {
  if (previous === 0 && recent > 0) return "new";
  return recent > previous ? "up" : recent < previous ? "down" : "same";
}

/** Insights for the demo, built from its question groups; the numbers are made up. */
export function demoInsights(groups: QuestionGroup[], days: number, now: string, timeZone: string): InsightsOut {
  const recent = (g: QuestionGroup) => Math.ceil(g.ask_count / 2);
  const previous = (g: QuestionGroup) => Math.floor(g.ask_count / 3);
  const top = (g: QuestionGroup): TopQuestion => ({
    group_id: g.id,
    question: g.canonical_question,
    topic: g.topic,
    review_status: g.review_status,
    ask_count: g.ask_count,
    recent: recent(g),
    previous: previous(g),
    trend: demoTrend(recent(g), previous(g)),
  });
  const byAsks = [...groups].sort((a, b) => b.ask_count - a.ask_count);
  const topics = new Map<string | null, { groups: number; questions: number; previous: number }>();
  for (const g of groups) {
    const t = topics.get(g.topic) ?? { groups: 0, questions: 0, previous: 0 };
    topics.set(g.topic, { groups: t.groups + 1, questions: t.questions + recent(g), previous: t.previous + previous(g) });
  }
  const today = businessDay(now, timeZone);
  const start = addDays(today, -(days - 1));
  const monday = (day: string) => addDays(day, -((new Date(`${day}T00:00:00Z`).getUTCDay() + 6) % 7));
  const weeks: InsightsOut["weeks"] = [];
  for (let w = monday(start), i = 0; w <= today; w = addDays(w, 7), i++) {
    const questions = 30 + ((i * 7) % 11);
    const fallback = Math.max(2, 12 - i * 2);
    weeks.push({
      week_start: w,
      questions,
      fallback,
      fallback_rate: Math.round((fallback / questions) * 10000) / 10000,
      by_topic: [
        { topic: "prices", questions: Math.round(questions * 0.3) },
        { topic: "treks", questions: Math.round(questions * 0.25) },
        { topic: "seasons", questions: Math.round(questions * 0.2) },
      ],
    });
  }
  return {
    generated_at: now,
    timezone: timeZone,
    days,
    start: `${start}T00:00:00`,
    end: `${addDays(today, 1)}T00:00:00`,
    log_retention_days: 90,
    top_all_time: byAsks.slice(0, 10).map(top),
    top_recent: [...byAsks].sort((a, b) => recent(b) - recent(a)).slice(0, 10).map(top),
    unmet_demand: [
      ...groups
        .filter((g) => g.review_status === "out_of_scope" || g.flags.includes("docs_missing"))
        .map((g) => ({
          group_id: g.id,
          question: g.canonical_question,
          kind: g.review_status === "out_of_scope" ? ("out_of_scope" as const) : ("docs_missing" as const),
          note: g.admin_note,
          ask_count: g.ask_count,
          recent: recent(g),
        })),
      {
        group_id: `${SAMPLE_PREFIX}mustang`,
        question: "Do you run treks in Upper Mustang?",
        kind: "out_of_scope" as const,
        note: "Not offered yet",
        ask_count: 41,
        recent: 9,
      },
      {
        group_id: `${SAMPLE_PREFIX}vegan`,
        question: "Are vegan meals available on the trek?",
        kind: "docs_missing" as const,
        note: "Add meals to the FAQ",
        ask_count: 6,
        recent: 2,
      },
    ].sort((a, b) => b.ask_count - a.ask_count),
    topics: [...topics.entries()]
      .map(([topic, t]) => ({ topic, ...t, trend: demoTrend(t.questions, t.previous) }))
      .sort((a, b) => b.questions - a.questions || (a.topic ?? "~").localeCompare(b.topic ?? "~")),
    weeks,
    busiest_hours: DEMO_HOURS.map((questions, hour) => ({ hour, questions })),
  };
}
