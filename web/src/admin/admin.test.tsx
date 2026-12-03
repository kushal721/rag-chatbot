import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { AdminSessionProvider, tokenExpiry } from "./session";
import { AdminStoreProvider, EditError, reviewList, useAdminStore } from "./store";

const b64 = (o: unknown) => btoa(JSON.stringify(o)).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
const tokenExpiringIn = (seconds: number) => `${b64({ v: 1, sub: "admin", exp: Math.floor(Date.now() / 1000) + seconds })}.sig`;

let loginResponse: () => Response;

beforeEach(() => {
  loginResponse = () => new Response(JSON.stringify({ token: tokenExpiringIn(3600) }), { status: 200 });
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      if (String(url).endsWith("/admin/login")) return loginResponse();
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

  it("lists unanswered questions most asked first", () => {
    visit("/admin/review");
    const rows = within(screen.getByRole("table")).getAllByRole("row").slice(1);
    const asks = rows.map((r) => Number(within(r).getByText(/\d+×/).textContent!.replace("×", "")));
    expect(asks).toEqual([...asks].sort((a, b) => b - a));
    expect(rows[0]).toHaveTextContent("Can I fly a drone");
  });

  it("disables every edit control", async () => {
    const user = userEvent.setup();
    visit("/admin/groups/g-abc-price");
    expect(screen.getByText(/SC-3 live data/)).toBeInTheDocument();
    for (const name of ["Approve answer", "Out of scope", "Docs missing info"]) {
      expect(screen.getByRole("button", { name })).toBeDisabled();
    }
    await user.click(screen.getByRole("link", { name: "Live data" }));
    await user.click(screen.getByRole("link", { name: "Trek prices" }));
    expect(screen.getByRole("button", { name: "Edit abc" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Add row" })).toBeDisabled();
  });

  it("shows masked questions only", () => {
    visit("/admin/groups/g-itinerary-mail");
    expect(screen.getByText(/\[email\].*\[phone\]/)).toBeInTheDocument();
  });

  it("re-check lists verified answers with missing live data or a past review date", async () => {
    visit("/admin/review/recheck");
    const table = screen.getByRole("table");
    expect(within(table).getByText(/departures langtang-2027-03-28 was deleted/)).toBeInTheDocument();
    expect(within(table).getByText(/review date 2026-11-30 passed/)).toBeInTheDocument();
  });

  it("documents mark the old booking policy as expired", () => {
    visit("/admin/documents");
    const row = screen.getByText("Booking and Cancellation Policy (2025)").closest("tr")!;
    expect(row).toHaveTextContent("Expired");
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
  it("approving creates verified answer v1 and empties the item from the queue", async () => {
    const user = userEvent.setup();
    visit("/admin/groups/g-wifi");
    await signIn(user);
    await user.click(screen.getByRole("button", { name: "Approve answer" }));
    expect(await screen.findByRole("heading", { name: "Approved" })).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Open the verified answer" }));
    expect(screen.getByText("version 1")).toBeInTheDocument();
    await user.click(screen.getByRole("link", { name: "Review queue" }));
    expect(screen.queryByText(/wifi and phone charging/)).not.toBeInTheDocument();
  });

  it("refuses an answer with a literal price and suggests a placeholder", async () => {
    const user = userEvent.setup();
    visit("/admin/groups/g-abc-price");
    await signIn(user);
    await user.click(screen.getByRole("button", { name: "Approve answer" }));
    expect(screen.getByRole("alert")).toHaveTextContent("USD 900");
    expect(screen.getByRole("alert")).toHaveTextContent("{trek_prices.price_usd:abc|usd}");

    const box = screen.getByLabelText("Answer to approve");
    await user.clear(box);
    await user.type(box, "It costs {{trek_prices.price_usd:abc|usd} per person.");
    expect(screen.getByText("It costs USD 950 per person.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Approve answer" }));
    expect(await screen.findByRole("heading", { name: "Approved" })).toBeInTheDocument();
  });

  it("editing a verified answer adds a version and supersedes the old one", async () => {
    const user = userEvent.setup();
    visit("/admin/verified/va-group-discount");
    await signIn(user);
    const box = screen.getByLabelText("Answer template");
    await user.type(box, " Ask us for details.");
    await user.click(screen.getByRole("button", { name: "Save new version" }));
    expect(screen.getByText("version 2")).toBeInTheDocument();
    const history = screen.getByRole("heading", { name: "History" }).closest("section")!;
    expect(within(history).getByText("Superseded")).toBeInTheDocument();
    expect(within(history).getAllByText(/^v\d$/).map((e) => e.textContent)).toEqual(["v2", "v1"]);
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
