import { readFile } from "node:fs/promises";
import path from "node:path";
import { describe, expect, it } from "vitest";

import manifest from "./manifest";

function pngDimensions(buf: Buffer): { width: number; height: number } {
  // PNG signature is 8 bytes, followed by IHDR chunk (4-byte length, 4-byte "IHDR", 4-byte width, 4-byte height).
  expect(buf.subarray(0, 8).toString("hex")).toBe("89504e470d0a1a0a");
  expect(buf.subarray(12, 16).toString("ascii")).toBe("IHDR");
  return {
    width: buf.readUInt32BE(16),
    height: buf.readUInt32BE(20),
  };
}

describe("manifest (#943)", () => {
  it("returns standalone manifest with /portfolio start_url and matching PNG icons", async () => {
    const data = manifest();
    expect(data.display).toBe("standalone");
    expect(data.start_url).toBe("/portfolio");
    expect(data.icons).toBeDefined();
    expect(data.icons).toHaveLength(4);

    const combos = data.icons!.map((icon) => `${icon.sizes}:${icon.purpose}`);
    expect(combos).toEqual(
      expect.arrayContaining([
        "192x192:any",
        "192x192:maskable",
        "512x512:any",
        "512x512:maskable",
      ]),
    );

    const publicDir = path.join(process.cwd(), "public");
    for (const icon of data.icons!) {
      expect(icon.type).toBe("image/png");
      const filePath = path.join(publicDir, icon.src.replace(/^\//, ""));
      const buf = await readFile(filePath);
      const { width, height } = pngDimensions(buf);
      expect(`${width}x${height}`).toBe(icon.sizes);
    }
  });
});
