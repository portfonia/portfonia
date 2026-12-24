// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/server-api", () => ({ forwardedClientHeaders: async () => ({}) }));
const { signInWithPassword } = vi.hoisted(() => ({ signInWithPassword: vi.fn() }));
vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({ auth: { signInWithPassword } }),
}));

import { confirmEmailVerification } from "./actions";

const { redirect } = vi.hoisted(() => ({ redirect: vi.fn(() => { throw new Error("NEXT_REDIRECT"); }) }));
vi.mock("next/navigation", () => ({ redirect }));

const originalFetch = global.fetch;

function formData(fields: Record<string, string>) {
  const fd = new FormData();
  for (const [k, v] of Object.entries(fields)) fd.set(k, v);
  return fd;
}

describe("confirmEmailVerification action", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  it("rejects a missing token without calling the backend", async () => {
    const fetchMock = vi.fn();
    global.fetch = fetchMock;

    const state = await confirmEmailVerification(undefined, formData({ altcha: "solved" }));

    expect(state?.error).toBe("invalidOrExpired");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects a missing altcha payload without calling the backend", async () => {
    const fetchMock = vi.fn();
    global.fetch = fetchMock;

    const state = await confirmEmailVerification(undefined, formData({ token: "tok" }));

    expect(state?.error).toBe("genericError");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("posts token and altcha payload to the backend", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ email: "a@b.com" }), { status: 200 }));
    global.fetch = fetchMock;

    await expect(confirmEmailVerification(undefined, formData({ token: "tok-1", altcha: "solved" }))).rejects.toThrow("NEXT_REDIRECT");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toContain("/email-verifications/confirm");
    const body = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(body.token).toBe("tok-1");
    expect(body.altcha).toBe("solved");
  });

  it("redirects to /profile on successful confirmation", async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ email: "a@b.com" }), { status: 200 }));

    await expect(confirmEmailVerification(undefined, formData({ token: "tok-1", altcha: "solved" }))).rejects.toThrow("NEXT_REDIRECT");
    expect(redirect).toHaveBeenCalledExactlyOnceWith("/profile");
  });

  it("maps a 400 to the invalidOrExpired key, not the raw backend detail", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ detail: "invalid or expired verification link" }), {
        status: 400,
      }),
    );

    const state = await confirmEmailVerification(
      undefined,
      formData({ token: "tok-1", altcha: "garbage" }),
    );

    expect(state?.error).toBe("invalidOrExpired");
    expect(state?.email).toBeUndefined();
  });

  it("maps any other non-2xx status to genericError", async () => {
    global.fetch = vi.fn().mockResolvedValue(new Response("", { status: 500 }));

    const state = await confirmEmailVerification(
      undefined,
      formData({ token: "tok-1", altcha: "solved" }),
    );

    expect(state?.error).toBe("genericError");
  });

  it("posts password, signs in, and redirects to /portfolio when password is provided (#932)", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ email: "a@b.com" }), { status: 200 }));
    global.fetch = fetchMock;
    signInWithPassword.mockResolvedValue({ error: null });

    await expect(
      confirmEmailVerification(
        undefined,
        formData({ token: "tok-1", altcha: "solved", password: "new-password-123" }),
      ),
    ).rejects.toThrow("NEXT_REDIRECT");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const body = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(body.password).toBe("new-password-123");
    expect(signInWithPassword).toHaveBeenCalledExactlyOnceWith({
      email: "a@b.com",
      password: "new-password-123",
    });
    expect(redirect).toHaveBeenCalledExactlyOnceWith("/portfolio");
  });

  it("redirects to /login when confirmation succeeds but sign-in fails (#932)", async () => {
    global.fetch = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ email: "a@b.com" }), { status: 200 }));
    signInWithPassword.mockResolvedValue({ error: { message: "bad credentials" } });

    await expect(
      confirmEmailVerification(
        undefined,
        formData({ token: "tok-1", altcha: "solved", password: "new-password-123" }),
      ),
    ).rejects.toThrow("NEXT_REDIRECT");

    expect(redirect).toHaveBeenCalledExactlyOnceWith("/login");
  });
});
