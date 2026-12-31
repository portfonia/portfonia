"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { useTranslations } from "next-intl";

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  ApiError,
  addBackupEmail,
  removeBackupEmail,
  selectEmailRecipient,
  type BackupEmailStatus,
  type EmailDelivery,
  type PendingEmailVerification,
} from "@/lib/api";
import { useVerificationResend } from "./use-verification-resend";
import { useVerificationSend } from "./use-verification-send";

const EMAIL_RE = /^[^\s@]+@[^\s@.,;<>():"']+(\.[^\s@.,;<>():"']+)+$/;

function backupStatusKey(status: BackupEmailStatus): string {
  switch (status) {
    case "verified":
      return "emailStatusVerified";
    case "pending":
      return "emailStatusPending";
    case "undeliverable":
      return "emailStatusUndeliverable";
    default:
      return "emailStatusUnverified";
  }
}

export function EmailRecipientSection({
  emailDelivery,
  pendingVerifications,
}: {
  emailDelivery: EmailDelivery;
  pendingVerifications: PendingEmailVerification[];
}) {
  const t = useTranslations("profile");
  const router = useRouter();
  const accountSend = useVerificationSend();
  const accountResend = useVerificationResend();

  const [backupInput, setBackupInput] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmRemoveOpen, setConfirmRemoveOpen] = useState(false);

  const accountActionable = pendingVerifications.find(
    (v) => v.purpose === "account_email" && v.email === emailDelivery.account_email,
  );

  function mapError(err: unknown): string {
    if (err instanceof ApiError) {
      if (err.message === "invalid_email") return t("invalidEmailError");
      if (err.message === "same_as_account") return t("backupEmailSameAsAccount");
      if (err.message === "backup_email_exists") return t("backupEmailExists");
      if (err.status === 429) return t("emailVerificationResendTooSoon");
      if (err.status === 503) return t("emailVerificationResendUnavailable");
    }
    return t("emailRecipientError");
  }

  async function handleSelect(recipient: "account" | "backup") {
    setPending(true);
    setError(null);
    try {
      await selectEmailRecipient(recipient);
      router.refresh();
    } catch (err) {
      setError(mapError(err));
    } finally {
      setPending(false);
    }
  }

  async function handleAddBackup(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const trimmed = backupInput.trim();
    if (!EMAIL_RE.test(trimmed)) {
      setError(t("invalidEmailError"));
      return;
    }
    setPending(true);
    setError(null);
    try {
      await addBackupEmail(trimmed);
      setBackupInput("");
      router.refresh();
    } catch (err) {
      setError(mapError(err));
    } finally {
      setPending(false);
    }
  }

  async function handleResendBackup() {
    if (!emailDelivery.backup_email) return;
    setPending(true);
    setError(null);
    try {
      await addBackupEmail(emailDelivery.backup_email);
      router.refresh();
    } catch (err) {
      setError(mapError(err));
    } finally {
      setPending(false);
    }
  }

  async function handleRemoveBackup(confirm: boolean) {
    setConfirmRemoveOpen(false);
    setPending(true);
    setError(null);
    try {
      await removeBackupEmail(confirm);
      router.refresh();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.message === "confirmation_required") {
        setConfirmRemoveOpen(true);
      } else {
        setError(mapError(err));
      }
    } finally {
      setPending(false);
    }
  }

  const combinedError = error ?? accountSend.error ?? accountResend.error;
  const accountBusy = accountSend.pendingPurpose !== null || accountResend.pendingId !== null;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-0.5">
        <span className="text-sm font-medium text-foreground">{t("receivingEmailHeading")}</span>
        <span className="text-xs text-muted-foreground">{t("receivingEmailDescription")}</span>
      </div>

      {emailDelivery.paused && (
        <p className="rounded-md border border-border bg-muted/40 px-3 py-2 text-xs text-foreground">
          {t("emailPausedNotice")}
        </p>
      )}

      <div role="radiogroup" aria-label={t("receivingEmailHeading")} className="flex flex-col gap-3">
        <div className="flex flex-col gap-1.5 rounded-md border border-border p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="email-recipient"
                value="account"
                checked={emailDelivery.recipient === "account"}
                disabled={!emailDelivery.account_email_verified || pending}
                onChange={() => void handleSelect("account")}
              />
              <span className="font-medium">{t("accountEmailGroup")}</span>
            </label>
            <Badge variant={emailDelivery.account_email_verified ? "secondary" : "outline"}>
              {emailDelivery.account_email_verified
                ? t("emailStatusVerified")
                : t("emailStatusUnverified")}
            </Badge>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2 pl-6">
            <span className="break-all text-sm">{emailDelivery.account_email}</span>
            {!emailDelivery.account_email_verified && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={accountBusy || pending}
                onClick={() => {
                  if (accountActionable) {
                    void accountResend.handleResend(accountActionable.id);
                  } else {
                    void accountSend.handleSend("account_email");
                  }
                }}
              >
                {accountBusy
                  ? t("emailVerificationResending")
                  : accountActionable
                    ? t("resendBackupButton")
                    : t("sendVerificationButton")}
              </Button>
            )}
          </div>
        </div>

        <div className="flex flex-col gap-1.5 rounded-md border border-border p-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="flex items-center gap-2 text-sm">
              <input
                type="radio"
                name="email-recipient"
                value="backup"
                checked={emailDelivery.recipient === "backup"}
                disabled={emailDelivery.backup_email_status !== "verified" || pending}
                onChange={() => void handleSelect("backup")}
              />
              <span className="font-medium">{t("backupEmailGroup")}</span>
            </label>
            {emailDelivery.backup_email != null && (
              <Badge
                variant={emailDelivery.backup_email_status === "verified" ? "secondary" : "outline"}
              >
                {t(backupStatusKey(emailDelivery.backup_email_status))}
              </Badge>
            )}
          </div>

          {emailDelivery.backup_email == null ? (
            <form
              noValidate
              onSubmit={(event) => void handleAddBackup(event)}
              className="flex flex-wrap items-center gap-2 pl-6"
            >
              <Input
                type="email"
                aria-label={t("backupEmailGroup")}
                value={backupInput}
                disabled={pending}
                onChange={(event) => setBackupInput(event.target.value)}
                className="min-w-48 flex-1"
              />
              <Button type="submit" variant="outline" size="sm" disabled={pending}>
                {t("sendVerificationButton")}
              </Button>
            </form>
          ) : (
            <div className="flex flex-wrap items-center justify-between gap-2 pl-6">
              <span className="break-all text-sm">{emailDelivery.backup_email}</span>
              <div className="flex flex-wrap items-center gap-2">
                {emailDelivery.backup_email_status !== "verified" && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={pending}
                    onClick={() => void handleResendBackup()}
                  >
                    {t("resendBackupButton")}
                  </Button>
                )}
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={pending}
                  onClick={() => void handleRemoveBackup(false)}
                >
                  {t("removeBackupButton")}
                </Button>
              </div>
            </div>
          )}
        </div>
      </div>

      {combinedError && (
        <p className="text-sm text-destructive" role="alert">
          {combinedError}
        </p>
      )}

      <AlertDialog open={confirmRemoveOpen} onOpenChange={setConfirmRemoveOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("removeBackupConfirmTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("removeBackupConfirmBody")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("removeBackupConfirmCancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={() => void handleRemoveBackup(true)}>
              {t("removeBackupConfirmAction")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
