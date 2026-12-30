"use client";

import { useTranslations } from "next-intl";

import { useNewsFlash } from "./use-news-flash";

export function NewsFlashControl({
  initialEnabled,
}: {
  initialEnabled: boolean;
}) {
  const t = useTranslations("profile");
  const newsFlash = useNewsFlash(initialEnabled);

  return (
    <div className="flex flex-col gap-1.5">
      <label className="flex cursor-pointer items-center gap-2 text-sm select-none">
        <input
          type="checkbox"
          checked={newsFlash.enabled}
          disabled={newsFlash.pending}
          onChange={() => void newsFlash.handleToggle()}
          className="size-4 rounded border-input accent-primary"
        />
        <span className="text-foreground/80">{t("newsFlashLabel")}</span>
      </label>
      <p className="text-xs text-muted-foreground">{t("newsFlashDescription")}</p>
      {newsFlash.error && (
        <p className="text-sm text-destructive" role="alert">
          {newsFlash.error}
        </p>
      )}
    </div>
  );
}
