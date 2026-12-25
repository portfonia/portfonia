import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { catalogs, LOCALES } from "@/locales";
import { LocaleProvider } from "../_components/locale-provider";
import { AboutBody } from "./about-body";
it.each(LOCALES.map(({ value }) => value))("944 renders every %s section and question as a heading, with localized public links", (locale) => {
  render(<LocaleProvider routeLocale={locale}><AboutBody /></LocaleProvider>);
  const { sections, faq, cta } = catalogs[locale].about;
  expect(screen.getAllByRole("heading", { level: 2 }).map((h) => h.textContent)).toEqual([...sections.map((s) => s.heading), faq.heading]);
  expect(screen.getAllByRole("heading", { level: 3 }).map((h) => h.textContent)).toEqual(faq.items.map((item) => item.q));
  for (const item of faq.items) expect(screen.getByText(item.a)).toBeInTheDocument();
  const prefix = locale === "en" ? "" : `/${locale}`;
  expect(screen.getByRole("link", { name: cta.signup })).toHaveAttribute("href", "/signup");
  expect(screen.getByRole("link", { name: cta.pricing })).toHaveAttribute("href", `${prefix}/pricing`);
});

it("917 the English Languages section names Spanish", () => {
  expect(catalogs.en.about.sections.at(-1)?.body.join(" ")).toContain("Spanish");
});


it("renders crawlable language choices on About", () => {
  window.history.replaceState(null, "", "/zh-Hans/about");
  const { container } = render(<LocaleProvider routeLocale="zh-Hans"><AboutBody /></LocaleProvider>);
  expect(container.querySelector('a[href="/zh-Hant/about"]')).not.toBeNull();
  window.history.replaceState(null, "", "/");
});
