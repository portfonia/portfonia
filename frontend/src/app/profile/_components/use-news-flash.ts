"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { useTranslations } from "next-intl";

import { updateNewsFlash } from "@/lib/api";

export function useNewsFlash(initialEnabled: boolean) {
  const t = useTranslations("profile");
  const router = useRouter();
  const [enabled, setEnabled] = useState<boolean>(() => initialEnabled);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleToggle() {
    const next = !enabled;
    setPending(true);
    setError(null);
    try {
      const res = await updateNewsFlash(next);
      setEnabled(res.news_flash_enabled);
      router.refresh();
    } catch {
      setError(t("newsFlashError"));
    } finally {
      setPending(false);
    }
  }

  return { enabled, pending, error, handleToggle };
}
