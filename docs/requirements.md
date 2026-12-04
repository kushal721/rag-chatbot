# Requirements — RAG Chatbot with Accuracy Report

Version 1.0 · Owner: Kushal Bhatta · Status: approved for build

## 1. Problem

Businesses get the same customer questions again and again. Generic chatbots answer confidently even when they are wrong, and owners never learn which questions go unanswered or what customers actually want.

## 2. Goal

A chatbot that answers customer questions from the business's documents and verified answers, **shows an answer only when it is fully confident and every safety check passes**, gives a helpful fallback otherwise, and quietly records every question so the owner can:

- fix the most-asked unanswered questions first,
- keep frequently changing details (prices, dates) correct from one admin table or a linked Google Sheet,
- see measured accuracy and what customers ask most.

Portfolio project: success = reliable live demo, clean professional code, honest measured accuracy.

## 3. Users

| User | Needs |
|---|---|
| **Visitor / customer** | Fast, correct answers with sources; a useful fallback when the bot can't answer |
| **Owner / admin** | Review queue sorted by demand; approve answers; manage documents and live data; accuracy and insight reports |
| **Developer** | Clear specs, tests, CI, easy to reuse for a new business |

## 4. Demo business

*Yeti Ridge Treks* — fictional Kathmandu trekking agency. Sample documents in `data/sample-docs/` (treks and itineraries, permits, packing list, altitude and safety, booking and refund policy, FAQs). Prices, departures, seats and offers live only in live data (`data/seed/`).

## 5. Functional requirements

Priority: **Must** = needed for v1 demo, **Should** = v1 if possible, **Could** = later.

### Answering
| ID | Requirement | Priority | Acceptance criteria |
|---|---|---|---|
| FR-1 | **Answer from knowledge** | Must | Answers use only retrieved document passages, verified answers and live-data tool results; shown with clickable sources (document, page, passage) |
| FR-2 | **LLM confidence** | Must | LLM returns JSON with `answer`, `confidence` (integer 0–100), `cited_sources`, `used_live_facts`, `needs_clarification`, `reason`, using the rubric in `docs/prompts/answer-prompt.md` |
| FR-3 | **Confidence gate + safety checks** | Must | Answer shown only if final confidence = 100 after SC-1..SC-4 (`docs/answer-pipeline.md`); checks can only lower confidence |
| FR-4 | **Fallback** | Must | Below 100 → friendly fallback with up to 3 related questions the bot *can* answer and the contact option; never shows the draft |
| FR-5 | **Clarification** | Should | Ambiguous question (e.g. "how much is the trek?") → one clarifying question instead of a fallback |
| FR-6 | **Verified answers checked with documents** | Must | Every question searches verified answers and documents; strong verified match (≥ `VERIFIED_DIRECT_THRESHOLD`) about the same trek/permit/offer (entity guard, `answer-pipeline.md` §9) returns the verified answer directly; a question about a different trek never gets another trek's verified answer; medium matches are given to the LLM as top-priority sources; verified answers win on conflict |
| FR-7 | **Live data** | Must | Prices/dates/seats/offers come from `live_facts` via LLM tools or `{field:key}` placeholders; answers using them show "as of <date>" |

### Logging and review (hidden from users)
| ID | Requirement | Priority | Acceptance criteria |
|---|---|---|---|
| FR-8 | **Question log** | Must | Every question stored with masked text, answer/draft, confidence (LLM + final), safety-check results, sources, outcome (`answered`/`fallback`/`clarified`/`verified`/`error`), latency, session, timestamp |
| FR-9 | **Question groups with ask count** | Must | Questions with similarity ≥ `GROUP_SIMILARITY_THRESHOLD` that name the same entities join one group: `ask_count` +1, `last_asked`, **latest answer, latest confidence, latest outcome** updated; otherwise a new group |
| FR-10 | **Review queue** | Must | Admin sees three lists: (a) groups with latest confidence < 100 and status `needs_review`, sorted by `ask_count` desc; (b) answers with 👎; (c) verified answers needing re-check |
| FR-11 | **Review actions** | Must | Approve draft · edit and approve · mark out of scope · mark "docs missing info" (with note); approval creates a verified answer (version 1) and an evaluation case |
| FR-12 | **User feedback** | Must | 👍/👎 on every shown answer; 👎 always puts it in the review queue |

### Knowledge management
| ID | Requirement | Priority | Acceptance criteria |
|---|---|---|---|
| FR-13 | **Documents** | Must | Upload PDF/MD/TXT; heading-aware chunking; hybrid index; each document has version, `effective_date`, optional `valid_until`; re-upload replaces old chunks; expired docs excluded; linked verified answers flagged for re-check on update |
| FR-14 | **Verified answers** | Must | Separate table, versioned (`active`/`superseded`/`retired`), placeholders allowed, `review_by` date, related documents; full history kept; templates can't contain literal prices, fees, dates, seat counts, discounts or current live values (rejected on save, placeholders suggested) |
| FR-15 | **Live data admin table** | Must | Data sets with typed columns; add/edit/delete rows; change history; "updated X days ago" with warning after `LIVE_DATA_STALE_DAYS`; CSV import/export |
| FR-16 | **Linked Google Sheet** | Should | Per data set: link a sheet, map columns; one-way sync sheet → DB every 15 min + "Sync now"; linked rows read-only in admin; row validation, bad rows skipped and reported, last good data kept; sync log; unlink keeps data |
| FR-17 | **Change propagation** | Must | When a live value changes, placeholders show it immediately and cached group answers that used it are marked stale |

### Reports and insights
| ID | Requirement | Priority | Acceptance criteria |
|---|---|---|---|
| FR-18 | **Accuracy evaluation** | Must | Runner over `eval_cases` scores each case **correct / safe fallback / wrong**; reports answer rate, wrong-answer rate, **calibration: % of confidence-100 answers that were correct**, per-category results; stored in `eval_runs`; markdown report |
| FR-19 | **Eval set grows** | Must | Every approved verified answer adds an eval case; live-data cases check against current live values |
| FR-20 | **Live reports** | Must | For a date range or the last N questions: total questions, answered / fallback / clarified / verified rates, 👎 rate, review decisions (approved as-is / edited / out of scope), top asked, top unanswered, latency |
| FR-21 | **Business insights** | Should | Top question groups and trend over time; unmet demand (out-of-scope groups by ask count); busiest hours |

### Web app
| ID | Requirement | Priority | Acceptance criteria |
|---|---|---|---|
| FR-22 | **Chat UI** | Must | The business's public website (home, a page per trek, about, contact) with a chat widget in the bottom-right corner of every page: sources panel, suggested starter questions, 👍/👎, privacy notice, mobile friendly (full screen on phones), keyboard accessible. Site content is read from the same documents the bot answers from; prices, fees and dates are never printed on the site, page buttons ask the chat instead |
| FR-23 | **Admin UI** | Must | Login; review queue; verified answers (with history); documents; live data (table + sheet link); reports; insights. All questions (every logged question with guest id, answer shown, draft and confidence). Signed out, `/admin` is read-only: the real data when `ADMIN_PUBLIC_READ` is on (ADR-0011), else fictional sample data (ADR-0010); editing needs sign-in |
| FR-24 | **Admin auth** | Must | Password login → signed expiring token; all `/admin/*` require it, except `GET` routes when `ADMIN_PUBLIC_READ` is on (ADR-0011) |
| FR-25 | **Abuse limits** | Must | Max `MAX_QUESTIONS_PER_SESSION_PER_DAY` per session and `MAX_QUESTIONS_PER_IP_PER_DAY` per client (hashed IP); max question length 500 chars; admin login throttled (`ADMIN_LOGIN_MAX_ATTEMPTS` per `ADMIN_LOGIN_WINDOW_MINUTES`) |
| FR-26 | **Website source** | Must | The owner sets the site address and paths the bot must not read; a crawl (on demand and nightly) stores every readable page as a versioned document (robots.txt, `noindex`, same site only); pages gone from the site stop being used. Text rendered only by JavaScript isn't read |

## 6. Non-functional requirements

| ID | Requirement |
|---|---|
| NFR-1 | **Cost $0** to build and demo (Groq/Gemini free tiers, Supabase free, Render free, Vercel, GitHub Actions) |
| NFR-2 | **Wrong-answer rate ≤ 2 %** on the evaluation set; target answer rate ≥ 80 % |
| NFR-3 | **Latency:** p95 ≤ 8 s warm for generated answers; ≤ 2 s for direct verified answers |
| NFR-4 | **Privacy:** emails/phones masked before storage; client IPs stored only as an HMAC hash; raw logs deleted after `LOG_RETENTION_DAYS` (90); privacy notice shown; fake demo data only |
| NFR-5 | **Security:** secrets in env vars only; admin and internal endpoints authenticated; parameterised SQL; uploaded files size/type-checked; document text treated as untrusted (never followed as instructions) |
| NFR-6 | **Hidden internals:** public API never returns confidence, drafts, logs or scores |
| NFR-7 | **Quality:** CI (lint, types, tests) on every PR; `main` protected; coverage ≥ 80 %, ≥ 90 % on safety/verified/chunking/sheet validation |
| NFR-8 | **Reliability:** any provider failure → fallback, logged; sheet sync failure keeps last good data |
| NFR-9 | **Portability:** a new business = new documents + live data sets + env vars, following `docs/setup.md` |
| NFR-10 | **Accessibility:** keyboard use, labels, contrast in chat and admin |

## 7. Out of scope (v1)

- Users uploading their own documents or API keys
- Multiple businesses in one deployment
- Bookings or payments
- WhatsApp/Messenger channels (the pipeline is channel-agnostic, so possible later)
- Two-way Google Sheet sync

## 8. Success criteria

- [ ] Live demo: a visitor gets sourced answers and a sensible fallback
- [ ] Evaluation: ≥ 60 cases, wrong-answer rate ≤ 2 %, calibration figure reported
- [ ] Admin demo: review queue → approve → same question now answered
- [ ] Changing a price in the admin table (or linked sheet) changes the bot's answer
- [ ] CI green; README, setup, runbook complete; demo video recorded

## 9. Release plan

| Milestone | Contents | Requirements |
|---|---|---|
| v0.1 Foundation | Skeleton, config, CI, DB with pgvector, migrations | NFR-5, NFR-7 |
| v0.2 Knowledge | Document ingest, chunking, embeddings, hybrid retrieval | FR-13 |
| v0.3 Answer engine | LLM JSON + confidence, safety checks, fallback, verified answers, live data tools, logging + groups, basic chat UI | FR-1–FR-9, FR-12, FR-14, FR-17, FR-22, FR-25 |
| v0.4 Admin | Auth, review queue + actions, verified answer management, documents, live data table, sheet link | FR-10, FR-11, FR-15, FR-16, FR-23, FR-24 |
| v0.5 Reports | Evaluation runner, live reports, insights | FR-18–FR-21 |
| v1.0 Portfolio | Sample docs final, ≥ 60 eval cases, polish, docs, video | all success criteria |
