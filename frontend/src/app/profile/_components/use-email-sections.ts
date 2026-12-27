"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { useTranslations } from "next-intl";

import {
  EMAIL_SECTION_KEYS,
  updateEmailSections,
  type EmailSectionKey,
} from "@/lib/api";

export function useEmailSections(initialSections: EmailSectionKey[]) {
  const t = useTranslations("profile");
  const router = useRouter();
  const [sections, setSections] = useState<EmailSectionKey[]>(() => initialSections);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleToggle(key: EmailSectionKey) {
    const nextSet = new Set(sections);
    if (nextSet.has(key)) {
      nextSet.delete(key);
    } else {
      nextSet.add(key);
    }
    const next = EMAIL_SECTION_KEYS.filter((k) => nextSet.has(k));

    setPending(true);
    setError(null);
    try {
      const res = await updateEmailSections(next);
      setSections(res.email_sections);
      router.refresh();
    } catch {
      setError(t("emailSectionsError"));
    } finally {
      setPending(false);
    }
  }

  return { sections, pending, error, handleToggle };
}
