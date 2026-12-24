import { Children, isValidElement, type ReactNode } from "react";
import { beforeEach, expect, it, vi } from "vitest";
import { catalogs, type Locale } from "@/locales";

const captured = vi.hoisted(() => ({ element: null as ReactNode }));
vi.mock("@/lib/og-font", () => ({ loadOgFonts: vi.fn(async () => []) }));
vi.mock("next/og", () => ({ ImageResponse: class extends Response {
  constructor(element: ReactNode, options: { width: number; height: number }) {
    captured.element = element;
    super(JSON.stringify({ width: options.width, height: options.height }), { headers: { "Content-Type": "image/png" } });
  }
} }));
import { GET, dynamic, dynamicParams, generateStaticParams } from "./route";
import { loadOgFonts } from "@/lib/og-font";

function strings(node: ReactNode): string[] {
  return Children.toArray(node).flatMap((child) => {
    if (typeof child === "string" || typeof child === "number") return [String(child)];
    return isValidElement<{ children?: ReactNode }>(child) ? strings(child.props.children) : [];
  });
}
const get = (locale: string) => GET(new Request(`https://portfonia.com/og/${locale}/share`), { params: Promise.resolve({ locale }) });
beforeEach(() => vi.clearAllMocks());

it("#936 prerenders exactly four share images and rejects unknown locales", async () => {
  expect(dynamic).toBe("force-static"); expect(dynamicParams).toBe(false);
  expect(generateStaticParams()).toEqual([{ locale: "en" }, { locale: "es" }, { locale: "zh-Hans" }, { locale: "zh-Hant" }]);
  expect((await get("invalid")).status).toBe(404);
  expect(loadOgFonts).not.toHaveBeenCalled();
});

it.each(["en", "es", "zh-Hans", "zh-Hant"] as Locale[])("#936 shows only the brand, headline and three values in %s", async (locale) => {
  const response = await get(locale);
  expect(response.headers.get("content-type")).toBe("image/png");
  expect(await response.json()).toEqual({ width: 1200, height: 630 });
  const { common, seo: { og } } = catalogs[locale];
  const rendered = strings(captured.element);
  expect(rendered.join("")).toBe([common.brandName, og.headline, og.share.agent, og.share.news, og.share.risk].join(""));
  const [calledLocale, text] = vi.mocked(loadOgFonts).mock.calls[0];
  expect(calledLocale).toBe(locale);
  for (const value of rendered) expect(text).toContain(value);
});
