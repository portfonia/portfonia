import { SITE_URL } from "@/lib/seo";

export const GOOGLE_FLOW_COOKIE = "pf_google_flow";
export const GOOGLE_PENDING_COOKIE = "pf_google_pending";
export const GOOGLE_COOKIE_MAX_AGE = 600;

export const GOOGLE_COOKIE_OPTIONS = {
  httpOnly: true,
  secure: true,
  sameSite: "lax" as const,
  maxAge: GOOGLE_COOKIE_MAX_AGE,
  path: "/",
};

export interface GoogleFlowCookie {
  state: string;
  nonce: string;
  intent: "signin";
  next?: string;
  remember?: boolean;
  invite?: string;
  locale?: string;
}

export interface GooglePendingCookie {
  id_token: string;
  nonce: string;
  email: string;
  invite?: string;
  locale?: string;
}

export function googleClientId(): string | null {
  const value = process.env.GOOGLE_CLIENT_ID?.trim();
  return value ? value : null;
}

export function isGoogleSignInEnabled(): boolean {
  return googleClientId() !== null;
}

export function googleRedirectUri(): string {
  return `${SITE_URL}/auth/google/callback`;
}

export function parseGoogleFlowCookie(raw: string | undefined): GoogleFlowCookie | null {
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    const obj = parsed as Record<string, unknown>;
    if (
      typeof obj.state !== "string" ||
      !obj.state ||
      typeof obj.nonce !== "string" ||
      !obj.nonce ||
      obj.intent !== "signin"
    ) {
      return null;
    }
    return {
      state: obj.state,
      nonce: obj.nonce,
      intent: "signin",
      next: typeof obj.next === "string" ? obj.next : undefined,
      remember: obj.remember === true,
      invite: typeof obj.invite === "string" ? obj.invite : undefined,
      locale: typeof obj.locale === "string" ? obj.locale : undefined,
    };
  } catch {
    return null;
  }
}

export function parseGooglePendingCookie(raw: string | undefined): GooglePendingCookie | null {
  if (!raw) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    const obj = parsed as Record<string, unknown>;
    if (
      typeof obj.id_token !== "string" ||
      !obj.id_token ||
      typeof obj.nonce !== "string" ||
      !obj.nonce ||
      typeof obj.email !== "string" ||
      !obj.email
    ) {
      return null;
    }
    return {
      id_token: obj.id_token,
      nonce: obj.nonce,
      email: obj.email,
      invite: typeof obj.invite === "string" ? obj.invite : undefined,
      locale: typeof obj.locale === "string" ? obj.locale : undefined,
    };
  } catch {
    return null;
  }
}

export type GoogleErrorCatalogKey =
  | "googleCancelled"
  | "googleFailed"
  | "googleEmailUnverified"
  | "googleOtherAccount"
  | "googleConnectInProfile";

const GOOGLE_ERROR_CODE_TO_KEY: Record<string, GoogleErrorCatalogKey> = {
  cancelled: "googleCancelled",
  failed: "googleFailed",
  google_email_unverified: "googleEmailUnverified",
  google_other_account: "googleOtherAccount",
  google_connect_in_profile: "googleConnectInProfile",
};

export function googleErrorKey(code: string | undefined): GoogleErrorCatalogKey | null {
  if (!code) return null;
  return GOOGLE_ERROR_CODE_TO_KEY[code] ?? null;
}

export function buildGoogleStartHref(params: {
  next?: string;
  remember?: boolean;
  invite?: string;
  locale?: string;
}): string {
  const sp = new URLSearchParams();
  sp.set("intent", "signin");
  if (params.next) sp.set("next", params.next);
  if (params.remember) sp.set("remember", "1");
  if (params.invite) sp.set("invite", params.invite);
  if (params.locale) sp.set("locale", params.locale);
  return `/auth/google/start?${sp.toString()}`;
}
