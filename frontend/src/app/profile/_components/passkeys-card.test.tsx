import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { passkeyList, passkeyDelete, registerPasskey, logout } = vi.hoisted(() => ({
  passkeyList: vi.fn(),
  passkeyDelete: vi.fn(),
  registerPasskey: vi.fn(),
  logout: vi.fn(),
}));

vi.mock("@/lib/auth-actions", () => ({ logout }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      registerPasskey,
      passkey: {
        list: passkeyList,
        delete: passkeyDelete,
      },
    },
  }),
}));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import { PasskeysCard } from "./passkeys-card";

function renderCard() {
  return render(
    <LocaleProvider routeLocale={null}>
      <PasskeysCard />
    </LocaleProvider>,
  );
}

describe("PasskeysCard", () => {
  const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(window, "PublicKeyCredential", {
      value: function PublicKeyCredential() {},
      configurable: true,
    });
    passkeyList.mockResolvedValue({
      data: [
        {
          id: "pk-1",
          friendly_name: "MacBook Pro",
          created_at: "2026-12-20T15:00:00Z",
          last_used_at: "2026-12-26T18:30:00Z",
        },
        {
          id: "pk-2",
          friendly_name: "",
          created_at: "2026-12-21T15:00:00Z",
        },
      ],
      error: null,
    });
    passkeyDelete.mockResolvedValue({ data: null, error: null });
    registerPasskey.mockResolvedValue({
      data: { id: "pk-3", friendly_name: "iPhone", created_at: "2026-12-27T00:00:00Z" },
      error: null,
    });
    fetchMock.mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
  });

  afterEach(() => {
    if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
    else Reflect.deleteProperty(window, "PublicKeyCredential");
  });

  it("lists passkeys with fallback name, ET times, and Never when unused", async () => {
    renderCard();
    expect(await screen.findByText("MacBook Pro")).toBeInTheDocument();
    expect(screen.getByText("Passkey")).toBeInTheDocument();
    expect(screen.getByText(/2026-12-20, 10:00 ET/)).toBeInTheDocument();
    expect(screen.getByText(/2026-12-26, 13:30 ET/)).toBeInTheDocument();
    expect(screen.getByText(/Never/)).toBeInTheDocument();
  });

  it("deletes a passkey after confirmation dialog", async () => {
    const user = userEvent.setup();
    renderCard();
    expect(await screen.findByText("MacBook Pro")).toBeInTheDocument();

    const deleteButtons = screen.getAllByRole("button", { name: /^Delete$/i });
    await user.click(deleteButtons[0]);

    const dialog = await screen.findByRole("alertdialog");
    expect(
      within(dialog).getByText(catalogs.en.profile.passkeyDeleteConfirmBody),
    ).toBeInTheDocument();

    await user.click(within(dialog).getByRole("button", { name: /^Delete$/i }));
    await waitFor(() => expect(passkeyDelete).toHaveBeenCalledWith({ passkeyId: "pk-1" }));
    await waitFor(() => expect(screen.queryByText("MacBook Pro")).not.toBeInTheDocument());
  });

  it("runs two-step add: wrong password never reaches registerPasskey; valid password creates passkey and reloads list", async () => {
    const user = userEvent.setup();
    fetchMock.mockResolvedValueOnce(
      Response.json({ detail: "password_incorrect" }, { status: 403 }),
    );
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));

    renderCard();
    await screen.findByText("MacBook Pro");

    await user.click(screen.getByRole("button", { name: /Add a passkey/i }));
    const dialog = await screen.findByRole("alertdialog");

    // Wrong password stays on step 1 and never calls registerPasskey
    await user.type(within(dialog).getByLabelText(/password/i), "wrong-pass");
    await user.click(within(dialog).getByRole("button", { name: /Continue/i }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      catalogs.en.profile.deleteAccountPasswordIncorrect,
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/me/password-check",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ password: "wrong-pass" }),
      }),
    );
    expect(registerPasskey).not.toHaveBeenCalled();

    // Valid password advances to step 2
    await user.clear(within(dialog).getByLabelText(/password/i));
    await user.type(within(dialog).getByLabelText(/password/i), "good-pass");
    await user.click(within(dialog).getByRole("button", { name: /Continue/i }));

    const createBtn = await within(dialog).findByRole("button", { name: /Create passkey/i });
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/me/password-check",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ password: "good-pass" }),
      }),
    );
    expect(registerPasskey).not.toHaveBeenCalled();
    await user.click(createBtn);

    await waitFor(() => expect(registerPasskey).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(passkeyList).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });

  it("keeps step 2 open with error when registerPasskey fails", async () => {
    const user = userEvent.setup();
    registerPasskey.mockResolvedValue({ data: null, error: new Error("cancelled") });
    renderCard();
    await screen.findByText("MacBook Pro");

    await user.click(screen.getByRole("button", { name: /Add a passkey/i }));
    const dialog = await screen.findByRole("alertdialog");
    await user.type(within(dialog).getByLabelText(/password/i), "good-pass");
    await user.click(within(dialog).getByRole("button", { name: /Continue/i }));
    await user.click(await within(dialog).findByRole("button", { name: /Create passkey/i }));

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      catalogs.en.profile.passkeyAddError,
    );
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
  });

  it("hides Add a passkey when browser lacks PublicKeyCredential while keeping the list", async () => {
    Reflect.deleteProperty(window, "PublicKeyCredential");
    renderCard();
    expect(await screen.findByText("MacBook Pro")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Add a passkey/i })).not.toBeInTheDocument();
  });
});
