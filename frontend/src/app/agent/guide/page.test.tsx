import { cleanup, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { catalogs, type Locale } from "@/locales";
const route = vi.hoisted(() => ({ locale: "en" as Locale }));
vi.mock("@/lib/seo-server", () => ({ getRouteLocale: async () => route.locale }));
import GuidePage from "./page";

it("775/921/927 guests see the complete pipeline guide with the MCP section and everyday prompts in all four locales", async () => {
  for (const locale of ["en", "es", "zh-Hans", "zh-Hant"] as const) {
    route.locale = locale;
    const view = render(await GuidePage());
    const copy = catalogs[locale].agentGuide;
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(copy.title);
    const headings = screen.getAllByRole("heading", { level: 2 });
    expect(headings.map(h => h.textContent)).toEqual([
      copy.whatHeading,
      copy.connectHeading,
      copy.howHeading,
      copy.dailyHeading,
      copy.runHeading,
      copy.limitsHeading,
      copy.effectHeading,
    ]);
    expect(screen.getByText("https://api.portfonia.com/mcp")).toBeInTheDocument();
    for (const text of [copy.what, copy.connectBody, copy.how, copy.dailyIntro, copy.dailyRule, copy.effect]) {
      expect(screen.getByText(text)).toBeInTheDocument();
    }
    const dailySection = headings[3].closest("section");
    expect(dailySection).not.toBeNull();
    const dailyItems = within(dailySection!).getAllByRole("listitem");
    expect(dailyItems).toHaveLength(3);
    for (const prompt of copy.dailyPrompts) {
      expect(within(dailySection!).getByText(prompt, { exact: false })).toBeInTheDocument();
    }
    expect(view.container.querySelectorAll("a")).toHaveLength(0);
    expect(view.container.querySelectorAll("form, input")).toHaveLength(0);
    expect(view.container.querySelectorAll("code")).toHaveLength(1);
    cleanup();
  }
});
