import { describe, expect, it } from "vitest";
// Read from disk: a CSS import gives no text in the test environment. The
// app has no Node types, so node:fs comes in untyped, as in buildStamp.ts.
const node = (name: string): Promise<any> => import(/* @vite-ignore */ name);
const { readFileSync } = await node("node:fs");
const read = (path: string): string =>
  readFileSync(new URL(path, import.meta.url), "utf8") as string;
const indexCss = read("./index.css");
const viewerCss = read("./viewer.css");
const sharedCss = read("../../joshua_gateway/ui/joshua-ui.css");

describe("the scroll bars", () => {
  it("are asked for with auto, never with scroll", () => {
    for (const css of [sharedCss, indexCss, viewerCss]) {
      expect(css).not.toMatch(/overflow(-x|-y)?\s*:\s*scroll/);
    }
  });

  it("are thin, and their thumb is invisible at rest", () => {
    expect(indexCss).toMatch(/scrollbar-width:\s*thin/);
    expect(indexCss).toMatch(/scrollbar-color:\s*transparent transparent/);
    expect(indexCss).toMatch(/:hover,\s*\*:focus-within\s*\{\s*scrollbar-color:\s*var\(--j-/);
  });

  it("show their thumb on hover and on focus in Chromium and Safari", () => {
    expect(indexCss).toMatch(/::-webkit-scrollbar\s*\{[^}]*width:/);
    expect(indexCss).toMatch(/::-webkit-scrollbar-track[^{]*\{[^}]*background:\s*transparent/);
    expect(indexCss).toMatch(
      /\*:hover::-webkit-scrollbar-thumb,\s*\*:focus-within::-webkit-scrollbar-thumb\s*\{[^}]*background:\s*var\(--j-/,
    );
  });

  it("leaves the composer with no bar until it stops growing", () => {
    expect(indexCss).toMatch(/max-height:\s*calc\(8 \* 1\.5em \+ 18px\);[\s\S]*?overflow-y:\s*hidden/);
  });
});
