"use client";

import Link from "next/link";
import { useEffect, useState, useSyncExternalStore } from "react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { createClient } from "@/lib/supabase/browser";

const STORAGE_KEY = "portfonia:passkey-hint-dismissed";

function subscribe(): () => void {
  return () => {};
}

function getDismissedSnapshot(): boolean {
  try {
    return window.localStorage.getItem(STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function getServerDismissedSnapshot(): boolean {
  return true;
}

function getPasskeySupport(): boolean {
  return typeof window !== "undefined" && typeof window.PublicKeyCredential !== "undefined";
}

function getServerPasskeySupport(): boolean {
  return false;
}

export function PasskeyHint() {
  const t = useTranslations("portfolio.passkeyHint");
  const storedDismissed = useSyncExternalStore(
    subscribe,
    getDismissedSnapshot,
    getServerDismissedSnapshot,
  );
  const passkeySupported = useSyncExternalStore(
    subscribe,
    getPasskeySupport,
    getServerPasskeySupport,
  );
  const [dismissedLocally, setDismissedLocally] = useState(false);
  const [showHint, setShowHint] = useState(false);

  const eligible = passkeySupported && !storedDismissed && !dismissedLocally;

  useEffect(() => {
    if (!eligible) return;
    let cancelled = false;
    void (async () => {
      try {
        const { data, error } = await createClient().auth.passkey.list();
        if (!cancelled && !error && Array.isArray(data) && data.length === 0) {
          setShowHint(true);
        }
      } catch {
        // Render nothing on error.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [eligible]);

  if (!eligible || !showHint) {
    return null;
  }

  const handleDismiss = () => {
    try {
      window.localStorage.setItem(STORAGE_KEY, "1");
    } catch {
      // Storage unavailable; still hide for the current page view.
    }
    setDismissedLocally(true);
  };

  return (
    <div className="rounded-lg border border-border bg-muted px-4 py-3 text-sm">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <p className="font-medium">{t("title")}</p>
          <p className="text-muted-foreground">{t("body")}</p>
        </div>
        <div className="flex items-center gap-2">
          <Button size="sm" render={<Link href="/profile#passkeys" />}>
            {t("add")}
          </Button>
          <Button type="button" variant="outline" size="sm" onClick={handleDismiss}>
            {t("dismiss")}
          </Button>
        </div>
      </div>
    </div>
  );
}
