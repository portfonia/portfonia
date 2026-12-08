"use client";

import { Monitor, Moon, Sun } from "lucide-react";
import { useTranslations } from "next-intl";
import type { ThemePreference } from "@/lib/theme";

type ThemeProps = { preference: ThemePreference; onSelect: (next: ThemePreference) => void };
// Issue #911: one icon button cycles Follow system -> Dark -> Light -> Follow system.
const OPTIONS = {
  system: { key: "themeSystem", Icon: Monitor, next: "dark" },
  dark: { key: "themeDark", Icon: Moon, next: "light" },
  light: { key: "themeLight", Icon: Sun, next: "system" },
} as const;

export function ThemeSwitcher({ preference, onSelect }: ThemeProps) {
  const t = useTranslations("menu");
  const { key, Icon, next } = OPTIONS[preference];
  return (
    <button
      type="button"
      onClick={() => onSelect(next)}
      className="inline-flex shrink-0 items-center justify-center rounded-lg bg-primary px-2.5 py-2 text-sm font-semibold text-primary-foreground transition-all outline-none select-none focus-visible:border-ring focus-visible:ring-3 focus-visible:ring-ring/50"
    >
      <Icon aria-hidden="true" className="size-4" />
      <span className="sr-only">{t("theme")}: {t(key)}</span>
    </button>
  );
}
