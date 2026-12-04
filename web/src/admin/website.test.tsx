import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { treks } from "../content/treks";
import type { CrawlSummary, WebsiteView } from "./source";

const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const token = () => `${b64({ v: 1, sub: "admin", exp: Math.floor(Date.now() / 1000) + 3600 })}.sig`;

let calls: { method: string; path: string; body: unknown }[];
let view: WebsiteView;

const SUMMARY: CrawlSummary = {
  address: "https://shop.example/",
  excluded: ["/finance"],
  started_at: "2027-01-09T04:00:00Z",
  finished_at: "2027-01-09T04:01:00Z",
  pages: [
    { url: "https://shop.example/", slug: "web-home", title: "Home", outcome: "created" },
    { url: "https://shop.example/faq", slug: "web-faq", title: "FAQ", outcome: "updated" },
  ],
  skipped: [{ url: "https://shop.example/finance/q3", reason: "excluded (/finance)" }],
  retired: ["web-old"],
  limit_reached: false,
  error: null,
};

beforeEach(() => {
  calls = [];
  view = { address: null, excluded: [], max_pages: 100, last_crawl: null };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, "");
      const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
      if (path === "/admin/access") return json({ public_read: false });
      if (path === "/admin/login") return json({ token: token() });
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      calls.push({ method, path, body });
      if (path === "/admin/website" && method === "PUT") {
        const b = body as { address: string | null; excluded: string[] };
        if (b.address === "ftp://x") return json({ detail: "Enter a web address starting with http:// or https://." }, 422);
        view = {
          ...view,
          address: b.address ? `https://${b.address.replace(/^https?:\/\//, "")}/` : null,
          excluded: b.excluded.map((e) => e.trim()).filter(Boolean).map((e) => (e.startsWith("/") ? e : `/${e}`)),
        };
        return json(view);
      }
      if (path === "/admin/website") return json(view);
      if (path === "/admin/website/crawl") {
        view = { ...view, last_crawl: SUMMARY };
        return json(SUMMARY);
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
  render(<App />);
  await waitFor(() => expect(screen.queryByText("Opening admin…")).not.toBeInTheDocument());
}

async function signIn(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("link", { name: "Sign in to edit" }));
  await user.type(screen.getByLabelText("Password"), "the password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  await screen.findByText(/Signed in\./);
}

describe("view-only demo", () => {
  it("shows the sample site's pages and can't crawl", async () => {
    await visit("/admin/website");
    await waitFor(() => expect(screen.getByLabelText("Website address")).toHaveValue("https://yeti-ridge.example/"));
    expect(screen.getByLabelText("Pages the bot must not read")).toHaveValue("/finance\n/account/*");
    const table = screen.getByRole("table", { name: "Pages read" });
    expect(within(table).getAllByRole("row")).toHaveLength(1 + 2 + treks.length);
    expect(screen.getByRole("button", { name: "Crawl now" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
    expect(calls).toEqual([]);
  });
});

describe("signed in", () => {
  it("saves the address and excluded paths, then crawls", async () => {
    const user = userEvent.setup();
    await visit("/admin/website");
    await signIn(user);
    expect(await screen.findByText("Not crawled yet.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Crawl now" })).toBeDisabled(); // no address yet

    await user.type(screen.getByLabelText("Website address"), "shop.example");
    await user.type(screen.getByLabelText("Pages the bot must not read"), "finance{enter}{enter}/account/*");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(calls).toContainEqual({
      method: "PUT",
      path: "/admin/website",
      body: { address: "shop.example", excluded: ["finance", "", "/account/*"] },
    });
    expect(screen.getByLabelText("Website address")).toHaveValue("https://shop.example/");
    expect(screen.getByLabelText("Pages the bot must not read")).toHaveValue("/finance\n/account/*");

    await user.click(screen.getByRole("button", { name: "Crawl now" }));
    expect(await screen.findByText("Done: 2 pages read.")).toBeInTheDocument();
    expect(screen.getByText(/2 pages read \(1 new, 1 changed, 0 same\) · 1 skipped · 1 removed/)).toBeInTheDocument();
    expect(within(screen.getByRole("table", { name: "Pages read" })).getByRole("link", { name: "/faq" })).toHaveAttribute(
      "href",
      "https://shop.example/faq",
    );
    expect(screen.getByText("/finance/q3: excluded (/finance)")).toBeInTheDocument();
    expect(screen.getByText(/Removed .*web-old/)).toBeInTheDocument();
  });

  it("shows the API's reason when the address is refused", async () => {
    const user = userEvent.setup();
    await visit("/admin/website");
    await signIn(user);
    await screen.findByText("Not crawled yet.");
    await user.type(screen.getByLabelText("Website address"), "ftp://x");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Enter a web address starting with http:// or https://.");
  });
});
