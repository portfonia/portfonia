import { createHash, randomBytes } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";

import {
  GOOGLE_COOKIE_OPTIONS,
  GOOGLE_FLOW_COOKIE,
  googleClientId,
  googleRedirectUri,
  type GoogleFlowCookie,
} from "@/lib/google-auth";

const GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth";

export async function GET(request: NextRequest): Promise<NextResponse> {
  const clientId = googleClientId();
  if (!clientId) {
    return new NextResponse(null, { status: 404 });
  }

  const sp = request.nextUrl.searchParams;
  const intent = sp.get("intent");
  if (intent !== "signin") {
    return new NextResponse(null, { status: 400 });
  }

  const state = randomBytes(24).toString("base64url");
  const nonce = randomBytes(24).toString("base64url");
  const nonceHash = createHash("sha256").update(nonce).digest("hex");

  const flow: GoogleFlowCookie = {
    state,
    nonce,
    intent: "signin",
    ...(sp.get("next") ? { next: sp.get("next") ?? undefined } : {}),
    ...(sp.get("remember") === "1" ? { remember: true } : {}),
    ...(sp.get("invite") ? { invite: sp.get("invite") ?? undefined } : {}),
    ...(sp.get("locale") ? { locale: sp.get("locale") ?? undefined } : {}),
  };

  const authUrl = new URL(GOOGLE_AUTH_URL);
  authUrl.searchParams.set("client_id", clientId);
  authUrl.searchParams.set("redirect_uri", googleRedirectUri());
  authUrl.searchParams.set("response_type", "code");
  authUrl.searchParams.set("scope", "openid email");
  authUrl.searchParams.set("prompt", "select_account");
  authUrl.searchParams.set("state", state);
  authUrl.searchParams.set("nonce", nonceHash);

  const response = NextResponse.redirect(authUrl);
  response.cookies.set(GOOGLE_FLOW_COOKIE, JSON.stringify(flow), GOOGLE_COOKIE_OPTIONS);
  return response;
}
