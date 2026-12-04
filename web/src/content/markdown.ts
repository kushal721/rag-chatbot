/**
 * A small Markdown reader for the sample documents: front matter, headings, paragraphs,
 * lists and tables, with **bold** inline. Enough for data/sample-docs, nothing more; an
 * unexpected shape throws, so a malformed document fails the build instead of rendering
 * half a page.
 */

export type Block =
  | { type: "heading"; level: number; text: string }
  | { type: "paragraph"; text: string }
  | { type: "list"; ordered: boolean; items: string[] }
  | { type: "table"; header: string[]; rows: string[][] };

export interface MarkdownDoc {
  meta: Record<string, string>;
  title: string;
  blocks: Block[];
}

export interface Section {
  heading: string;
  blocks: Block[];
}

const LIST_ITEM = /^\s*(?:([-*])|(\d+)\.)\s+(.*)$/;

export function parseFrontMatter(source: string): { meta: Record<string, string>; body: string } {
  const match = /^---\n([\s\S]*?)\n---\n?/.exec(source);
  if (!match) return { meta: {}, body: source };
  const meta: Record<string, string> = {};
  for (const line of match[1]!.split("\n")) {
    const colon = line.indexOf(":");
    if (colon > 0) meta[line.slice(0, colon).trim()] = line.slice(colon + 1).trim();
  }
  return { meta, body: source.slice(match[0].length) };
}

function cells(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((c) => c.trim());
}

export function parseBlocks(body: string): Block[] {
  const lines = body.split("\n");
  const blocks: Block[] = [];
  let i = 0;
  while (i < lines.length) {
    const line = lines[i]!;
    if (!line.trim()) {
      i += 1;
      continue;
    }
    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      blocks.push({ type: "heading", level: heading[1]!.length, text: heading[2]!.trim() });
      i += 1;
      continue;
    }
    if (line.trim().startsWith("|")) {
      const rows: string[][] = [];
      while (i < lines.length && lines[i]!.trim().startsWith("|")) {
        rows.push(cells(lines[i]!));
        i += 1;
      }
      const [header, separator, ...rest] = rows;
      if (!header || !separator || !separator.every((c) => /^:?-+:?$/.test(c))) {
        throw new Error(`malformed table near: ${line}`);
      }
      blocks.push({ type: "table", header, rows: rest });
      continue;
    }
    const item = LIST_ITEM.exec(line);
    if (item) {
      const ordered = item[2] !== undefined;
      const items: string[] = [];
      while (i < lines.length) {
        const next = LIST_ITEM.exec(lines[i]!);
        if (!next) break;
        items.push(next[3]!.trim());
        i += 1;
      }
      blocks.push({ type: "list", ordered, items });
      continue;
    }
    const paragraph: string[] = [];
    while (
      i < lines.length &&
      lines[i]!.trim() &&
      !/^#{1,6}\s/.test(lines[i]!) &&
      !lines[i]!.trim().startsWith("|") &&
      !LIST_ITEM.test(lines[i]!)
    ) {
      paragraph.push(lines[i]!.trim());
      i += 1;
    }
    blocks.push({ type: "paragraph", text: paragraph.join(" ") });
  }
  return blocks;
}

export function parseMarkdown(source: string): MarkdownDoc {
  const { meta, body } = parseFrontMatter(source);
  const blocks = parseBlocks(body);
  const h1 = blocks.find((b) => b.type === "heading" && b.level === 1);
  const title = meta.title ?? (h1 && h1.type === "heading" ? h1.text : "");
  if (!title) throw new Error("document has no title");
  return { meta, title, blocks: blocks.filter((b) => b !== h1) };
}

/** Split blocks at level-2 headings. Blocks before the first one are dropped. */
export function sections(blocks: Block[]): Section[] {
  const result: Section[] = [];
  for (const block of blocks) {
    if (block.type === "heading" && block.level === 2) {
      result.push({ heading: block.text, blocks: [] });
    } else if (result.length > 0) {
      result[result.length - 1]!.blocks.push(block);
    }
  }
  return result;
}

/** Inline text as segments: plain text and **bold**. */
export type InlinePart = { text: string; bold: boolean };

export function inline(text: string): InlinePart[] {
  const parts: InlinePart[] = [];
  const pattern = /\*\*(.+?)\*\*/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    if (match.index > last) parts.push({ text: text.slice(last, match.index), bold: false });
    parts.push({ text: match[1]!, bold: true });
    last = match.index + match[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last), bold: false });
  return parts;
}

/** All visible text of some blocks (for content checks in tests). */
export function plainText(blocks: Block[]): string {
  return blocks
    .map((b) => {
      switch (b.type) {
        case "heading":
        case "paragraph":
          return b.text;
        case "list":
          return b.items.join("\n");
        case "table":
          return [b.header, ...b.rows].map((r) => r.join(" ")).join("\n");
      }
    })
    .join("\n");
}
