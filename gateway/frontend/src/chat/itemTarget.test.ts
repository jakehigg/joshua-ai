import { describe, expect, it } from "vitest";
import type { WorkspaceItem } from "../api/workspaces";
import { isImageItem, itemTarget } from "./itemTarget";

function item(over: Partial<WorkspaceItem>): WorkspaceItem {
  return {
    id: "i",
    kind: "link",
    ref: "x",
    title: "T",
    url: null,
    added_by: "tool:x",
    pinned: false,
    seen: true,
    ...over,
  };
}

describe("itemTarget", () => {
  it("opens a document by its ref, with or without .md or .html", () => {
    for (const ref of ["documents/alex/garden-plan.md", "documents/alex/garden-plan"]) {
      expect(itemTarget(item({ kind: "document", ref }))).toEqual({
        type: "document",
        artifact: {
          path: "documents/alex/garden-plan.md",
          slug: "garden-plan",
          url: "/documents/alex/garden-plan",
        },
      });
    }
  });

  it("keeps the .html of an artifact ref", () => {
    expect(itemTarget(item({ kind: "artifact", ref: "documents/alex/garden-plan-mockup.html", url: "/documents/alex/garden-plan-mockup" }))).toEqual({
      type: "document",
      artifact: {
        path: "documents/alex/garden-plan-mockup.html",
        slug: "garden-plan-mockup",
        url: "/documents/alex/garden-plan-mockup",
      },
    });
  });

  it("opens a document of any kind, because the path decides", () => {
    for (const kind of ["document", "artifact", "plan", "task", "link", "note"]) {
      expect(itemTarget(item({ kind, ref: "documents/jake/port-plan.md", url: null })), kind).toEqual({
        type: "document",
        artifact: {
          path: "documents/jake/port-plan.md",
          slug: "port-plan",
          url: "/documents/jake/port-plan",
        },
      });
    }
  });

  it("opens a document of any kind by its url alone", () => {
    for (const kind of ["plan", "task", "link"]) {
      expect(itemTarget(item({ kind, ref: "odd", url: "/documents/jake/port-plan" })), kind).toMatchObject({
        type: "document",
        artifact: { url: "/documents/jake/port-plan" },
      });
    }
  });

  it("opens a document by its url when the ref says nothing", () => {
    const target = itemTarget(item({ kind: "artifact", ref: "odd", url: "/documents/alex/garden-plan" }));
    expect(target?.type).toBe("document");
  });

  it("frames a wiki page from its ref, with or without the wiki root", () => {
    for (const ref of ["wiki/recipes/turkey.md", "recipes/turkey.md"]) {
      expect(itemTarget(item({ kind: "wiki", ref, title: "Turkey", url: null }))).toEqual({
        type: "page",
        page: { url: "/wiki/recipes/turkey.md", title: "Turkey", kindLabel: "Wiki page" },
      });
    }
  });

  it("frames another viewer path as a page", () => {
    expect(itemTarget(item({ kind: "wiki", ref: "w", title: "Menu", url: "/wiki/menu.md" }))).toEqual({
      type: "page",
      page: { url: "/wiki/menu.md", title: "Menu", kindLabel: "Wiki page" },
    });
    expect(itemTarget(item({ kind: "assignment", ref: "7", url: null }))).toMatchObject({
      type: "page",
      page: { url: "/assignments/7" },
    });
  });

  it("shows a card with an external button for an http(s) url", () => {
    expect(itemTarget(item({ kind: "pr", ref: "r", title: "Fix", url: "https://github.com/a/b/pull/1" }))).toEqual({
      type: "card",
      card: {
        title: "Fix",
        kindLabel: "Pull request",
        address: "https://github.com/a/b/pull/1",
        external: "https://github.com/a/b/pull/1",
      },
    });
  });

  it("shows a card for an item with no url and no viewer page", () => {
    expect(itemTarget(item({ kind: "tasks_project", ref: "trip-plan", title: "Trip" }))).toEqual({
      type: "card",
      card: { title: "Trip", kindLabel: "Task project", address: "trip-plan", external: null },
    });
  });

  it("gives no target for an unsafe url", () => {
    expect(itemTarget(item({ url: "javascript:alert(1)" }))).toBeNull();
    expect(itemTarget(item({ url: "//evil.test/x" }))).toBeNull();
  });
});

describe("a photo item", () => {
  const url = "/api/v1/files/wiki/attachments/2026/11/garden.jpg";

  it("opens as an image in the panel", () => {
    expect(itemTarget(item({ kind: "file", ref: "wiki/attachments/2026/11/garden.jpg", title: "Garden bed", url }))).toEqual({
      type: "image",
      image: { url, title: "Garden bed" },
    });
    expect(isImageItem(item({ kind: "file", ref: "x.PNG", url }))).toBe(true);
  });

  it("is not an image without a viewer path, or for another kind, or another file type", () => {
    expect(isImageItem(item({ kind: "file", ref: "a.jpg", url: null }))).toBe(false);
    expect(isImageItem(item({ kind: "file", ref: "a.jpg", url: "https://x.test/a.jpg" }))).toBe(false);
    expect(isImageItem(item({ kind: "link", ref: "a.jpg", url }))).toBe(false);
    expect(isImageItem(item({ kind: "file", ref: "bill.pdf", url: "/api/v1/files/wiki/bill.pdf" }))).toBe(false);
  });
});
