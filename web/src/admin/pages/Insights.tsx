/**
 * Admin → Insights (#31, FR-21, docs/accuracy-reports.md §3): what visitors ask, what the
 * business can't answer yet, when they ask, and whether the bot improves.
 */
import { usePageTitle } from "../../pages/usePageTitle";
import { useState } from "react";
import { Link } from "../../router";
import { type InsightsOut, pct, SAMPLE_PREFIX, type TopQuestion, type Trend } from "../reports";
import { useLoad, useReportsSource } from "../source";
import { Panel, Status } from "../ui";

const PERIODS = [7, 30, 90];
const NO_TOPIC = "No topic";

const TREND: Record<Trend, { mark: string; label: string }> = {
  new: { mark: "★", label: "new" },
  up: { mark: "↑", label: "up" },
  down: { mark: "↓", label: "down" },
  same: { mark: "→", label: "same" },
};

function TrendMark({ trend }: { trend: Trend }) {
  const t = TREND[trend];
  return (
    <span className={`trend trend--${trend}`} title={`Trend: ${t.label}`}>
      <span aria-hidden="true">{t.mark}</span>
      <span className="visually-hidden">{t.label}</span>
    </span>
  );
}

function TopTable({ rows, days }: { rows: TopQuestion[]; days: number }) {
  if (rows.length === 0) return <p className="muted">No questions yet.</p>;
  return (
    <div className="table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th scope="col">Question</th>
            <th scope="col">Topic</th>
            <th scope="col" className="num">
              Last {days} days
            </th>
            <th scope="col" className="num">
              Before
            </th>
            <th scope="col">Trend</th>
            <th scope="col" className="num">
              All time
            </th>
            <th scope="col">Status</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => (
            <tr key={t.group_id}>
              <td>
                <Link to={`/admin/groups/${t.group_id}`}>{t.question}</Link>
              </td>
              <td>{t.topic ?? <span className="muted">–</span>}</td>
              <td className="num">{t.recent}</td>
              <td className="num">{t.previous}</td>
              <td>
                <TrendMark trend={t.trend} />
              </td>
              <td className="num">{t.ask_count}</td>
              <td>
                <Status value={t.review_status} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Bars({ rows, label }: { rows: { key: string; label: string; value: number; extra?: string }[]; label: string }) {
  const most = Math.max(1, ...rows.map((r) => r.value));
  return (
    <div className="table-wrap">
      <table className="admin-table day-bars">
        <caption className="visually-hidden">{label}</caption>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key}>
              <th scope="row">{r.label}</th>
              <td className="num">{r.value}</td>
              {r.extra !== undefined && <td className="num">{r.extra}</td>}
              <td aria-hidden="true" className="day-bars__bar-cell">
                <span className="day-bars__bar" style={{ width: `${(r.value / most) * 100}%` }} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Sections({ data }: { data: InsightsOut }) {
  const partial = data.days * 2 > data.log_retention_days;
  return (
    <>
      {partial && (
        <p className="muted small">
          Questions are kept for {data.log_retention_days} days, so the comparison with the previous {data.days} days is
          incomplete.
        </p>
      )}

      <Panel title={`Top questions in the last ${data.days} days`}>
        <TopTable rows={data.top_recent} days={data.days} />
      </Panel>

      <Panel title="Top questions of all time">
        <TopTable rows={data.top_all_time} days={data.days} />
      </Panel>

      <Panel title="Unmet demand">
        <p className="muted small">
          Questions you marked out of scope or missing from the documents, most asked first: ideas for new treks,
          services or documents.
        </p>
        {data.unmet_demand.length === 0 ? (
          <p>Nothing yet. Questions you mark Out of scope or Docs missing in the review queue appear here.</p>
        ) : (
          <ul className="unmet">
            {data.unmet_demand.map((u) => (
              <li key={u.group_id}>
                {u.group_id.startsWith(SAMPLE_PREFIX) ? (
                  <strong>{u.question}</strong>
                ) : (
                  <Link to={`/admin/groups/${u.group_id}`}>{u.question}</Link>
                )}{" "}
                — asked {u.ask_count} {u.ask_count === 1 ? "time" : "times"} ({u.recent} in the last {data.days} days){" "}
                <span className={`pill ${u.kind === "out_of_scope" ? "pill--muted" : "pill--warn"}`}>
                  {u.kind === "out_of_scope" ? "Out of scope" : "Docs missing"}
                </span>
                {u.note && <div className="muted small">Note: {u.note}</div>}
              </li>
            ))}
          </ul>
        )}
      </Panel>

      <Panel title="Topics">
        <p className="muted small">Set a group's topic on its page in the review queue.</p>
        {data.topics.length === 0 ? (
          <p className="muted">No questions yet.</p>
        ) : (
          <div className="table-wrap">
            <table className="admin-table">
              <thead>
                <tr>
                  <th scope="col">Topic</th>
                  <th scope="col" className="num">
                    Groups
                  </th>
                  <th scope="col" className="num">
                    Last {data.days} days
                  </th>
                  <th scope="col" className="num">
                    Before
                  </th>
                  <th scope="col">Trend</th>
                </tr>
              </thead>
              <tbody>
                {data.topics.map((t) => (
                  <tr key={t.topic ?? ""}>
                    <th scope="row">{t.topic ?? <span className="muted">{NO_TOPIC}</span>}</th>
                    <td className="num">{t.groups}</td>
                    <td className="num">{t.questions}</td>
                    <td className="num">{t.previous}</td>
                    <td>
                      <TrendMark trend={t.trend} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <Panel title="Week by week">
        <p className="muted small">
          Questions per week (weeks start on Monday) and the share that got the fallback. As you approve answers, the
          fallback rate should fall.
        </p>
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th scope="col">Week of</th>
                <th scope="col" className="num">
                  Questions
                </th>
                <th scope="col" className="num">
                  Fallback rate
                </th>
                <th scope="col">By topic</th>
              </tr>
            </thead>
            <tbody>
              {data.weeks.map((w) => (
                <tr key={w.week_start}>
                  <th scope="row">{w.week_start}</th>
                  <td className="num">{w.questions}</td>
                  <td className="num">{pct(w.fallback_rate)}</td>
                  <td className="small">
                    {w.by_topic.map((t) => `${t.topic ?? NO_TOPIC} ${t.questions}`).join(" · ") || "–"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Panel>

      <Panel title="Busiest hours">
        <p className="muted small">Questions per hour of the day in {data.timezone}.</p>
        <Bars
          label="Questions per hour"
          rows={data.busiest_hours.map((h) => ({
            key: String(h.hour),
            label: `${String(h.hour).padStart(2, "0")}:00`,
            value: h.questions,
          }))}
        />
      </Panel>
    </>
  );
}

export function Insights() {
  usePageTitle("Insights · Admin");
  const [days, setDays] = useState(30);
  const source = useReportsSource();
  const loaded = useLoad(() => source.insights(days), [source, days]);
  return (
    <>
      <h1 className="admin__title">Insights</h1>
      <p className="muted">What visitors ask about, compared with the period before.</p>
      <div className="tabs" role="group" aria-label="Period">
        {PERIODS.map((d) => (
          <button
            key={d}
            type="button"
            className="tabs__tab tabs__tab--button"
            aria-pressed={d === days}
            onClick={() => setDays(d)}
          >
            Last {d} days
          </button>
        ))}
      </div>
      {!source.live && <p className="muted small">Sample numbers for a fictional business.</p>}
      {loaded.error ? (
        <p className="form-error" role="alert">
          {loaded.error}{" "}
          <button type="button" className="link-button" onClick={loaded.reload}>
            Try again
          </button>
        </p>
      ) : !loaded.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : (
        <Sections data={loaded.data} />
      )}
    </>
  );
}
