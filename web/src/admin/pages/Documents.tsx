import { usePageTitle } from "../../pages/usePageTitle";
import { useAdminStore } from "../store";
import { Panel } from "../ui";

export function Documents() {
  usePageTitle("Documents · Admin");
  const { state, canEdit } = useAdminStore();
  const today = state.now.slice(0, 10);
  return (
    <>
      <h1 className="admin__title">Documents</h1>
      <p className="muted">
        The bot answers only from these documents (and live data). An expired document is
        excluded from search, so an old policy can't answer for a new one.
      </p>
      <Panel title={`${state.documents.length} documents`}>
        <div className="table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th scope="col">Title</th>
                <th scope="col">Version</th>
                <th scope="col">Effective</th>
                <th scope="col">Valid until</th>
                <th scope="col">Status</th>
                <th scope="col" className="num">
                  Sections
                </th>
                <th scope="col" className="num">
                  Words
                </th>
              </tr>
            </thead>
            <tbody>
              {state.documents.map((d) => {
                const expired = d.valid_until !== null && d.valid_until < today;
                return (
                  <tr key={d.slug}>
                    <td>
                      {d.title}
                      <span className="muted small"> · {d.slug}</span>
                    </td>
                    <td>v{d.version}</td>
                    <td>{d.effective_date}</td>
                    <td>{d.valid_until ?? "—"}</td>
                    <td>
                      <span className={`pill ${expired ? "pill--muted" : "pill--ok"}`}>{expired ? "Expired" : "In use"}</span>
                    </td>
                    <td className="num">{d.sections}</td>
                    <td className="num">{d.words.toLocaleString("en-US")}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p className="muted small">
          {canEdit
            ? "Uploading and retiring documents arrive with the documents API (#24)."
            : "Signed in, admins upload new documents or versions (PDF, Markdown, text) and retire old ones."}
        </p>
      </Panel>
    </>
  );
}
