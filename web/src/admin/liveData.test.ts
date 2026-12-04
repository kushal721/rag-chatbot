import { describe, expect, it } from "vitest";
import { demoDatasets, demoDocuments } from "./demo";
import {
  csvRecords,
  fillTemplate,
  formatValue,
  literalLiveValues,
  parseCsv,
  rowProblems,
} from "./liveData";

describe("CSV", () => {
  it("keeps quoted commas, quotes and newlines", () => {
    expect(parseCsv('a,b\n1,"x, ""y""\nz"\r\n\n2,\n')).toEqual([
      ["a", "b"],
      ["1", 'x, "y"\nz'],
      ["2", ""],
    ]);
  });

  it("reads records by header", () => {
    expect(csvRecords("key,price\nabc,950\n")).toEqual([{ key: "abc", price: "950" }]);
  });
});

describe("seed data", () => {
  const sets = demoDatasets();

  it("loads every data set with its typed fields and rows", () => {
    expect(sets.map((s) => s.name)).toEqual(["trek_prices", "departures", "offers", "permit_fees", "booking_terms"]);
    expect(sets.find((s) => s.name === "booking_terms")!.rows).toEqual([
      expect.objectContaining({ key: "standard", deposit_percent: "20" }),
    ]);
    const prices = sets.find((s) => s.name === "trek_prices")!;
    expect(prices.fields.find((f) => f.name === "price_usd")).toEqual({
      name: "price_usd",
      type: "money",
      required: true,
      unit: "USD",
    });
    expect(prices.description).toMatch(/^Price per person in USD/);
    expect(prices.rows.find((r) => r.key === "abc")?.includes).toContain("licensed guide");
  });

  it("lists the sample documents, not the README", () => {
    expect(demoDocuments.map((d) => d.slug)).toContain("booking-policy-2025-old");
    expect(demoDocuments.map((d) => d.slug)).not.toContain("");
    expect(demoDocuments.find((d) => d.slug === "booking-policy-2025-old")?.valid_until).toBe("2025-12-31");
  });

  it("fills placeholders like the API", () => {
    const filled = fillTemplate(
      "ABC {trek_prices.price_usd:abc|usd}, {offers.discount_percent:group4|percent} off until {offers.valid_until:group4|date}, ACAP {permit_fees.fee_npr:acap|npr}.",
      sets,
    );
    expect(filled).toEqual({
      text: "ABC USD 950, 10% off until 30 June 2027, ACAP NPR 3,000.",
      missing: [],
    });
  });

  it("leaves unknown placeholders and reports them", () => {
    const filled = fillTemplate("{departures.seats_left:nope} / {permit_fees.fee_usd:acap|usd}", sets);
    expect(filled.missing).toEqual(["{departures.seats_left:nope}", "{permit_fees.fee_usd:acap|usd}"]);
  });
});

it("formats values", () => {
  expect(formatValue("1450", "usd")).toBe("USD 1,450");
  expect(formatValue("12.5", "usd")).toBe("USD 12.50");
  expect(formatValue("2027-03-06", "date")).toBe("6 March 2027");
  expect(formatValue("x", "usd")).toBeNull();
  expect(formatValue("x", undefined)).toBe("x");
});

it("finds live values written as text", () => {
  expect(literalLiveValues("It costs USD 950 or $1,000, 10% off until 2027-06-30.")).toEqual([
    "USD 950",
    "$1,000",
    "10%",
    "2027-06-30",
  ]);
  expect(literalLiveValues("It costs {trek_prices.price_usd:abc|usd} for 14 days.")).toEqual([]);
});

it("validates rows by field type", () => {
  const prices = demoDatasets().find((s) => s.name === "trek_prices")!;
  expect(rowProblems(prices.fields, "key", { key: "abc", trek_name: "ABC", price_usd: "950", days: "10" })).toEqual({});
  expect(
    rowProblems(prices.fields, "key", { key: "Bad Key", trek_name: "", price_usd: "$950", days: "ten" }),
  ).toEqual({
    key: expect.any(String),
    trek_name: "Required.",
    price_usd: expect.any(String),
    days: "A whole number.",
  });
});
