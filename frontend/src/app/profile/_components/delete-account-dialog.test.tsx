import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import type { Me } from "@/lib/api";
import { ProfilePageBody } from "./profile-page-body";

const { signOut, replace, passkeyList, passkeyDelete, registerPasskey, checkSignInWithPasskey, checkSignOut } = vi.hoisted(() => ({
  signOut: vi.fn(),
  replace: vi.fn(),
  passkeyList: vi.fn(),
  passkeyDelete: vi.fn(),
  registerPasskey: vi.fn(),
  checkSignInWithPasskey: vi.fn(),
  checkSignOut: vi.fn(),
}));
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      signOut,
      registerPasskey,
      passkey: { list: passkeyList, delete: passkeyDelete },
    },
  }),
  createPasskeyCheckClient: () => ({
    auth: {
      signInWithPasskey: checkSignInWithPasskey,
      signOut: checkSignOut,
    },
  }),
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn(), replace }), usePathname: () => "/profile" }));
vi.mock("next/script", () => ({ default: () => null }));
const me: Me = {
  email: "user@example.com", credit_balance: "5.00", delivery_email: null,
  email_verified_at: null, delivery_email_verified_at: null, tos_accepted_at: null,
  has_questionnaire: true, has_holdings: true, missing: [], pending_email_verifications: [],
  report_language: "en", report_currency: "USD", email_sections: ["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"], news_flash_enabled: false,
  email_delivery: { account_email: "user@example.com", account_email_verified: false, backup_email: null, backup_email_status: "none", recipient: "none", paused: false, next_steps: [] },
  subscription: { status: "inactive", type: null, cadence: "none", expires_on: null, cancel_pending: false, next_adjustment_at: null },
};
const fetchMock = vi.fn<typeof fetch>();
let summary = { cash_balance: "0.00", refundable_cash: "0.00", gift_balance: "3.01", subscription_active: true };
let result = new Response(null, { status: 204 });
beforeEach(() => {
  signOut.mockReset();
  signOut.mockResolvedValue({ error: null });
  passkeyList.mockReset();
  passkeyList.mockResolvedValue({ data: [], error: null });
  passkeyDelete.mockReset();
  passkeyDelete.mockResolvedValue({ data: null, error: null });
  registerPasskey.mockReset();
  registerPasskey.mockResolvedValue({ data: null, error: null });
  checkSignInWithPasskey.mockReset();
  checkSignOut.mockReset();
  checkSignOut.mockResolvedValue({ error: null });
  replace.mockReset();
  summary = { cash_balance: "0.00", refundable_cash: "0.00", gift_balance: "3.01", subscription_active: true };
  result = new Response(null, { status: 204 });
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (input, options) => {
    if (String(input) === "/api/me/sessions") return Response.json([]);
    return options?.method === "POST" ? result : Response.json(summary);
  });
  vi.stubGlobal("fetch", fetchMock);
});
function renderProfile() { render(<LocaleProvider routeLocale={null}><ProfilePageBody me={me} hadLoadError={false} /></LocaleProvider>); }
async function open() {
  const trigger = screen.getByRole("button", { name: "Delete account" });
  expect(trigger).toBeEnabled();
  await userEvent.click(trigger);
  return screen.findByRole("alertdialog");
}
async function continueToCash() {
  summary.cash_balance = "12.00";
  const first = await open();
  await userEvent.type(within(first).getByRole("textbox"), "USER@example.com");
  await userEvent.click(within(first).getByRole("button", { name: "Continue" }));
  return screen.findByRole("alertdialog");
}
function solve() {
  const widget = document.querySelector("altcha-widget");
  if (!widget) throw new Error("missing account deletion Altcha widget");
  expect(widget).toHaveAttribute("challengeurl", "/api/me/account-deletion/altcha-challenge");
  fireEvent(widget, new CustomEvent("statechange", { detail: { state: "verified", payload: "solved" } }));
}
it("12 cash zero submits only the first dialog and logs out on 204", async () => {
  renderProfile();
  const dialog = await open();
  const confirm = within(dialog).getByRole("button", { name: "Delete account" });
  expect(confirm).toBeDisabled();
  await userEvent.type(within(dialog).getByRole("textbox"), "wrong@example.com");
  expect(confirm).toBeDisabled();
  await userEvent.clear(within(dialog).getByRole("textbox"));
  await userEvent.type(within(dialog).getByRole("textbox"), " USER@example.com ");
  expect(confirm).toBeDisabled();
  await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
  await userEvent.click(confirm);
  await waitFor(() => expect(replace).toHaveBeenCalledExactlyOnceWith("/"));
  expect(signOut).toHaveBeenCalledExactlyOnceWith({ scope: "local" });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(fetchMock).toHaveBeenCalledWith("/api/me/account-deletion", expect.objectContaining({
    method: "POST", body: JSON.stringify({ confirm_email: " USER@example.com ", password: "secret123", relinquish_cash: "0.00", altcha: null }),
  }));
  expect(document.querySelector("altcha-widget")).toBeNull();
});
it("keeps the dialog open and shows an error when the password is wrong", async () => {
  result = Response.json({ detail: "password_incorrect" }, { status: 403 });
  renderProfile();
  const dialog = await open();
  await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
  await userEvent.type(within(dialog).getByLabelText("Password"), "wrongpass");
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete account" }));
  expect(await within(dialog).findByRole("alert")).toHaveTextContent("Incorrect password.");
  expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  expect(signOut).not.toHaveBeenCalled();
});
it.each(["0.00", "10.00"])("13 purchased credits require a fresh signature and proof; refundable %s", async (refundable) => {
  summary.refundable_cash = refundable;
  renderProfile();
  const dialog = await continueToCash();
  expect(within(dialog).getByText(/You are giving up 12.00 purchased credits/)).toBeInTheDocument();
  if (refundable === "0.00") expect(within(dialog).queryByText(/info@portfonia.com/)).toBeNull();
  else expect(within(dialog).getByText(/10.00.*info@portfonia.com/)).toBeInTheDocument();
  const confirm = within(dialog).getByRole("button", { name: "Give up 12.00 purchased credits and delete account" });
  expect(within(dialog).getByRole("textbox")).toHaveValue("");
  expect(confirm).toBeDisabled();
  solve();
  expect(confirm).toBeDisabled();
  await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
  await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
  // Expiry/rejection events also remove the solved state.
  const widget = document.querySelector("altcha-widget");
  if (!widget) throw new Error("missing widget");
  fireEvent(widget, new CustomEvent("statechange", { detail: { state: "expired" } }));
  expect(confirm).toBeDisabled();
  solve();
  await userEvent.click(confirm);
  await waitFor(() => expect(replace).toHaveBeenCalledExactlyOnceWith("/"));
  expect(signOut).toHaveBeenCalledExactlyOnceWith({ scope: "local" });
  expect(screen.queryByRole("alert")).toBeNull();
  expect(fetchMock).toHaveBeenCalledWith("/api/me/account-deletion", expect.objectContaining({
    method: "POST", body: JSON.stringify({ confirm_email: "user@example.com", password: "secret123", relinquish_cash: "12.00", altcha: "solved" }),
  }));
});
it.each([[409, "balance_changed", "Your balance changed. Please start again."],
  [400, "invalid captcha", "Verification expired or is invalid. Please start again."]])(
  "14 %s closes the flow and reopening starts at dialog one", async (status, detail, message) => {
    result = Response.json({ detail }, { status: Number(status) });
    renderProfile();
    const dialog = await continueToCash();
    await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
    await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
    solve();
    await userEvent.click(within(dialog).getByRole("button", { name: /Give up/ }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(screen.getByRole("alert")).toHaveTextContent(String(message));
    const first = await open();
    expect(within(first).getByRole("textbox")).toHaveValue("");
    expect(within(first).getByRole("button", { name: "Continue" })).toBeDisabled();
  });
it.each(["first", "second"])("14 closing the %s dialog discards all inputs and proof", async (step) => {
  renderProfile();
  const dialog = step === "first" ? await open() : await continueToCash();
  await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
  if (step === "second") solve();
  await userEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  const first = await open();
  expect(within(first).getByRole("textbox")).toHaveValue("");
  expect(document.querySelector("altcha-widget")).toBeNull();
});
it.each(["0.00", "3.01"])("16 discloses tokens, fingerprint, re-registration and gift %s", async (gift) => {
  summary.gift_balance = gift;
  renderProfile();
  const dialog = await open();
  expect(within(dialog).getByText(/All your API tokens will be revoked/)).toBeInTheDocument();
  expect(within(dialog).getByText(/one-way fingerprint/)).toBeInTheDocument();
  expect(within(dialog).getByText(catalogs.en.profile.deleteAccountReregister)).toBeInTheDocument();
  expect(within(dialog).getByText(/unused part of the current period/)).toBeInTheDocument();
  if (gift === "0.00") expect(within(dialog).queryByText(/gift credits/)).toBeNull();
  else expect(within(dialog).getByText("Your 3.01 gift credits will also be cleared.")).toBeInTheDocument();
});
it.each([[502, "Deletion failed. Nothing was changed; please retry."],
  [500, "Deletion could not be completed. Please contact info@portfonia.com."]])("shows the %s failure without logging out", async (status, message) => {
  result = Response.json({ detail: "fixture" }, { status: Number(status) });
  renderProfile();
  const dialog = await open();
  await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
  await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete account" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent(String(message)));
  expect(signOut).not.toHaveBeenCalled();
  expect(replace).not.toHaveBeenCalled();
});

it("3 a thrown request error shows the failure and does not sign out", async () => {
  fetchMock.mockImplementation(async (input, options) => {
    if (String(input) === "/api/me/sessions") return Response.json([]);
    if (options?.method === "POST") throw new Error("network down");
    return Response.json(summary);
  });
  renderProfile();
  const dialog = await open();
  await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
  await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete account" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("Deletion failed. Nothing was changed; please retry."));
  expect(signOut).not.toHaveBeenCalled();
  expect(replace).not.toHaveBeenCalled();
});
it("shows the negative balance contact message without deleting or signing out", async () => {
  summary.cash_balance = "-0.01";
  result = Response.json({ detail: "account has a negative balance; contact info@portfonia.com" }, { status: 409 });
  renderProfile();
  const dialog = await open();
  await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
  await userEvent.type(within(dialog).getByLabelText("Password"), "secret123");
  await userEvent.click(within(dialog).getByRole("button", { name: "Delete account" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Your account has a negative credit balance. Please contact info@portfonia.com to delete your account.");
  expect(signOut).not.toHaveBeenCalled();
  expect(replace).not.toHaveBeenCalled();
});

it("deletes account using passkey on the separate check client with no password", async () => {
  const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
  Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true });
  passkeyList.mockResolvedValue({
    data: [{ id: "pk-1", friendly_name: "MacBook", created_at: "2026-12-20T15:00:00Z" }],
    error: null,
  });
  checkSignInWithPasskey.mockResolvedValue({
    data: { session: { access_token: "pk-deletion-jwt" }, user: { id: "u1" } },
    error: null,
  });
  try {
    renderProfile();
    const dialog = await open();
    await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
    const passkeyBtn = await within(dialog).findByRole("button", { name: /Use a passkey instead/i });
    await userEvent.click(passkeyBtn);

    await waitFor(() => expect(replace).toHaveBeenCalledExactlyOnceWith("/"));
    expect(checkSignInWithPasskey).toHaveBeenCalledTimes(1);
    expect(checkSignOut).toHaveBeenCalledExactlyOnceWith({ scope: "local" });
    expect(signOut).toHaveBeenCalledExactlyOnceWith({ scope: "local" });
    const postCall = fetchMock.mock.calls.find((c) => c[0] === "/api/me/account-deletion" && c[1]?.method === "POST");
    expect(postCall).toBeDefined();
    const sentBody = JSON.parse(String(postCall?.[1]?.body)) as Record<string, unknown>;
    expect(sentBody.passkey_token).toBe("pk-deletion-jwt");
    expect(sentBody).not.toHaveProperty("password");
  } finally {
    if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
    else Reflect.deleteProperty(window, "PublicKeyCredential");
  }
});

it("keeps deletion dialog open with error when passkey verification fails", async () => {
  const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
  Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true });
  passkeyList.mockResolvedValue({
    data: [{ id: "pk-1", friendly_name: "MacBook", created_at: "2026-12-20T15:00:00Z" }],
    error: null,
  });
  checkSignInWithPasskey.mockResolvedValue({
    data: { session: { access_token: "pk-deletion-jwt" }, user: { id: "u1" } },
    error: null,
  });
  result = Response.json({ detail: "passkey_invalid" }, { status: 403 });
  try {
    renderProfile();
    const dialog = await open();
    await userEvent.type(within(dialog).getByRole("textbox"), "user@example.com");
    await userEvent.click(await within(dialog).findByRole("button", { name: /Use a passkey instead/i }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      catalogs.en.profile.deleteAccountPasskeyInvalid,
    );
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(checkSignOut).toHaveBeenCalledExactlyOnceWith({ scope: "local" });
    expect(signOut).not.toHaveBeenCalled();
  } finally {
    if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
    else Reflect.deleteProperty(window, "PublicKeyCredential");
  }
});
