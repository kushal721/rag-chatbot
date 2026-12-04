/**
 * What each admin tab is for, written once (#82): the menu shows `label` and `hint`, the Start
 * here page shows `what` and `todo` on a card, and each page opens with the same two lines.
 * The UI says "To review" and "Approved answers"; the API and docs call them the review queue
 * and verified answers.
 */
export type SectionId =
  | "questions"
  | "review"
  | "approved"
  | "live"
  | "documents"
  | "website"
  | "reports"
  | "insights"
  | "settings";

export interface Section {
  id: SectionId;
  to: string;
  label: string;
  hint: string;
  what: string;
  todo: string;
  match: RegExp;
}

export interface SectionGroup {
  title: string;
  sections: Section[];
}

export const GROUPS: SectionGroup[] = [
  {
    title: "Questions",
    sections: [
      {
        id: "questions",
        to: "/admin/questions",
        label: "All questions",
        hint: "Everything visitors asked",
        what: "Every question asked in the chat, newest first, with what the visitor saw and the bot's confidence.",
        todo: "Read what people ask. Click a guest to see one visitor's conversation, or open a question to review it.",
        match: /^\/admin\/questions/,
      },
      {
        id: "review",
        to: "/admin/review",
        label: "To review",
        hint: "Questions the bot couldn't answer",
        what: "Questions the bot held back (confidence under 100), grouped by meaning, most asked first. Also answers rated 👎 and approved answers to re-check.",
        todo: "Open a question, check or edit the bot's draft and approve it. From then on the bot gives that answer.",
        match: /^\/admin\/(review|groups)/,
      },
    ],
  },
  {
    title: "What the bot knows",
    sections: [
      {
        id: "approved",
        to: "/admin/verified",
        label: "Approved answers",
        hint: "Answers you wrote or approved",
        what: "Answers you approved. The bot gives them word for word when the same question comes again, in any wording.",
        todo: "Edit an answer (a new version is kept, nothing is lost) or retire one that no longer applies.",
        match: /^\/admin\/verified/,
      },
      {
        id: "live",
        to: "/admin/live",
        label: "Live data",
        hint: "Prices, dates, offers",
        what: "Facts that change often: prices, departure dates, seats, offers, fees, deposit. The bot reads them only from here.",
        todo: "Change a value once and every answer uses it straight away. A table can also follow a Google Sheet.",
        match: /^\/admin\/live/,
      },
      {
        id: "website",
        to: "/admin/website",
        label: "Website",
        hint: "Pages the bot reads",
        what: "Your website as a source: the bot reads its pages and answers from them, except the paths you exclude.",
        todo: "Enter the site address and any paths to skip (e.g. /finance), then Crawl now. It re-reads the site every night.",
        match: /^\/admin\/website/,
      },
      {
        id: "documents",
        to: "/admin/documents",
        label: "Documents",
        hint: "Files the bot reads",
        what: "Files the bot answers from: trek guides, policies, packing lists.",
        todo: "Upload a PDF, Markdown or text file, or a new version of one. Retire a document the bot should stop using.",
        match: /^\/admin\/documents/,
      },
    ],
  },
  {
    title: "Results",
    sections: [
      {
        id: "reports",
        to: "/admin/reports",
        label: "Reports",
        hint: "How well the bot did",
        what: "For a period: how many questions were answered, held back or rated 👎, plus the accuracy test runs.",
        todo: "Pick a period and read the numbers, or export them as Markdown or CSV.",
        match: /^\/admin\/reports/,
      },
      {
        id: "insights",
        to: "/admin/insights",
        label: "Insights",
        hint: "What people ask most",
        what: "The most-asked questions and topics, what's rising, what visitors want that you don't offer, and the busiest hours.",
        todo: "Spot trends and gaps, then add answers or documents for them.",
        match: /^\/admin\/insights/,
      },
    ],
  },
  {
    title: "Setup",
    sections: [
      {
        id: "settings",
        to: "/admin/settings",
        label: "Settings",
        hint: "Turn the bot on or off",
        what: "The chat switch and the settings this server runs with.",
        todo: "Turn the chat off for visitors (they see the contact details instead), or check which model and limits are in use.",
        match: /^\/admin\/settings/,
      },
    ],
  },
];

export const SECTIONS: Section[] = GROUPS.flatMap((g) => g.sections);

export function section(id: SectionId): Section {
  return SECTIONS.find((s) => s.id === id)!;
}
