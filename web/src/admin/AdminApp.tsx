/**
 * The admin side at /admin. Signed out it is public and read-only: the real data when the API
 * has ADMIN_PUBLIC_READ on (ADR-0011), else sample data (ADR-0010). /admin/login signs in with
 * ADMIN_PASSWORD and turns the edit controls on.
 */
import type { ReactNode } from "react";
import { LogoMark } from "../components/Mountains";
import { business } from "../content/business";
import { Link, useRouter } from "../router";
import { Documents } from "./pages/Documents";
import { GroupDetail } from "./pages/GroupDetail";
import { Insights } from "./pages/Insights";
import { LiveDataList, LiveDatasetPage } from "./pages/LiveData";
import { Login } from "./pages/Login";
import { Questions } from "./pages/Questions";
import { EvalRun, EvalRuns, LiveReport } from "./pages/Reports";
import { ReviewQueue } from "./pages/ReviewQueue";
import { Settings } from "./pages/Settings";
import { Start } from "./pages/Start";
import { VerifiedDetail, VerifiedList } from "./pages/Verified";
import { Website } from "./pages/Website";
import { GROUPS } from "./sections";
import { AdminSessionProvider, RETURN_KEY, useAdminSession } from "./session";
import { AdminStoreProvider } from "./store";



function route(path: string): ReactNode {
  const p = path.replace(/\/+$/, "") || "/";
  if (p === "/admin") return <Start />;
  if (p === "/admin/review") return <ReviewQueue list="unanswered" />;
  if (p === "/admin/review/thumbs-down") return <ReviewQueue list="thumbs_down" />;
  if (p === "/admin/review/recheck") return <ReviewQueue list="recheck" />;
  if (p === "/admin/questions") return <Questions />;
  if (p === "/admin/verified") return <VerifiedList />;
  if (p === "/admin/live") return <LiveDataList />;
  if (p === "/admin/documents") return <Documents />;
  if (p === "/admin/website") return <Website />;
  if (p === "/admin/settings") return <Settings />;
  if (p === "/admin/reports") return <LiveReport />;
  if (p === "/admin/insights") return <Insights />;
  if (p === "/admin/reports/eval") return <EvalRuns />;
  const run = /^\/admin\/reports\/eval\/([A-Za-z0-9_-]+)$/.exec(p);
  if (run) return <EvalRun id={run[1]!} />;
  const m = /^\/admin\/(groups|verified|live)\/([A-Za-z0-9_-]+)$/.exec(p);
  if (m?.[1] === "groups") return <GroupDetail id={m[2]!} />;
  if (m?.[1] === "verified") return <VerifiedDetail id={m[2]!} />;
  if (m?.[1] === "live") return <LiveDatasetPage name={m[2]!} />;
  return (
    <>
      <h1 className="admin__title">Page not found</h1>
      <Link to="/admin">Back to Start here</Link>
    </>
  );
}

function ModeBanner() {
  const { signedIn, publicRead, signOut } = useAdminSession();
  if (signedIn) {
    return (
      <div className="mode mode--edit" role="status">
        <p>
          <strong>Signed in.</strong> Everything here is real and your changes are saved.
        </p>
        <button type="button" className="button button--ghost button--small" onClick={signOut}>
          Sign out
        </button>
      </div>
    );
  }
  const signIn = (
    <Link
      to="/admin/login"
      className="button button--primary button--small"
      onClick={() => sessionStorage.setItem(RETURN_KEY, window.location.pathname)}
    >
      Sign in to edit
    </Link>
  );
  if (publicRead) {
    return (
      <div className="mode mode--view" role="status">
        <p>
          <strong>View-only, real data.</strong> This is the owner's side of the chatbot, live: every question
          asked on the website shows up under All questions. Look around: nothing can be changed.
        </p>
        {signIn}
      </div>
    );
  }
  return (
    <div className="mode mode--view" role="status">
      <p>
        <strong>View-only demo.</strong> This is the owner's side of the chatbot, with sample
        data for a fictional business. Look around: nothing can be changed.
      </p>
      {signIn}
    </div>
  );
}

function Shell() {
  const { path } = useRouter();
  const { signedIn, publicRead } = useAdminSession();
  const ready = signedIn || publicRead !== null; // signed out: wait to know real vs sample data
  const login = path.replace(/\/+$/, "") === "/admin/login";
  return (
    <div className="admin">
      <a className="skip-link" href="#admin-main">
        Skip to content
      </a>
      <header className="admin__header">
        <Link to="/admin" className="admin__brand">
          <LogoMark size={26} />
          <span>{business.name}</span>
          <span className="admin__badge">Admin</span>
        </Link>
        <Link to="/" className="admin__site-link">
          View website ↗
        </Link>
      </header>
      {login ? (
        <main id="admin-main" tabIndex={-1}>
          <Login />
        </main>
      ) : (
        <div className="admin__body">
          <nav aria-label="Admin" className="admin__nav">
            <ul>
              <li>
                <Link to="/admin" aria-current={/^\/admin\/?$/.test(path) ? "page" : undefined}>
                  Start here
                  <span className="admin__nav-hint" aria-hidden="true">
                    How it all works
                  </span>
                </Link>
              </li>
            </ul>
            {GROUPS.map((g) => (
              <div key={g.title} className="admin__nav-group">
                <p className="admin__nav-title">{g.title}</p>
                <ul>
                  {g.sections.map((item) => (
                    <li key={item.to}>
                      <Link to={item.to} aria-current={item.match.test(path) ? "page" : undefined}>
                        {item.label}
                        <span className="admin__nav-hint" aria-hidden="true">
                          {item.hint}
                        </span>
                      </Link>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </nav>
          <main id="admin-main" className="admin__main" tabIndex={-1}>
            {ready ? (
              <>
                <ModeBanner />
                {route(path)}
              </>
            ) : (
              <p className="muted" role="status">
                Opening admin…
              </p>
            )}
          </main>
        </div>
      )}
    </div>
  );
}

export function AdminApp() {
  return (
    <AdminSessionProvider>
      <AdminStoreProvider>
        <Shell />
      </AdminStoreProvider>
    </AdminSessionProvider>
  );
}
