/**
 * Start here (#82): how the bot works in four steps and what every tab is for, with a few live
 * numbers so the owner sees where to go first.
 */
import type { ReactNode } from "react";
import { usePageTitle } from "../../pages/usePageTitle";
import { Link } from "../../router";
import { GROUPS, type SectionId } from "../sections";
import { useLiveSource, useLoad, useQuestionsSource, useReviewSource } from "../source";

const STEPS: { title: string; text: string }[] = [
  {
    title: "A visitor asks",
    text: "The chat on every page of the website takes the question. Nothing is shown to the visitor except the answer.",
  },
  {
    title: "The bot answers only when it's sure",
    text: "It reads your documents, live data and approved answers. Only an answer it is 100% confident in, that passes every safety check, is shown. Otherwise the visitor gets a polite fallback with your contact details.",
  },
  {
    title: "You answer once",
    text: "Held-back questions land in To review, grouped by meaning with the bot's draft. Edit or approve it.",
  },
  {
    title: "Next time it's answered",
    text: "The approved answer is used for the same question in any wording. Prices and dates in it come from Live data, so they stay current.",
  },
];

export function Start() {
  usePageTitle("Start here · Admin");
  const questions = useQuestionsSource();
  const review = useReviewSource();
  const live = useLiveSource();
  const asked = useLoad(() => questions.list({ outcome: null, guest: null, text: "", page: 1 }), [questions]);
  const counts = useLoad(() => review.counts(), [review]);
  const sets = useLoad(() => live.list(), [live]);

  const stale = sets.data?.filter((s) => s.stale).length ?? 0;
  const facts: Partial<Record<SectionId, ReactNode>> = {
    questions: asked.data && `${asked.data.total} question${asked.data.total === 1 ? "" : "s"} asked`,
    review:
      counts.data &&
      `${counts.data.unanswered} unanswered · ${counts.data.thumbs_down} rated 👎 · ${counts.data.recheck} to re-check`,
    live:
      sets.data &&
      `${sets.data.length} table${sets.data.length === 1 ? "" : "s"}${stale ? ` · ${stale} out of date` : " · all up to date"}`,
  };

  return (
    <>
      <h1 className="admin__title">Start here</h1>
      <p className="muted">
        This is the owner's side of the chatbot. Here is how it works, and what each part of the menu is for.
      </p>

      <ol className="steps" aria-label="How the bot works">
        {STEPS.map((s) => (
          <li key={s.title} className="steps__step">
            <strong>{s.title}</strong>
            <span>{s.text}</span>
          </li>
        ))}
      </ol>

      {GROUPS.map((g) => (
        <section key={g.title} aria-label={g.title} className="start-group">
          <h2 className="start-group__title">{g.title}</h2>
          <div className="start-cards">
            {g.sections.map((s) => (
              <article key={s.id} className="start-card">
                <h3 className="start-card__title">
                  <Link to={s.to}>{s.label} →</Link>
                </h3>
                <p>{s.what}</p>
                <p className="muted small">{s.todo}</p>
                {facts[s.id] && <p className="start-card__fact">{facts[s.id]}</p>}
              </article>
            ))}
          </div>
        </section>
      ))}
    </>
  );
}
