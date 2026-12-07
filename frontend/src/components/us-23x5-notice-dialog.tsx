"use client";

import { useId, useState } from "react";
import { useTranslations } from "next-intl";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";

export const US_23X5_NOTICE_STORAGE_PREFIX =
  "portfonia:notice-dismissed:us-23x5-trading-2026-12:";

function storageKeyFor(email: string): string {
  return `${US_23X5_NOTICE_STORAGE_PREFIX}${email.trim().toLowerCase()}`;
}

function isDismissedInStorage(key: string): boolean {
  if (typeof window === "undefined") return true;
  try {
    return window.localStorage.getItem(key) === "1";
  } catch {
    return false;
  }
}

function saveDismissalInStorage(key: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(key, "1");
  } catch {
    // Restricted storage degrades to session-only dismissal.
  }
}

function Us23x5NoticeDialogInner({ storageKey }: { storageKey: string }) {
  const t = useTranslations("us23x5Notice");
  const checkboxId = useId();
  const [open, setOpen] = useState(() => !isDismissedInStorage(storageKey));
  const [dontShowAgain, setDontShowAgain] = useState(false);

  function handleClose() {
    if (dontShowAgain) {
      saveDismissalInStorage(storageKey);
    }
    setOpen(false);
  }

  return (
    <AlertDialog
      open={open}
      onOpenChange={(nextOpen) => {
        if (!nextOpen) handleClose();
      }}
    >
      <AlertDialogContent className="flex max-h-[85vh] flex-col data-[size=default]:max-w-[calc(100vw-2rem)] data-[size=default]:sm:max-w-xl">
        <AlertDialogHeader className="shrink-0">
          <AlertDialogTitle>{t("title")}</AlertDialogTitle>
          <AlertDialogDescription>{t("greeting")}</AlertDialogDescription>
        </AlertDialogHeader>

        <div className="min-h-0 space-y-3 overflow-y-auto pr-1 text-sm leading-relaxed text-foreground/90">
          <p>{t("opening")}</p>
          <p>{t("decision")}</p>
          <p>{t("bridge")}</p>

          <div className="space-y-1">
            <h3 className="font-medium text-foreground">{t("section1Title")}</h3>
            <p>{t("section1Body")}</p>
          </div>

          <div className="space-y-1.5">
            <h3 className="font-medium text-foreground">{t("section2Title")}</h3>
            <p>{t("section2Intro")}</p>
            <ul className="list-disc space-y-1 pl-5">
              <li>{t("section2Bullet1")}</li>
              <li>{t("section2Bullet2")}</li>
            </ul>
          </div>

          <div className="space-y-1">
            <h3 className="font-medium text-foreground">{t("section3Title")}</h3>
            <p>{t("section3Body")}</p>
          </div>

          <p>{t("closing")}</p>
          <p className="text-right text-xs text-muted-foreground">{t("signOff")}</p>
        </div>

        <AlertDialogFooter className="shrink-0 flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <label
            htmlFor={checkboxId}
            className="flex cursor-pointer items-center gap-2 text-sm text-muted-foreground select-none"
          >
            <input
              id={checkboxId}
              type="checkbox"
              checked={dontShowAgain}
              onChange={(event) => setDontShowAgain(event.target.checked)}
              className="size-4 rounded border-input accent-primary"
            />
            <span>{t("dontShowAgain")}</span>
          </label>
          <AlertDialogAction onClick={handleClose}>{t("acknowledge")}</AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

export function Us23x5NoticeDialog({ email }: { email: string }) {
  const storageKey = storageKeyFor(email);
  return <Us23x5NoticeDialogInner key={storageKey} storageKey={storageKey} />;
}
