import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { updateUser, getSession, setSession, signOut, replace } = vi.hoisted(() => ({
  updateUser: vi.fn(),
  getSession: vi.fn(),
  setSession: vi.fn(),
  signOut: vi.fn(),
  replace: vi.fn(),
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
    },
  }),
}));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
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
    window.history.replaceState(null, "", "/reset-password");
    signOut.mockResolvedValue({ error: null });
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

  it("shows no form for a passkey session and links to /forgot-password", async () => {
    getSession.mockResolvedValue({
      data: { session: { access_token: fakeJwt([{ method: "passkey", timestamp: 1700000000 }]) } },
    });
    renderForm();

    expect(
      await screen.findByText(catalogs.en.auth.resetPasswordNeedEmailLink),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /update password/i })).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /forgot password/i })).toHaveAttribute(
      "href",
      "/forgot-password",
    );
  });

  it("does not call setSession for a fragment whose access token only has password amr", async () => {
    const passwordToken = fakeJwt([{ method: "password", timestamp: 1700000000 }]);
    window.history.replaceState(
      null,
      "",
      `/reset-password#access_token=${encodeURIComponent(passwordToken)}&refresh_token=ref-123&type=recovery`,
    );
    getSession.mockResolvedValue({ data: { session: null } });

    renderForm();

    expect(
      await screen.findByText(/open the link in the password reset email to choose a new password/i),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /update password/i })).not.toBeInTheDocument();
    expect(setSession).not.toHaveBeenCalled();
    expect(window.location.hash).toBe("");
  });

  it("renders neither form nor email-link message while setSession is pending, then shows form on resolve", async () => {
    const recoveryToken = fakeJwt([{ method: "recovery", timestamp: 1700000000 }]);
    window.history.replaceState(
      null,
      "",
      `/reset-password#access_token=${encodeURIComponent(recoveryToken)}&refresh_token=ref-123&type=recovery`,
    );
    getSession.mockResolvedValue({ data: { session: null } });

    let resolveSetSession!: (value: {
      data: { session: { access_token: string } };
      error: null;
    }) => void;
    setSession.mockReturnValue(
      new Promise((resolve) => {
        resolveSetSession = resolve;
      }),
    );

    renderForm();

    expect(screen.queryByRole("button", { name: /update password/i })).not.toBeInTheDocument();
    expect(
      screen.queryByText(/open the link in the password reset email to choose a new password/i),
    ).not.toBeInTheDocument();

    await act(async () => {
      resolveSetSession({
        data: { session: { access_token: recoveryToken } },
        error: null,
      });
    });

    expect(await screen.findByRole("button", { name: /update password/i })).toBeInTheDocument();
    expect(setSession).toHaveBeenCalledWith({
      access_token: recoveryToken,
      refresh_token: "ref-123",
    });
    expect(window.location.hash).toBe("");
  });

  it("shows the email-link message when setSession rejects a recovery-amr fragment", async () => {
    const recoveryToken = fakeJwt([{ method: "recovery", timestamp: 1700000000 }]);
    window.history.replaceState(
      null,
      "",
      `/reset-password#access_token=${encodeURIComponent(recoveryToken)}&refresh_token=bad-ref&type=recovery`,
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
    expect(setSession).toHaveBeenCalledWith({
      access_token: recoveryToken,
      refresh_token: "bad-ref",
    });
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

  it("shows success message, does not redirect at 1999ms, and redirects to /login at 2000ms", async () => {
    updateUser.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    await user.type(await password(), "correcthorse");
    await user.type(await confirmPassword(), "correcthorse");

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole("button", { name: /update password/i }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });

    expect(screen.getByRole("status")).toHaveTextContent(/password has been updated/i);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/me/sessions",
      expect.objectContaining({ method: "DELETE" }),
    );
    expect(signOut).toHaveBeenCalledWith({ scope: "local" });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1999);
    });
    expect(replace).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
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
