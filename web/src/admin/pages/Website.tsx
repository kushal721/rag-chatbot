/**
 * Website (#86): the site the bot reads, the paths it must skip, and the last crawl.
 */
import { useEffect, useState, type FormEvent } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { type CrawlSummary, useLoad, useWebsiteSource } from "../source";
import { EditButton, PageIntro, Panel, Time } from "../ui";

const OUTCOME = { created: "New", updated: "Changed", unchanged: "Same as before" } as const;

export function Website() {
  usePageTitle("Website · Admin");
  const source = useWebsiteSource();
  const loaded = useLoad(() => source.get(), [source]);
  const [address, setAddress] = useState("");
  const [excluded, setExcluded] = useState("");
  const [summary, setSummary] = useState<CrawlSummary | null>(null);
  const [saved, setSaved] = useState<string | null>(null); // the address the server has
  const [busy, setBusy] = useState<"save" | "crawl" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);

  useEffect(() => {
    if (!loaded.data) return;
    setAddress(loaded.data.address ?? "");
    setSaved(loaded.data.address);
    setExcluded(loaded.data.excluded.join("\n"));
    setSummary(loaded.data.last_crawl);
  }, [loaded.data]);

  const act = async (kind: "save" | "crawl", f: () => Promise<string>) => {
    setBusy(kind);
    setError(null);
    setDone(null);
    try {
      setDone(await f());
    } catch (e) {
      setError(e instanceof Error ? e.message : "Something went wrong.");
    } finally {
      setBusy(null);
    }
  };

  const save = (event: FormEvent) => {
    event.preventDefault();
    void act("save", async () => {
      const view = await source.save(address.trim() || null, excluded.split("\n"));
      setAddress(view.address ?? "");
      setSaved(view.address);
      setExcluded(view.excluded.join("\n"));
      return "Saved.";
    });
  };

  const crawl = () =>
    void act("crawl", async () => {
      const result = await source.crawl();
      setSummary(result);
      return `Done: ${result.pages.length} page${result.pages.length === 1 ? "" : "s"} read.`;
    });

  return (
    <>
      <PageIntro id="website" />
      {loaded.error ? (
        <p className="form-error" role="alert">
          {loaded.error}
        </p>
      ) : !loaded.data ? (
        <p className="muted" role="status">
          Loading…
        </p>
      ) : (
        <>
          <Panel title="Your website">
            <form onSubmit={save} aria-label="Website settings" noValidate>
              <div className="field">
                <label className="field__label" htmlFor="site-address">
                  Website address
                </label>
                <input
                  id="site-address"
                  type="url"
                  placeholder="https://www.example.com"
                  value={address}
                  onChange={(e) => setAddress(e.target.value)}
                  maxLength={500}
                />
              </div>
              <div className="field">
                <label className="field__label" htmlFor="site-excluded">
                  Pages the bot must not read
                </label>
                <textarea
                  id="site-excluded"
                  rows={4}
                  placeholder={"/finance\n/account/*"}
                  value={excluded}
                  onChange={(e) => setExcluded(e.target.value)}
                  aria-describedby="site-excluded-help"
                />
                <p id="site-excluded-help" className="muted small">
                  One path per line. <code>/finance</code> also covers everything under it; <code>*</code> matches
                  anything. Pages your robots.txt blocks or marks <code>noindex</code> are skipped anyway.
                </p>
              </div>
              <div className="actions">
                <EditButton type="submit" disabled={busy !== null}>
                  {busy === "save" ? "Saving…" : "Save"}
                </EditButton>
                <EditButton
                  type="button"
                  className="button button--ghost"
                  disabled={busy !== null || !saved}
                  onClick={crawl}
                >
                  {busy === "crawl" ? "Reading the site…" : "Crawl now"}
                </EditButton>
              </div>
              <p className="muted small">
                Reads up to {loaded.data.max_pages} pages. Only text in the page's HTML counts: a site that shows its
                text only with JavaScript needs server-side rendering.
              </p>
              {error && (
                <p className="form-error" role="alert">
                  {error}
                </p>
              )}
              {done && (
                <p className="form-done" role="status">
                  {done}
                </p>
              )}
            </form>
          </Panel>
          <LastCrawl summary={summary} />
        </>
      )}
    </>
  );
}

function LastCrawl({ summary }: { summary: CrawlSummary | null }) {
  if (!summary) {
    return (
      <Panel title="Last crawl">
        <p className="empty">Not crawled yet.</p>
      </Panel>
    );
  }
  const count = (o: keyof typeof OUTCOME) => summary.pages.filter((p) => p.outcome === o).length;
  return (
    <Panel title="Last crawl">
      <p>
        {summary.finished_at ? <Time iso={summary.finished_at} /> : "Unfinished"} · {summary.pages.length} pages read (
        {count("created")} new, {count("updated")} changed, {count("unchanged")} same) · {summary.skipped.length} skipped ·{" "}
        {summary.retired.length} removed
      </p>
      {summary.error && (
        <p className="form-error" role="alert">
          {summary.error}
        </p>
      )}
      {summary.limit_reached && (
        <p className="note note--warn">The page limit was reached, so some pages weren't read and none were removed.</p>
      )}
      {summary.pages.length > 0 && (
        <div className="table-wrap">
          <table className="admin-table" aria-label="Pages read">
            <thead>
              <tr>
                <th scope="col">Page</th>
                <th scope="col">Address</th>
                <th scope="col">Result</th>
              </tr>
            </thead>
            <tbody>
              {summary.pages.map((p) => (
                <tr key={p.slug}>
                  <td>{p.title}</td>
                  <td>
                    <a href={p.url} target="_blank" rel="noreferrer">
                      {new URL(p.url).pathname}
                    </a>
                  </td>
                  <td>{OUTCOME[p.outcome]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {summary.skipped.length > 0 && (
        <details className="small">
          <summary>Skipped pages ({summary.skipped.length})</summary>
          <ul>
            {summary.skipped.map((s) => (
              <li key={s.url}>
                {new URL(s.url).pathname}: {s.reason}
              </li>
            ))}
          </ul>
        </details>
      )}
      {summary.retired.length > 0 && (
        <p className="small">Removed (no longer on the site or now excluded): {summary.retired.join(", ")}</p>
      )}
    </Panel>
  );
}
