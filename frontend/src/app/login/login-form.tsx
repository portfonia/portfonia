"use client";

import { useActionState, useState, useSyncExternalStore } from "react";
import Link from "next/link";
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
import { GoogleSignInButton } from "@/components/google-sign-in-button";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { useLocale } from "@/app/_components/locale-provider";
import { markPendingLogin } from "@/hooks/use-session";
import { googleErrorKey } from "@/lib/google-auth";
import { safeNext } from "@/lib/safe-next";
import { settleAuthAction } from "@/lib/settle-auth-action";
import { createClient } from "@/lib/supabase/browser";
import { login, type LoginState } from "./actions";

const subscribeNoop = () => () => {};
const getPasskeySupport = () =>
  typeof window !== "undefined" && typeof window.PublicKeyCredential !== "undefined";
const getServerPasskeySupport = () => true;

export function LoginForm({
  next,
  googleEnabled = false,
  googleCode,
}: {
  next?: string;
  googleEnabled?: boolean;
  googleCode?: string;
}) {
  const t = useTranslations("auth");
  const { locale } = useLocale();
  const [remember, setRemember] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const passkeySupported = useSyncExternalStore(
    subscribeNoop,
    getPasskeySupport,
    getServerPasskeySupport,
  );
  const [passkeyPending, setPasskeyPending] = useState(false);
  const [passkeyError, setPasskeyError] = useState<string | null>(null);
  const googleErrorCatalogKey = googleErrorKey(googleCode);
  const googleError = googleErrorCatalogKey ? t(googleErrorCatalogKey) : null;

  async function loginAndDisarmOnError(
    prev: LoginState | undefined,
    formData: FormData,
  ): Promise<LoginState | undefined> {
    setPasskeyError(null);
    return settleAuthAction(() => login(prev, formData), t("signinThrownError"));
  }

  const [state, formAction, pending] = useActionState<LoginState | undefined, FormData>(
    loginAndDisarmOnError,
    undefined,
  );

  const busy = pending || passkeyPending;

  async function handlePasskeySignIn() {
    if (busy) return;
    setPasskeyError(null);
    setPasskeyPending(true);
    try {
      const { data, error } = await createClient().auth.signInWithPasskey();
      if (error || !data?.session) {
        setPasskeyError(t("passkeyError"));
        setPasskeyPending(false);
        return;
      }
      if (remember) {
        try {
          await fetch("/api/me/sessions/current/remember", { method: "POST" });
        } catch {
          // Ignore remember failure so sign-in still completes.
        }
      }
      window.location.assign(safeNext(next));
    } catch {
      setPasskeyError(t("passkeyError"));
      setPasskeyPending(false);
    }
  }

  return (
    <form
      action={formAction}
      onSubmit={() => markPendingLogin()}
      className="mx-auto flex max-w-sm flex-col gap-4"
    >
      {/* The login Server Action has no other way to know the visitor's
          selected locale (no URL-based routing — see src/locales/README.md),
          so the client-only locale state rides along as a plain form field. */}
      <input type="hidden" name="locale" value={locale} />
      <input type="hidden" name="next" value={next ?? ""} />
      <label className="flex items-center gap-2 text-sm text-foreground/80">
        <input
          type="checkbox"
          name="remember"
          value="1"
          checked={remember}
          onChange={(e) => {
            if (e.target.checked) {
              setDialogOpen(true);
            } else {
              setRemember(false);
            }
          }}
        />
        <span>{t("rememberLabel")}</span>
      </label>
      <AlertDialog open={dialogOpen} onOpenChange={setDialogOpen}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>{t("rememberDialogTitle")}</AlertDialogTitle>
            <AlertDialogDescription>{t("rememberDialogBody")}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("rememberDialogCancel")}</AlertDialogCancel>
            <AlertDialogAction
              onClick={() => {
                setRemember(true);
                setDialogOpen(false);
              }}
            >
              {t("rememberDialogConfirm")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      {passkeySupported && (
        <>
          <Button
            type="button"
            disabled={busy}
            onClick={() => void handlePasskeySignIn()}
          >
            {t("passkeyButton")}
          </Button>
          {passkeyError && (
            <p className="text-sm text-destructive" role="alert">
              {passkeyError}
            </p>
          )}
        </>
      )}
      {googleEnabled && (
        <GoogleSignInButton next={next} remember={remember} locale={locale} />
      )}
      {googleError && (
        <p className="text-sm text-destructive" role="alert">
          {googleError}
        </p>
      )}
      {(passkeySupported || googleEnabled) && (
        <div className="flex items-center gap-3 text-xs text-muted-foreground">
          <span className="h-px flex-1 bg-border" aria-hidden="true" />
          <span>{t("orUseEmail")}</span>
          <span className="h-px flex-1 bg-border" aria-hidden="true" />
        </div>
      )}
      <div className="flex flex-col gap-1.5">
        <label htmlFor="email" className="text-sm text-foreground/80">
          {t("emailLabel")}
        </label>
        <Input id="email" name="email" type="email" autoComplete="email" required />
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="password" className="text-sm text-foreground/80">
          {t("passwordLabel")}
        </label>
        <Input
          id="password"
          name="password"
          type="password"
          autoComplete="current-password"
          required
        />
      </div>
      {!passkeyError && state?.error && (
        <p className="text-sm text-destructive" role="alert">
          {state.error}
        </p>
      )}
      <Button type="submit" variant="outline" disabled={busy}>
        {pending ? t("loggingIn") : t("loginButton")}
      </Button>
      <Link href="/forgot-password" className="text-center text-xs text-muted-foreground underline">
        {t("forgotPasswordLink")}
      </Link>
      <p className="text-center text-xs text-muted-foreground">
        {t("signupHint")}<Link href="/signup" className="underline">{t("signupLink")}</Link>
      </p>
    </form>
  );
}
