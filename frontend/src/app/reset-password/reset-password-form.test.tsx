import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { updateUser, getSession, setSession, signOut, replace, authCallbacks } = vi.hoisted(() => ({
  updateUser: vi.fn(),
  getSession: vi.fn(),
  setSession: vi.fn(),
  signOut: vi.fn(),
  replace: vi.fn(),
  authCallbacks: [] as Array<(event: string, session: { access_token?: string } | null) => void>,
}));

vi.mock("next/navigation", () => ({
  usePathname: () => window.location.pathname,
  useRouter: () => ({ replace }),
}));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      updateUser,
      getSession,
      setSession,
      signOut,
      onAuthStateChange: (
        cb: (event: string, session: { access_token?: string } | null) => void,
      ) => {
        authCallbacks.push(cb);
        return { data: { subscription: { unsubscribe: vi.fn() } } };
      },
    },
  }),
}));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { ResetPasswordForm } from "./reset-password-form";

function fakeJwt(amr: { method: string; timestamp: number }[]): string {
  const header = btoa(JSON.stringify({ alg: "ES256" }));
  const payload = btoa(JSON.stringify({ sub: "u1", amr }));
  return `${header}.${payload}.sig`;
}

function renderForm() {
  return render(
    <LocaleProvider routeLocale={null}>
      <ResetPasswordForm />
    </LocaleProvider>,
  );
}

const password = () => screen.findByLabelText(/^password$/i);
const confirmPassword = () => screen.findByLabelText(/^confirm password$/i);

describe("ResetPasswordForm", () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    vi.clearAllMocks();
    authCallbacks.length = 0;
    window.history.replaceState(null, "", "/reset-password");
    signOut.mockImplementation(async () => {
      for (const cb of authCallbacks) cb("SIGNED_OUT", null);
      return { error: null };
    });
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    getSession.mockResolvedValue({
      data: { session: { access_token: fakeJwt([{ method: "recovery", timestamp: 1700000000 }]) } },
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    window.history.replaceState(null, "", "/reset-password");
  });

  it("shows no form for a password session and links to /forgot-password", async () => {
    getSession.mockResolvedValue({
      data: { session: { access_token: fakeJwt([{ method: "password", timestamp: 1700000000 }]) } },
    });
    renderForm();

    expect(
      await screen.findByText(/open the link in the password reset email to choose a new password/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /update password/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /forgot password/i })).toHaveAttribute(
      "href",
      "/forgot-password",
    );
  });

  it("sets the session from a recovery URL fragment, clears the fragment, and shows the form", async () => {
    const recoveryToken = fakeJwt([{ method: "recovery", timestamp: 1700000000 }]);
    window.history.replaceState(
      null,
      "",
      `/reset-password#access_token=${encodeURIComponent(recoveryToken)}&refresh_token=ref-123&type=recovery`,
    );
    getSession.mockResolvedValue({ data: { session: null } });
    setSession.mockResolvedValue({
      data: { session: { access_token: recoveryToken } },
      error: null,
    });

    renderForm();

    // Simulate an early INITIAL_SESSION event with no session before setSession settles.
    for (const cb of authCallbacks) cb("INITIAL_SESSION", null);

    expect(await screen.findByRole("button", { name: /update password/i })).toBeInTheDocument();
    expect(setSession).toHaveBeenCalledWith({
      access_token: recoveryToken,
      refresh_token: "ref-123",
    });
    expect(window.location.hash).toBe("");
  });

  it("shows the email-link message when setSession rejects the recovery fragment", async () => {
    window.history.replaceState(
      null,
      "",
      "/reset-password#access_token=bad-tok&refresh_token=bad-ref&type=recovery",
    );
    getSession.mockResolvedValue({ data: { session: null } });
    setSession.mockResolvedValue({
      data: { session: null },
      error: { message: "invalid token" },
    });

    renderForm();

    expect(
      await screen.findByText(/open the link in the password reset email to choose a new password/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /update password/i })).not.toBeInTheDocument();
    expect(window.location.hash).toBe("");
  });

  it("blocks submit when the passwords do not match, without calling Supabase", async () => {
    const user = userEvent.setup();
    renderForm();

    await user.type(await password(), "correcthorse");
    await user.type(await confirmPassword(), "wronghorse");
    await user.click(screen.getByRole("button", { name: /update password/i }));

    expect(await screen.findByText(/do not match/i)).toBeInTheDocument();
    expect(updateUser).not.toHaveBeenCalled();
  });

  it("calls supabase.auth.updateUser with the new password when they match", async () => {
    updateUser.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    await user.type(await password(), "correcthorse");
    await user.type(await confirmPassword(), "correcthorse");
    await user.click(screen.getByRole("button", { name: /update password/i }));

    await waitFor(() =>
      expect(updateUser).toHaveBeenCalledWith({ password: "correcthorse" }),
    );
  });

  it("shows a success message for 2s even after SIGNED_OUT, revokes all sessions, signs out locally, and redirects to /login", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    updateUser.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    await user.type(await password(), "correcthorse");
    await user.type(await confirmPassword(), "correcthorse");
    await user.click(screen.getByRole("button", { name: /update password/i }));

    expect(await screen.findByRole("status")).toHaveTextContent(/password has been updated/i);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/me/sessions",
      expect.objectContaining({ method: "DELETE" }),
    );
    expect(signOut).toHaveBeenCalledWith({ scope: "local" });
    expect(replace).not.toHaveBeenCalled();
    await vi.runAllTimersAsync();
    expect(replace).toHaveBeenCalledWith("/login");
  });

  it("shows a generic failure message when Supabase rejects the update (e.g. expired link)", async () => {
    updateUser.mockResolvedValue({ error: { message: "Auth session missing!" } });
    const user = userEvent.setup();
    renderForm();

    await user.type(await password(), "correcthorse");
    await user.type(await confirmPassword(), "correcthorse");
    await user.click(screen.getByRole("button", { name: /update password/i }));

    expect(await screen.findByText(/could not update your password/i)).toBeInTheDocument();
    expect(replace).not.toHaveBeenCalled();
  });
});
