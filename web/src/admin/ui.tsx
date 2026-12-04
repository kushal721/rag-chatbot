/** Small shared pieces of the admin pages. */
import { useId, useState, type ButtonHTMLAttributes, type ReactNode } from "react";
import { business } from "../content/business";
import { section, type SectionId } from "./sections";
import { EditError, useAdminStore } from "./store";

const timeFormat = new Intl.DateTimeFormat("en-GB", {
  timeZone: business.timezone,
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

/** A UTC time shown in the business time zone (AGENTS.md rule 11). */
export function Time({ iso }: { iso: string }) {
  return <time dateTime={iso}>{timeFormat.format(new Date(iso))}</time>;
}

export function daysAgo(iso: string, now: string): string {
  const days = Math.floor((Date.parse(now) - Date.parse(iso)) / 86_400_000);
  if (days <= 0) return "today";
  return days === 1 ? "1 day ago" : `${days} days ago`;
}

export function Confidence({ value }: { value: number | null }) {
  if (value === null) return <span className="pill pill--muted">none</span>;
  const tone = value === 100 ? "ok" : value >= 70 ? "warn" : "bad";
  return <span className={`pill pill--${tone}`}>{value}</span>;
}

const STATUS_LABEL: Record<string, string> = {
  needs_review: "Needs review",
  approved: "Approved",
  out_of_scope: "Out of scope",
  no_action: "No action",
  active: "Active",
  superseded: "Superseded",
  retired: "Retired",
};

export function Status({ value }: { value: string }) {
  return <span className={`pill pill--status-${value}`}>{STATUS_LABEL[value] ?? value}</span>;
}

/** A button that only works signed in; signed out it is disabled and says why. */
export function EditButton({ children, className = "button button--primary", ...rest }: ButtonHTMLAttributes<HTMLButtonElement>) {
  const { canEdit } = useAdminStore();
  return (
    <button
      type="button"
      className={className}
      {...rest}
      disabled={!canEdit || rest.disabled}
      title={canEdit ? rest.title : "View-only demo: sign in to edit"}
    >
      {children}
    </button>
  );
}

/** Runs an edit and keeps its error message (EditError) for display. */
export function useEdit(): { error: string | null; done: string | null; run: (f: () => void, done?: string) => boolean } {
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  return {
    error,
    done,
    run: (f, message) => {
      try {
        f();
        setError(null);
        setDone(message ?? null);
        return true;
      } catch (e) {
        if (!(e instanceof EditError)) throw e;
        setError(e.message);
        setDone(null);
        return false;
      }
    },
  };
}

export function Feedback({ error, done }: { error: string | null; done: string | null }) {
  if (error) return <p className="form-error" role="alert">{error}</p>;
  if (done) return <p className="form-done" role="status">{done}</p>;
  return null;
}

export function Panel({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  const id = useId();
  return (
    <section className="panel" aria-labelledby={id}>
      <div className="panel__head">
        <h2 id={id} className="panel__title">
          {title}
        </h2>
        {actions}
      </div>
      {children}
    </section>
  );
}

/** Saves `text` as a file download. */
export function downloadText(filename: string, text: string, type = "text/plain") {
  const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }));
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

/** A page's title and the two lines that say what it's for (#82, sections.ts). */
export function PageIntro({ id, children }: { id: SectionId; children?: ReactNode }) {
  const s = section(id);
  return (
    <>
      <h1 className="admin__title">{s.label}</h1>
      {children}
      <div className="intro">
        <p>
          <strong>What it is:</strong> {s.what}
        </p>
        <p>
          <strong>What to do here:</strong> {s.todo}
        </p>
      </div>
    </>
  );
}
