import { render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { demoGroups } from "./demo";
import { GROUPS, SECTIONS } from "./sections";
import { demoQuestions } from "./source";

beforeEach(() => {
  // Signed out, public read off: the sample data, no admin API calls.
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, "");
      if (path === "/admin/access") return new Response(JSON.stringify({ public_read: false }), { status: 200 });
      return new Response("[]", { status: 200 });
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

async function visit(path: string) {
  window.history.pushState(null, "", path);
  render(<App />);
  await waitFor(() => expect(screen.queryByText("Opening admin…")).not.toBeInTheDocument());
}

describe("Start here", () => {
  it("explains the workflow and every tab, with live numbers", async () => {
    await visit("/admin");
    expect(screen.getByRole("heading", { level: 1, name: "Start here" })).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "How the bot works" })).getAllByRole("listitem")).toHaveLength(4);

    for (const group of GROUPS) {
      const region = screen.getByRole("region", { name: group.title });
      for (const s of group.sections) {
        expect(within(region).getByRole("link", { name: `${s.label} →` })).toHaveAttribute("href", s.to);
        expect(within(region).getByText(s.what)).toBeInTheDocument();
      }
    }
    const total = demoQuestions(demoGroups).length;
    expect(await screen.findByText(`${total} questions asked`)).toBeInTheDocument();
    expect(await screen.findByText(/\d+ unanswered · \d+ rated 👎 · \d+ to re-check/)).toBeInTheDocument();
    expect(await screen.findByText(/\d+ tables · /)).toBeInTheDocument();
  });

  it("the menu groups the tabs, marks the current one and links to Start here", async () => {
    await visit("/admin/live");
    const nav = screen.getByRole("navigation", { name: "Admin" });
    for (const g of GROUPS) expect(within(nav).getByText(g.title)).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Live data" })).toHaveAttribute("aria-current", "page");
    expect(within(nav).getByRole("link", { name: "Start here" })).toHaveAttribute("href", "/admin");
    expect(within(nav).getByText("Prices, dates, offers")).toBeInTheDocument();
  });
});

describe("every tab says what it is for", () => {
  it.each(SECTIONS.map((s) => [s.label, s] as const))("%s", async (_, s) => {
    await visit(s.to);
    expect(await screen.findByRole("heading", { level: 1, name: s.label })).toBeInTheDocument();
    expect(screen.getByText(s.what)).toBeInTheDocument();
    expect(screen.getByText(s.todo)).toBeInTheDocument();
  });
});
