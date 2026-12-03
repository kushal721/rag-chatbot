/**
 * Trek pages, read from data/sample-docs/*-trek.md at build time: the same documents the
 * chatbot answers from, so the site and the bot can't disagree.
 *
 * Prices, fees and departure dates are never in these documents (they are live data, AGENTS.md
 * rule 3); the site sends those questions to the chat instead.
 */
import { parseMarkdown, type Block, type Section, sections } from "./markdown";

const files = import.meta.glob<string>("../../../data/sample-docs/*-trek.md", {
  query: "?raw",
  import: "default",
  eager: true,
});

export type Difficulty = "easy" | "moderate" | "challenging" | "strenuous";

export interface Trek {
  slug: string;
  title: string;
  name: string; // title without "Trek": "Annapurna Base Camp"
  summary: string; // first sentence of the overview
  overview: string[]; // overview paragraphs
  facts: [string, string][]; // the "Key facts" table
  days: string; // "10 days"
  maxAltitude: string; // "4,130 m"
  difficulty: string; // "Moderate"
  level: Difficulty;
  itinerary: { header: string[]; rows: string[][] } | null;
  sections: Section[]; // everything else, in document order
}

// Display order: most popular first (the rest follow alphabetically).
const ORDER = ["abc-trek", "ebc-trek", "poon-hill-trek", "langtang-trek", "manaslu-trek"];

function fact(facts: [string, string][], prefix: string, slug: string): string {
  const row = facts.find(([k]) => k.toLowerCase().startsWith(prefix));
  if (!row) throw new Error(`${slug}: key facts have no "${prefix}…" row`);
  return row[1];
}

function level(difficulty: string): Difficulty {
  const d = difficulty.toLowerCase();
  if (d.startsWith("easy")) return "easy";
  if (d.startsWith("strenuous")) return "strenuous";
  if (d.startsWith("challenging")) return "challenging";
  return "moderate";
}

export function parseTrek(source: string): Trek {
  const doc = parseMarkdown(source);
  const slug = doc.meta.slug;
  if (!slug) throw new Error(`${doc.title}: no slug in front matter`);
  const all = sections(doc.blocks);
  const take = (name: string): Section | undefined => all.find((s) => s.heading === name);

  const overview = take("Overview");
  const paragraphs = (overview?.blocks ?? []).flatMap((b) => (b.type === "paragraph" ? [b.text] : []));
  if (paragraphs.length === 0) throw new Error(`${slug}: no overview`);

  const factsTable = take("Key facts")?.blocks.find(
    (b): b is Extract<Block, { type: "table" }> => b.type === "table",
  );
  if (!factsTable) throw new Error(`${slug}: no key facts table`);
  const facts = factsTable.rows.map((r) => [r[0] ?? "", r[1] ?? ""] as [string, string]);

  const itineraryTable = take("Itinerary")?.blocks.find(
    (b): b is Extract<Block, { type: "table" }> => b.type === "table",
  );
  const itineraryNotes = (take("Itinerary")?.blocks ?? []).filter((b) => b.type !== "table");

  const difficulty = fact(facts, "difficulty", slug);
  const rest = all.filter((s) => !["Overview", "Key facts", "Itinerary"].includes(s.heading));
  const altitude = fact(facts, "maximum", slug);

  return {
    slug,
    title: doc.title,
    name: doc.title.replace(/\s+Trek$/, ""),
    summary: /^.*?[.!?](?=\s|$)/.exec(paragraphs[0]!)?.[0] ?? paragraphs[0]!,
    overview: paragraphs,
    facts,
    days: fact(facts, "duration", slug).split(",")[0]!.trim(),
    maxAltitude: /[\d,]+\s?m\b/.exec(altitude)?.[0] ?? altitude,
    difficulty: difficulty.split("(")[0]!.trim(),
    level: level(difficulty),
    itinerary: itineraryTable
      ? { header: itineraryTable.header, rows: itineraryTable.rows }
      : null,
    sections: itineraryNotes.length
      ? [{ heading: "Itinerary notes", blocks: itineraryNotes }, ...rest]
      : rest,
  };
}

function rank(slug: string): number {
  const i = ORDER.indexOf(slug);
  return i === -1 ? ORDER.length : i;
}

export const treks: Trek[] = Object.values(files)
  .map(parseTrek)
  .sort((a, b) => rank(a.slug) - rank(b.slug) || a.slug.localeCompare(b.slug));

export function findTrek(slug: string): Trek | undefined {
  return treks.find((t) => t.slug === slug);
}

/** The questions a trek page sends to the chat. */
export function trekQuestions(trek: Trek): { price: string; dates: string } {
  return {
    price: `How much does the ${trek.title} cost?`,
    dates: `What are the next departure dates for the ${trek.title}?`,
  };
}
