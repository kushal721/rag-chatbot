# web — Yeti Ridge Treks site and chat widget

The public website of the (fictional) demo business, with the chatbot as a widget in the
bottom-right corner of every page. The admin side is at `/admin`: signed out it is a view-only demo with sample data; `/admin/login` signs in with `ADMIN_PASSWORD` and turns editing on (ADR-0010).

```bash
npm install
cp .env.example .env.local   # VITE_API_URL, default http://localhost:8000
npm run dev                  # http://localhost:5173
npm test                     # Vitest + Testing Library
npm run lint && npm run build
```

- **Content comes from the repo, not from this folder.** Trek pages are read from
  `data/sample-docs/*-trek.md`, the About page from `about-us.md`, and name, contact details,
  starter questions and the privacy notice from `app/business.json`. The site shows exactly what
  the bot knows. A document missing its overview or key facts fails the build.
- **No prices, fees or dates on the site** (AGENTS.md rule 3). They are live data; the trek pages
  ask the chat instead. `src/content/content.test.ts` fails if one appears.
- **No third-party requests:** inline SVG scenery, system fonts, no analytics.
- The chat talks only to the public endpoints (`/chat`, `/feedback`, `/suggestions`). The session id
  lives in `localStorage`, the conversation in `sessionStorage`.
