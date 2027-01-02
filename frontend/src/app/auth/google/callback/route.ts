import { timingSafeEqual } from "node:crypto";
import { createServerClient } from "@supabase/ssr";
import { NextResponse, type NextRequest } from "next/server";

import {
  GOOGLE_COOKIE_OPTIONS,
  GOOGLE_FLOW_COOKIE,
  GOOGLE_PENDING_COOKIE,
  googleClientId,
  parseGoogleFlowCookie,
  type GooglePendingCookie,
} from "@/lib/google-auth";
import { safeNext } from "@/lib/safe-next";
import { SITE_URL } from "@/lib/seo";
import { supabasePublicEnv } from "@/lib/supabase/env";

const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";

const FORWARDED_GOOGLE_ERRORS = new Set([
  "google_email_unverified",
  "google_other_account",
  "google_connect_in_profile",
]);

function statesMatch(a: string, b: string): boolean {
  const bufA = Buffer.from(a);
  const bufB = Buffer.from(b);
  return bufA.length === bufB.length && timingSafeEqual(bufA, bufB);
}

function redirectClearingFlow(path: string): NextResponse {
  const res = NextResponse.redirect(new URL(path, SITE_URL));
  res.cookies.set(GOOGLE_FLOW_COOKIE, "", { ...GOOGLE_COOKIE_OPTIONS, maxAge: 0 });
  return res;
}

function clientHeadersFromRequest(request: NextRequest): Record<string, string> {
  const out: Record<string, string> = {};
  const xff = request.headers.get("x-forwarded-for");
  const realIp = request.headers.get("x-real-ip");
  const ua = request.headers.get("user-agent");
  const vid = request.headers.get("x-portfonia-visitor-id");
  if (xff) out["X-Forwarded-For"] = xff;
  if (realIp) out["X-Real-IP"] = realIp;
  if (ua) out["User-Agent"] = ua;
  if (vid) out["X-Portfonia-Visitor-Id"] = vid;
  return out;
}

export async function GET(request: NextRequest): Promise<NextResponse> {
  if (!googleClientId()) {
    return new NextResponse(null, { status: 404 });
  }

  const sp = request.nextUrl.searchParams;
  const googleError = sp.get("error");
  if (googleError) {
    return redirectClearingFlow(
      googleError === "access_denied" ? "/login?google=cancelled" : "/login?google=failed",
    );
  }

  const flow = parseGoogleFlowCookie(request.cookies.get(GOOGLE_FLOW_COOKIE)?.value);
  const state = sp.get("state");
  const code = sp.get("code");
  if (!flow || !state || !code || !statesMatch(flow.state, state)) {
    return redirectClearingFlow("/login?google=failed");
  }

  const forwardedHeaders = clientHeadersFromRequest(request);
  let backendRes: Response;
  try {
    backendRes = await fetch(`${BACKEND_URL}/auth/google`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...forwardedHeaders },
      cache: "no-store",
      body: JSON.stringify({ code, nonce: flow.nonce, intent: "signin" }),
    });
  } catch {
    return redirectClearingFlow("/login?google=failed");
  }

  if (!backendRes.ok) {
    const errBody = (await backendRes.json().catch(() => null)) as { detail?: unknown } | null;
    const detail = typeof errBody?.detail === "string" ? errBody.detail : "";
    const codeParam = FORWARDED_GOOGLE_ERRORS.has(detail) ? detail : "failed";
    return redirectClearingFlow(`/login?google=${codeParam}`);
  }

  const body = (await backendRes.json().catch(() => null)) as {
    result?: unknown;
    id_token?: unknown;
    email?: unknown;
  } | null;
  if (
    !body ||
    typeof body.id_token !== "string" ||
    typeof body.email !== "string" ||
    (body.result !== "sign_in" && body.result !== "signup_required")
  ) {
    return redirectClearingFlow("/login?google=failed");
  }

  if (body.result === "signup_required") {
    const pending: GooglePendingCookie = {
      id_token: body.id_token,
      nonce: flow.nonce,
      email: body.email,
      ...(flow.invite ? { invite: flow.invite } : {}),
      ...(flow.locale ? { locale: flow.locale } : {}),
    };
    const res = redirectClearingFlow("/signup/google");
    res.cookies.set(GOOGLE_PENDING_COOKIE, JSON.stringify(pending), GOOGLE_COOKIE_OPTIONS);
    return res;
  }

  const { url, anonKey } = supabasePublicEnv();
  const pendingCookies: { name: string; value: string; options?: Record<string, unknown> }[] = [];
  let authHeaders: Record<string, string> = {};
  const supabase = createServerClient(url, anonKey, {
    cookies: {
      getAll() {
        return request.cookies.getAll();
      },
      setAll(cookiesToSet, headers) {
        cookiesToSet.forEach(({ name, value, options }) =>
          pendingCookies.push({ name, value, options: options as Record<string, unknown> }),
        );
        authHeaders = headers;
      },
    },
  });

  const { data, error } = await supabase.auth.signInWithIdToken({
    provider: "google",
    token: body.id_token,
    nonce: flow.nonce,
  });
  if (error || !data?.session) {
    return redirectClearingFlow("/login?google=failed");
  }

  if (flow.remember && data.session.access_token) {
    try {
      await fetch(`${BACKEND_URL}/me/sessions/current/remember`, {
        method: "POST",
        headers: {
          ...forwardedHeaders,
          authorization: `Bearer ${data.session.access_token}`,
        },
      });
    } catch {
      // If remembering fails, sign-in still succeeds with the normal limits.
    }
  }

  const res = redirectClearingFlow(safeNext(flow.next));
  pendingCookies.forEach(({ name, value, options }) => res.cookies.set(name, value, options));
  Object.entries(authHeaders).forEach(([key, value]) => res.headers.set(key, value));
  return res;
}
