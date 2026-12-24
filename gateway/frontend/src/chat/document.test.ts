import { describe, expect, it } from "vitest";
import { documentAt } from "./document";

describe("documentAt", () => {
  it("takes the slug and the viewer page of a document path", () => {
    expect(documentAt("documents/sam/pumpkin-soup.md")).toEqual({
      path: "documents/sam/pumpkin-soup.md",
      slug: "pumpkin-soup",
      url: "/documents/sam/pumpkin-soup",
    });
    expect(documentAt("\ndocuments/sam/notes.md\n")?.slug).toBe("notes");
  });

  it("takes an .html artifact and keeps its extension", () => {
    expect(documentAt("documents/alex/garden-plan-mockup.html")).toEqual({
      path: "documents/alex/garden-plan-mockup.html",
      slug: "garden-plan-mockup",
      url: "/documents/alex/garden-plan-mockup",
    });
  });

  it("takes an address of the viewer, with a query or a fragment", () => {
    for (const text of [
      "/documents/sam/notes",
      "documents/sam/notes",
      "/documents/sam/notes?embed=1",
      "/documents/sam/notes#L4",
    ]) {
      expect(documentAt(text), text).toEqual({
        path: "documents/sam/notes.md",
        slug: "notes",
        url: "/documents/sam/notes",
      });
    }
  });

  it("gives null for anything that is not one such path", () => {
    for (const bad of [
      "",
      "   ",
      "notes.md",
      "documents/notes.md",
      "documents/sam/sub/notes.md",
      "wiki/sam/notes.md",
      "documents//notes.md",
      "documents/sam/.md",
      "documents/../sam/notes.md",
      "documents/sam/my notes.md",
      "documents/sam/a.md\ndocuments/sam/b.md",
      '{"path": "documents/sam/notes.md"}',
      "https://elsewhere.test/documents/sam/notes.md",
    ]) {
      expect(documentAt(bad), bad).toBeNull();
    }
  });
});
