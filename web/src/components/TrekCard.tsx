import { useChat } from "../chat/ChatProvider";
import { trekQuestions, type Trek } from "../content/treks";
import { Link } from "../router";
import { Mountains } from "./Mountains";

export function TrekCard({ trek, index }: { trek: Trek; index: number }) {
  const { ask } = useChat();
  return (
    <article className="trek-card">
      <div className="trek-card__art">
        <Mountains seed={index} />
        <span className={`level level--${trek.level}`}>{trek.difficulty}</span>
      </div>
      <div className="trek-card__body">
        <h3 className="trek-card__title">
          <Link to={`/treks/${trek.slug}`} className="trek-card__link">
            {trek.title}
          </Link>
        </h3>
        <p className="trek-card__summary">{trek.summary}</p>
        <dl className="trek-card__facts">
          <div>
            <dt>Duration</dt>
            <dd>{trek.days}</dd>
          </div>
          <div>
            <dt>Highest point</dt>
            <dd>{trek.maxAltitude}</dd>
          </div>
        </dl>
        <button type="button" className="button button--ghost trek-card__ask" onClick={() => ask(trekQuestions(trek).price)}>
          Ask the current price
        </button>
      </div>
    </article>
  );
}
