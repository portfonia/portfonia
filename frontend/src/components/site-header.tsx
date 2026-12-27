"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useTranslations } from "next-intl";

import { splitLocalePrefix } from "@/lib/seo";
import { useLocalizedHref } from "@/app/_components/locale-provider";
import { GetStartedMenu } from "@/components/get-started-menu";
import { useThemePreference } from "@/hooks/use-theme-preference";
import { ThemeSwitcher } from "@/components/theme-switcher";
import { LocaleSwitcher } from "@/components/locale-switcher";

export function SiteHeader() {
  const { preference, setPreference } = useThemePreference();
  const pathname = usePathname();
  const href = useLocalizedHref();
  const isHome = splitLocalePrefix(pathname).path === "/";
  const tCommon = useTranslations("common");

  // One bar shape on every route (issue #207 R1): brand + language + theme + menu.
  // The locale switcher used to be home-only because messages.ts had no zh
  // map — now that every route reads the same catalog (issue #209), it
  // shows everywhere. Issue #350 item 4: LocaleSwitcher replaces the plain
  // native <select> with the same Base UI Menu styling as GetStartedMenu.
  return (
    <header className="sticky top-4 z-20 flex justify-center px-4">
      <nav className="flex w-full max-w-4xl items-center justify-between gap-2 rounded-full border border-border bg-card/70 px-3 py-3 backdrop-blur-md sm:gap-4 sm:px-5">
        <Link href={isHome ? "#top" : href("/")} className="inline-flex items-center gap-2 font-serif text-lg tracking-tight">
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img src="/icon-192.png" alt="" aria-hidden="true" className="size-7 shrink-0 rounded-md" />
          <span className="sr-only sm:not-sr-only">{tCommon("brandName")}</span>
        </Link>
        <div className="flex min-w-0 items-center gap-2 sm:gap-4">
          <ThemeSwitcher preference={preference} onSelect={setPreference} />
          <LocaleSwitcher />
          <GetStartedMenu />
        </div>
      </nav>
    </header>
  );
}
