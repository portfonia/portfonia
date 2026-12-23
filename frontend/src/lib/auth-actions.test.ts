import { describe, expect, it, vi } from "vitest";

const { redirect } = vi.hoisted(() => ({ redirect: vi.fn() }));
vi.mock("next/navigation", () => ({ redirect }));
vi.mock("@/lib/supabase/server", () => ({
  createClient: async () => ({ auth: { signOut: async () => ({ error: null }) } }),
}));

import { logout } from "./auth-actions";

describe("logout redirect", () => {
  it.each([
    [[], "/login"],
    [["expired"], "/login?reason=expired"],
    [["expired", "/connect?request=a"], "/login?reason=expired&next=%2Fconnect%3Frequest%3Da"],
  ])("%j goes to %s", async (args, target) => {
    redirect.mockClear();
    await logout(...args);
    expect(redirect).toHaveBeenCalledWith(target);
  });
});
