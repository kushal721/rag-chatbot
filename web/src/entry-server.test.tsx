// @vitest-environment node
// No window, document or storage: what the build-time prerender sees (#84).
import { describe, expect, it } from "vitest";
import { business } from "./content/business";
import { treks } from "./content/treks";
import { render, routes } from "./entry-server";
import { titles } from "./pages/titles";

const text = (html: string) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

describe("prerender", () => {
  it("lists the public pages with their titles", () => {
    expect(routes.map((r) => r.path)).toEqual(["/", "/about", ...treks.map((t) => `/treks/${t.slug}`)]);
    expect(routes[0]!.title).toBe(titles.home);
    expect(routes.at(-1)!.title).toBe(titles.trek(treks.at(-1)!));
  });

  it("renders each page's text without a browser", () => {
    const home = text(render("/"));
    expect(home).toContain(business.name);
    for (const t of treks) expect(home).toContain(t.title);

    for (const t of treks) {
      const page = text(render(`/treks/${t.slug}`));
      expect(page).toContain(t.title);
      expect(page).toContain("Day"); // the itinerary
    }
    expect(text(render("/about"))).toContain("About");
  });

  it("never renders the admin or chat conversation", () => {
    const home = render("/");
    expect(home).not.toContain("Sign in to edit");
    expect(home).not.toContain("Namaste! Ask me");
  });
});

describe("prerendered file URLs", () => {
  it("map to their pages", async () => {
    const { pagePath } = await import("./router");
    expect(pagePath("/about.html")).toBe("/about");
    expect(pagePath("/treks/abc-trek.html")).toBe("/treks/abc-trek");
    expect(pagePath("/index.html")).toBe("/");
    expect(pagePath("/treks/abc-trek")).toBe("/treks/abc-trek");
    expect(pagePath("/")).toBe("/");
  });
});
