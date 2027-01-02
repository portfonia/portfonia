// @vitest-environment node
import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { signInWithIdToken } = vi.hoisted(() => ({
  signInWithIdToken: vi.fn(),
}));

vi.mock("@supabase/ssr", () => ({
  createServerClient: (
    _url: string,
    _key: string,
    opts: { cookies: { setAll: (c: { name: string; value: string; options?: object }[], h: Record<string, string>) => void } },
  ) => ({
    auth: {
      signInWithIdToken: async (args: unknown) => {
        const res = await signInWithIdToken(args);
        if (!res.error) {
          opts.cookies.setAll([{ name: "sb-access-token", value: "tok" }], {
            "Cache-Control": "no-store",
          });
        }
        return res;
      },
    },
  }),
}));

import { GOOGLE_FLOW_COOKIE, GOOGLE_PENDING_COOKIE } from "@/lib/google-auth";
import { GET as startGet } from "./start/route";
import { GET as callbackGet } from "./callback/route";

const originalFetch = global.fetch;

describe("Google OAuth start and callback routes", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    process.env.GOOGLE_CLIENT_ID = "client-id-123";
    process.env.NEXT_PUBLIC_SUPABASE_URL = "https://auth.example.com";
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = "anon-key";
  });

  afterEach(() => {
    global.fetch = originalFetch;
    delete process.env.GOOGLE_CLIENT_ID;
  });

  it("returns 404 from start and callback when GOOGLE_CLIENT_ID is unset", async () => {
    delete process.env.GOOGLE_CLIENT_ID;
    const r1 = await startGet(new NextRequest("http://localhost:3000/auth/google/start?intent=signin"));
    const r2 = await callbackGet(new NextRequest("http://localhost:3000/auth/google/callback?code=x&state=y"));
    expect(r1.status).toBe(404);
    expect(r2.status).toBe(404);
  });

  it("start redirects to Google with hashed nonce, fixed redirect_uri, and flow cookie", async () => {
    const req = new NextRequest(
      "http://evil.example/auth/google/start?intent=signin&next=/holdings&remember=1&invite=inv1&locale=zh-Hans",
    );
    const res = await startGet(req);
    expect(res.status).toBe(307);

    const loc = new URL(res.headers.get("location") ?? "");
    expect(loc.origin + loc.pathname).toBe("https://accounts.google.com/o/oauth2/v2/auth");
    expect(loc.searchParams.get("client_id")).toBe("client-id-123");
    expect(loc.searchParams.get("redirect_uri")).toBe("https://portfonia.com/auth/google/callback");
    expect(loc.searchParams.get("response_type")).toBe("code");
    expect(loc.searchParams.get("scope")).toBe("openid email");
    expect(loc.searchParams.get("prompt")).toBe("select_account");

    const flowCookie = res.cookies.get(GOOGLE_FLOW_COOKIE);
    expect(flowCookie?.httpOnly).toBe(true);
    expect(flowCookie?.secure).toBe(true);
    expect(flowCookie?.sameSite).toBe("lax");
    const parsed = JSON.parse(flowCookie?.value ?? "{}") as {
      state: string;
      nonce: string;
      next: string;
      remember: boolean;
      invite: string;
      locale: string;
    };
    expect(loc.searchParams.get("state")).toBe(parsed.state);
    expect(loc.searchParams.get("nonce")).toBe(
      createHash("sha256").update(parsed.nonce).digest("hex"),
    );
    expect(parsed.next).toBe("/holdings");
    expect(parsed.remember).toBe(true);
    expect(parsed.invite).toBe("inv1");
    expect(parsed.locale).toBe("zh-Hans");
  });

  it("start rejects unsupported intents with 400", async () => {
    const res = await startGet(
      new NextRequest("http://localhost:3000/auth/google/start?intent=connect"),
    );
    expect(res.status).toBe(400);
  });

  it("callback with wrong or missing state makes no backend call and redirects to ?google=failed", async () => {
    const fetchMock = vi.fn();
    global.fetch = fetchMock;

    const reqMissing = new NextRequest("http://localhost:3000/auth/google/callback?code=c1&state=s1");
    const resMissing = await callbackGet(reqMissing);
    expect(resMissing.headers.get("location")).toBe("https://portfonia.com/login?google=failed");

    const reqWrong = new NextRequest("http://localhost:3000/auth/google/callback?code=c1&state=wrong", {
      headers: {
        cookie: `${GOOGLE_FLOW_COOKIE}=${encodeURIComponent(
          JSON.stringify({ state: "expected", nonce: "n1", intent: "signin" }),
        )}`,
      },
    });
    const resWrong = await callbackGet(reqWrong);
    expect(resWrong.headers.get("location")).toBe("https://portfonia.com/login?google=failed");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("callback maps access_denied to ?google=cancelled without calling backend", async () => {
    const fetchMock = vi.fn();
    global.fetch = fetchMock;
    const req = new NextRequest("http://localhost:3000/auth/google/callback?error=access_denied");
    const res = await callbackGet(req);
    expect(res.headers.get("location")).toBe("https://portfonia.com/login?google=cancelled");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("callback signs in, calls remember when requested, and redirects to safeNext", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({ result: "sign_in", id_token: "id-tok", email: "a@gmail.com" }),
          { status: 200 },
        ),
      )
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    global.fetch = fetchMock;
    signInWithIdToken.mockResolvedValue({
      data: { session: { access_token: "supa-tok" } },
      error: null,
    });

    const flow = {
      state: "st-1",
      nonce: "raw-n",
      intent: "signin",
      next: "/holdings?tab=1",
      remember: true,
    };
    const req = new NextRequest("http://localhost:3000/auth/google/callback?code=c1&state=st-1", {
      headers: {
        cookie: `${GOOGLE_FLOW_COOKIE}=${encodeURIComponent(JSON.stringify(flow))}`,
        "x-forwarded-for": "203.0.113.9",
      },
    });
    const res = await callbackGet(req);
    expect(res.headers.get("location")).toBe("https://portfonia.com/holdings?tab=1");
    expect(signInWithIdToken).toHaveBeenCalledWith({
      provider: "google",
      token: "id-tok",
      nonce: "raw-n",
    });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(String(fetchMock.mock.calls[1][0])).toContain("/me/sessions/current/remember");
    expect(res.cookies.get(GOOGLE_FLOW_COOKIE)?.value).toBe("");
    expect(res.cookies.get("sb-access-token")?.value).toBe("tok");
  });

  it("callback sets pf_google_pending and redirects to /signup/google on signup_required", async () => {
    global.fetch = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({ result: "signup_required", id_token: "id-tok-2", email: "new@gmail.com" }),
        { status: 200 },
      ),
    );
    const flow = {
      state: "st-2",
      nonce: "raw-n2",
      intent: "signin",
      invite: "inv-xyz",
      locale: "es",
    };
    const req = new NextRequest("http://localhost:3000/auth/google/callback?code=c2&state=st-2", {
      headers: { cookie: `${GOOGLE_FLOW_COOKIE}=${encodeURIComponent(JSON.stringify(flow))}` },
    });
    const res = await callbackGet(req);
    expect(res.headers.get("location")).toBe("https://portfonia.com/signup/google");
    const pending = res.cookies.get(GOOGLE_PENDING_COOKIE);
    expect(pending?.httpOnly).toBe(true);
    expect(pending?.secure).toBe(true);
    expect(JSON.parse(pending?.value ?? "{}")).toMatchObject({
      id_token: "id-tok-2",
      nonce: "raw-n2",
      email: "new@gmail.com",
      invite: "inv-xyz",
      locale: "es",
    });
  });

  it("callback forwards known backend 409 error codes to /login?google=<code>", async () => {
    global.fetch = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ detail: "google_connect_in_profile" }), { status: 409 }),
    );
    const flow = { state: "st-3", nonce: "n3", intent: "signin" };
    const req = new NextRequest("http://localhost:3000/auth/google/callback?code=c3&state=st-3", {
      headers: { cookie: `${GOOGLE_FLOW_COOKIE}=${encodeURIComponent(JSON.stringify(flow))}` },
    });
    const res = await callbackGet(req);
    expect(res.headers.get("location")).toBe(
      "https://portfonia.com/login?google=google_connect_in_profile",
    );
  });
});
