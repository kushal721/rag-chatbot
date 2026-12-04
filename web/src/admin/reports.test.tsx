import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { business } from "../content/business";
import {
  addDays,
  businessDay,
  demoEvalDetail,
  demoEvalRuns,
  demoLiveReport,
  type LiveReportOut,
  liveQueryString,
  pct,
} from "./reports";

const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const token = () => `${b64({ v: 1, sub: "admin", exp: Math.floor(Date.now() / 1000) + 3600 })}.sig`;

let calls: string[];
let report: LiveReportOut;

beforeEach(() => {
  calls = [];
  report = {
    ...demoLiveReport({ kind: "range", from: "2027-01-01", to: "2027-01-02" }, "2027-01-02T04:00:00Z", business.timezone),
    top_unanswered: [
      { group_id: "11111111-1111-4111-8111-111111111111", question: "Is the Tsum Valley open in winter?", asked: 7, ask_count: 7, review_status: "needs_review" },
    ],
    freshness: {
      stale_days: 14,
      stale_datasets: [{ name: "departures", title: "Departures", as_of: "2026-12-01T00:00:00Z", days_old: 32 }],
      stale_group_answers: 0,
      verified_to_recheck: 0,
    },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, "");
      const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
      if (path === "/admin/login") return json({ token: token() });
      if (path === "/admin/access") return new Response(JSON.stringify({ public_read: false }), { status: 200 });
      calls.push(path);
      if (path.startsWith("/admin/reports/live?")) {
        if (path.includes("format=csv")) return new Response("section,metric,value\nvolume,questions,3\n");
        return json(report);
      }
      if (path === "/admin/reports/eval?page=1") return json({ page: 1, page_size: 20, total: 1, items: [demoEvalRuns[1]] });
      if (path === "/admin/reports/eval/demo-run-1") return json(demoEvalDetail("demo-run-1"));
      if (path.startsWith("/admin/reports/eval/")) return json({ detail: "No such evaluation run." }, 404);
      return new Response("[]", { status: 200 });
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

describe("helpers", () => {
  it("formats rates and days", () => {
    expect(pct(0.1234)).toBe("12.3%");
    expect(pct(null)).toBe("–");
    expect(addDays("2027-01-30", 3)).toBe("2027-02-02");
    expect(addDays("2027-01-01", -1)).toBe("2026-12-31");
    // 18:30 UTC is already the next day in Kathmandu (UTC+5:45).
    expect(businessDay("2027-01-01T18:30:00Z", "Asia/Kathmandu")).toBe("2027-01-02");
    expect(liveQueryString({ kind: "range", from: "2027-01-01", to: "2027-01-31" })).toBe("from=2027-01-01&to=2027-01-31");
    expect(liveQueryString({ kind: "last_n", n: 500 })).toBe("last_n=500");
  });

  it("the demo report adds up", () => {
    const demo = demoLiveReport({ kind: "last_n", n: 50 }, "2026-12-03T06:15:00Z", "Asia/Kathmandu");
    const total = demo.volume.questions;
    expect(demo.volume.per_day.reduce((a, d) => a + d.questions, 0)).toBe(total);
    expect(demo.outcomes.reduce((a, o) => a + o.count, 0)).toBe(total);
    expect(demo.confidence.buckets.reduce((a, b) => a + b.count, 0)).toBe(total);
    expect(demo.review.approved_as_is + demo.review.edited).toBe(demo.review.approved);
    expect(demo.period.last_n).toBe(50);
    expect(demo.volume.per_day.at(-1)!.day).toBe("2026-12-03");
  });
});

describe("view-only demo", () => {
  it("shows a sample live report without export", async () => {
    await visit("/admin/reports");
    expect(await screen.findByRole("heading", { name: "Volume" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Reports", current: "page" })).toBeInTheDocument();
    const unanswered = screen.getByRole("region", { name: "Top unanswered" });
    expect(within(unanswered).getAllByRole("row")[1]).toHaveTextContent("best month for the Everest Base Camp");
    expect(within(unanswered).getByRole("link", { name: /drone/ })).toHaveAttribute("href", "/admin/groups/g-drone");
    expect(screen.getByText(/Sign in to export real reports/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Export CSV" })).not.toBeInTheDocument();
    expect(calls).toEqual([]);
  });

  it("shows the sample evaluation runs and a run's results", async () => {
    const user = userEvent.setup();
    await visit("/admin/reports/eval");
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    await user.click(within(rows[1]!).getByRole("link"));
    expect(await screen.findByRole("heading", { name: /Evaluation run of/ })).toBeInTheDocument();
    expect(screen.getByText("abc-max-altitude").closest("tr")).toHaveTextContent("Wrong");
    expect(screen.queryByText("Change since the previous run")).not.toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "← All runs" }));
    await user.click(within((await screen.findAllByRole("row"))[1]!).getByRole("link"));
    expect(await screen.findByText(/Correct: 77\.5% → 81\.7% \(\+4\.2 points\)/)).toBeInTheDocument();
  });
});

describe("signed in", () => {
  it("asks the API for the last 30 days, then for the last N questions", async () => {
    const user = userEvent.setup();
    await visit("/admin/reports");
    await signIn(user);
    const today = businessDay(new Date().toISOString(), business.timezone);
    await screen.findByRole("heading", { name: "Volume" });
    expect(calls).toContain(`/admin/reports/live?from=${addDays(today, -29)}&to=${today}`);
    expect(screen.getByRole("region", { name: "Top unanswered" })).toHaveTextContent("Tsum Valley");
    expect(screen.getByRole("link", { name: "Departures" })).toHaveAttribute("href", "/admin/live/departures");

    await user.selectOptions(screen.getByLabelText("Report on"), "last_n");
    await user.clear(screen.getByLabelText("Questions"));
    await user.type(screen.getByLabelText("Questions"), "100");
    await user.click(screen.getByRole("button", { name: "Show report" }));
    await vi.waitFor(() => expect(calls).toContain("/admin/reports/live?last_n=100"));
  });

  it("refuses a start date after the end date", async () => {
    const user = userEvent.setup();
    await visit("/admin/reports");
    await signIn(user);
    await screen.findByRole("heading", { name: "Volume" });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2099-01-01" } });
    await user.click(screen.getByRole("button", { name: "Show report" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Choose a start date on or before the end date.");
  });

  it("exports the report as CSV", async () => {
    const user = userEvent.setup();
    const created = vi.fn(() => "blob:report");
    vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: created, revokeObjectURL: vi.fn() }));
    const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
    await visit("/admin/reports");
    await signIn(user);
    await user.click(await screen.findByRole("button", { name: "Export CSV" }));
    await vi.waitFor(() => expect(click).toHaveBeenCalled());
    expect(calls.some((c) => c.endsWith("&format=csv"))).toBe(true);
    expect(created).toHaveBeenCalled();
    click.mockRestore();
  });

  it("lists published runs and says when a run is unknown", async () => {
    const user = userEvent.setup();
    await visit("/admin/reports/eval");
    await signIn(user);
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("1");
    window.history.pushState(null, "", "/admin/reports/eval/nope");
    window.dispatchEvent(new PopStateEvent("popstate"));
    expect(await screen.findByRole("heading", { name: "Evaluation run not found" })).toBeInTheDocument();
  });
});
