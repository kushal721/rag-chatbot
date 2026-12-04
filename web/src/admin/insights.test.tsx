import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { business } from "../content/business";
import { demoGroups } from "./demo";
import { demoInsights, type InsightsOut } from "./reports";
import { normalTopic } from "./store";

const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const token = () => `${b64({ v: 1, sub: "admin", exp: Math.floor(Date.now() / 1000) + 3600 })}.sig`;
const GROUP = "11111111-1111-4111-8111-111111111111";

let calls: { method: string; path: string; body: unknown }[];
let topic: string | null;

const insights = (days: number): InsightsOut => ({
  ...demoInsights(demoGroups, days, "2027-01-09T04:15:00Z", business.timezone),
  log_retention_days: 90,
  unmet_demand: [
    { group_id: GROUP, question: "Do you run Kanchenjunga treks?", kind: "out_of_scope", note: null, ask_count: 12, recent: 4 },
  ],
});

beforeEach(() => {
  calls = [];
  topic = null;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, "");
      const method = init?.method ?? "GET";
      const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
      if (path === "/admin/login") return json({ token: token() });
      if (path === "/admin/access") return new Response(JSON.stringify({ public_read: false }), { status: 200 });
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      calls.push({ method, path, body });
      const days = /^\/admin\/insights\?days=(\d+)$/.exec(path);
      if (days) return json(insights(Number(days[1])));
      if (path === `/admin/groups/${GROUP}`) {
        if (method === "PATCH") topic = normalTopic((body as { topic: string }).topic);
        return json({
          id: GROUP,
          canonical_question: "Do you run Kanchenjunga treks?",
          topic,
          ask_count: 12,
          first_asked: "2027-01-02T03:00:00Z",
          last_asked: "2027-01-08T03:00:00Z",
          review_status: "out_of_scope",
          flags: [],
          admin_note: null,
          verified_answer_id: null,
          latest: null,
          recent_questions: [],
        });
      }
      return json({ list: "unanswered", page: 1, page_size: 20, total: 0, items: [] });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

async function visit(path: string) {
  window.history.pushState(null, "", path);
  const view = render(<App />);
  if (path.startsWith("/admin")) await waitFor(() => expect(screen.queryByText("Opening admin…")).not.toBeInTheDocument());
  return view;
}

async function signIn(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("link", { name: "Sign in to edit" }));
  await user.type(screen.getByLabelText("Password"), "the password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  await screen.findByText(/Signed in\./);
}

it("normalises topics like the API", () => {
  expect(normalTopic("  Trek   Prices ")).toBe("trek prices");
  expect(normalTopic("   ")).toBeNull();
  expect(normalTopic(null)).toBeNull();
});

describe("view-only demo", () => {
  it("shows sample insights built from the demo groups", async () => {
    await visit("/admin/insights");
    const recent = await screen.findByRole("region", { name: "Top questions in the last 30 days" });
    expect(within(recent).getAllByRole("row")[1]).toHaveTextContent("How many days is the Everest Base Camp trek?");
    const unmet = screen.getByRole("region", { name: "Unmet demand" });
    expect(within(unmet).getByText("Do you run treks in Upper Mustang?")).toBeInTheDocument();
    expect(within(unmet).queryByRole("link")).not.toBeInTheDocument(); // sample rows aren't real groups
    expect(screen.getByRole("region", { name: "Busiest hours" })).toHaveTextContent("17:00");
    expect(screen.getByText("Sample numbers for a fictional business.")).toBeInTheDocument();
    expect(calls).toEqual([]);
  });

  it("the topic can't be changed signed out", async () => {
    await visit("/admin/groups/g-drone");
    expect(await screen.findByText("gear")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change" })).toBeDisabled();
  });
});

describe("signed in", () => {
  it("asks the API for the chosen period and warns when it outlasts the log", async () => {
    const user = userEvent.setup();
    await visit("/admin/insights");
    await signIn(user);
    const unmet = await screen.findByRole("region", { name: "Unmet demand" });
    expect(within(unmet).getByRole("link", { name: "Do you run Kanchenjunga treks?" })).toHaveAttribute(
      "href",
      `/admin/groups/${GROUP}`,
    );
    expect(calls.map((c) => c.path)).toContain("/admin/insights?days=30");
    expect(screen.queryByText(/comparison with the previous/)).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Last 90 days" }));
    expect(await screen.findByText(/comparison with the previous 90 days is incomplete/)).toBeInTheDocument();
    expect(calls.map((c) => c.path)).toContain("/admin/insights?days=90");
  });

  it("sets a group's topic", async () => {
    const user = userEvent.setup();
    await visit(`/admin/groups/${GROUP}`);
    await signIn(user);
    await user.click(await screen.findByRole("button", { name: "Add a topic" }));
    await user.type(screen.getByLabelText("Topic"), "Treks");
    await user.click(screen.getByRole("button", { name: "Save topic" }));
    expect(await screen.findByText("treks")).toBeInTheDocument();
    expect(calls).toContainEqual({ method: "PATCH", path: `/admin/groups/${GROUP}`, body: { topic: "Treks" } });
  });
});
