"use client";

import { useState, useSyncExternalStore } from "react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";

const STORAGE_KEY = "portfonia:install-hint-dismissed";

const listeners = new Set<() => void>();

function subscribe(callback: () => void): () => void {
  listeners.add(callback);
  window.addEventListener("storage", callback);
  return () => {
    listeners.delete(callback);
    window.removeEventListener("storage", callback);
  };
}

function getSnapshot(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function getServerSnapshot(): boolean {
  return true;
}

export function InstallHint() {
  const t = useTranslations("portfolio.installHint");
  const storedDismissed = useSyncExternalStore(subscribe, getSnapshot, getServerSnapshot);
  const [dismissedLocally, setDismissedLocally] = useState(false);

  if (storedDismissed || dismissedLocally) {
    return null;
  }

  const handleDismiss = () => {
    try {
      window.localStorage.setItem(STORAGE_KEY, "1");
    } catch {
      // Storage unavailable; still hide for the current page view.
    }
    setDismissedLocally(true);
    listeners.forEach((listener) => listener());
  };

  return (
    <div className="hidden [@media(pointer:coarse)_and_(display-mode:browser)]:block rounded-lg border border-border bg-muted px-4 py-3 text-sm">
      <div className="flex items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <p className="font-medium">{t("title")}</p>
          <p className="text-muted-foreground">{t("ios")}</p>
          <p className="text-muted-foreground">{t("android")}</p>
          <p className="text-muted-foreground">{t("signIn")}</p>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={handleDismiss}>
          {t("dismiss")}
        </Button>
      </div>
    </div>
  );
}
