import { describe, expect, it } from "vitest";
import { about } from "./about";
import { business } from "./business";
import { inline, parseMarkdown, plainText, sections } from "./markdown";
import { findTrek, parseTrek, treks, trekQuestions } from "./treks";

describe("markdown", () => {
  const doc = parseMarkdown(`---
slug: x
title: The Title
---
# The Title

## First
Line one
continues here.

- **Bold** item
- second

| A | B |
|---|---|
| 1 | 2 |

## Second
1. one
2. two
`);

  it("reads front matter, sections, paragraphs, lists and tables", () => {
    expect(doc.meta.slug).toBe("x");
    expect(doc.title).toBe("The Title");
    const [first, second] = sections(doc.blocks);
    expect(first?.heading).toBe("First");
    expect(first?.blocks).toEqual([
      { type: "paragraph", text: "Line one continues here." },
      { type: "list", ordered: false, items: ["**Bold** item", "second"] },
      { type: "table", header: ["A", "B"], rows: [["1", "2"]] },
    ]);
    expect(second?.blocks).toEqual([{ type: "list", ordered: true, items: ["one", "two"] }]);
  });

  it("splits bold inline text", () => {
    expect(inline("a **b** c")).toEqual([
      { text: "a ", bold: false },
      { text: "b", bold: true },
      { text: " c", bold: false },
    ]);
  });

  it("rejects a malformed table", () => {
    expect(() => parseMarkdown("# T\n\n| a |\n| b |\n")).toThrow(/malformed table/);
  });
});

describe("treks from data/sample-docs", () => {
  it("has the five treks, most popular first", () => {
    expect(treks.map((t) => t.slug)).toEqual([
      "abc-trek",
      "ebc-trek",
      "poon-hill-trek",
      "langtang-trek",
      "manaslu-trek",
    ]);
  });

  it("reads key facts as the documents state them", () => {
    const abc = findTrek("abc-trek")!;
    expect(abc.title).toBe("Annapurna Base Camp Trek");
    expect(abc.name).toBe("Annapurna Base Camp");
    expect(abc.days).toBe("10 days");
    expect(abc.maxAltitude).toBe("4,130 m");
    expect(abc.difficulty).toBe("Moderate");
    expect(abc.itinerary?.rows).toHaveLength(10);
    expect(abc.summary).toMatch(/^The Annapurna Base Camp \(ABC\) trek .*\.$/);
    expect(findTrek("ebc-trek")!.maxAltitude).toBe("5,644 m");
    expect(findTrek("ebc-trek")!.difficulty).toBe("Challenging");
    expect(findTrek("langtang-trek")!.maxAltitude).toBe("3,870 m"); // "Maximum sleeping altitude"
    expect(findTrek("manaslu-trek")!.level).toBe("strenuous");
    expect(findTrek("nope")).toBeUndefined();
  });

  it("fails loudly when a document lacks its key facts", () => {
    expect(() => parseTrek("---\nslug: t\ntitle: T Trek\n---\n## Overview\nText.\n")).toThrow(
      /key facts/,
    );
  });

  // AGENTS.md rule 3: prices, fees, dates and seats come only from live data.
  it("never shows a price, fee, discount or date on the site", () => {
    const texts = [
      ...treks.flatMap((t) => [
        t.summary,
        ...t.overview,
        ...t.facts.flat(),
        ...(t.itinerary?.rows.flat() ?? []),
        ...t.sections.map((s) => plainText(s.blocks)),
      ]),
      ...about.sections.map((s) => plainText(s.blocks)),
    ].join("\n");
    expect(texts).not.toMatch(/(?:\$|USD|NPR|NRs|Rs\.?|€|£)\s?\d/);
    expect(texts).not.toMatch(/\d\s?(?:USD|NPR|dollars|rupees)\b/i);
    expect(texts).not.toMatch(/\d+\s?%/);
    expect(texts).not.toMatch(/\b20\d\d-\d\d-\d\d\b/);
  });

  it("asks the chat questions that name the trek", () => {
    const q = trekQuestions(findTrek("abc-trek")!);
    expect(q.price).toBe("How much does the Annapurna Base Camp Trek cost?");
    expect(q.dates).toContain("Annapurna Base Camp Trek");
  });
});

describe("about and business", () => {
  it("leaves contact details to business.json", () => {
    expect(about.sections.map((s) => s.heading)).not.toContain("Contact us");
    expect(about.sections.map((s) => s.heading)).toContain("Our guides");
    expect(business.contact.email).toMatch(/@.*\.example$/);
    expect(business.privacy_notice.length).toBeGreaterThan(20);
  });
});
