import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { current, recheckReason, reviewList, useAdminStore } from "../store";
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
    help: "Answers a visitor rated 👎.",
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
};

export function ReviewQueue({ list }: { list: ReviewList }) {
  usePageTitle("Review queue · Admin");
  const { state } = useAdminStore();
  const recheck = state.verified.filter((a) => recheckReason(a, state) !== null);
  const counts: Record<ReviewList, number> = {
    unanswered: reviewList(state, "unanswered").length,
    thumbs_down: reviewList(state, "thumbs_down").length,
    recheck: recheck.length,
  };
  const tab = LISTS.find((l) => l.list === list)!;

  return (
    <>
      <h1 className="admin__title">Review queue</h1>
      <nav aria-label="Review lists" className="tabs">
        {LISTS.map((l) => (
          <Link key={l.list} to={l.path} className="tabs__tab" aria-current={l.list === list ? "page" : undefined}>
            {l.label} <span className="tabs__count">{counts[l.list]}</span>
          </Link>
        ))}
      </nav>
      <p className="muted">{tab.help}</p>

      {list === "recheck" ? (
        recheck.length === 0 ? (
          <p className="empty">Nothing to re-check.</p>
        ) : (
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
                {recheck.map((a) => (
                  <tr key={a.id}>
                    <td>
                      <Link to={`/admin/verified/${a.id}`}>{current(a).question}</Link>
                    </td>
                    <td>{recheckReason(a, state)}</td>
                    <td>v{current(a).version}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )
      ) : (
        <GroupTable list={list} />
      )}
    </>
  );
}

function GroupTable({ list }: { list: "unanswered" | "thumbs_down" }) {
  const { state } = useAdminStore();
  const groups = reviewList(state, list);
  if (groups.length === 0) return <p className="empty">All caught up.</p>;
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
            <th scope="col">Why not answered</th>
          </tr>
        </thead>
        <tbody>
          {groups.map((g) => (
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
              <td>
                {g.flags.includes("thumbs_down")
                  ? "Shown, then rated 👎"
                  : (REASON[g.fallback_reason ?? ""] ?? g.fallback_reason ?? "")}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
