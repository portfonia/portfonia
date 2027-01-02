import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const { confirmEmailVerification } = vi.hoisted(() => ({
  confirmEmailVerification: vi.fn(),
}));

vi.mock("./actions", () => ({ confirmEmailVerification }));
// Same rationale as forgot-password-form.test.tsx: jsdom never executes the
// vendored public/altcha.js, so next/script is stubbed and the custom
// element renders as an empty tag — enough to exercise this form's own
// state transitions without a real PoW solve. The mocked action below
// doesn't validate the (empty) altcha field itself, unlike the real one.
vi.mock("next/script", () => ({ default: () => null }));

import { catalogs } from "@/locales";
import { LOCALE_STORAGE_KEY, LocaleProvider, useLocale } from "@/app/_components/locale-provider";
import type { VerifyEmailStatus } from "./page";
import { VerifyEmailForm } from "./verify-email-form";

const originalLocalStorageDescriptor = Object.getOwnPropertyDescriptor(window, "localStorage");

function installMemoryStorage(initial?: Record<string, string>) {
  const store = new Map<string, string>(Object.entries(initial ?? {}));
  Object.defineProperty(window, "localStorage", {
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
    configurable: true,
  });
}

function renderForm(status: VerifyEmailStatus, token = "tok-1", lang?: string) {
  return render(
    <LocaleProvider routeLocale={null}>
      <VerifyEmailForm token={token} status={status} lang={lang} />
    </LocaleProvider>,
  );
}

describe("VerifyEmailForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    if (originalLocalStorageDescriptor) {
      Object.defineProperty(window, "localStorage", originalLocalStorageDescriptor);
    }
  });

  it("shows the invalid/expired message and no form when the token isn't found", () => {
    renderForm({ found: false, status: null, email: null });

    expect(screen.getByRole("alert")).toHaveTextContent(/invalid or has expired/i);
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("shows the invalid/expired message for an expired token", () => {
    renderForm({ found: true, status: "expired", email: "a@b.com" });

    expect(screen.getByRole("alert")).toHaveTextContent(/invalid or has expired/i);
  });

  it("shows the already-verified message and no form for a token already used", () => {
    renderForm({ found: true, status: "verified", email: "a@b.com" });

    expect(screen.getByRole("status")).toHaveTextContent("a@b.com");
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("renders the confirm form for a pending token, submitting the token", async () => {
    confirmEmailVerification.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderForm({ found: true, status: "pending", email: "a@b.com" }, "tok-1");

    await user.click(screen.getByRole("button", { name: /confirm/i }));

    await waitFor(() => expect(confirmEmailVerification).toHaveBeenCalled());
    const submittedForm = confirmEmailVerification.mock.calls[0][1] as FormData;
    expect(submittedForm.get("token")).toBe("tok-1");
  });

  it("does not render a success state while the action redirects", async () => {
    confirmEmailVerification.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderForm({ found: true, status: "pending", email: "a@b.com" });

    await user.click(screen.getByRole("button", { name: /confirm/i }));

    await waitFor(() => expect(confirmEmailVerification).toHaveBeenCalledOnce());
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows a translated error and keeps the form when the action rejects", async () => {
    confirmEmailVerification.mockResolvedValue({ error: "invalidOrExpired" });
    const user = userEvent.setup();
    renderForm({ found: true, status: "pending", email: "a@b.com" });

    await user.click(screen.getByRole("button", { name: /confirm/i }));

    expect(await screen.findByRole("alert")).toHaveTextContent(/invalid or has expired/i);
    expect(screen.getByRole("button", { name: /confirm/i })).toBeInTheDocument();
  });

  it("shows password field and submits it when needs_password is true (#932)", async () => {
    confirmEmailVerification.mockResolvedValue(undefined);
    const user = userEvent.setup();
    const copy = catalogs.en.emailVerification;
    renderForm({ found: true, status: "pending", email: "agent@example.com", needs_password: true }, "tok-2");

    expect(screen.getByRole("heading", { name: copy.setPasswordHeading })).toBeInTheDocument();
    expect(screen.getByText(copy.setPasswordSubtitle.replace("{email}", "agent@example.com"))).toBeInTheDocument();
    expect(screen.getByText(copy.setPasswordAgentWarning)).toBeInTheDocument();
    expect(screen.getByText(copy.setPasswordInstallTip)).toBeInTheDocument();
    const input = screen.getByLabelText(copy.passwordLabel);
    expect(input).toHaveAttribute("type", "password");
    expect(input).toHaveAttribute("autocomplete", "new-password");
    expect(input).toHaveAttribute("minLength", "8");

    await user.type(input, "secretpass1");
    await user.click(screen.getByRole("button", { name: copy.setPasswordButton }));

    await waitFor(() => expect(confirmEmailVerification).toHaveBeenCalledOnce());
    const submittedForm = confirmEmailVerification.mock.calls[0][1] as FormData;
    expect(submittedForm.get("token")).toBe("tok-2");
    expect(submittedForm.get("password")).toBe("secretpass1");
  });

  it("omits password field when needs_password is false (#932)", () => {
    renderForm({ found: true, status: "pending", email: "a@b.com", needs_password: false });

    expect(document.querySelector('input[type="password"]')).toBeNull();
    expect(screen.getByRole("button", { name: catalogs.en.emailVerification.confirmButton })).toBeInTheDocument();
    expect(screen.queryByText(catalogs.en.emailVerification.setPasswordInstallTip)).not.toBeInTheDocument();
  });

  it("shows new-account-email heading and subtitle when becomes_account_email is true (#999)", () => {
    const copy = catalogs.en.emailVerification as Record<string, string>;
    renderForm({
      found: true,
      status: "pending",
      email: "c@z.com",
      needs_password: false,
      becomes_account_email: true,
    });

    expect(screen.getByRole("heading", { name: copy.newAccountHeading })).toBeInTheDocument();
    expect(screen.getByText(copy.newAccountSubtitle.replace("{email}", "c@z.com"))).toBeInTheDocument();
    expect(document.querySelector('input[type="password"]')).toBeNull();
  });

  it("applies and saves zh-Hans when nothing is saved and lang is zh (#950)", async () => {
    installMemoryStorage();
    renderForm({ found: true, status: "pending", email: "a@b.com" }, "tok-1", "zh");

    expect(
      await screen.findByRole("heading", { name: catalogs["zh-Hans"].emailVerification.heading }),
    ).toBeInTheDocument();
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("zh-Hans");
  });

  it("keeps saved es locale when lang is en (#950)", async () => {
    installMemoryStorage({ [LOCALE_STORAGE_KEY]: "es" });
    renderForm({ found: true, status: "pending", email: "a@b.com" }, "tok-1", "en");

    expect(
      await screen.findByRole("heading", { name: catalogs.es.emailVerification.heading }),
    ).toBeInTheDocument();
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("es");
  });

  it("keeps a language chosen on the page when storage is blocked (#950)", async () => {
    const blocked = () => {
      throw new Error("storage blocked");
    };
    Object.defineProperty(window, "localStorage", {
      value: { getItem: blocked, setItem: blocked },
      configurable: true,
    });
    function ChooseSpanish() {
      const { setLocale } = useLocale();
      return <button onClick={() => setLocale("es")}>choose-es</button>;
    }
    const user = userEvent.setup();
    render(
      <LocaleProvider routeLocale={null}>
        <ChooseSpanish />
        <VerifyEmailForm token="tok-1" status={{ found: true, status: "pending", email: "a@b.com" }} lang="zh" />
      </LocaleProvider>,
    );
    await screen.findByRole("heading", { name: catalogs["zh-Hans"].emailVerification.heading });

    await user.click(screen.getByRole("button", { name: "choose-es" }));

    expect(screen.getByRole("heading", { name: catalogs.es.emailVerification.heading })).toBeInTheDocument();
  });

  it("defaults to en and saves nothing when nothing is saved and lang is missing (#950)", () => {
    installMemoryStorage();
    renderForm({ found: true, status: "pending", email: "a@b.com" }, "tok-1");

    expect(
      screen.getByRole("heading", { name: catalogs.en.emailVerification.heading }),
    ).toBeInTheDocument();
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBeNull();
  });
});
