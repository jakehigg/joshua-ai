import { describe, expect, it } from "vitest";
import { fileSize } from "./fileSize";

describe("the size on a chip", () => {
  it("is bytes, whole kilobytes, or one decimal of a megabyte", () => {
    expect(fileSize(0)).toBe("0 B");
    expect(fileSize(940)).toBe("940 B");
    expect(fileSize(1024)).toBe("1 KB");
    expect(fileSize(325_632)).toBe("318 KB");
    expect(fileSize(3 * 1024 * 1024)).toBe("3.0 MB");
    expect(fileSize(9_961_472)).toBe("9.5 MB");
  });

  it("says nothing for a size that is not a size", () => {
    expect(fileSize(-1)).toBe("");
    expect(fileSize(Number.NaN)).toBe("");
  });
});
