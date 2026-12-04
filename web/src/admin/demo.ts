/**
 * Sample data for the public, view-only admin demo (ADR-0010). Everything here is fictional:
 * no visitor question is ever shown to the public. Live data and documents come from the same
 * seed files the API loads, so the demo matches what the bot knows.
 */
import { parseFrontMatter } from "../content/markdown";
import { seedDatasets } from "./liveData";
import type { DocumentInfo, LiveDataset, QuestionGroup, VerifiedAnswer } from "./types";

/** "Today" in the demo, so dates like "review by" read the same for every visitor. */
export const DEMO_NOW = "2026-12-03T06:15:00Z";

const PASS = (name: string) => ({ name, passed: true, cap: null, detail: null });

export const demoGroups: QuestionGroup[] = [
  {
    id: "g-drone",
    canonical_question: "Can I fly a drone on the Everest Base Camp trek?",
    topic: "gear",
    ask_count: 14,
    first_asked: "2026-10-02T03:10:00Z",
    last_asked: "2026-12-02T11:42:00Z",
    review_status: "needs_review",
    flags: [],
    admin_note: null,
    latest_outcome: "fallback",
    latest_confidence: null,
    latest_answer: null,
    reason: null,
    fallback_reason: "no_relevant_context",
    checks: [],
    sources: [],
    recent_questions: [
      { asked_at: "2026-12-02T11:42:00Z", question: "can i bring my drone to EBC", outcome: "fallback", confidence: null },
      { asked_at: "2026-11-28T08:05:00Z", question: "Drone permit Everest region?", outcome: "fallback", confidence: null },
      { asked_at: "2026-11-20T15:31:00Z", question: "Is flying a drone allowed near base camp?", outcome: "fallback", confidence: null },
    ],
    verified_answer_id: null,
  },
  {
    id: "g-abc-price",
    canonical_question: "How much does the Annapurna Base Camp trek cost?",
    topic: "prices",
    ask_count: 11,
    first_asked: "2026-10-11T05:00:00Z",
    last_asked: "2026-12-01T09:20:00Z",
    review_status: "needs_review",
    flags: [],
    admin_note: null,
    latest_outcome: "fallback",
    latest_confidence: 40,
    latest_answer: "The Annapurna Base Camp trek costs USD 900 per person, including permits and a licensed guide [D1].",
    reason: "The price is stated in the booking policy.",
    fallback_reason: "low_confidence",
    checks: [
      PASS("SC-1 citations"),
      PASS("SC-2 grounding"),
      {
        name: "SC-3 live data",
        passed: false,
        cap: 40,
        detail: "USD 900 is not in live data (trek_prices abc price_usd is 950): prices come from live data only.",
      },
    ],
    sources: [
      {
        kind: "document",
        label: "Booking and Cancellation Policy (2025)",
        page: 1,
        snippet: "Annapurna Base Camp, 10 days: USD 900 per person.",
      },
    ],
    recent_questions: [
      { asked_at: "2026-12-01T09:20:00Z", question: "ABC trek price?", outcome: "fallback", confidence: 40 },
      { asked_at: "2026-11-26T04:47:00Z", question: "How much is Annapurna base camp for 2 people", outcome: "fallback", confidence: 40 },
    ],
    verified_answer_id: null,
  },
  {
    id: "g-wifi",
    canonical_question: "Is there wifi and phone charging in the teahouses on the ABC route?",
    topic: "accommodation",
    ask_count: 9,
    first_asked: "2026-10-20T07:12:00Z",
    last_asked: "2026-11-30T13:03:00Z",
    review_status: "needs_review",
    flags: [],
    admin_note: null,
    latest_outcome: "fallback",
    latest_confidence: 80,
    latest_answer:
      "Most teahouses on the Annapurna Base Camp route let you charge phones for a small fee [D1]. Wifi is available in the lower villages but is slow or missing above Chhomrong [D1].",
    reason: "Charging is covered; wifi above Chhomrong is only implied.",
    fallback_reason: "low_confidence",
    checks: [PASS("SC-1 citations"), PASS("SC-2 grounding"), PASS("SC-3 live data")],
    sources: [
      {
        kind: "document",
        label: "Annapurna Base Camp Trek",
        page: 2,
        snippet: "Teahouses charge a small fee for charging phones and cameras.",
      },
    ],
    recent_questions: [
      { asked_at: "2026-11-30T13:03:00Z", question: "wifi on abc trek?", outcome: "fallback", confidence: 80 },
      { asked_at: "2026-11-22T02:40:00Z", question: "Can I charge my phone at the teahouses (Annapurna)?", outcome: "fallback", confidence: 80 },
    ],
    verified_answer_id: null,
  },
  {
    id: "g-circuit",
    canonical_question: "Do you organise the Annapurna Circuit trek?",
    topic: "treks",
    ask_count: 5,
    first_asked: "2026-11-02T10:00:00Z",
    last_asked: "2026-11-29T06:30:00Z",
    review_status: "needs_review",
    flags: [],
    admin_note: null,
    latest_outcome: "fallback",
    latest_confidence: 30,
    latest_answer: "We offer the Annapurna Base Camp and Ghorepani Poon Hill treks in the Annapurna region [D1].",
    reason: "The documents list our treks; the Circuit isn't one of them, but they don't say we never run it.",
    fallback_reason: "low_confidence",
    checks: [PASS("SC-1 citations"), PASS("SC-2 grounding"), PASS("SC-3 live data")],
    sources: [{ kind: "document", label: "About Yeti Ridge Treks", page: 1 }],
    recent_questions: [
      { asked_at: "2026-11-29T06:30:00Z", question: "Annapurna circuit with you?", outcome: "fallback", confidence: 30 },
    ],
    verified_answer_id: null,
  },
  {
    id: "g-itinerary-mail",
    canonical_question: "Can you send me the Manaslu itinerary by email?",
    topic: "booking",
    ask_count: 2,
    first_asked: "2026-11-27T12:00:00Z",
    last_asked: "2026-12-02T16:10:00Z",
    review_status: "needs_review",
    flags: [],
    admin_note: null,
    latest_outcome: "fallback",
    latest_confidence: 60,
    latest_answer:
      "The Manaslu Circuit itinerary is on our website, day by day [D1]. For a copy by email, write to our team [D2].",
    reason: "The bot can't send email; it can point to the itinerary and the contact address.",
    fallback_reason: "low_confidence",
    checks: [PASS("SC-1 citations"), PASS("SC-2 grounding"), PASS("SC-3 live data")],
    sources: [
      { kind: "document", label: "Manaslu Circuit Trek", page: 1 },
      { kind: "document", label: "About Yeti Ridge Treks", page: 2 },
    ],
    recent_questions: [
      {
        asked_at: "2026-12-02T16:10:00Z",
        question: "Can you send the Manaslu itinerary to [email]? Or WhatsApp me on [phone]",
        outcome: "fallback",
        confidence: 60,
      },
    ],
    verified_answer_id: null,
  },
  {
    id: "g-ebc-month",
    canonical_question: "What is the best month for the Everest Base Camp trek?",
    topic: "seasons",
    ask_count: 18,
    first_asked: "2026-09-14T09:00:00Z",
    last_asked: "2026-12-02T07:55:00Z",
    review_status: "needs_review",
    flags: ["thumbs_down"],
    admin_note: null,
    latest_outcome: "answered",
    latest_confidence: 100,
    latest_answer:
      "The best seasons for Everest Base Camp are spring (March to May) and autumn (late September to November) [D1].",
    reason: "Both seasons are stated in the trek document.",
    fallback_reason: null,
    checks: [PASS("SC-1 citations"), PASS("SC-2 grounding"), PASS("SC-3 live data")],
    sources: [
      {
        kind: "document",
        label: "Everest Base Camp Trek",
        page: 2,
        snippet: "Spring (March to May): warmer, rhododendrons lower down.",
      },
    ],
    recent_questions: [
      { asked_at: "2026-12-02T07:55:00Z", question: "best month for ebc", outcome: "answered", confidence: 100 },
      { asked_at: "2026-11-24T10:14:00Z", question: "Which month is best for Everest base camp? 👎", outcome: "answered", confidence: 100 },
    ],
    verified_answer_id: null,
  },
  {
    id: "g-ebc-days",
    canonical_question: "How many days is the Everest Base Camp trek?",
    topic: "treks",
    ask_count: 23,
    first_asked: "2026-09-10T04:00:00Z",
    last_asked: "2026-12-02T18:30:00Z",
    review_status: "approved",
    flags: [],
    admin_note: null,
    latest_outcome: "verified",
    latest_confidence: 100,
    latest_answer: "The Everest Base Camp trek takes 14 days, Kathmandu to Kathmandu, with two acclimatisation days.",
    reason: null,
    fallback_reason: null,
    checks: [],
    sources: [{ kind: "verified", label: "Verified answer" }],
    recent_questions: [
      { asked_at: "2026-12-02T18:30:00Z", question: "how long is ebc", outcome: "verified", confidence: 100 },
    ],
    verified_answer_id: "va-ebc-days",
  },
  {
    id: "g-group-discount",
    canonical_question: "Is there a discount for groups?",
    topic: "prices",
    ask_count: 12,
    first_asked: "2026-09-21T06:00:00Z",
    last_asked: "2026-12-01T05:10:00Z",
    review_status: "approved",
    flags: [],
    admin_note: null,
    latest_outcome: "verified",
    latest_confidence: 100,
    latest_answer: null,
    reason: null,
    fallback_reason: null,
    checks: [],
    sources: [{ kind: "verified", label: "Verified answer" }],
    recent_questions: [],
    verified_answer_id: "va-group-discount",
  },
];

export const demoVerified: VerifiedAnswer[] = [
  {
    id: "va-ebc-days",
    group_id: "g-ebc-days",
    versions: [
      {
        version: 1,
        question: "How many days is the Everest Base Camp trek?",
        answer_template: "The Everest Base Camp trek takes 14 days.",
        status: "superseded",
        needs_recheck: null,
        created_at: "2026-09-18T08:00:00Z",
        review_by: null,
      },
      {
        version: 2,
        question: "How many days is the Everest Base Camp trek?",
        answer_template:
          "The Everest Base Camp trek takes {trek_prices.days:ebc|number} days, Kathmandu to Kathmandu, with two acclimatisation days (Namche Bazaar and Dingboche).",
        status: "active",
        needs_recheck: null,
        created_at: "2026-10-04T09:30:00Z",
        review_by: "2027-06-30",
      },
    ],
  },
  {
    id: "va-group-discount",
    group_id: "g-group-discount",
    versions: [
      {
        version: 1,
        question: "Is there a discount for groups?",
        answer_template:
          "Yes: {offers.discount_percent:group4|percent} off for {offers.conditions:group4}, until {offers.valid_until:group4|date}.",
        status: "active",
        needs_recheck: null,
        created_at: "2026-09-25T07:00:00Z",
        review_by: "2027-06-30",
      },
    ],
  },
  {
    id: "va-manaslu-permit",
    group_id: null,
    versions: [
      {
        version: 1,
        question: "How much is the Manaslu restricted area permit?",
        answer_template:
          "The Manaslu Restricted Area Permit costs {permit_fees.fee_usd:manaslu_rap|usd} per person; we arrange it for you, as it needs a licensed guide and at least two trekkers.",
        status: "active",
        needs_recheck: null,
        created_at: "2026-08-01T07:00:00Z",
        review_by: "2026-11-30",
      },
    ],
  },
  {
    id: "va-langtang-seats",
    group_id: null,
    versions: [
      {
        version: 1,
        question: "Are there seats on the late-March Langtang departure?",
        answer_template:
          "The {departures.date:langtang-2027-03-28|date} Langtang departure has {departures.seats_left:langtang-2027-03-28} seats left.",
        status: "active",
        needs_recheck: "missing_live_field: departures langtang-2027-03-28 was deleted",
        created_at: "2026-10-30T07:00:00Z",
        review_by: null,
      },
    ],
  },
];

export const demoDatasets = (): LiveDataset[] => {
  const sets = seedDatasets("2026-11-28T04:00:00Z");
  // One data set linked to a Google Sheet, to show the read-only state.
  return sets.map((s) =>
    s.name === "departures" ? { ...s, source: "sheet", updated_at: "2026-12-03T06:00:00Z" } : s,
  );
};

const docFiles = import.meta.glob<string>("../../../data/sample-docs/*.md", {
  query: "?raw",
  import: "default",
  eager: true,
});

export const demoDocuments: DocumentInfo[] = Object.entries(docFiles)
  .filter(([path]) => !path.endsWith("/README.md"))
  .map(([, source]) => {
    const { meta, body } = parseFrontMatter(source);
    return {
      slug: meta.slug ?? "",
      title: meta.title ?? "",
      version: 1,
      effective_date: meta.effective_date ?? "",
      valid_until: meta.valid_until || null,
      sections: body.split("\n").filter((l) => /^#{1,3} /.test(l)).length,
      words: body.split(/\s+/).filter(Boolean).length,
    };
  })
  .sort((a, b) => a.title.localeCompare(b.title));
