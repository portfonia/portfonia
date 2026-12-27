import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { updateUser, getSession, signOut, replace } = vi.hoisted(() => ({
  updateUser: vi.fn(),
  getSession: vi.fn(),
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
      signOut,
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: vi.fn() } } }),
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
    signOut.mockResolvedValue({ error: null });
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    getSession.mockResolvedValue({
      data: { session: { access_token: fakeJwt([{ method: "recovery", timestamp: 1700000000 }]) } },
    });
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

  it("revokes all sessions, signs out locally, and redirects to /login after a successful update", async () => {
    updateUser.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    await user.type(await password(), "correcthorse");
    await user.type(await confirmPassword(), "correcthorse");
    await user.click(screen.getByRole("button", { name: /update password/i }));

    await waitFor(() => expect(replace).toHaveBeenCalledWith("/login"));
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/me/sessions",
      expect.objectContaining({ method: "DELETE" }),
    );
    expect(signOut).toHaveBeenCalledWith({ scope: "local" });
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
