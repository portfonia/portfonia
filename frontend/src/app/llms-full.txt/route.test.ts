import { describe, expect, it } from "vitest";
import { GET } from "./route";

describe("issue #912 /llms-full.txt route", () => {
  it("returns plain text built from the agent docs", async () => {
    const res = await GET();
    expect(res.status).toBe(200);
    expect(res.headers.get("content-type")).toBe("text/plain; charset=utf-8");
    expect(await res.text()).toContain("# Portfonia");
  });
});
