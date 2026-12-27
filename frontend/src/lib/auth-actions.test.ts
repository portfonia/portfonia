// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";

const { signOut, getSession, redirect } = vi.hoisted(() => ({
  signOut: vi.fn(),
  getSession: vi.fn(),
  redirect: vi.fn(),
}));

vi.mock("next/navigation", () => ({ redirect }));
vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({ auth: { signOut, getSession } }),
}));

import { logout } from "./auth-actions";

const originalFetch = global.fetch;

describe("logout action", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  it("revokes the current backend session and signs out with local scope", async () => {
    getSession.mockResolvedValue({ data: { session: { access_token: "tok-1" } } });
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    global.fetch = fetchMock;
    signOut.mockResolvedValue({ error: null });

    await logout();

    expect(fetchMock).toHaveBeenCalledWith(
      expect.stringMatching(/\/me\/sessions\/current$/),
      expect.objectContaining({
        method: "DELETE",
        headers: expect.objectContaining({ authorization: "Bearer tok-1" }),
      }),
    );
    expect(signOut).toHaveBeenCalledWith({ scope: "local" });
    expect(redirect).toHaveBeenCalledWith("/login");
  });

  it("still signs out with local scope when backend revocation fails", async () => {
    getSession.mockResolvedValue({ data: { session: { access_token: "tok-1" } } });
    global.fetch = vi.fn().mockRejectedValue(new Error("network down"));
    signOut.mockResolvedValue({ error: null });

    await logout("expired");

    expect(signOut).toHaveBeenCalledWith({ scope: "local" });
    expect(redirect).toHaveBeenCalledWith("/login?reason=expired");
  });
});
