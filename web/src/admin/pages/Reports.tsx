/**
 * Admin → Reports (#30): the live report over real questions (docs/accuracy-reports.md §2)
 * and the evaluation runs published from the test database (§1).
 */
import { useState, type FormEvent } from "react";
import { business } from "../../content/business";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { AdminApiError } from "../api";
import {
  addDays,
  businessDay,
  type EvalRunSummary,
  type LiveQuery,
  type LiveReportOut,
  num,
  pct,
  type Share,
} from "../reports";
import { useLoad, useReportsSource } from "../source";
import { useAdminStore } from "../store";
import { downloadText, Panel, Status, Time } from "../ui";

const OUTCOME_LABEL: Record<string, string> = {
  answered: "Answered",
  verified: "Verified answer",
  clarified: "Asked to clarify",
  fallback: "Fallback",
  error: "Error",
  rate_limited: "Rate-limited",
  all: "All",
};

const VERDICT_LABEL: Record<string, string> = {
  wrong: "Wrong",
  safe_fallback: "Safe fallback",
  correct: "Correct",
};

function Tabs({ current }: { current: "live" | "eval" }) {
  return (
    <nav aria-label="Reports" className="tabs">
      <Link to="/admin/reports" className="tabs__tab" aria-current={current === "live" ? "page" : undefined}>
        Live
      </Link>
      <Link to="/admin/reports/eval" className="tabs__tab" aria-current={current === "eval" ? "page" : undefined}>
        Evaluation
      </Link>
    </nav>
  );
}

function Failed({ error, retry }: { error: string; retry: () => void }) {
  return (
    <p className="form-error" role="alert">
      {error}{" "}
      <button type="button" className="link-button" onClick={retry}>
        Try again
      </button>
    </p>
  );
}

function Loading() {
  return (
    <p className="muted" role="status">
      Loading…
    </p>
  );
}

// --- Live report ---------------------------------------------------------------------------------

function ShareTable({ caption, rows, label }: { caption: string; rows: Share[]; label?: Record<string, string> }) {
  return (
    <div className="table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th scope="col">{caption}</th>
            <th scope="col" className="num">
              Count
            </th>
            <th scope="col" className="num">
              Share
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.name}>
              <th scope="row">{label?.[r.name] ?? r.name}</th>
              <td className="num">{r.count}</td>
              <td className="num">{pct(r.rate)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Stat({ label, value }: { label: string; value: string | number }) {
  return (
    <div className="stat">
      <dt className="stat__label">{label}</dt>
      <dd className="stat__value">{value}</dd>
    </div>
  );
}

function periodText(report: LiveReportOut): string {
  const p = report.period;
  if (p.kind === "range") return `${p.from_day} to ${p.to_day}`;
  return `last ${report.volume.questions} questions`;
}

function LiveSections({ report }: { report: LiveReportOut }) {
  const { volume, confidence, feedback, review, freshness } = report;
  const busiest = Math.max(1, ...volume.per_day.map((d) => d.questions));
  return (
    <>
      <Panel title="Volume">
        <dl className="stats">
          <Stat label="Questions" value={volume.questions} />
          <Stat label="Chat sessions" value={volume.sessions} />
        </dl>
        {volume.per_day.length > 0 && (
          <div className="table-wrap">
            <table className="admin-table day-bars">
              <caption className="visually-hidden">Questions per day</caption>
              <tbody>
                {volume.per_day.map((d) => (
                  <tr key={d.day}>
                    <th scope="row">{d.day}</th>
                    <td className="num">{d.questions}</td>
                    <td aria-hidden="true" className="day-bars__bar-cell">
                      <span className="day-bars__bar" style={{ width: `${(d.questions / busiest) * 100}%` }} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel title="Outcomes">
        <ShareTable caption="Outcome" rows={report.outcomes} label={OUTCOME_LABEL} />
      </Panel>

      <Panel title="Confidence">
        <ShareTable caption="Final confidence" rows={confidence.buckets} />
        <p className="small">
          The model said 100 on {confidence.llm_100} questions; the safety checks lowered {confidence.lowered} of
          them ({pct(confidence.lowered_rate)}).
        </p>
      </Panel>

      <Panel title="Feedback">
        <dl className="stats">
          <Stat label="Answers shown" value={feedback.shown} />
          <Stat label="👍" value={feedback.up} />
          <Stat label="👎" value={feedback.down} />
          <Stat label="👎 rate" value={pct(feedback.down_rate)} />
        </dl>
      </Panel>

      <Panel title="Review">
        <dl className="stats">
          <Stat label="Groups reviewed" value={review.groups_reviewed} />
          <Stat label="Approved as-is" value={review.approved_as_is} />
          <Stat label="Approved after edits" value={review.edited} />
          <Stat label="Out of scope" value={review.out_of_scope} />
          <Stat label="Docs missing" value={review.docs_missing} />
        </dl>
        <p className="muted small">
          {pct(review.as_is_rate)} of approved drafts were right as they were. If most are, the confidence gate may be
          stricter than it needs to be.
        </p>
      </Panel>

      <Panel title="Top asked">
        <TopTable rows={report.top_asked} period />
      </Panel>

      <Panel title="Top unanswered">
        <TopTable rows={report.top_unanswered} />
      </Panel>

      <Panel title="Freshness">
        {freshness.stale_datasets.length === 0 ? (
          <p>No live data set is older than {freshness.stale_days} days.</p>
        ) : (
          <ul>
            {freshness.stale_datasets.map((d) => (
              <li key={d.name}>
                <Link to={`/admin/live/${d.name}`}>{d.title}</Link>{" "}
                <span className="pill pill--warn">{d.days_old} days old</span>
              </li>
            ))}
          </ul>
        )}
        <dl className="stats">
          <Stat label="Stale group answers" value={freshness.stale_group_answers} />
          <Stat label="Verified answers to re-check" value={freshness.verified_to_recheck} />
        </dl>
      </Panel>

      <Panel title="Latency">
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th scope="col">Outcome</th>
                <th scope="col" className="num">
                  n
                </th>
                <th scope="col" className="num">
                  p50 (ms)
                </th>
                <th scope="col" className="num">
                  p95 (ms)
                </th>
              </tr>
            </thead>
            <tbody>
              {report.latency.map((l) => (
                <tr key={l.outcome}>
                  <th scope="row">{OUTCOME_LABEL[l.outcome] ?? l.outcome}</th>
                  <td className="num">{l.count}</td>
                  <td className="num">{num(l.p50_ms)}</td>
                  <td className="num">{num(l.p95_ms)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}

function TopTable({ rows, period = false }: { rows: LiveReportOut["top_asked"]; period?: boolean }) {
  if (rows.length === 0) return <p className="muted">Nothing here.</p>;
  return (
    <div className="table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th scope="col">Question</th>
            {period && (
              <th scope="col" className="num">
                In period
              </th>
            )}
            <th scope="col" className="num">
              Asked
            </th>
            <th scope="col">Status</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((g) => (
            <tr key={g.group_id}>
              <td>
                <Link to={`/admin/groups/${g.group_id}`}>{g.question}</Link>
              </td>
              {period && <td className="num">{g.asked}</td>}
              <td className="num">{g.ask_count}</td>
              <td>
                <Status value={g.review_status} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function LiveReport() {
  usePageTitle("Live report · Reports · Admin");
  const source = useReportsSource();
  const { state } = useAdminStore();
  const today = businessDay(source.live ? new Date().toISOString() : state.now, business.timezone);
  const [mode, setMode] = useState<"range" | "last_n">("range");
  const [from, setFrom] = useState(addDays(today, -29));
  const [to, setTo] = useState(today);
  const [n, setN] = useState("500");
  const [query, setQuery] = useState<LiveQuery>({ kind: "range", from: addDays(today, -29), to: today });
  const [formError, setFormError] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);
  const loaded = useLoad(() => source.liveReport(query), [source, query]);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (mode === "range") {
      if (!from || !to || from > to) return setFormError("Choose a start date on or before the end date.");
      setQuery({ kind: "range", from, to });
    } else {
      const count = Number(n);
      if (!Number.isInteger(count) || count < 1 || count > 10_000) {
        return setFormError("Choose a number of questions from 1 to 10,000.");
      }
      setQuery({ kind: "last_n", n: count });
    }
    setFormError(null);
  };

  const exportAs = async (format: "md" | "csv") => {
    if (!source.exportLive) return;
    setExportError(null);
    try {
      const name =
        query.kind === "range" ? `live-report-${query.from}-to-${query.to}` : `live-report-last-${query.n}-${today}`;
      const type = format === "md" ? "text/markdown" : "text/csv";
      downloadText(`${name}.${format}`, await source.exportLive(query, format), type);
    } catch (e) {
      if (e instanceof AdminApiError) setExportError(e.message);
      else throw e;
    }
  };

  return (
    <>
      <h1 className="admin__title">Reports</h1>
      <Tabs current="live" />
      <p className="muted">
        How the bot did on real questions. Times are in {business.timezone}. Questions are never shown to visitors.
      </p>

      <form className="report-form" onSubmit={submit} aria-label="Report period" noValidate>
        <div className="field field--inline">
          <label className="field__label" htmlFor="report-mode">
            Report on
          </label>
          <select id="report-mode" value={mode} onChange={(e) => setMode(e.target.value as "range" | "last_n")}>
            <option value="range">A date range</option>
            <option value="last_n">The last N questions</option>
          </select>
        </div>
        {mode === "range" ? (
          <>
            <div className="field field--inline">
              <label className="field__label" htmlFor="report-from">
                From
              </label>
              <input id="report-from" type="date" value={from} max={to} onChange={(e) => setFrom(e.target.value)} />
            </div>
            <div className="field field--inline">
              <label className="field__label" htmlFor="report-to">
                To
              </label>
              <input id="report-to" type="date" value={to} min={from} onChange={(e) => setTo(e.target.value)} />
            </div>
          </>
        ) : (
          <div className="field field--inline">
            <label className="field__label" htmlFor="report-n">
              Questions
            </label>
            <input id="report-n" type="number" min={1} max={10000} value={n} onChange={(e) => setN(e.target.value)} />
          </div>
        )}
        <button type="submit" className="button button--primary">
          Show report
        </button>
      </form>
      {formError && (
        <p className="form-error" role="alert">
          {formError}
        </p>
      )}

      {loaded.error ? (
        <Failed error={loaded.error} retry={loaded.reload} />
      ) : !loaded.data ? (
        <Loading />
      ) : (
        <>
          <div className="report-head">
            <p>
              <strong>{periodText(loaded.data)}</strong> · generated <Time iso={loaded.data.generated_at} />
            </p>
            <div className="actions">
              {source.exportLive ? (
                <>
                  <button type="button" className="button button--ghost button--small" onClick={() => void exportAs("md")}>
                    Export Markdown
                  </button>
                  <button type="button" className="button button--ghost button--small" onClick={() => void exportAs("csv")}>
                    Export CSV
                  </button>
                </>
              ) : (
                <p className="muted small">Sample numbers: they don't follow the period. Sign in to export real reports.</p>
              )}
            </div>
          </div>
          {exportError && (
            <p className="form-error" role="alert">
              {exportError}
            </p>
          )}
          <LiveSections report={loaded.data} />
        </>
      )}
    </>
  );
}

// --- Evaluation -----------------------------------------------------------------------------------

/** Rates in `changes` are fractions, their delta percentage points (app/reports/grading.py). */
const isRate = (key: string) => key.endsWith("_rate") || key.startsWith("calibration_");

function RunSummary({ run }: { run: EvalRunSummary }) {
  return (
    <dl className="stats">
      <Stat label="Cases" value={num(run.cases)} />
      <Stat label="Correct" value={`${num(run.correct)} (${pct(run.correct_rate)})`} />
      <Stat label="Safe fallback" value={`${num(run.safe_fallback)} (${pct(run.safe_fallback_rate)})`} />
      <Stat label="Wrong" value={`${num(run.wrong)} (${pct(run.wrong_rate)})`} />
      <Stat label="Answer rate" value={pct(run.answer_rate)} />
      <Stat label="Calibration (final)" value={pct(run.calibration_final)} />
      <Stat label="Calibration (model only)" value={pct(run.calibration_llm)} />
      <Stat label="Wrong answers the checks stopped" value={num(run.checks_saved)} />
    </dl>
  );
}

export function EvalRuns() {
  usePageTitle("Evaluation · Reports · Admin");
  const source = useReportsSource();
  const [page, setPage] = useState(1);
  const loaded = useLoad(() => source.evalRuns(page), [source, page]);
  const data = loaded.data;
  const pages = data ? Math.max(1, Math.ceil(data.total / data.page_size)) : 1;
  return (
    <>
      <h1 className="admin__title">Reports</h1>
      <Tabs current="eval" />
      <p className="muted">
        Accuracy runs on a fixed set of test questions with known answers, in a separate test database. Runs appear here
        when they are published (<code>eval_runner --publish</code>).
      </p>
      {loaded.error ? (
        <Failed error={loaded.error} retry={loaded.reload} />
      ) : !data ? (
        <Loading />
      ) : data.items.length === 0 ? (
        <p>No evaluation runs published yet.</p>
      ) : (
        <>
          <div className="table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th scope="col">Run</th>
                  <th scope="col">Model</th>
                  <th scope="col" className="num">
                    Cases
                  </th>
                  <th scope="col" className="num">
                    Correct
                  </th>
                  <th scope="col" className="num">
                    Safe fallback
                  </th>
                  <th scope="col" className="num">
                    Wrong
                  </th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((r) => (
                  <tr key={r.id}>
                    <td>
                      <Link to={`/admin/reports/eval/${r.id}`}>
                        <Time iso={r.started_at} />
                      </Link>
                      {r.finished_at === null && <span className="pill pill--muted">unfinished</span>}
                    </td>
                    <td>{r.model ?? "–"}</td>
                    <td className="num">{num(r.cases)}</td>
                    <td className="num">{pct(r.correct_rate)}</td>
                    <td className="num">{pct(r.safe_fallback_rate)}</td>
                    <td className="num">
                      <span className={`pill ${r.wrong ? "pill--bad" : "pill--ok"}`}>{num(r.wrong)}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {pages > 1 && (
            <div className="actions">
              <button type="button" className="button button--ghost button--small" disabled={page <= 1} onClick={() => setPage(page - 1)}>
                Newer
              </button>
              <span className="muted small">
                Page {page} of {pages}
              </span>
              <button type="button" className="button button--ghost button--small" disabled={page >= pages} onClick={() => setPage(page + 1)}>
                Older
              </button>
            </div>
          )}
        </>
      )}
    </>
  );
}

export function EvalRun({ id }: { id: string }) {
  usePageTitle("Evaluation run · Reports · Admin");
  const source = useReportsSource();
  const loaded = useLoad(() => source.evalRun(id), [source, id]);
  if (loaded.error) return <Failed error={loaded.error} retry={loaded.reload} />;
  if (loaded.loading && !loaded.data) return <Loading />;
  const detail = loaded.data;
  if (!detail) {
    return (
      <>
        <h1 className="admin__title">Evaluation run not found</h1>
        <Link to="/admin/reports/eval">All runs</Link>
      </>
    );
  }
  const { run, previous } = detail;
  return (
    <>
      <p>
        <Link to="/admin/reports/eval">← All runs</Link>
      </p>
      <h1 className="admin__title">
        Evaluation run of <Time iso={run.started_at} />
      </h1>
      <p className="muted small">
        Model {run.model ?? "–"} · embeddings {run.embedding_model ?? "–"}
        {run.git_sha && ` · git ${run.git_sha}`}
      </p>
      <Panel title="Summary">
        <RunSummary run={run} />
      </Panel>
      {previous && (
        <Panel title="Change since the previous run">
          <p className="muted small">
            Previous run: <Link to={`/admin/reports/eval/${previous.id}`}><Time iso={previous.started_at} /></Link>
          </p>
          {detail.changes.length === 0 ? (
            <p>No change.</p>
          ) : (
            <ul>
              {detail.changes.map((c) => {
                const rate = isRate(c.key);
                const show = (v: number | null) => (rate ? pct(v) : num(v));
                const sign = c.delta !== null && c.delta > 0 ? "+" : "";
                return (
                  <li key={c.key}>
                    {c.label}: {show(c.previous)} → {show(c.current)}
                    {c.delta !== null && ` (${sign}${c.delta}${rate ? " points" : ""})`}
                  </li>
                );
              })}
            </ul>
          )}
        </Panel>
      )}
      <Panel title="Results">
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th scope="col">Case</th>
                <th scope="col">Verdict</th>
                <th scope="col">Expected</th>
                <th scope="col">Got</th>
                <th scope="col" className="num">
                  Confidence
                </th>
                <th scope="col">Answer and notes</th>
              </tr>
            </thead>
            <tbody>
              {detail.results.map((r) => (
                <tr key={r.case_id}>
                  <td>
                    <code>{r.case}</code>
                    <div className="small">{r.question}</div>
                    {r.category && <div className="muted small">{r.category}</div>}
                  </td>
                  <td>
                    <span
                      className={`pill ${r.verdict === "wrong" ? "pill--bad" : r.verdict === "correct" ? "pill--ok" : "pill--warn"}`}
                    >
                      {VERDICT_LABEL[r.verdict] ?? r.verdict}
                    </span>
                  </td>
                  <td>{r.expected_outcome}</td>
                  <td>{r.outcome ?? "–"}</td>
                  <td className="num">
                    {num(r.final_confidence)}
                    {r.llm_confidence !== null && r.llm_confidence !== r.final_confidence && (
                      <div className="muted small">model {r.llm_confidence}</div>
                    )}
                  </td>
                  <td>
                    {r.answer && <div className="small">{r.answer}</div>}
                    {r.notes && <div className="muted small">{r.notes}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
      <Panel title="Settings used">
        <div className="table-wrap">
          <table className="admin-table">
            <tbody>
              {Object.entries(detail.settings).map(([name, value]) => (
                <tr key={name}>
                  <th scope="row">
                    <code>{name}</code>
                  </th>
                  <td>{typeof value === "object" ? JSON.stringify(value) : String(value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>
    </>
  );
}
