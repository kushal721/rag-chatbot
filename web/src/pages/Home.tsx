import { useChat } from "../chat/ChatProvider";
import { Mountains } from "../components/Mountains";
import { TrekCard } from "../components/TrekCard";
import { about } from "../content/about";
import { business, whatsappLink } from "../content/business";
import { inline } from "../content/markdown";
import { treks } from "../content/treks";
import { Link } from "../router";
import { titles } from "./titles";
import { usePageTitle } from "./usePageTitle";

// Topics people plan around; each opens the chat with a question the documents answer.
const TOPICS = [
  {
    title: "Permits",
    text: "Which permits your trek needs and how we arrange them for you.",
    question: "Which permits do I need for the Annapurna Base Camp trek?",
  },
  {
    title: "Altitude safety",
    text: "How we acclimatise, what our guides watch for, and when we turn back.",
    question: "How do your guides handle altitude sickness?",
  },
  {
    title: "Packing",
    text: "What to bring for each season, and what you can rent in Kathmandu.",
    question: "What should I pack for a trek in spring?",
  },
  {
    title: "Booking & cancellations",
    text: "How to book, change your dates, and our refund rules.",
    question: "What is your cancellation and refund policy?",
  },
];

function listItems(heading: string): string[] {
  const section = about.sections.find((s) => s.heading === heading);
  return (section?.blocks ?? []).flatMap((b) => (b.type === "list" ? b.items : []));
}

function plain(text: string): string {
  return inline(text)
    .map((p) => p.text)
    .join("");
}

export function Home() {
  usePageTitle(titles.home);
  const { ask, open } = useChat();
  const howWeWork = listItems("How we work");
  const guides = listItems("Our guides").slice(0, 2);
  const { contact } = business;

  return (
    <>
      <section className="hero" aria-labelledby="hero-title">
        <Mountains seed={7} detail="hero" className="hero__art" />
        <div className="container hero__content">
          <p className="eyebrow">Thamel, Kathmandu · since 2012</p>
          <h1 id="hero-title" className="hero__title">
            Trek the Himalaya with guides who call it home
          </h1>
          <p className="hero__lead">
            Small-group and private treks to Annapurna, Everest, Langtang and Manaslu, with
            licensed local guides, fair pay for every porter, and honest advice about what each
            trek is really like.
          </p>
          <div className="hero__actions">
            <Link to="/#treks" className="button button--primary">
              Explore our treks
            </Link>
            <button type="button" className="button button--light" onClick={open}>
              Ask us a question
            </button>
          </div>
        </div>
      </section>

      <section id="treks" className="section" aria-labelledby="treks-title">
        <div className="container">
          <div className="section__head">
            <h2 id="treks-title">Our treks</h2>
            <p className="section__lead">
              From a five-day family walk to a two-week circuit over a 5,000 m pass. Prices and
              departure dates change through the season, so our assistant checks the latest for
              you.
            </p>
          </div>
          <div className="trek-grid">
            {treks.map((trek, i) => (
              <TrekCard key={trek.slug} trek={trek} index={i} />
            ))}
          </div>
        </div>
      </section>

      <section className="section section--tinted" aria-labelledby="why-title">
        <div className="container why">
          <div>
            <h2 id="why-title">Why trek with us</h2>
            <ul className="why__guides">
              {guides.map((g) => (
                <li key={g}>{plain(g)}</li>
              ))}
            </ul>
            <Link to="/about" className="text-link">
              Read our story →
            </Link>
          </div>
          <ul className="why__grid">
            {howWeWork.map((item, i) => (
              <li key={item} className="why__item">
                <span className="why__number" aria-hidden="true">
                  {String(i + 1).padStart(2, "0")}
                </span>
                {plain(item)}
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section id="plan" className="section" aria-labelledby="plan-title">
        <div className="container">
          <div className="section__head">
            <h2 id="plan-title">Plan your trek</h2>
            <p className="section__lead">
              Our assistant answers from our own trek information. When it isn't sure, it says so
              and points you to our team.
            </p>
          </div>
          <ul className="topic-grid">
            {TOPICS.map((topic) => (
              <li key={topic.title} className="topic">
                <h3>{topic.title}</h3>
                <p>{topic.text}</p>
                <button type="button" className="topic__ask" onClick={() => ask(topic.question)}>
                  <span className="visually-hidden">Ask: </span>“{topic.question}”
                </button>
              </li>
            ))}
          </ul>
        </div>
      </section>

      <section id="contact" className="section section--dark" aria-labelledby="contact-title">
        <div className="container contact">
          <div>
            <h2 id="contact-title">Talk to our team</h2>
            <p>
              Drop in at our office in Thamel before your trek to meet your guide, check your
              gear and leave extra luggage.
            </p>
          </div>
          <ul className="contact__list">
            <li>
              <span className="contact__label">WhatsApp</span>
              <a href={whatsappLink(contact.whatsapp)}>{contact.whatsapp}</a>
            </li>
            <li>
              <span className="contact__label">Email</span>
              <a href={`mailto:${contact.email}`}>{contact.email}</a>
            </li>
            <li>
              <span className="contact__label">Office hours</span>
              {contact.office_hours} (Nepal time)
            </li>
          </ul>
        </div>
      </section>
    </>
  );
}
