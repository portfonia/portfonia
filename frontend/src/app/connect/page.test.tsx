// @vitest-environment node
import { describe, expect, it, vi } from "vitest";

vi.mock("./connect-body", () => ({ ConnectBody: () => null }));

import nextConfig from "../../../next.config";
import { metadata } from "./page";

describe("927 /connect metadata and headers", () => {
  it("is not indexed", () => {
    expect(metadata.robots).toMatchObject({ index: false });
  });

  it("sends Content-Security-Policy: frame-ancestors 'none' for /connect", async () => {
    expect(nextConfig.headers).toBeDefined();
    const rules = await nextConfig.headers!();
    const connectRule = rules.find((rule) => rule.source === "/connect");
    expect(connectRule).toBeDefined();
    expect(connectRule?.headers).toContainEqual({
      key: "Content-Security-Policy",
      value: "frame-ancestors 'none'",
    });
  });
});
