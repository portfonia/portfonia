"use client";

import { useTranslations } from "next-intl";

import { EMAIL_SECTION_KEYS, type EmailSectionKey } from "@/lib/api";
import { useEmailSections } from "./use-email-sections";

export function EmailSectionsControl({
  initialSections,
}: {
  initialSections: EmailSectionKey[];
}) {
  const t = useTranslations("profile");
  const emailSections = useEmailSections(initialSections);

  return (
    <div className="flex flex-col gap-2">
      <span className="text-sm text-foreground/80">{t("emailSectionsLabel")}</span>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        {EMAIL_SECTION_KEYS.map((key) => (
          <label
            key={key}
            className="flex cursor-pointer items-center gap-2 text-sm select-none"
          >
            <input
              type="checkbox"
              checked={emailSections.sections.includes(key)}
              disabled={emailSections.pending}
              onChange={() => void emailSections.handleToggle(key)}
              className="size-4 rounded border-input accent-primary"
            />
            <span>{t(`emailSections.${key}`)}</span>
          </label>
        ))}
      </div>
      {emailSections.sections.length === 0 && (
        <p className="text-sm text-muted-foreground">{t("emailSectionsAllOff")}</p>
      )}
      {emailSections.error && (
        <p className="text-sm text-destructive" role="alert">
          {emailSections.error}
        </p>
      )}
    </div>
  );
}
