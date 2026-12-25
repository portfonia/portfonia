import { expect, it, vi } from "vitest";
import { catalogs, type Locale } from "@/locales";
const route = vi.hoisted(() => ({ locale: "en" as Locale }));
vi.mock("@/lib/seo-server", () => ({ getRouteLocale: async () => route.locale }));
vi.mock("./agent-body", () => ({ AgentBody: () => null }));
import { generateMetadata } from "./page";

it.each([["en", "https://portfonia.com/agent"], ["zh-Hant", "https://portfonia.com/zh-Hant/agent"]] as const)("944 the Agent page has its own %s metadata and canonical", async (locale, canonical) => {
  route.locale = locale;
  const metadata = await generateMetadata();
  expect(metadata.alternates?.canonical).toBe(canonical);
  expect(metadata.title).toBe(catalogs[locale].seo.pages.agent.title);
});
