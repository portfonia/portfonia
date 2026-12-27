"use client";

import Link from "next/link";
import { useEffect, useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { createClient } from "@/lib/supabase/browser";

const ALLOWED_RESET_AMR_METHODS = new Set(["otp", "magiclink", "recovery"]);

function hasResetAmr(accessToken: string | undefined): boolean {
  if (!accessToken) return false;
  const parts = accessToken.split(".");
  if (parts.length < 2) return false;
  try {
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, "=");
    const payload: unknown = JSON.parse(atob(padded));
    if (!payload || typeof payload !== "object" || !("amr" in payload)) return false;
    const amr = (payload as { amr?: unknown }).amr;
    if (!Array.isArray(amr)) return false;
    return amr.some(
      (entry) =>
        entry &&
        typeof entry === "object" &&
        "method" in entry &&
        typeof (entry as { method?: unknown }).method === "string" &&
        ALLOWED_RESET_AMR_METHODS.has((entry as { method: string }).method),
    );
  } catch {
    return false;
  }
}

export function ResetPasswordForm() {
  const t = useTranslations("auth");
  const router = useRouter();
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [mismatch, setMismatch] = useState(false);
  const [pending, setPending] = useState(false);
  const [success, setSuccess] = useState(false);

  useEffect(() => {
    let active = true;
    const supabase = createClient();
    const checkSession = (token: string | undefined) => {
      if (active) setAllowed(hasResetAmr(token));
    };
    void supabase.auth
      .getSession()
      .then(({ data }) => checkSession(data.session?.access_token))
      .catch(() => checkSession(undefined));
    const subscription = supabase.auth.onAuthStateChange?.((_event, session) => {
      checkSession(session?.access_token);
    });
    return () => {
      active = false;
      subscription?.data?.subscription?.unsubscribe();
    };
  }, []);

  async function handleSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const password = String(form.get("password") ?? "");
    const confirmation = String(form.get("confirm_password") ?? "");

    if (password !== confirmation) {
      setMismatch(true);
      return;
    }
    setMismatch(false);
    setError(null);
    setPending(true);

    const supabase = createClient();
    const { error: updateError } = await supabase.auth.updateUser({ password });

    if (updateError) {
      setPending(false);
      setError(t("resetPasswordFailed"));
      return;
    }
    try {
      await fetch("/api/me/sessions", { method: "DELETE" });
    } catch {
      // Ignore network failure so local sign-out still runs.
    }
    await supabase.auth.signOut({ scope: "local" });
    setPending(false);
    setSuccess(true);
    router.replace("/login");
  }

  if (allowed === null) {
    return null;
  }

  if (!allowed) {
    return (
      <div className="mx-auto flex max-w-sm flex-col items-center gap-3 text-center">
        <p className="text-sm text-foreground/80">{t("resetPasswordNeedEmailLink")}</p>
        <Link href="/forgot-password" className="text-sm underline">
          {t("forgotPasswordLink")}
        </Link>
      </div>
    );
  }

  if (success) {
    return (
      <p className="text-center text-sm text-foreground/80" role="status">
        {t("resetPasswordSuccess")}
      </p>
    );
  }

  return (
    <form onSubmit={handleSubmit} className="mx-auto flex max-w-sm flex-col gap-4">
      <div className="flex flex-col gap-1.5">
        <label htmlFor="password" className="text-sm text-foreground/80">
          {t("passwordLabel")}
        </label>
        <Input
          id="password"
          name="password"
          type="password"
          autoComplete="new-password"
          minLength={8}
          required
        />
      </div>
      <div className="flex flex-col gap-1.5">
        <label htmlFor="confirm-password" className="text-sm text-foreground/80">
          {t("confirmPasswordLabel")}
        </label>
        <Input
          id="confirm-password"
          name="confirm_password"
          type="password"
          autoComplete="new-password"
          minLength={8}
          required
        />
      </div>
      {mismatch ? (
        <p className="text-sm text-destructive" role="alert">
          {t("passwordMismatch")}
        </p>
      ) : error ? (
        <p className="text-sm text-destructive" role="alert">
          {error}
        </p>
      ) : null}
      <Button type="submit" disabled={pending}>
        {pending ? t("resetPasswordSubmitting") : t("resetPasswordSubmit")}
      </Button>
    </form>
  );
}
