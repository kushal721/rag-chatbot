import { useChat } from "../chat/ChatProvider";
import { Mountains } from "../components/Mountains";
import { Prose } from "../components/Prose";
import { business, whatsappLink } from "../content/business";
import { treks, trekQuestions, type Trek } from "../content/treks";
import { Link } from "../router";
import { titles } from "./titles";
import { usePageTitle } from "./usePageTitle";

export function TrekPage({ trek }: { trek: Trek }) {
  usePageTitle(titles.trek(trek));
  const { ask } = useChat();
  const questions = trekQuestions(trek);
  const index = treks.indexOf(trek);
  const others = treks.filter((t) => t.slug !== trek.slug);

  return (
    <article className="trek">
      <header className="trek-hero">
        <Mountains seed={index} detail="hero" className="trek-hero__art" />
        <div className="container trek-hero__content">
          <nav aria-label="Breadcrumb" className="breadcrumb">
            <Link to="/#treks">Treks</Link> <span aria-hidden="true">/</span>{" "}
            <span aria-current="page">{trek.name}</span>
          </nav>
          <h1 className="trek-hero__title">{trek.title}</h1>
          <ul className="trek-hero__chips" aria-label="At a glance">
            <li>{trek.days}</li>
            <li>Up to {trek.maxAltitude}</li>
            <li className={`level level--${trek.level}`}>{trek.difficulty}</li>
          </ul>
        </div>
      </header>

      <div className="container trek__layout">
        <div className="trek__main prose">
          <section aria-labelledby="overview">
            <h2 id="overview">Overview</h2>
            {trek.overview.map((p, i) => (
              <p key={i} className={i === 0 ? "lead" : undefined}>
                {p}
              </p>
            ))}
          </section>

          {trek.itinerary && (
            <section aria-labelledby="itinerary">
              <h2 id="itinerary">Day by day</h2>
              <div className="table-wrap">
                <table className="itinerary">
                  <thead>
                    <tr>
                      {trek.itinerary.header.map((h) => (
                        <th key={h} scope="col">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {trek.itinerary.rows.map((row, i) => (
                      <tr key={i}>
                        {row.map((cell, j) =>
                          j === 0 ? (
                            <th key={j} scope="row">
                              {cell}
                            </th>
                          ) : (
                            <td key={j}>{cell}</td>
                          ),
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {trek.sections.map((section) => (
            <section key={section.heading}>
              <h2>{section.heading}</h2>
              <Prose blocks={section.blocks} onAskPrice={() => ask(questions.price)} />
            </section>
          ))}
        </div>

        <aside className="trek__aside" aria-label="Prices, dates and key facts">
          <div className="card card--accent">
            <h2 className="card__title">Prices &amp; departures</h2>
            <p>
              Prices, departure dates and open seats change through the season, so we don't
              print them here. Our assistant checks the latest figures for you.
            </p>
            <div className="stack">
              <button type="button" className="button button--primary" onClick={() => ask(questions.price)}>
                Ask the current price
              </button>
              <button type="button" className="button button--ghost" onClick={() => ask(questions.dates)}>
                Ask next departure dates
              </button>
            </div>
          </div>

          <div className="card">
            <h2 className="card__title">Key facts</h2>
            <dl className="facts">
              {trek.facts.map(([key, value]) => (
                <div key={key}>
                  <dt>{key}</dt>
                  <dd>{value}</dd>
                </div>
              ))}
            </dl>
          </div>

          <div className="card">
            <h2 className="card__title">Prefer to talk?</h2>
            <p className="muted">Our team in Thamel is happy to help.</p>
            <ul className="plain-list">
              <li>
                <a href={whatsappLink(business.contact.whatsapp)}>WhatsApp {business.contact.whatsapp}</a>
              </li>
              <li>
                <a href={`mailto:${business.contact.email}`}>{business.contact.email}</a>
              </li>
            </ul>
          </div>
        </aside>
      </div>

      <section className="section section--tinted" aria-labelledby="more-treks">
        <div className="container">
          <h2 id="more-treks">More treks</h2>
          <ul className="more-treks">
            {others.map((t) => (
              <li key={t.slug}>
                <Link to={`/treks/${t.slug}`}>
                  <span className="more-treks__name">{t.title}</span>
                  <span className="muted">
                    {t.days} · up to {t.maxAltitude} · {t.difficulty}
                  </span>
                </Link>
              </li>
            ))}
          </ul>
        </div>
      </section>
    </article>
  );
}
