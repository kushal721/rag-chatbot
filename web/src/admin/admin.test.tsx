import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import type { DocumentOut, GroupOut, VerifiedOut } from "./api";
import { AdminSessionProvider, tokenExpiry } from "./session";
import { AdminStoreProvider, EditError, initialState, reduce, reviewList, useAdminStore } from "./store";

const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const tokenExpiringIn = (seconds: number) => `${b64({ v: 1, sub: "admin", exp: Math.floor(Date.now() / 1000) + seconds })}.sig`;

let loginResponse: () => Response;
let api: FakeApi;

/** The review endpoints of docs/api.md, in memory. */
class FakeApi {
  calls: { method: string; path: string; body: unknown }[] = [];
  approveReplies: Response[] = [];
  groups: GroupOut[] = [
    {
      id: "11111111-1111-4111-8111-111111111111",
      canonical_question: "How much is the Langtang trek?",
      topic: null,
      ask_count: 4,
      first_asked: "2027-01-02T03:00:00Z",
      last_asked: "2027-01-08T03:00:00Z",
      review_status: "needs_review",
      flags: [],
      admin_note: null,
      verified_answer_id: null,
      latest: {
        asked_at: "2027-01-08T03:00:00Z",
        answer: "The Langtang trek costs USD 690 [D1].",
        outcome: "fallback",
        llm_confidence: 100,
        confidence: 40,
        reason: "From the price list.",
        checks: [{ name: "SC-3 live data", passed: false, cap: 40, detail: "USD 690 not used from live data" }],
        sources: [{ id: "D1", kind: "document", title: "Langtang Valley Trek", page_from: 2 }],
        live_facts_used: [],
        fallback_reason: "low_confidence",
        model: "fake",
        stale: false,
      },
      recent_questions: [
        { asked_at: "2027-01-08T03:00:00Z", question: "langtang price? mail me at [email]", outcome: "fallback", confidence: 40 },
      ],
    },
  ];

  verified: VerifiedOut[] = [
    {
      id: "aaaaaaaa-0000-4000-8000-000000000001",
      question: "Is there a group discount?",
      answer_template: "Yes: {offers.discount_percent:group4|percent} off.",
      version: 1,
      status: "active",
      group_id: null,
      review_by: null,
      needs_recheck: true,
      recheck_reason: "document_updated",
      approved_by: "admin",
      approved_at: "2027-01-02T03:00:00Z",
    },
  ];

  documents: DocumentOut[] = [
    {
      id: "dddddddd-0000-4000-8000-000000000001",
      slug: "permits",
      title: "Permits and Entry Fees",
      filename: "permits.md",
      version: 1,
      status: "active",
      effective_date: "2027-01-01",
      valid_until: null,
      expired: false,
      uploaded_at: "2027-01-02T03:00:00Z",
      chunks: 6,
    },
  ];

  private chain(id: string): VerifiedOut[] {
    const byId = new Map(this.verified.map((v) => [v.id, v]));
    let first = byId.get(id);
    if (!first) return [];
    for (let prev; (prev = this.verified.find((v) => v.id === (first as VerifiedOut & { supersedes?: string }).supersedes)); ) first = prev;
    const out = [first];
    for (let next; (next = this.verified.find((v) => (v as VerifiedOut & { supersedes?: string }).supersedes === out.at(-1)!.id)); ) out.push(next);
    return out;
  }

  private detail(id: string) {
    const versions = this.chain(id);
    const current = versions.at(-1)!;
    return { current, versions, preview: { text: current.answer_template.replace(/\{[^}]+\}/g, "10%"), unresolved: [] } };
  }

  handle(method: string, path: string, body: unknown): Response {
    this.calls.push({ method, path, body });
    const json = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
    if (path.startsWith("/admin/verified?")) {
      const status = new URLSearchParams(path.split("?")[1]).get("status");
      const items = this.verified.filter((v) => status === "all" || v.status === status);
      return json({ status, page: 1, page_size: 20, total: items.length, items });
    }
    const verified = /^\/admin\/verified\/([\w-]+)(?:\/(\w+))?$/.exec(path);
    if (verified) {
      const found = this.verified.find((v) => v.id === verified[1]);
      if (!found) return json({ detail: "No such verified answer." }, 404);
      if (method === "PUT") {
        const edit = body as { answer_template: string; review_by: string | null };
        found.status = "superseded";
        const next = { ...found, id: `aaaaaaaa-0000-4000-8000-00000000000${this.verified.length + 1}`, version: found.version + 1, status: "active" as const, answer_template: edit.answer_template, review_by: edit.review_by, needs_recheck: false, recheck_reason: null, supersedes: found.id };
        this.verified.push(next);
        return json(this.detail(next.id));
      }
      if (verified[2] === "retire") found.status = "retired";
      if (verified[2] === "rechecked") Object.assign(found, { needs_recheck: false, recheck_reason: null });
      return json(this.detail(found.id));
    }
    if (path === "/admin/documents" && method === "GET") return json({ items: this.documents });
    if (path === "/admin/documents" && method === "POST") {
      const form = body as FormData;
      const file = form.get("file") as File;
      const title = String(form.get("title") ?? file.name);
      if (!form.get("slug")) return json({ detail: "slug, title and effective_date are required (form fields or Markdown front matter)" }, 422);
      const document: DocumentOut = { ...this.documents[0]!, id: "dddddddd-0000-4000-8000-000000000002", slug: String(form.get("slug")), title, filename: file.name, chunks: 2 };
      this.documents.push(document);
      return json({ outcome: "created", version: 1, chunks: 2, rechecked: 0, document });
    }
    const doc = /^\/admin\/documents\/([\w-]+)\/retire$/.exec(path);
    if (doc) {
      const found = this.documents.find((d) => d.id === doc[1])!;
      Object.assign(found, { status: "retired", chunks: 0 });
      return json({ rechecked: 1, document: found });
    }
    const review = /^\/admin\/review\?list=(\w+)&page=(\d+)$/.exec(path);
    if (review) {
      const items =
        review[1] === "unanswered"
          ? this.groups
              .filter((g) => g.review_status === "needs_review")
              .map((g) => ({ ...g, latest_confidence: g.latest?.confidence ?? null, latest_outcome: g.latest?.outcome ?? null, fallback_reason: g.latest?.fallback_reason ?? null }))
          : [];
      return json({ list: review[1], page: Number(review[2]), page_size: 20, total: items.length, items });
    }
    const group = /^\/admin\/groups\/([\w-]+)(?:\/([\w-]+))?$/.exec(path);
    const found = this.groups.find((g) => g.id === group?.[1]);
    if (group && !found) return json({ detail: "No such question group." }, 404);
    if (group && found && method === "GET") return json(found);
    if (group && found && group[2] === "approve") {
      const reply = this.approveReplies.shift();
      if (reply) return reply;
      const template = (body as { answer_template?: string }).answer_template ?? "converted";
      Object.assign(found, { review_status: "approved", verified_answer_id: "v1" });
      return json({ verified_answer_id: "v1", version: 1, answer_template: template, converted: [] });
    }
    if (group && found && group[2] === "out-of-scope") {
      Object.assign(found, { review_status: "out_of_scope", admin_note: (body as { note: string | null }).note });
      return json(found);
    }
    return json({ detail: "Not Found" }, 404);
  }
}

beforeEach(() => {
  api = new FakeApi();
  loginResponse = () => new Response(JSON.stringify({ token: tokenExpiringIn(3600) }), { status: 200 });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = String(url).replace(/^https?:\/\/[^/]+/, "");
      if (path === "/admin/login") return loginResponse();
      if (path.startsWith("/admin/")) {
        expect(new Headers(init?.headers).get("Authorization")).toMatch(/^Bearer /);
        const body = init?.body instanceof FormData ? init.body : init?.body ? JSON.parse(String(init.body)) : null;
        if (body instanceof FormData) expect(new Headers(init?.headers).has("Content-Type")).toBe(false);
        return api.handle(init?.method ?? "GET", path, body);
      }
      return new Response("[]", { status: 200 }); // e.g. /suggestions
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function visit(path: string) {
  window.history.pushState(null, "", path);
  return render(<App />);
}

async function signIn(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("link", { name: "Sign in to edit" }));
  await user.type(screen.getByLabelText("Password"), "the password");
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  await screen.findByText(/Signed in\./);
}

describe("view-only demo (signed out)", () => {
  it("shows the admin side with sample data and no chat widget", () => {
    visit("/admin");
    expect(screen.getByRole("heading", { name: "Review queue" })).toBeInTheDocument();
    expect(screen.getByText(/View-only demo\./)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Chat with us" })).not.toBeInTheDocument();
  });

  it("lists unanswered questions most asked first", async () => {
    visit("/admin/review");
    const rows = within(await screen.findByRole("table")).getAllByRole("row").slice(1);
    const asks = rows.map((r) => Number(within(r).getByText(/\d+×/).textContent!.replace("×", "")));
    expect(asks).toEqual([...asks].sort((a, b) => b - a));
    expect(rows[0]).toHaveTextContent("Can I fly a drone");
  });

  it("disables every edit control", async () => {
    const user = userEvent.setup();
    visit("/admin/groups/g-abc-price");
    expect(await screen.findByText(/SC-3 live data/)).toBeInTheDocument();
    for (const name of ["Approve answer", "Out of scope", "Docs missing info"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    await user.click(screen.getByRole("link", { name: "Live data" }));
    await user.click(screen.getByRole("link", { name: "Trek prices" }));
    expect(screen.getByRole("button", { name: "Edit abc" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add row" })).toBeDisabled();
  });

  it("shows masked questions only", async () => {
    visit("/admin/groups/g-itinerary-mail");
    expect(await screen.findByText(/\[email\].*\[phone\]/)).toBeInTheDocument();
  });

  it("re-check lists verified answers with missing live data or a past review date", async () => {
    visit("/admin/review/recheck");
    const table = await screen.findByRole("table");
    expect(within(table).getByText(/departures langtang-2027-03-28 was deleted/)).toBeInTheDocument();
    expect(within(table).getByText(/review date 2026-11-30 passed/)).toBeInTheDocument();
  });

  it("documents mark the old booking policy as expired", async () => {
    visit("/admin/documents");
    const row = (await screen.findByText("Booking and Cancellation Policy (2025)")).closest("tr")!;
    expect(row).toHaveTextContent("Expired");
    expect(within(row).getByRole("button", { name: /Retire/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: "Upload" })).not.toBeInTheDocument();
  });
});

describe("signing in", () => {
  it("wrong password shows the API's reason and stays view-only", async () => {
    loginResponse = () => new Response("{}", { status: 401 });
    const user = userEvent.setup();
    visit("/admin/login");
    await user.type(screen.getByLabelText("Password"), "nope");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong password.");
    expect(sessionStorage.length).toBe(0);
  });

  it("explains the lockout with the wait from Retry-After", async () => {
    loginResponse = () => new Response("{}", { status: 429, headers: { "Retry-After": "540" } });
    const user = userEvent.setup();
    visit("/admin/login");
    await user.type(screen.getByLabelText("Password"), "nope");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in 9 minutes.");
  });

  it("an expired stored token is dropped", () => {
    sessionStorage.setItem("yrt.admin.token", tokenExpiringIn(-1));
    visit("/admin");
    expect(screen.getByText(/View-only demo\./)).toBeInTheDocument();
    expect(sessionStorage.getItem("yrt.admin.token")).toBeNull();
  });

  it("sign out returns to view-only", async () => {
    const user = userEvent.setup();
    visit("/admin");
    await signIn(user);
    await user.click(screen.getByRole("button", { name: "Sign out" }));
    expect(screen.getByText(/View-only demo\./)).toBeInTheDocument();
    expect(sessionStorage.getItem("yrt.admin.token")).toBeNull();
  });

  it("reads the token's expiry", () => {
    expect(tokenExpiry(`${b64({ exp: 123 })}.x`)).toBe(123);
    expect(tokenExpiry("garbage")).toBeNull();
  });
});

describe("signed in", () => {
  it("shows real questions from the API and approves the draft as it is", async () => {
    const user = userEvent.setup();
    visit("/admin");
    await signIn(user);
    const table = await screen.findByRole("table");
    expect(within(table).queryByText(/fly a drone/)).not.toBeInTheDocument(); // no sample data
    await user.click(within(table).getByRole("link", { name: "How much is the Langtang trek?" }));

    expect(await screen.findByText("langtang price? mail me at [email]")).toBeInTheDocument();
    expect(screen.getByText(/USD 690 not used from live data/)).toBeInTheDocument();
    expect(screen.getByText("Langtang Valley Trek")).toBeInTheDocument();
    expect(screen.getByLabelText("Answer to approve")).toHaveValue("The Langtang trek costs USD 690.");

    await user.click(screen.getByRole("button", { name: "Approve answer" }));
    expect(await screen.findByRole("heading", { name: "Approved" })).toBeInTheDocument();
    const approve = api.calls.find((c) => c.path.endsWith("/approve"))!;
    expect(approve.body).toEqual({ review_by: null }); // unchanged draft: the API converts it

    await user.click(within(screen.getByRole("navigation", { name: "Admin" })).getByRole("link", { name: "Review queue" }));
    expect(await screen.findByText("All caught up.")).toBeInTheDocument();
  });

  it("shows the API's literal-value issues and applies a suggested placeholder", async () => {
    api.approveReplies.push(
      new Response(
        JSON.stringify({
          error: "literal_live_values",
          items: [
            { text: "USD 700", start: 9, end: 16, kind: "money", suggestion: null, message: "money written out; live values must be placeholders" },
            { text: "8", start: 26, end: 27, kind: "live_value", suggestion: "{trek_prices.days:langtang}", message: "equals a current live value; use a placeholder" },
          ],
        }),
        { status: 422 },
      ),
    );
    const user = userEvent.setup();
    visit(`/admin/groups/${api.groups[0]!.id}`);
    await signIn(user);
    const box = await screen.findByLabelText("Answer to approve");
    await user.clear(box);
    await user.type(box, "It costs USD 700 and takes 8 days.");
    await user.click(screen.getByRole("button", { name: "Approve answer" }));

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("USD 700");
    expect(alert).toHaveTextContent("Remove it, or write a placeholder.");
    await user.click(within(alert).getByRole("button", { name: "Use {trek_prices.days:langtang}" }));
    expect(box).toHaveValue("It costs USD 700 and takes {trek_prices.days:langtang} days.");

    await user.clear(box);
    await user.type(box, "Ask us for the price; it takes {{trek_prices.days:langtang} days.");
    await user.click(screen.getByRole("button", { name: "Approve answer" }));
    expect(await screen.findByRole("heading", { name: "Approved" })).toBeInTheDocument();
    expect(api.calls.filter((c) => c.path.endsWith("/approve")).at(-1)!.body).toEqual({
      answer_template: "Ask us for the price; it takes {trek_prices.days:langtang} days.",
      review_by: null,
    });
  });

  it("marks a question out of scope with a note", async () => {
    const user = userEvent.setup();
    visit(`/admin/groups/${api.groups[0]!.id}`);
    await signIn(user);
    await user.type(await screen.findByLabelText(/^Note/), "Not offered");
    await user.click(screen.getByRole("button", { name: "Out of scope" }));
    expect(await screen.findByText("Out of scope", { selector: ".pill" })).toBeInTheDocument();
    expect(api.calls.at(-2)).toMatchObject({ method: "POST", body: { note: "Not offered" } });
  });

  it("an expired session on the server signs out", async () => {
    const user = userEvent.setup();
    visit("/admin");
    await signIn(user);
    await screen.findByRole("table");
    vi.spyOn(api, "handle").mockReturnValue(new Response("{}", { status: 401 }));
    await user.click(screen.getByRole("link", { name: /Thumbs down/ }));
    expect(await screen.findByText(/View-only demo\./)).toBeInTheDocument();
    expect(sessionStorage.getItem("yrt.admin.token")).toBeNull();
  });

  it("docs missing in the demo keeps the question in the queue", async () => {
    // Signed out, the store refuses; the rule itself is the reducer's.
    const state = initialState();
    const next = reduce(state, { type: "docs_missing", groupId: "g-drone", note: "Add a drone policy." });
    const drone = next.groups.find((g) => g.id === "g-drone")!;
    expect(drone.review_status).toBe("needs_review");
    expect(drone.flags).toContain("docs_missing");
    expect(reviewList(next, "unanswered").map((g) => g.id)).toContain("g-drone");
  });

  it("verified answers come from the API: re-check, edit as a new version, retire", async () => {
    const user = userEvent.setup();
    visit("/admin/verified");
    await signIn(user);
    const table = await screen.findByRole("table");
    expect(within(table).queryByText(/Everest Base Camp/)).not.toBeInTheDocument(); // no sample data
    await user.click(within(table).getByRole("link", { name: "Is there a group discount?" }));

    expect(await screen.findByText(/Needs a re-check: document_updated/)).toBeInTheDocument();
    expect(screen.getByText("Yes: 10% off.")).toBeInTheDocument(); // the API's preview
    await user.click(screen.getByRole("button", { name: "Mark re-checked" }));
    expect(await screen.findByText("Marked as re-checked.")).toBeInTheDocument();
    expect(screen.queryByText(/Needs a re-check/)).not.toBeInTheDocument();

    await user.type(screen.getByLabelText("Answer template"), " Ask us for details.");
    await user.click(screen.getByRole("button", { name: "Save new version" }));
    expect(await screen.findByText("version 2")).toBeInTheDocument();
    expect(window.location.pathname).toBe("/admin/verified/aaaaaaaa-0000-4000-8000-000000000002");
    const history = screen.getByRole("heading", { name: "History" }).closest("section")!;
    expect(within(history).getByText("Superseded")).toBeInTheDocument();
    expect(within(history).getAllByText(/^v\d$/).map((e) => e.textContent)).toEqual(["v2", "v1"]);
    expect(api.calls.find((c) => c.method === "PUT")!.body).toEqual({
      answer_template: "Yes: {offers.discount_percent:group4|percent} off. Ask us for details.",
      review_by: null,
    });

    await user.click(screen.getByRole("button", { name: "Retire" }));
    expect((await screen.findAllByText("Retired", { selector: ".pill" })).length).toBeGreaterThan(0);
    expect(screen.queryByRole("button", { name: "Save new version" })).not.toBeInTheDocument();
  });

  it("documents come from the API: upload a new one, retire one", async () => {
    const user = userEvent.setup();
    visit("/admin/documents");
    await signIn(user);
    const row = (await screen.findByText("Permits and Entry Fees")).closest("tr")!;
    expect(row).toHaveTextContent("6");
    expect(screen.getByRole("columnheader", { name: "Chunks" })).toBeInTheDocument();

    const file = new File(["# Drones\n\nAsk first."], "drones.md", { type: "text/markdown" });
    await user.upload(screen.getByLabelText("File"), file);
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("slug, title and effective_date are required");

    await user.type(screen.getByLabelText("Slug"), "drone-policy");
    await user.type(screen.getByLabelText("Title"), "Drone Policy");
    await user.click(screen.getByRole("button", { name: "Upload" }));
    expect(await screen.findByText('Added "Drone Policy" as v1 (2 chunks).')).toBeInTheDocument();
    expect(await screen.findByText("Drone Policy")).toBeInTheDocument();
    const sent = api.calls.find((c) => c.method === "POST" && c.path === "/admin/documents" && (c.body as FormData).get("title"));
    const form = sent!.body as FormData;
    expect([form.get("slug"), form.get("title"), form.has("effective_date")]).toEqual(["drone-policy", "Drone Policy", false]);

    vi.spyOn(window, "confirm").mockReturnValue(true);
    await user.click(within(row).getByRole("button", { name: "Retire Permits and Entry Fees" }));
    expect(await screen.findByText(/Retired "Permits and Entry Fees"\. 1 verified answer now need a re-check\./)).toBeInTheDocument();
    const retired = (await screen.findAllByText("Permits and Entry Fees"))[0]!.closest("tr")!;
    expect(await within(retired).findByText("Retired")).toBeInTheDocument();
  });

  it("retiring a sample verified answer puts its question back in review", () => {
    const state = initialState();
    const next = reduce(state, { type: "retire", id: "va-group-discount" });
    expect(next.groups.find((g) => g.id === "g-group-discount")!.review_status).toBe("needs_review");
  });

  it("edits a live data row and records the change", async () => {
    const user = userEvent.setup();
    visit("/admin/live/trek_prices");
    await signIn(user);
    await user.click(screen.getByRole("button", { name: "Edit abc" }));
    const price = screen.getByRole("textbox", { name: "price_usd" });
    await user.clear(price);
    await user.type(price, "USD 990");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getAllByText(/without currency/).length).toBeGreaterThan(0);
    await user.clear(price);
    await user.type(price, "990");
    await user.click(screen.getByRole("button", { name: "Save" }));
    const history = screen.getByRole("heading", { name: "Change history" }).closest("section")!;
    expect(within(history).getByText("950")).toBeInTheDocument();
    expect(within(history).getByText("990")).toBeInTheDocument();
  });

  it("keeps sheet-linked data read-only", async () => {
    const user = userEvent.setup();
    visit("/admin/live/departures");
    await signIn(user);
    expect(screen.getByText(/Linked to a Google Sheet/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Edit / })).not.toBeInTheDocument();
  });
});

it("the store refuses edits when signed out, whatever the UI does", () => {
  let store: ReturnType<typeof useAdminStore> | null = null;
  function Probe() {
    store = useAdminStore();
    return null;
  }
  render(
    <AdminSessionProvider>
      <AdminStoreProvider>
        <Probe />
      </AdminStoreProvider>
    </AdminSessionProvider>,
  );
  expect(store!.canEdit).toBe(false);
  expect(() => store!.edits.approve("g-wifi", "Fine.", null)).toThrow(EditError);
  expect(() => store!.edits.deleteRow("trek_prices", "abc")).toThrow(EditError);
  expect(reviewList(store!.state, "unanswered").map((g) => g.id)).toContain("g-wifi");
});
