import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { business } from "../content/business";
import { RouterProvider } from "../router";
import { MAX_QUESTION_CHARS } from "./api";
import { ChatProvider, networkErrorText, useChat } from "./ChatProvider";
import type { ChatReply } from "./types";

const LOG_ID = "0b7e1f3a-0000-4000-8000-000000000001";

function reply(overrides: Partial<ChatReply> = {}): ChatReply {
  return {
    log_id: LOG_ID,
    type: "answer",
    message: "The ABC trek takes 10 days.",
    sources: [
      { kind: "document", label: "Annapurna Base Camp Trek", page: 1, snippet: "Duration: 10 days." },
    ],
    related_questions: [],
    ...overrides,
  };
}

interface Call {
  url: string;
  body: unknown;
}

let calls: Call[];
let replies: ((url: string) => Response | Promise<Response>)[];

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  calls = [];
  replies = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      if (url.endsWith("/suggestions")) return json({ questions: ["Approved question?"] });
      const next = replies.shift();
      if (!next) throw new Error(`unexpected request to ${url}`);
      return next(url);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function AskButton({ question }: { question: string }) {
  const { ask } = useChat();
  return (
    <button type="button" onClick={() => ask(question)}>
      page button
    </button>
  );
}

function setup(page?: React.ReactNode) {
  const user = userEvent.setup();
  render(
    <RouterProvider>
      <ChatProvider>{page}</ChatProvider>
    </RouterProvider>,
  );
  return user;
}

const launcher = () => screen.getByRole("button", { name: "Chat with us" });
const input = () => screen.getByRole("textbox", { name: "Your question" });
const chatPosts = () => calls.filter((c) => c.url.endsWith("/chat"));

describe("chat widget", () => {
  it("opens from the corner with the privacy notice and suggestions, closes with Escape", async () => {
    const user = setup();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();

    await user.click(launcher());

    const dialog = screen.getByRole("dialog", { name: business.name });
    expect(within(dialog).getByText(business.privacy_notice)).toBeInTheDocument();
    expect(input()).toHaveFocus();
    expect(await within(dialog).findByRole("button", { name: "Approved question?" })).toBeVisible();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(launcher()).toHaveFocus();
    expect(launcher()).toHaveAttribute("aria-expanded", "false");
  });

  it("shows starter questions from business.json when suggestions fail", async () => {
    vi.mocked(fetch).mockImplementationOnce(async () => json({}, 503));
    const user = setup();
    await user.click(launcher());
    expect(
      screen.getByRole("button", { name: business.starter_questions[0]! }),
    ).toBeInTheDocument();
  });

  it("sends with Enter and shows the answer with its sources", async () => {
    replies.push(() => json(reply()));
    const user = setup();
    await user.click(launcher());

    await user.type(input(), "  How long is ABC?{Enter}");

    expect(await screen.findByText("The ABC trek takes 10 days.")).toBeInTheDocument();
    expect(screen.getByText("How long is ABC?")).toBeInTheDocument();
    const [post] = chatPosts();
    expect(post?.body).toMatchObject({ message: "How long is ABC?" });
    expect((post?.body as { session_id: string }).session_id).toMatch(/^[0-9a-f-]{36}$/);
    expect(input()).toHaveValue("");

    await user.click(screen.getByText("1 source"));
    expect(screen.getByText("Annapurna Base Camp Trek")).toBeVisible();
    expect(screen.getByText(/page 1/)).toBeVisible();
    expect(screen.getByText("Duration: 10 days.")).toBeVisible();
  });

  it("keeps the same session id for every question", async () => {
    replies.push(() => json(reply()), () => json(reply({ log_id: "other" })));
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "One?{Enter}");
    await screen.findByText("The ABC trek takes 10 days.");
    await user.type(input(), "Two?{Enter}");
    await waitFor(() => expect(chatPosts()).toHaveLength(2));
    const ids = chatPosts().map((c) => (c.body as { session_id: string }).session_id);
    expect(ids[0]).toBe(ids[1]);
  });

  it("Shift+Enter adds a line instead of sending", async () => {
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "line one{Shift>}{Enter}{/Shift}line two");
    expect(input()).toHaveValue("line one\nline two");
    expect(chatPosts()).toHaveLength(0);
  });

  it("shows a verified answer with its live-data date", async () => {
    replies.push(() =>
      json(
        reply({
          type: "verified",
          message: "It costs USD 1,450 (as of 9 January 2027).",
          sources: [
            { kind: "verified", label: "Verified answer" },
            { kind: "live", label: "Trek prices", as_of: "2027-01-09" },
          ],
        }),
      ),
    );
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "Price?{Enter}");
    await screen.findByText(/USD 1,450/);
    expect(screen.getAllByText("Verified answer").length).toBeGreaterThan(0);
    await user.click(screen.getByText("2 sources"));
    expect(screen.getByText("Trek prices")).toBeVisible();
    expect(screen.getByText("as of 9 Jan 2027")).toBeVisible();
  });

  it("offers related questions on a fallback and asks one when clicked", async () => {
    replies.push(
      () =>
        json(
          reply({
            type: "fallback",
            message: "Sorry, I couldn't find a reliable answer to that.",
            sources: [],
            related_questions: ["What permits do I need?"],
          }),
        ),
      () => json(reply({ message: "You need an ACAP permit." })),
    );
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "K2?{Enter}");
    await screen.findByText(/couldn't find a reliable answer/);
    // A fallback can't be rated.
    expect(screen.queryByRole("button", { name: "Not helpful" })).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "What permits do I need?" }));

    expect(await screen.findByText("You need an ACAP permit.")).toBeInTheDocument();
    expect(chatPosts()[1]?.body).toMatchObject({ message: "What permits do I need?" });
  });

  it("sends 👎 feedback for a shown answer once", async () => {
    replies.push(() => json(reply()), () => json({ ok: true }));
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "How long?{Enter}");
    await screen.findByText("The ABC trek takes 10 days.");

    await user.click(screen.getByRole("button", { name: "Not helpful" }));

    expect(await screen.findByText(/our team will review this answer/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Helpful" })).not.toBeInTheDocument();
    const feedback = calls.filter((c) => c.url.endsWith("/feedback"));
    expect(feedback.map((c) => c.body)).toEqual([{ log_id: LOG_ID, value: -1 }]);
  });

  it("retries feedback once when the answer isn't logged yet", async () => {
    replies.push(
      () => json(reply()),
      () => json({ detail: "No recent answer to rate." }, 404),
      () => json({ ok: true }),
    );
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "How long?{Enter}");
    await screen.findByText("The ABC trek takes 10 days.");
    await user.click(screen.getByRole("button", { name: "Helpful" }));
    await waitFor(() => expect(calls.filter((c) => c.url.endsWith("/feedback"))).toHaveLength(2), {
      timeout: 2000,
    });
    expect(screen.getByText(/Thanks for the feedback!/)).toBeInTheDocument();
  });

  it("shows the buttons again when feedback can't be sent", async () => {
    replies.push(() => json(reply()), () => json({}, 503));
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "How long?{Enter}");
    await screen.findByText("The ABC trek takes 10 days.");
    await user.click(screen.getByRole("button", { name: "Helpful" }));
    expect(await screen.findByRole("button", { name: "Helpful" })).toBeInTheDocument();
  });

  it("shows the limit message from the API", async () => {
    replies.push(() =>
      json(reply({ type: "limit", message: "You've reached today's question limit.", sources: [] })),
    );
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "Again?{Enter}");
    expect(await screen.findByText("You've reached today's question limit.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Helpful" })).not.toBeInTheDocument();
  });

  it("shows a contact message when the API can't be reached", async () => {
    replies.push(() => Promise.reject(new TypeError("Failed to fetch")));
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "Hello?{Enter}");
    expect(await screen.findByText(networkErrorText())).toBeInTheDocument();
    expect(networkErrorText()).toContain(business.contact.whatsapp);
  });

  it("disables sending while a reply is pending and announces it", async () => {
    let release: (r: Response) => void = () => {};
    replies.push(() => new Promise<Response>((resolve) => (release = resolve)));
    const user = setup();
    await user.click(launcher());
    await user.type(input(), "Slow?{Enter}");

    expect(screen.getByRole("status")).toHaveTextContent(/writing a reply/);
    await user.type(input(), "Another");
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();

    await act(async () => release(json(reply())));
    expect(await screen.findByText("The ABC trek takes 10 days.")).toBeInTheDocument();
    expect(chatPosts()).toHaveLength(1);
  });

  it("limits a question to the API's maximum length", async () => {
    const user = setup();
    await user.click(launcher());
    expect(input()).toHaveAttribute("maxLength", String(MAX_QUESTION_CHARS));
    await user.click(input());
    await user.paste("x".repeat(MAX_QUESTION_CHARS - 50));
    expect(screen.getByText(`${MAX_QUESTION_CHARS - 50}/${MAX_QUESTION_CHARS} characters`)).toBeInTheDocument();
  });

  it("lets any page open the chat and ask a question", async () => {
    replies.push(() => json(reply({ message: "From a page button." })));
    const user = setup(<AskButton question="How much does the ABC trek cost?" />);

    await user.click(screen.getByRole("button", { name: "page button" }));

    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(await screen.findByText("From a page button.")).toBeInTheDocument();
    expect(chatPosts()[0]?.body).toMatchObject({ message: "How much does the ABC trek cost?" });
  });

  it("keeps the conversation across a reload and can start over", async () => {
    replies.push(() => json(reply()));
    const user = userEvent.setup();
    const tree = () => (
      <RouterProvider>
        <ChatProvider>{null}</ChatProvider>
      </RouterProvider>
    );
    const first = render(tree());
    await user.click(launcher());
    await user.type(input(), "How long?{Enter}");
    await screen.findByText("The ABC trek takes 10 days.");
    first.unmount();

    render(tree()); // as after a reload: state comes back from sessionStorage
    await user.click(launcher());
    expect(screen.getByText("How long?")).toBeInTheDocument();
    expect(screen.getByText("The ABC trek takes 10 days.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Start over" }));
    expect(screen.queryByText("The ABC trek takes 10 days.")).not.toBeInTheDocument();
    expect(sessionStorage.getItem("yrt.chat.messages")).toBe("[]");
  });
});
