// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

const { signInWithPassword, redirect, getMeServer, forwardedClientHeaders } = vi.hoisted(() => ({
  signInWithPassword: vi.fn(),
  redirect: vi.fn(),
  getMeServer: vi.fn(),
  forwardedClientHeaders: vi.fn().mockResolvedValue({ "User-Agent": "Mozilla/5.0 Chrome/130" }),
}));

vi.mock("next/navigation", () => ({ redirect }));
vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({ auth: { signInWithPassword } }),
}));
vi.mock("@/lib/server-api", () => ({ getMeServer, forwardedClientHeaders }));

import { login } from "./actions";

function formData(fields: Record<string, string>) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

describe("login action", () => {
  afterEach(() => vi.resetAllMocks());

  it("rejects a missing email or password without calling the provider", async () => {
    const state = await login(undefined, formData({ email: "", password: "" }));

    expect(state?.error).toBeTruthy();
    expect(signInWithPassword).not.toHaveBeenCalled();
  });

  it("returns a generic error on invalid credentials, not the provider's own message", async () => {
    signInWithPassword.mockResolvedValue({ error: { message: "invalid_grant: bad password" } });

    const state = await login(
      undefined,
      formData({ email: "a@b.com", password: "wrongpassword" }),
    );

    expect(state?.error).toBeTruthy();
    expect(state?.error).not.toContain("invalid_grant");
    expect(redirect).not.toHaveBeenCalled();
  });

  it("redirects to /portfolio on success without a /me round-trip (issue #586)", async () => {
    signInWithPassword.mockResolvedValue({ data: { session: { access_token: "tok" } }, error: null });

    await login(undefined, formData({ email: "a@b.com", password: "correcthorse" }));

    expect(redirect).toHaveBeenCalledWith("/portfolio");
    expect(getMeServer).not.toHaveBeenCalled();
  });

  it("calls POST /me/sessions/current/remember when remember is checked and still redirects on failure", async () => {
    const originalFetch = global.fetch;
    const fetchMock = vi.fn().mockRejectedValue(new Error("down"));
    global.fetch = fetchMock;
    forwardedClientHeaders.mockResolvedValue({ "User-Agent": "Mozilla/5.0 Chrome/130" });
    signInWithPassword.mockResolvedValue({
      data: { session: { access_token: "tok-960" } },
      error: null,
    });

    try {
      await login(
        undefined,
        formData({ email: "a@b.com", password: "correcthorse", remember: "1" }),
      );

      expect(fetchMock).toHaveBeenCalledWith(
        expect.stringMatching(/\/me\/sessions\/current\/remember$/),
        expect.objectContaining({
          method: "POST",
          headers: expect.objectContaining({
            authorization: "Bearer tok-960",
            "User-Agent": "Mozilla/5.0 Chrome/130",
          }),
        }),
      );
      expect(redirect).toHaveBeenCalledWith("/portfolio");
    } finally {
      global.fetch = originalFetch;
    }
  });
});
