import { Mountains } from "../components/Mountains";
import { Prose } from "../components/Prose";
import { about } from "../content/about";
import { business } from "../content/business";
import { usePageTitle } from "./usePageTitle";

export function About() {
  usePageTitle(`About us — ${business.name}`);
  return (
    <article>
      <header className="trek-hero trek-hero--short">
        <Mountains seed={3} detail="hero" className="trek-hero__art" />
        <div className="container trek-hero__content">
          <h1 className="trek-hero__title">{about.title}</h1>
        </div>
      </header>
      <div className="container prose prose--narrow about">
        {about.sections.map((section) => (
          <section key={section.heading}>
            <h2>{section.heading}</h2>
            <Prose blocks={section.blocks} />
          </section>
        ))}
      </div>
    </article>
  );
}
