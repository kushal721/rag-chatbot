import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { guestLabel } from "./pages/Questions";
import { demoGroups } from "./demo";
import { demoQuestions, questionQueryString, type QuestionRow } from "./source";

const GUEST = "6f1c2c1e-8a61-4b7e-9a37-2d4f0b1e5c11";
const GROUP = "11111111-1111-4111-8111-111111111111";

const ROWS: QuestionRow[] = [
  {
    id: "a1",
    asked_at: "2027-01-09T04:10:00Z",
    guest: GUEST,
    question: "Can I fly a drone at EBC?",
    outcome: "fallback",
    llm_confidence: 95,
    confidence: 95,
    answer: null,
    draft: "Drones need a permit from the national park.",
    fallback_reason: "low_confidence",
    group_id: GROUP,
    feedback: null,
  },
  {
    id: "a2",
    asked_at: "2027-01-09T04:05:00Z",
    guest: "b2c3d4e5-0000-4000-8000-000000000000",
    question: "How long is the ABC trek?",
    outcome: "answered",
    llm_confidence: 100,
    confidence: 100,
    answer: "10 days, Kathmandu to Kathmandu.",
    draft: "10 days, Kathmandu to Kathmandu. [D1]", // saved for every answer; shown only for fallbacks
    fallback_reason: null,
    group_id: null,
    feedback: 1,
  },
];

let calls: { path: string; auth: string | null }[];
let publicRead: boolean;

beforeEach(() => {
  calls = [];
  publicRead = true;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, "");
      const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
      if (path === "/admin/access") return json({ public_read: publicRead });
      calls.push({ path, auth: new Headers(init?.headers).get("Authorization") });
      if (path.startsWith("/admin/questions")) {
        const guest = new URLSearchParams(path.split("?")[1]).get("guest");
        const items = ROWS.filter((r) => !guest || r.guest === guest);
        return json({ page: 1, page_size: 20, total: items.length, items });
      }
      if (path.startsWith("/admin/review")) return json({ list: "unanswered", page: 1, page_size: 20, total: 0, items: [] });
      return json([]);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

async function visit(path: string) {
  window.history.pushState(null, "", path);
  render(<App />);
  await waitFor(() => expect(screen.queryByText("Opening admin…")).not.toBeInTheDocument());
}

it("shortens guest ids and builds the query string", () => {
  expect(guestLabel(GUEST)).toBe("Guest 6f1c2c");
  expect(guestLabel("demo-guest-3")).toBe("Guest 3");
  expect(guestLabel(null)).toBe("Unknown");
  expect(questionQueryString({ outcome: "fallback", guest: "g", text: "  abc ", page: 2 })).toBe(
    "outcome=fallback&guest=g&q=abc&page=2",
  );
  expect(questionQueryString({ outcome: null, guest: null, text: " ", page: 1 })).toBe("page=1");
});

describe("signed out, API with public read on (ADR-0011)", () => {
  it("lists every real question without a token, with the draft the visitor didn't see", async () => {
    await visit("/admin/questions");
    expect(screen.getByText(/View-only, real data\./)).toBeInTheDocument();
    await screen.findByText("Can I fly a drone at EBC?");
    const items = within(screen.getByRole("list", { name: "Asked questions" })).getAllByRole("listitem");
    const first = items.find((i) => i.textContent?.includes("drone"))!;
    expect(within(first).getByText("Fallback")).toBeInTheDocument();
    expect(first).toHaveTextContent("Draft kept for you (not shown): Drones need a permit");
    expect(first).toHaveTextContent("the fallback message (confidence under 100)");
    expect(within(first).getByRole("link", { name: /Review it/ })).toHaveAttribute("href", `/admin/groups/${GROUP}`);
    const second = items.find((i) => i.textContent?.includes("ABC"))!;
    expect(second).toHaveTextContent("Visitor saw: 10 days, Kathmandu to Kathmandu.");
    expect(second).toHaveTextContent("👍");
    expect(second).not.toHaveTextContent("Draft kept");
    expect(calls[0]).toEqual({ path: "/admin/questions?page=1", auth: null });
  });

  it("shows one guest's conversation", async () => {
    const user = userEvent.setup();
    await visit("/admin/questions");
    await user.click(await screen.findByRole("button", { name: "Guest 6f1c2c" }));
    expect(await screen.findByText(/Conversation of/)).toHaveTextContent("Guest 6f1c2c");
    await waitFor(() => expect(screen.queryByText("How long is the ABC trek?")).not.toBeInTheDocument());
    expect(calls.map((c) => c.path)).toContain(`/admin/questions?guest=${GUEST}&page=1`);
    await user.click(screen.getByRole("button", { name: "Show everyone" }));
    expect(await screen.findByText("How long is the ABC trek?")).toBeInTheDocument();
  });

  it("other pages read the real API too", async () => {
    await visit("/admin/review");
    expect(await screen.findByText("All caught up.")).toBeInTheDocument();
    expect(calls.some((c) => c.path.startsWith("/admin/review") && c.auth === null)).toBe(true);
  });
});

describe("signed out, public read off", () => {
  it("shows the sample questions and never calls the admin API", async () => {
    publicRead = false;
    await visit("/admin/questions");
    expect(screen.getByText(/View-only demo\./)).toBeInTheDocument();
    const sample = demoQuestions(demoGroups);
    expect(sample.length).toBeGreaterThan(5);
    expect(await screen.findByText(`${sample.length} questions`)).toBeInTheDocument();
    expect(calls).toEqual([]);
  });
});
