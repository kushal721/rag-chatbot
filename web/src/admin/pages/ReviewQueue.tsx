import { useState } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { useLoad, useReviewSource, type QueueRow } from "../source";
import type { ReviewList } from "../types";
import { Confidence, Time } from "../ui";

export const LISTS: { list: ReviewList; path: string; label: string; help: string }[] = [
  {
    list: "unanswered",
    path: "/admin/review",
    label: "Unanswered",
    help: "Questions the bot didn't answer (confidence under 100), most asked first.",
  },
  {
    list: "thumbs_down",
    path: "/admin/review/thumbs-down",
    label: "Thumbs down",
    help: "Answers a visitor rated 👎, newest first.",
  },
  {
    list: "recheck",
    path: "/admin/review/recheck",
    label: "Re-check",
    help: "Verified answers whose live data is missing or whose review date has passed.",
  },
];

const REASON: Record<string, string> = {
  no_relevant_context: "Nothing relevant in the documents",
  low_confidence: "Confidence under 100",
  invalid_llm_output: "Invalid model output",
  empty_answer: "The model gave no answer",
  clarification_not_grounded: "Clarifying question not grounded",
};

function why(row: QueueRow): string {
  if (row.flags.includes("thumbs_down")) return "Rated 👎";
  if (row.flags.includes("docs_missing")) return "Documents missing this";
  return REASON[row.fallback_reason ?? ""] ?? row.fallback_reason ?? "";
}

export function ReviewQueue({ list }: { list: ReviewList }) {
  usePageTitle("Review queue · Admin");
  const source = useReviewSource();
  const [page, setPage] = useState(1);
  const counts = useLoad(() => source.counts(), [source]);
  const data = useLoad(() => source.list(list, page), [source, list, page]);
  const tab = LISTS.find((l) => l.list === list)!;
  const pages = data.data ? Math.max(1, Math.ceil(data.data.total / data.data.pageSize)) : 1;

  return (
    <>
      <h1 className="admin__title">Review queue</h1>
      <nav aria-label="Review lists" className="tabs">
        {LISTS.map((l) => (
          <Link
            key={l.list}
            to={l.path}
            className="tabs__tab"
            aria-current={l.list === list ? "page" : undefined}
            onClick={() => setPage(1)}
          >
            {l.label} <span className="tabs__count">{counts.data?.[l.list] ?? "–"}</span>
          </Link>
        ))}
      </nav>
      <p className="muted">{tab.help}</p>

      {data.error ? (
        <p className="form-error" role="alert">
          {data.error}{" "}
          <button type="button" className="link-button" onClick={data.reload}>
            Try again
          </button>
        </p>
      ) : !data.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : data.data.total === 0 ? (
        <p className="empty">{list === "recheck" ? "Nothing to re-check." : "All caught up."}</p>
      ) : list === "recheck" ? (
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th scope="col">Verified answer</th>
                <th scope="col">Why</th>
                <th scope="col">Version</th>
              </tr>
            </thead>
            <tbody>
              {data.data.recheck.map((r) => (
                <tr key={r.verified_answer_id}>
                  <td>
                    {source.live ? (
                      r.question // the verified answers page connects in #23
                    ) : (
                      <Link to={`/admin/verified/${r.verified_answer_id}`}>{r.question}</Link>
                    )}
                  </td>
                  <td>{r.reason}</td>
                  <td>v{r.version}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <GroupTable rows={data.data.groups} />
      )}

      {pages > 1 && (
        <nav aria-label="Pages" className="pager">
          <button type="button" className="link-button" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            ← Previous
          </button>
          <span>
            Page {page} of {pages}
          </span>
          <button type="button" className="link-button" disabled={page >= pages} onClick={() => setPage(page + 1)}>
            Next →
          </button>
        </nav>
      )}
    </>
  );
}

function GroupTable({ rows }: { rows: QueueRow[] }) {
  return (
    <div className="table-wrap">
      <table className="admin-table">
        <thead>
          <tr>
            <th scope="col">Question</th>
            <th scope="col" className="num">
              Asked
            </th>
            <th scope="col">Last asked</th>
            <th scope="col">Confidence</th>
            <th scope="col">Why it's here</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((g) => (
            <tr key={g.id}>
              <td>
                <Link to={`/admin/groups/${g.id}`}>{g.canonical_question}</Link>
                {g.topic && <span className="topic-tag">{g.topic}</span>}
              </td>
              <td className="num">{g.ask_count}×</td>
              <td>
                <Time iso={g.last_asked} />
              </td>
              <td>
                <Confidence value={g.latest_confidence} />
              </td>
              <td>{why(g)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
