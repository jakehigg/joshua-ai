/**
 * The boot of the app: what paints first, where `/` opens, and which calls a
 * cold open makes.
 *
 * jsdom has no paint, so "painted" here is the moment the shell is in the
 * document. A probe beside the routes says where the router went.
 */

import { render, screen } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import App from "./App";

const SESSION = {
  person: { id: "alex", name: "Alex", role: "member" },
  anonymous: false,
  sections: [
    { key: "wiki", label: "Wiki", path: "/wiki/" },
    { key: "chat", label: "Chat", path: "/chat/alex" },
  ],
  chat_url: "/chat/alex",
  timezone: "America/New_York",
  max_file_bytes: 26214400,
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

/** Where the router stands, beside the routes of the app. */
function Where() {
  return <span data-testid="where">{useLocation().pathname}</span>;
}

function where(): string {
  return screen.getByTestId("where").textContent ?? "";
}

/**
 * Opens the app at `at`. `session` is the answer of `GET /api/v1/session`, or
 * null for a session that never answers, which is the slowest boot call there
 * can be. Every other call answers an empty body, which is enough here.
 */
function openApp(at: string, session: unknown = SESSION) {
  const asked: string[] = [];
  vi.stubGlobal("fetch", (path: string) => {
    asked.push(String(path));
    if (path === "/api/v1/session") {
      return session === null ? new Promise<Response>(() => undefined) : Promise.resolve(json(session));
    }
    return Promise.resolve(json({}));
  });
  render(
    <MemoryRouter initialEntries={[at]}>
      <App />
      <Where />
    </MemoryRouter>,
  );
  return asked;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("a cold open", () => {
  it("paints the shell while the session is still on its way", () => {
    openApp("/wiki/", null);

    expect(document.querySelector(".j-shell")).not.toBeNull();
    expect(document.querySelector("main")).not.toBeNull();
  });

  it("opens the chat at /", async () => {
    openApp("/");

    await vi.waitFor(() => expect(where()).toBe("/chat/alex"));
  });

  it("opens the wiki at / for a person with no chat", async () => {
    openApp("/", { ...SESSION, sections: [{ key: "wiki", label: "Wiki", path: "/wiki/" }] });

    await vi.waitFor(() => expect(where()).toBe("/wiki/"));
  });

  it("asks for no wiki tree on the chat page", async () => {
    const asked = openApp("/chat/alex");

    await vi.waitFor(() => expect(asked).toContain("/api/v1/session"));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(asked.filter((one) => one.startsWith("/api/v1/wiki"))).toEqual([]);
  });
});
