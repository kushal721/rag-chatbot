/**
 * Live data helpers for the admin demo: the seed CSVs and data set definitions read at build
 * time (the same files scripts/seed_live_data.py loads), placeholder filling like
 * app/pipeline/verified.py, and a check for literal live values in answer templates.
 */
import definitions from "../../../data/seed/live_datasets.yaml?raw";
import type { FieldType, LiveDataset, LiveField, LiveRow } from "./types";

/** RFC 4180-style: quoted fields may hold commas, quotes ("") and newlines. */
export function parseCsv(text: string): string[][] {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  for (let i = 0; i < text.length; i++) {
    const c = text[i]!;
    if (quoted) {
      if (c === '"' && text[i + 1] === '"') {
        field += '"';
        i++;
      } else if (c === '"') quoted = false;
      else field += c;
    } else if (c === '"') quoted = true;
    else if (c === ",") {
      row.push(field);
      field = "";
    } else if (c === "\n" || c === "\r") {
      if (c === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      if (row.some((f) => f !== "")) rows.push(row);
      row = [];
      field = "";
    } else field += c;
  }
  row.push(field);
  if (row.some((f) => f !== "")) rows.push(row);
  return rows;
}

export function csvRecords(text: string): LiveRow[] {
  const [header, ...rows] = parseCsv(text);
  if (!header) return [];
  return rows.map((cells) => Object.fromEntries(header.map((h, i) => [h, cells[i] ?? ""])));
}

export interface DatasetDef {
  name: string;
  title: string;
  description: string;
  key_field: string;
  fields: LiveField[];
}

const FIELD = /\{name:\s*([a-z0-9_]+),\s*type:\s*([a-z]+)(.*)\}/;

/** Reads data/seed/live_datasets.yaml. Only the shapes that file uses; not a YAML parser. */
export function parseDatasetDefs(yaml: string): DatasetDef[] {
  const defs: DatasetDef[] = [];
  let current: DatasetDef | null = null;
  let inDescription = false;
  for (const raw of yaml.split("\n")) {
    const line = raw.replace(/\s+$/, "");
    if (line.trimStart().startsWith("#") || !line.trim()) continue;
    const name = /^- name:\s*(\S+)/.exec(line);
    if (name) {
      current = { name: name[1]!, title: name[1]!, description: "", key_field: "key", fields: [] };
      defs.push(current);
      inDescription = false;
      continue;
    }
    if (!current) continue;
    const prop = /^ {2}([a-z_]+):\s*(.*)$/.exec(line);
    if (prop) {
      const [, key, value] = prop;
      inDescription = key === "description" && value!.startsWith(">");
      if (key === "title") current.title = value!;
      if (key === "key_field") current.key_field = value!;
      if (key === "description" && !inDescription) current.description = value!;
      continue;
    }
    const field = FIELD.exec(line);
    if (field) {
      const unit = /unit:\s*"?([^",}]+)"?/.exec(field[3]!);
      current.fields.push({
        name: field[1]!,
        type: field[2] as FieldType,
        required: /required:\s*true/.test(field[3]!),
        ...(unit ? { unit: unit[1]!.trim() } : {}),
      });
      continue;
    }
    if (inDescription) current.description = `${current.description} ${line.trim()}`.trim();
  }
  return defs;
}

const csvFiles = import.meta.glob<string>("../../../data/seed/*.csv", {
  query: "?raw",
  import: "default",
  eager: true,
});

/** The demo data sets: definitions + seed rows, all "updated" at `updatedAt`. */
export function seedDatasets(updatedAt: string): LiveDataset[] {
  return parseDatasetDefs(definitions).map((def) => {
    const file = Object.entries(csvFiles).find(([path]) => path.endsWith(`/${def.name}.csv`));
    return {
      ...def,
      source: "manual",
      updated_at: updatedAt,
      rows: file ? csvRecords(file[1]) : [],
      history: [],
    };
  });
}

// --- Placeholders --------------------------------------------------------------------------

export const PLACEHOLDER =
  /\{([a-z][a-z0-9_]*)\.([a-z][a-z0-9_]*):([a-z0-9][a-z0-9_-]*)(?:\|([a-z_]+))?\}/g;

const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];

export function longDate(iso: string): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!m) return null;
  return `${Number(m[3])} ${MONTHS[Number(m[2]) - 1]} ${m[1]}`;
}

/** Like format_value in app/pipeline/verified.py; null when the format doesn't fit. */
export function formatValue(value: string, fmt: string | undefined): string | null {
  const n = value.trim() === "" ? NaN : Number(value);
  const group = (x: number) =>
    Number.isInteger(x)
      ? x.toLocaleString("en-US")
      : x.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  if (!fmt) return value;
  if ((fmt === "usd" || fmt === "npr") && !Number.isNaN(n)) return `${fmt.toUpperCase()} ${group(n)}`;
  if (fmt === "percent" && !Number.isNaN(n)) return `${n}%`;
  if (fmt === "number" && !Number.isNaN(n)) return n.toLocaleString("en-US");
  if (fmt === "date") return longDate(value);
  return null;
}

export interface Filled {
  text: string;
  missing: string[]; // placeholders that didn't resolve (→ needs re-check)
}

/** The template with live values filled in; unresolved placeholders left as they are. */
export function fillTemplate(template: string, datasets: LiveDataset[]): Filled {
  const missing: string[] = [];
  const text = template.replace(PLACEHOLDER, (whole, ds: string, field: string, key: string, fmt?: string) => {
    const set = datasets.find((d) => d.name === ds);
    const row = set?.rows.find((r) => r[set.key_field] === key);
    const value = row?.[field];
    const formatted = value === undefined || value === "" ? null : formatValue(value, fmt);
    if (formatted === null) {
      missing.push(whole);
      return whole;
    }
    return formatted;
  });
  return { text, missing };
}

/**
 * Prices, fees, discounts and dates written as text instead of placeholders (rule 3). A
 * simplified version of validate_template: the API is the real gate.
 */
const LITERAL =
  /(?:\b(?:USD|NPR|Rs\.?)\s?\d{1,3}(?:,\d{3})*(?:\.\d+)?|\$\s?\d{1,3}(?:,\d{3})*(?:\.\d+)?|\b\d+(?:\.\d+)?\s?%|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2} (?:January|February|March|April|May|June|July|August|September|October|November|December) \d{4}\b)/g;

export function literalLiveValues(template: string): string[] {
  const withoutPlaceholders = template.replace(PLACEHOLDER, (m) => " ".repeat(m.length));
  return [...withoutPlaceholders.matchAll(LITERAL)].map((m) => m[0]);
}

// --- Row validation (like the single parser in app/livedata/service.py, simplified) --------

const NUMBER = /^-?\d+(?:\.\d+)?$/;

/** Problems with a row, by field name; empty when the row is valid. */
export function rowProblems(fields: LiveField[], keyField: string, row: LiveRow): Record<string, string> {
  const problems: Record<string, string> = {};
  if (!/^[a-z0-9][a-z0-9_-]*$/.test(row[keyField] ?? "")) {
    problems[keyField] = "Lowercase letters, digits, - and _ only.";
  }
  for (const field of fields) {
    const value = (row[field.name] ?? "").trim();
    if (!value) {
      if (field.required) problems[field.name] = "Required.";
      continue;
    }
    if (field.type === "int" && !/^\d+$/.test(value)) problems[field.name] = "A whole number.";
    if ((field.type === "number" || field.type === "money") && !NUMBER.test(value)) {
      problems[field.name] = "A number, without currency or commas.";
    }
    if (field.type === "date" && longDate(value) === null) problems[field.name] = "A date as YYYY-MM-DD.";
  }
  return problems;
}

export const STALE_DAYS = 14; // LIVE_DATA_STALE_DAYS default

export function isStale(dataset: LiveDataset, now: string): boolean {
  return Date.parse(now) - Date.parse(dataset.updated_at) > STALE_DAYS * 86_400_000;
}
