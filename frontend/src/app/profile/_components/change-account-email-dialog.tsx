"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { useTranslations } from "next-intl";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { EmailDelivery } from "@/lib/api";
import { createClient, createPasskeyCheckClient } from "@/lib/supabase/browser";

const EMAIL_RE = /^[^\s@]+@[^\s@.,;<>():"']+(\.[^\s@.,;<>():"']+)+$/;

export function ChangeAccountEmailDialog({
  emailDelivery,
}: {
  emailDelivery: EmailDelivery;
}) {
  const t = useTranslations("profile");
  const tAuth = useTranslations("auth");
  const router = useRouter();

  const [open, setOpen] = useState(false);
  const [newEmail, setNewEmail] = useState("");
  const [password, setPassword] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [hasPasskeys, setHasPasskeys] = useState(false);

  const trimmed = newEmail.trim();
  const isSwap =
    emailDelivery.backup_email !== null &&
    emailDelivery.backup_email_status === "verified" &&
    trimmed.toLowerCase() === emailDelivery.backup_email.trim().toLowerCase();

  function reset() {
    setOpen(false);
    setNewEmail("");
    setPassword("");
    setError(null);
    setHasPasskeys(false);
  }

  async function start() {
    if (pending) return;
    setNewEmail("");
    setPassword("");
    setError(null);
    setOpen(true);
    if (typeof window !== "undefined" && typeof window.PublicKeyCredential !== "undefined") {
      try {
        const { data, error: listError } = await createClient().auth.passkey.list();
        setHasPasskeys(!listError && Array.isArray(data) && data.length > 0);
      } catch {
        setHasPasskeys(false);
      }
    } else {
      setHasPasskeys(false);
    }
  }

  async function submitChange(payload: {
    email: string;
    password?: string;
    passkey_token?: string;
  }) {
    const response = await fetch("/api/me/account-email", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (response.ok) {
      reset();
      router.refresh();
      return;
    }
    let detail: unknown = null;
    try {
      const data: unknown = await response.json();
      detail = data && typeof data === "object" && "detail" in data ? data.detail : null;
    } catch {
      detail = null;
    }
    if (response.status === 422 && detail === "invalid_email") {
      setError(t("invalidEmailError"));
    } else if (response.status === 422 && detail === "same_as_account") {
      setError(t("changeEmailSame"));
    } else if (response.status === 409 && detail === "email_unavailable") {
      setError(t("changeEmailUnavailable"));
    } else if (response.status === 403 && detail === "password_incorrect") {
      setError(t("deleteAccountPasswordIncorrect"));
    } else if (response.status === 403 && detail === "passkey_invalid") {
      setError(t("deleteAccountPasskeyInvalid"));
    } else if (response.status === 429 && detail === "resend_too_soon") {
      setError(t("emailVerificationResendTooSoon"));
    } else if (response.status === 429) {
      setError(tAuth("tooManyAttempts"));
    } else if (response.status === 503) {
      setError(t("emailVerificationResendUnavailable"));
    } else {
      setError(t("changeEmailError"));
    }
  }

  async function confirmWithPassword() {
    if (pending || !trimmed || !password) return;
    if (!EMAIL_RE.test(trimmed)) {
      setError(t("invalidEmailError"));
      return;
    }
    setPending(true);
    setError(null);
    try {
      await submitChange({ email: trimmed, password });
    } catch {
      setError(t("changeEmailError"));
    } finally {
      setPending(false);
    }
  }

  async function confirmWithPasskey() {
    if (pending || !trimmed) return;
    if (!EMAIL_RE.test(trimmed)) {
      setError(t("invalidEmailError"));
      return;
    }
    setPending(true);
    setError(null);
    const checkClient = createPasskeyCheckClient();
    let signedIn = false;
    try {
      const { data, error: passkeyError } = await checkClient.auth.signInWithPasskey();
      const accessToken = data?.session?.access_token;
      if (passkeyError || !accessToken) {
        setError(t("deleteAccountPasskeyInvalid"));
        return;
      }
      signedIn = true;
      await submitChange({ email: trimmed, passkey_token: accessToken });
    } catch {
      setError(signedIn ? t("changeEmailError") : t("deleteAccountPasskeyInvalid"));
    } finally {
      if (signedIn) {
        try {
          await checkClient.auth.signOut({ scope: "local" });
        } catch {
          // Ignore check-client sign-out failure.
        }
      }
      setPending(false);
    }
  }

  return (
    <>
      <Button variant="outline" size="sm" disabled={pending} onClick={() => void start()}>
        {t("changeEmailButton")}
      </Button>
      <AlertDialog
        open={open}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && !pending) reset();
        }}
      >
        <AlertDialogContent className="max-h-[90dvh] overflow-y-auto sm:max-w-lg">
          <AlertDialogHeader>
            <AlertDialogTitle>{t("changeEmailTitle")}</AlertDialogTitle>
            <AlertDialogDescription data-testid="change-email-mode-note">
              {isSwap ? t("changeEmailSwapBody") : t("changeEmailVerifyBody")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <div className="space-y-2">
            <label htmlFor="change-account-email-new" className="text-sm font-medium">
              {t("changeEmailNewLabel")}
            </label>
            <Input
              id="change-account-email-new"
              type="email"
              autoComplete="email"
              value={newEmail}
              disabled={pending}
              onChange={(event) => setNewEmail(event.target.value)}
            />
          </div>
          <div className="space-y-2">
            <label htmlFor="change-account-email-password" className="text-sm font-medium">
              {tAuth("passwordLabel")}
            </label>
            <Input
              id="change-account-email-password"
              type="password"
              autoComplete="current-password"
              value={password}
              disabled={pending}
              onChange={(event) => setPassword(event.target.value)}
            />
            {hasPasskeys && (
              <Button
                type="button"
                variant="outline"
                disabled={pending || !trimmed}
                onClick={() => void confirmWithPasskey()}
              >
                {t("deleteAccountUsePasskey")}
              </Button>
            )}
          </div>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <AlertDialogFooter>
            <AlertDialogCancel disabled={pending} onClick={reset}>
              {t("subscriptionDismiss")}
            </AlertDialogCancel>
            <Button
              disabled={pending || !trimmed || !password}
              onClick={() => void confirmWithPassword()}
            >
              {t("changeEmailSubmit")}
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
