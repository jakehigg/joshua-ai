import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import WikiTree, { Tree, isPage } from "./WikiTree";
import type { TreeNode } from "./treeSource";

function page(title: string, rel: string): TreeNode {
  return { title, rel, url: `/wiki/${rel}`, count: 0, children: [] };
}

function folder(title: string, rel: string, children: TreeNode[], count: number): TreeNode {
  return { title, rel, url: `/wiki/${rel}/`, count, children };
}

/** The root as the route answers it: each folder named and counted, with no
 * child of its own. */
const ROOT: TreeNode = {
  title: "wiki",
  rel: "",
  url: "/wiki/",
  count: 5,
  children: [
    page("Home", "Home.md"),
    folder("Recipes", "recipes", [], 1),
    { title: "journal", rel: "journal", url: "/journal", count: 7, children: [] },
    page("Loose", "loose-page.md"),
  ],
};

/** The folder of `recipes`, which the tree reads when that block opens. */
const RECIPES = folder("Recipes", "recipes", [page("Ponzu Sauce", "recipes/ponzu-sauce.md")], 1);

function json(body: unknown): Response {
  return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
}

/** The tree route: the root, then one answer per folder that opens. */
function stubTree(bodies: Record<string, TreeNode>) {
  const fetchMock = vi.fn((path: string) => {
    const query = String(path).split("?")[1] ?? "";
    const rel = new URLSearchParams(query).get("path") ?? "";
    const body = bodies[rel];
    return Promise.resolve(
      body === undefined ? json({ error: "not found" }) : json(body),
    );
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

/** Opens a `details` block, as a tap on its summary does in a browser. */
function openBlock(summary: HTMLElement): void {
  const block = summary.closest("details") as HTMLDetailsElement;
  act(() => {
    block.open = true;
    block.dispatchEvent(new Event("toggle"));
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the tree of the wiki", () => {
  it("shows the front page first, then each folder, then the loose pages", () => {
    stubTree({ recipes: RECIPES });

    render(<Tree root={ROOT} />);

    expect(screen.getByText("the front page")).toBeDefined();
    expect(screen.getByText("Home").getAttribute("href")).toEqual("/wiki/Home.md");
    expect(screen.getByText("Recipes").getAttribute("href")).toEqual("/wiki/recipes/");
    expect(screen.getByText("other pages")).toBeDefined();
    expect(screen.getByText("Loose")).toBeDefined();
  });

  it("shows the journal as one link with its pages counted", () => {
    stubTree({ recipes: RECIPES });

    render(<Tree root={ROOT} />);

    expect(screen.getByText("journal").getAttribute("href")).toEqual("/journal");
    expect(screen.getByText("7 pages")).toBeDefined();
  });

  it("opens a small folder of the root and closes the shipped docs", () => {
    const docs = folder("joshua-docs", "joshua-docs", [], 3);
    stubTree({ recipes: RECIPES, "joshua-docs": docs });

    render(<Tree root={{ ...ROOT, children: [ROOT.children[1]!, docs] }} />);

    const blocks = document.querySelectorAll("details");
    expect(blocks[0]?.hasAttribute("open")).toBe(true);
    expect(blocks[1]?.hasAttribute("open")).toBe(false);
  });

  it("closes a folder that holds more pages than the limit", () => {
    const big = folder("Big", "big", [], 40);
    stubTree({ big });

    render(<Tree root={{ ...ROOT, children: [big] }} />);

    expect(document.querySelector("details")?.hasAttribute("open")).toBe(false);
  });

  it("says there is nothing yet for a wiki with no page", () => {
    render(<Tree root={{ title: "wiki", rel: "", url: "/wiki/", count: 0, children: [] }} />);

    expect(screen.getByText("nothing yet.")).toBeDefined();
  });

  it("knows a page from a folder", () => {
    expect(isPage(page("Home", "Home.md"))).toBe(true);
    expect(isPage(folder("Recipes", "recipes", [], 1))).toBe(false);
  });
});

describe("the tree that reads the viewer", () => {
  it("reads the root of the tree and draws it", async () => {
    const fetchMock = stubTree({ "": ROOT, recipes: RECIPES });

    render(<WikiTree />);

    expect(await screen.findByText("Recipes")).toBeDefined();
    expect(fetchMock.mock.calls[0]?.[0]).toEqual("/api/v1/wiki/tree");
  });

  it("reads one folder when its block opens, and then no more", async () => {
    const fetchMock = stubTree({ "": { ...ROOT, children: [folder("Big", "big", [], 40)] }, big: folder("Big", "big", [page("One", "big/one.md")], 40) });

    render(<WikiTree />);

    const summary = await screen.findByText("Big");
    expect(screen.queryByText("One")).toBeNull();

    openBlock(summary);

    expect(await screen.findByText("One")).toBeDefined();
    const asked = fetchMock.mock.calls.map((call) => String(call[0]));
    expect(asked).toEqual(["/api/v1/wiki/tree", "/api/v1/wiki/tree?path=big"]);

    // The folder keeps what it read: closing it and opening it asks nothing.
    openBlock(summary);
    expect(fetchMock.mock.calls.length).toEqual(2);
  });

  it("says what went wrong when the viewer refuses", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ error: "no wiki" }), {
          status: 403,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );

    render(<WikiTree />);

    expect(await screen.findByText("no wiki")).toBeDefined();
  });

  it("keeps the refusal of one folder in that folder", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((path: string) =>
        Promise.resolve(
          String(path).includes("path=")
            ? new Response(JSON.stringify({ error: "that folder is gone" }), {
                status: 404,
                headers: { "Content-Type": "application/json" },
              })
            : json({ ...ROOT, children: [folder("Big", "big", [], 40)] }),
        ),
      ),
    );

    render(<WikiTree />);

    openBlock(await screen.findByText("Big"));

    expect(await screen.findByText("that folder is gone")).toBeDefined();
    // The rest of the tree is still there.
    expect(screen.getByText("Big").getAttribute("href")).toEqual("/wiki/big/");
  });
});
