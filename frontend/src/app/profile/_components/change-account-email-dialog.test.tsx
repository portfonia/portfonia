import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import type { Me } from "@/lib/api";
import { ProfilePageBody } from "./profile-page-body";

const { refresh, passkeyList, checkSignInWithPasskey, checkSignOut } = vi.hoisted(() => ({
  refresh: vi.fn(),
  passkeyList: vi.fn(),
  checkSignInWithPasskey: vi.fn(),
  checkSignOut: vi.fn(),
}));

vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      signOut: vi.fn().mockResolvedValue({ error: null }),
      registerPasskey: vi.fn(),
      passkey: { list: passkeyList, delete: vi.fn() },
    },
  }),
  createPasskeyCheckClient: () => ({
    auth: { signInWithPasskey: checkSignInWithPasskey, signOut: checkSignOut },
  }),
}));
vi.mock("next/navigation", () => ({
  useRouter: () => ({ refresh, replace: vi.fn() }),
  usePathname: () => "/profile",
}));
vi.mock("next/script", () => ({ default: () => null }));

const baseMe: Me = {
  email: "a@x.com",
  credit_balance: "5.00",
  delivery_email: "b@y.com",
  email_verified_at: "2026-12-01T00:00:00Z",
  delivery_email_verified_at: "2026-12-02T00:00:00Z",
  tos_accepted_at: "2026-12-01T00:00:00Z",
  has_questionnaire: true,
  has_holdings: true,
  missing: [],
  pending_email_verifications: [],
  report_language: "en",
  report_currency: "USD",
  email_sections: ["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"],
  news_flash_enabled: false,
  email_delivery: {
    account_email: "a@x.com",
    account_email_verified: true,
    backup_email: "b@y.com",
    backup_email_status: "verified",
    recipient: "backup",
    paused: false,
    next_steps: [],
  },
  subscription: {
    status: "inactive",
    type: null,
    cadence: "none",
    expires_on: null,
    cancel_pending: false,
    next_adjustment_at: null,
  },
};

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  refresh.mockReset();
  passkeyList.mockReset().mockResolvedValue({ data: [], error: null });
  checkSignInWithPasskey.mockReset();
  checkSignOut.mockReset().mockResolvedValue({ error: null });
  fetchMock.mockReset().mockImplementation(async (input) =>
    String(input) === "/api/me/sessions"
      ? Response.json([])
      : Response.json({ status: "verification_sent" }),
  );
  vi.stubGlobal("fetch", fetchMock);
  Object.defineProperty(window, "PublicKeyCredential", {
    configurable: true,
    writable: true,
    value: function PublicKeyCredential() {},
  });
});

function renderProfile(me: Me = baseMe) {
  render(
    <LocaleProvider routeLocale={null}>
      <ProfilePageBody me={me} hadLoadError={false} />
    </LocaleProvider>,
  );
}

async function openDialog() {
  renderProfile();
  await userEvent.click(screen.getByRole("button", { name: "Change" }));
  return screen.findByRole("alertdialog");
}

it("submits password change and shows swap text for verified backup email (#999)", async () => {
  const dialog = await openDialog();
  expect(within(dialog).getByTestId("change-email-mode-note")).toHaveTextContent(
    catalogs.en.profile.changeEmailVerifyBody,
  );
  await userEvent.type(within(dialog).getByLabelText("New email"), "b@y.com");
  expect(within(dialog).getByTestId("change-email-mode-note")).toHaveTextContent(
    catalogs.en.profile.changeEmailSwapBody,
  );

  await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
  await userEvent.click(within(dialog).getByRole("button", { name: "Change email" }));

  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/me/account-email",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ email: "b@y.com", password: "secret123" }),
    }),
  );
});

it("submits with passkey when user has passkeys and signs out check client locally (#999)", async () => {
  passkeyList.mockResolvedValue({
    data: [{ id: "pk-1", created_at: "2026-12-27T00:00:00Z", friendly_name: "Mac" }],
    error: null,
  });
  checkSignInWithPasskey.mockResolvedValue({
    data: { session: { access_token: "pk-jwt-999" } },
    error: null,
  });

  const dialog = await openDialog();
  await userEvent.type(within(dialog).getByLabelText("New email"), "c@z.com");
  await userEvent.click(
    await within(dialog).findByRole("button", { name: "Use a passkey instead" }),
  );

  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  expect(fetchMock).toHaveBeenCalledWith(
    "/api/me/account-email",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ email: "c@z.com", passkey_token: "pk-jwt-999" }),
    }),
  );
  expect(checkSignOut).toHaveBeenCalledExactlyOnceWith({ scope: "local" });
});

it("renders pending new_account_email in Email verification card with distinct purpose label (#999)", () => {
  renderProfile({
    ...baseMe,
    pending_email_verifications: [
      {
        id: "ver-999",
        purpose: "new_account_email",
        email: "c@z.com",
        status: "pending",
        expires_at: "2027-01-04T00:00:00Z",
        last_sent_at: "2027-01-02T00:00:00Z",
      },
    ],
  });
  expect(screen.getByText("c@z.com")).toBeInTheDocument();
  expect(
    screen.getByText(new RegExp(catalogs.en.profile.emailVerificationPurposeNewAccount)),
  ).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Resend" })).toBeInTheDocument();
});
