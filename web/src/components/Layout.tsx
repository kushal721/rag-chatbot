import type { ReactNode } from "react";
import { business, whatsappLink } from "../content/business";
import { Link, useRouter } from "../router";
import { LogoMark, PrayerFlags } from "./Mountains";

const NAV = [
  { to: "/#treks", label: "Treks" },
  { to: "/#plan", label: "Plan your trek" },
  { to: "/about", label: "About us" },
  { to: "/#contact", label: "Contact" },
];

export function Header() {
  const { path } = useRouter();
  return (
    <header className="site-header">
      <div className="container site-header__inner">
        <Link to="/" className="brand" aria-label={`${business.name}, home`}>
          <LogoMark />
          <span className="brand__name">{business.name}</span>
        </Link>
        <nav aria-label="Main">
          <ul className="nav">
            {NAV.map((item) => (
              <li key={item.to}>
                <Link
                  to={item.to}
                  className="nav__link"
                  aria-current={item.to === path ? "page" : undefined}
                >
                  {item.label}
                </Link>
              </li>
            ))}
          </ul>
        </nav>
      </div>
      <PrayerFlags />
    </header>
  );
}

export function Footer() {
  const { contact } = business;
  return (
    <footer className="site-footer">
      <div className="container site-footer__grid">
        <div>
          <p className="brand brand--footer">
            <LogoMark size={26} />
            <span className="brand__name">{business.name}</span>
          </p>
          <p className="muted">Small-group and private treks from Thamel, Kathmandu.</p>
        </div>
        <div>
          <h2 className="site-footer__heading">Contact</h2>
          <ul className="plain-list">
            <li>
              WhatsApp: <a href={whatsappLink(contact.whatsapp)}>{contact.whatsapp}</a>
            </li>
            <li>
              Email: <a href={`mailto:${contact.email}`}>{contact.email}</a>
            </li>
            <li>{contact.office_hours}</li>
          </ul>
        </div>
        <div>
          <h2 className="site-footer__heading">Explore</h2>
          <ul className="plain-list">
            {NAV.map((item) => (
              <li key={item.to}>
                <Link to={item.to}>{item.label}</Link>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <div className="container site-footer__legal">
        <p>
          {business.name} is a fictional company. This site demonstrates a document Q&amp;A
          chatbot; nothing here is travel advice.{" "}
          <Link to="/admin">See the owner's side (view-only demo)</Link>.
        </p>
      </div>
    </footer>
  );
}

export function Layout({ children }: { children: ReactNode }) {
  return (
    <>
      <a className="skip-link" href="#main">
        Skip to content
      </a>
      <Header />
      <main id="main" tabIndex={-1}>
        {children}
      </main>
      <Footer />
    </>
  );
}
