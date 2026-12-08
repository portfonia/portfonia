import { describe, expect, it } from "vitest";

import { SEO_PAGES, type SeoPageKey } from "@/lib/seo";

import { catalogs } from "./index";

// Issue #909: every public page's meta description stays in the range search
// engines display in full. Latin-script locales count characters; Chinese
// locales count characters too, but a Chinese character carries far more
// meaning, so their range is lower.
const RANGES = {
  en: [120, 160],
  es: [120, 160],
  "zh-Hans": [60, 80],
  "zh-Hant": [60, 80],
} as const;

describe("SEO meta descriptions", () => {
  for (const [locale, [min, max]] of Object.entries(RANGES) as [keyof typeof RANGES, readonly [number, number]][]) {
    for (const page of Object.keys(SEO_PAGES) as SeoPageKey[]) {
      it(`${locale} ${page} is ${min}-${max} characters`, () => {
        const description = catalogs[locale].seo.pages[page].description;
        const length = Array.from(description).length;
        expect(length, description).toBeGreaterThanOrEqual(min);
        expect(length, description).toBeLessThanOrEqual(max);
      });
    }
  }
});
