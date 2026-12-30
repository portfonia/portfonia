import { describe, expect, it } from "vitest";

import {
  classifyCrawler,
  classifyReferrer,
  extractVisitorIdFromCookieHeader,
  isValidVisitorId,
  normalizePublicPath,
} from "./public-activity";

describe("public-activity helpers (#973)", () => {
  it("classifies SEO monitor crawler families and ignores normal browsers", () => {
    expect(classifyCrawler("Mozilla/5.0 (compatible; Googlebot/2.1)")).toBe("Googlebot");
    expect(classifyCrawler("GPTBot/1.0")).toBe("GPTBot");
    expect(classifyCrawler("OAI-SearchBot/1.0")).toBe("OAI-SearchBot");
    expect(classifyCrawler("Mozilla/5.0 Chrome/130")).toBeNull();
  });

  it("classifies search, AI and direct/own-host referrers without keeping raw URLs", () => {
    expect(classifyReferrer("https://www.google.com/search?q=portfonia", "portfonia.com")).toBe(
      "Google",
    );
    expect(classifyReferrer("https://chatgpt.com/c/123", "portfonia.com")).toBe("ChatGPT");
    expect(classifyReferrer("https://perplexity.ai/search?q=x", "portfonia.com")).toBe(
      "Perplexity",
    );
    expect(classifyReferrer("https://portfonia.com/pricing?x=1", "portfonia.com")).toBeNull();
    expect(classifyReferrer("https://news.ycombinator.com/item?id=1", "portfonia.com")).toBe(
      "Other",
    );
    expect(classifyReferrer(null, "portfonia.com")).toBeNull();
  });

  it("normalizes locale prefixes and trailing slashes for public paths", () => {
    expect(normalizePublicPath("/zh-Hans/signup/")).toBe("/signup");
    expect(normalizePublicPath("/es/pricing")).toBe("/pricing");
    expect(normalizePublicPath("/zh-Hant")).toBe("/");
    expect(normalizePublicPath("/")).toBe("/");
  });

  it("validates and extracts the visitor cookie value", () => {
    const valid = "11111111-2222-3333-4444-555555555555";
    expect(isValidVisitorId(valid)).toBe(true);
    expect(isValidVisitorId("short")).toBe(false);
    expect(isValidVisitorId("bad value with spaces")).toBe(false);
    expect(extractVisitorIdFromCookieHeader(`a=1; pf_vid=${valid}; b=2`)).toBe(valid);
    expect(extractVisitorIdFromCookieHeader("a=1; pf_vid=bad")).toBeNull();
  });
});
