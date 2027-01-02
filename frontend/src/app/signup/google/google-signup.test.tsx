// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { cookieStore, headerStore, redirectMock, notFoundMock, signInWithIdToken } = vi.hoisted(
  () => ({
    cookieStore: new Map<string, string>(),
    headerStore: new Map<string, string>(),
    redirectMock: vi.fn((url: string) => {
      throw new Error(`REDIRECT:${url}`);
    }),
    notFoundMock: vi.fn(() => {
      throw new Error("NOT_FOUND");
    }),
    signInWithIdToken: vi.fn(),
  }),
);

vi.mock("next/headers", () => ({
  cookies: async () => ({
    get: (name: string) => {
      const value = cookieStore.get(name);
      return value !== undefined ? { name, value } : undefined;
    },
    delete: (name: string) => {
      cookieStore.delete(name);
    },
  }),
  headers: async () => ({
    get: (name: string) => headerStore.get(name.toLowerCase()) ?? null,
  }),
}));
vi.mock("next/navigation", () => ({
  redirect: redirectMock,
  notFound: notFoundMock,
}));
vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({ auth: { signInWithIdToken } }),
}));
vi.mock("./google-signup-form", () => ({ GoogleSignupForm: () => null }));

import { GOOGLE_PENDING_COOKIE } from "@/lib/google-auth";
import { catalogs } from "@/locales";
import { completeGoogleSignup } from "./actions";
import GoogleSignupPage from "./page";

const originalFetch = global.fetch;

describe("/signup/google page and action", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    cookieStore.clear();
    headerStore.clear();
    process.env.GOOGLE_CLIENT_ID = "client-id-123";
  });

  afterEach(() => {
    global.fetch = originalFetch;
    delete process.env.GOOGLE_CLIENT_ID;
  });

  it("returns 404 when GOOGLE_CLIENT_ID is unset and redirects to /signup without pending cookie", async () => {
    delete process.env.GOOGLE_CLIENT_ID;
    await expect(
      GoogleSignupPage({ searchParams: Promise.resolve({}) }),
    ).rejects.toThrow("NOT_FOUND");

    process.env.GOOGLE_CLIENT_ID = "client-id-123";
    await expect(
      GoogleSignupPage({ searchParams: Promise.resolve({}) }),
    ).rejects.toThrow("REDIRECT:/signup");
  });

  it("action creates account, deletes pending cookie, signs in, and redirects to onboarding", async () => {
    cookieStore.set(
      GOOGLE_PENDING_COOKIE,
      JSON.stringify({
        id_token: "id-tok",
        nonce: "raw-n",
        email: "new@gmail.com",
        invite: "inv-1",
      }),
    );
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(JSON.stringify({ id: "u1", email: "new@gmail.com" }), { status: 201 }));
    global.fetch = fetchMock;
    signInWithIdToken.mockResolvedValue({ data: { session: { access_token: "t" } }, error: null });

    const fd = new FormData();
    fd.set("tos_accepted", "on");
    fd.set("locale", "zh-Hans");
    await expect(completeGoogleSignup(undefined, fd)).rejects.toThrow(
      "REDIRECT:/questionnaire?onboarding=1",
    );

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/auth/google/signup");
    expect(JSON.parse(String(init.body))).toEqual({
      id_token: "id-tok",
      nonce: "raw-n",
      tos_accepted: true,
      locale: "zh",
      invite_token: "inv-1",
    });
    expect(cookieStore.has(GOOGLE_PENDING_COOKIE)).toBe(false);
    expect(signInWithIdToken).toHaveBeenCalledWith({
      provider: "google",
      token: "id-tok",
      nonce: "raw-n",
    });
  });

  it("action returns rejected flag on 400 signup rejected and expired message without cookie", async () => {
    const fd = new FormData();
    fd.set("tos_accepted", "on");
    fd.set("locale", "en");
    const expired = await completeGoogleSignup(undefined, fd);
    expect(expired).toEqual({ error: catalogs.en.auth.googleSignupExpired });

    cookieStore.set(
      GOOGLE_PENDING_COOKIE,
      JSON.stringify({ id_token: "id-tok", nonce: "raw-n", email: "a@gmail.com", invite: "bad" }),
    );
    global.fetch = vi
      .fn<typeof fetch>()
      .mockResolvedValue(new Response(JSON.stringify({ detail: "signup rejected" }), { status: 400 }));
    const rejected = await completeGoogleSignup(undefined, fd);
    expect(rejected).toEqual({ error: catalogs.en.auth.signupRejected, rejected: true });
  });
});
