"use server";

import { redirect } from "next/navigation";

import { safeNext } from "@/lib/safe-next";
import { forwardedClientHeaders } from "@/lib/server-api";
import { createClient } from "@/lib/supabase/server";
import { catalogs, DEFAULT_LOCALE, isLocale } from "@/locales";

const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";

export interface LoginState {
  error: string | null;
}

// Server Actions have no request-scoped locale (no URL-based i18n routing —
// see src/locales/README.md); the client form submits its current locale
// state as a plain hidden field instead (login-form.tsx).
function resolveLocale(formData: FormData) {
  const raw = String(formData.get("locale") ?? "");
  return isLocale(raw) ? raw : DEFAULT_LOCALE;
}

export async function login(
  _prevState: LoginState | undefined,
  formData: FormData,
): Promise<LoginState | undefined> {
  const email = String(formData.get("email") ?? "").trim();
  const password = String(formData.get("password") ?? "");
  const auth = catalogs[resolveLocale(formData)].auth;

  if (!email || !password) {
    return { error: auth.errorMissingCredentials };
  }

  const supabase = await createClient();
  const { data, error } = await supabase.auth.signInWithPassword({ email, password });
  if (error) {
    // Never surface the Auth provider's own error text (e.g. "invalid_grant")
    // to the client — it can distinguish "no such account" from "wrong
    // password" for an attacker probing emails.
    return { error: auth.errorInvalidCredentials };
  }

  const remember = Boolean(formData.get("remember"));
  if (remember && data?.session?.access_token) {
    try {
      const clientHeaders = await forwardedClientHeaders();
      await fetch(`${BACKEND_URL}/me/sessions/current/remember`, {
        method: "POST",
        headers: {
          ...clientHeaders,
          authorization: `Bearer ${data.session.access_token}`,
        },
      });
    } catch {
      // If remembering fails, sign-in still succeeds with the normal limits.
    }
  }

  // Issue #586: /login only ever serves returning users — signup
  // redirects straight to /questionnaire?onboarding=1 and never passes
  // through this action — so there is still no /me round trip and no
  // new-vs-returning branch. Issue #828 returns to a safe requested page,
  // defaulting to /portfolio. Interrupted onboarding is still resumed from
  // Profile's gap cards in edit mode.
  redirect(safeNext(formData.get("next")));
}
