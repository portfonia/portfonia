import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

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
import { LocaleProvider } from "@/app/_components/locale-provider";
import type { VerifyEmailStatus } from "./page";
import { VerifyEmailForm } from "./verify-email-form";

function renderForm(status: VerifyEmailStatus, token = "tok-1") {
  return render(
    <LocaleProvider routeLocale={null}>
      <VerifyEmailForm token={token} status={status} />
    </LocaleProvider>,
  );
}

describe("VerifyEmailForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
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
});
