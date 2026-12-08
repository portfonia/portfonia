import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, it } from "vitest";
import { NextIntlClientProvider } from "next-intl";
import { catalogs } from "@/locales";
import type { ThemePreference } from "@/lib/theme";
import { ThemeSwitcher } from "./theme-switcher";

function Harness() {
  const [preference, setPreference] = useState<ThemePreference>("system");
  return <ThemeSwitcher preference={preference} onSelect={setPreference} />;
}

it("911 R3 cycles Follow system -> Dark -> Light -> Follow system from one icon button", async () => {
  const menu = catalogs.en.menu;
  render(<NextIntlClientProvider locale="en" messages={catalogs.en} timeZone="America/New_York"><Harness /></NextIntlClientProvider>);
  const button = screen.getByRole("button");
  expect(button).not.toHaveAttribute("aria-haspopup");
  const user = userEvent.setup();
  const state = () => [button.textContent, button.querySelector("svg")?.getAttribute("class")?.match(/lucide-(monitor|moon|sun)\b/)?.[1]];
  const seen = [state()];
  for (let i = 0; i < 3; i++) {
    await user.click(button);
    seen.push(state());
  }
  expect(seen).toEqual([
    [`${menu.theme}: ${menu.themeSystem}`, "monitor"],
    [`${menu.theme}: ${menu.themeDark}`, "moon"],
    [`${menu.theme}: ${menu.themeLight}`, "sun"],
    [`${menu.theme}: ${menu.themeSystem}`, "monitor"],
  ]);
  expect(screen.queryByRole("menu")).toBeNull();
});
