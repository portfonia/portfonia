"use server";

import { cookies, headers } from "next/headers";
import { redirect } from "next/navigation";

import {
  GOOGLE_PENDING_COOKIE,
  isGoogleSignInEnabled,
  parseGooglePendingCookie,
} from "@/lib/google-auth";
import { createClient } from "@/lib/supabase/server";
import { catalogs, DEFAULT_LOCALE, isLocale, type Locale } from "@/locales";

const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";

export interface GoogleSignupState {
  error: string | null;
  rejected?: boolean;
}

const UI_LOCALE_TO_BACKEND_LOCALE: Record<Locale, "en" | "zh" | "zh-Hant"> = {
  en: "en",
  es: "en",
  "zh-Hans": "zh",
  "zh-Hant": "zh-Hant",
};

function resolveLocale(raw: string): Locale {
  return isLocale(raw) ? raw : DEFAULT_LOCALE;
}

async function googleSignupHeaders(): Promise<Record<string, string>> {
  const incoming = await headers();
  const out: Record<string, string> = { "Content-Type": "application/json" };
  const xff = incoming.get("x-forwarded-for");
  const realIp = incoming.get("x-real-ip");
  const ua = incoming.get("user-agent");
  const vid = incoming.get("x-portfonia-visitor-id");
  if (xff) out["X-Forwarded-For"] = xff;
  if (realIp) out["X-Real-IP"] = realIp;
  if (ua) out["User-Agent"] = ua;
  if (vid) out["X-Portfonia-Visitor-Id"] = vid;
  return out;
}

export async function completeGoogleSignup(
  _prevState: GoogleSignupState | undefined,
  formData: FormData,
): Promise<GoogleSignupState | undefined> {
  const uiLocale = resolveLocale(String(formData.get("locale") ?? ""));
  const auth = catalogs[uiLocale].auth;

  if (!isGoogleSignInEnabled()) {
    return { error: auth.googleFailed };
  }

  const cookieStore = await cookies();
  const pending = parseGooglePendingCookie(cookieStore.get(GOOGLE_PENDING_COOKIE)?.value);
  if (!pending) {
    return { error: auth.googleSignupExpired };
  }

  const tosAccepted = formData.get("tos_accepted") === "on";
  if (!tosAccepted) {
    return { error: auth.tosRequired };
  }

  const omitInvite = formData.get("omit_invite") === "1";
  const inviteToken = omitInvite ? undefined : pending.invite?.trim() || undefined;

  const res = await fetch(`${BACKEND_URL}/auth/google/signup`, {
    method: "POST",
    headers: await googleSignupHeaders(),
    body: JSON.stringify({
      id_token: pending.id_token,
      nonce: pending.nonce,
      tos_accepted: true,
      locale: UI_LOCALE_TO_BACKEND_LOCALE[uiLocale],
      ...(inviteToken ? { invite_token: inviteToken } : {}),
    }),
  });

  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = typeof body?.detail === "string" ? body.detail : null;
    if (res.status === 400 && detail === "google_failed") {
      cookieStore.delete(GOOGLE_PENDING_COOKIE);
      return { error: auth.googleSignupExpired };
    }
    if (res.status === 400) {
      return { error: auth.signupRejected, rejected: true };
    }
    if (res.status === 409 && detail === "google_email_unverified") {
      cookieStore.delete(GOOGLE_PENDING_COOKIE);
      return { error: auth.googleEmailUnverified };
    }
    if (res.status === 429) {
      return { error: detail ?? auth.tooManyAttempts };
    }
    if (res.status === 503) {
      return { error: detail ?? auth.temporarilyUnavailable };
    }
    return { error: detail ?? auth.signupThrownError };
  }

  cookieStore.delete(GOOGLE_PENDING_COOKIE);

  const supabase = await createClient();
  const { error } = await supabase.auth.signInWithIdToken({
    provider: "google",
    token: pending.id_token,
    nonce: pending.nonce,
  });
  if (error) {
    redirect("/login?google=failed");
  }

  redirect("/questionnaire?onboarding=1");
}
