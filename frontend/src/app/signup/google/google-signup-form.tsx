"use client";

import { useActionState, useState, type FormEvent } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";

import { useLocale } from "@/app/_components/locale-provider";
import { Button } from "@/components/ui/button";
import { markPendingLogin } from "@/hooks/use-session";
import { settleAuthAction } from "@/lib/settle-auth-action";
import { completeGoogleSignup, type GoogleSignupState } from "./actions";

export function GoogleSignupForm({
  email,
  hasInvite,
  omitInvite,
}: {
  email: string;
  hasInvite: boolean;
  omitInvite: boolean;
}) {
  const t = useTranslations("auth");
  const { locale } = useLocale();
  const [tosError, setTosError] = useState(false);

  async function signupAndDisarmOnError(
    prev: GoogleSignupState | undefined,
    formData: FormData,
  ): Promise<GoogleSignupState | undefined> {
    return settleAuthAction(() => completeGoogleSignup(prev, formData), t("signupThrownError"));
  }

  const [state, formAction, pending] = useActionState<GoogleSignupState | undefined, FormData>(
    signupAndDisarmOnError,
    undefined,
  );

  function handleSubmit(e: FormEvent<HTMLFormElement>) {
    const form = new FormData(e.currentTarget);
    if (form.get("tos_accepted") !== "on") {
      e.preventDefault();
      setTosError(true);
      return;
    }
    setTosError(false);
    markPendingLogin();
  }

  return (
    <div className="mx-auto flex w-full max-w-sm flex-col gap-6">
      <div className="text-center">
        <h1 className="text-2xl font-medium tracking-tight">{t("googleSignupHeading")}</h1>
        <p className="mt-2 text-sm text-muted-foreground">
          {t("googleSignupBody", { email })}
        </p>
      </div>
      <form action={formAction} onSubmit={handleSubmit} className="flex flex-col gap-4">
        <input type="hidden" name="locale" value={locale} />
        {omitInvite && <input type="hidden" name="omit_invite" value="1" />}
        <div className="flex items-center gap-2">
          <input
            id="tos"
            name="tos_accepted"
            type="checkbox"
            className="h-4 w-4 rounded border-input"
          />
          <label htmlFor="tos" className="text-sm text-foreground/80">
            {t("tosLabelPrefix")}
            <Link href="/terms" target="_blank" rel="noopener noreferrer" className="underline">
              {t("tosLabelTerms")}
            </Link>
            {t("tosLabelAnd")}
            <Link href="/privacy" target="_blank" rel="noopener noreferrer" className="underline">
              {t("tosLabelPrivacy")}
            </Link>
            {t("tosLabelSuffix")}
          </label>
        </div>
        {hasInvite && !omitInvite && state?.rejected && (
          <Link href="/signup/google?without_invite=1" className="text-sm underline">
            {t("signupWithoutInvite")}
          </Link>
        )}
        {tosError ? (
          <p className="text-sm text-destructive" role="alert">
            {t("tosRequired")}
          </p>
        ) : state?.error ? (
          <p className="text-sm text-destructive" role="alert">
            {state.error}
          </p>
        ) : null}
        <Button type="submit" disabled={pending}>
          {pending ? t("signingUp") : t("signupButton")}
        </Button>
      </form>
    </div>
  );
}
