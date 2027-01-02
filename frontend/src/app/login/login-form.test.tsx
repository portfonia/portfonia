import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { login, markPendingLogin, clearPendingLogin, signInWithPasskey } = vi.hoisted(() => ({
  login: vi.fn(),
  markPendingLogin: vi.fn(),
  clearPendingLogin: vi.fn(),
  signInWithPasskey: vi.fn(),
}));

vi.mock("./actions", () => ({ login }));
vi.mock("@/hooks/use-session", () => ({ markPendingLogin, clearPendingLogin }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({ auth: { signInWithPasskey } }),
}));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import { LoginForm } from "./login-form";

function renderForm(next?: string) {
  return render(
    <LocaleProvider routeLocale={null}>
      <LoginForm next={next} />
    </LocaleProvider>,
  );
}

describe("LoginForm", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("submits the entered email and password to the login action", async () => {
    login.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText(/email/i), "a@b.com");
    await user.type(screen.getByLabelText(/password/i), "correcthorse");
    await user.click(screen.getByRole("button", { name: /log in/i }));

    await waitFor(() => expect(login).toHaveBeenCalled());
    const submittedForm = login.mock.calls[0][1] as FormData;
    expect(submittedForm.get("email")).toBe("a@b.com");
    expect(submittedForm.get("password")).toBe("correcthorse");
  });

  it("marks the login as pending on submit, before the Server Action resolves", async () => {
    // The next page's useSession instance (SiteHeader lives in the shared
    // root layout and has already navigated away by the time login()
    // resolves) reads this signal to show "Logging in..." instead of a
    // blank menu spot during the post-redirect verification round-trip
    // (issue #214 follow-up).
    login.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText(/email/i), "a@b.com");
    await user.type(screen.getByLabelText(/password/i), "correcthorse");
    await user.click(screen.getByRole("button", { name: /log in/i }));

    expect(markPendingLogin).toHaveBeenCalled();
  });

  it("shows the error message returned by the action", async () => {
    login.mockResolvedValue({ error: "Invalid email or password." });
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText(/email/i), "a@b.com");
    await user.type(screen.getByLabelText(/password/i), "wrong");
    await user.click(screen.getByRole("button", { name: /log in/i }));

    expect(await screen.findByText("Invalid email or password.")).toBeInTheDocument();
  });

  it("clears the pending-login signal when the action returns an error", async () => {
    login.mockResolvedValue({ error: "Invalid email or password." });
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText(/email/i), "a@b.com");
    await user.type(screen.getByLabelText(/password/i), "wrong");
    await user.click(screen.getByRole("button", { name: /log in/i }));

    await screen.findByText("Invalid email or password.");
    expect(clearPendingLogin).toHaveBeenCalled();
  });

  it("clears the pending-login signal when the action throws, not only when it returns { error }", async () => {
    login.mockRejectedValue(new Error("auth.portfonia.com unreachable"));
    const user = userEvent.setup();
    renderForm();

    await user.type(screen.getByLabelText(/email/i), "a@b.com");
    await user.type(screen.getByLabelText(/password/i), "wrong");
    await user.click(screen.getByRole("button", { name: /log in/i }));

    await waitFor(() => expect(clearPendingLogin).toHaveBeenCalled());
  });

  it("opens confirmation dialog for 30-day sign-in; stays off on Cancel and turns on after confirming", async () => {
    login.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm();

    const checkbox = screen.getByRole("checkbox", {
      name: /keep me signed in on this device for 30 days/i,
    });
    expect(checkbox).not.toBeChecked();

    await user.click(checkbox);
    expect(checkbox).not.toBeChecked();
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /^cancel$/i }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(checkbox).not.toBeChecked();

    await user.click(checkbox);
    await screen.findByRole("alertdialog");
    await user.click(screen.getByRole("button", { name: /stay signed in/i }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
    expect(checkbox).toBeChecked();

    // Turning off needs no dialog.
    await user.click(checkbox);
    expect(checkbox).not.toBeChecked();
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("links visitors to public signup", () => {
    renderForm();

    expect(screen.getByText(catalogs.en.auth.signupHint.trimEnd())).toBeInTheDocument();
    expect(screen.getByRole("link", { name: catalogs.en.auth.signupLink })).toHaveAttribute("href", "/signup");
  });

  it("joins the signup hint and link with one space in English", () => {
    renderForm();

    const link = screen.getByRole("link", { name: catalogs.en.auth.signupLink });
    expect(link.parentElement?.textContent).toBe(
      `${catalogs.en.auth.signupHint}${catalogs.en.auth.signupLink}`,
    );
  });

  it("joins the signup hint and link with no space in Chinese", async () => {
    const original = Object.getOwnPropertyDescriptor(window, "localStorage");
    Object.defineProperty(window, "localStorage", {
      value: { getItem: () => "zh-Hans", setItem: () => undefined },
      configurable: true,
    });
    try {
      renderForm();

      const { signupHint, signupLink } = catalogs["zh-Hans"].auth;
      const link = await screen.findByRole("link", { name: signupLink });
      expect(signupHint.endsWith(" ")).toBe(false);
      expect(link.parentElement?.textContent).toBe(`${signupHint}${signupLink}`);
    } finally {
      if (original) Object.defineProperty(window, "localStorage", original);
    }
  });

  it("hides the passkey button and divider when the browser lacks PublicKeyCredential and email sign-in still works", async () => {
    const original = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
    Reflect.deleteProperty(window, "PublicKeyCredential");
    login.mockResolvedValue({ error: null });
    try {
      const user = userEvent.setup();
      renderForm();
      expect(screen.queryByRole("button", { name: catalogs.en.auth.passkeyButton })).not.toBeInTheDocument();
      expect(screen.queryByText(catalogs.en.auth.orUseEmail)).not.toBeInTheDocument();

      await user.type(screen.getByLabelText(catalogs.en.auth.emailLabel), "a@b.com");
      await user.type(screen.getByLabelText(catalogs.en.auth.passwordLabel), "correcthorse");
      await user.click(screen.getByRole("button", { name: catalogs.en.auth.loginButton }));
      await waitFor(() => expect(login).toHaveBeenCalled());
    } finally {
      if (original) Object.defineProperty(window, "PublicKeyCredential", original);
    }
  });

  it("places 30-day checkbox, passkey button, and divider before the email field when supported", () => {
    const original = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
    Object.defineProperty(window, "PublicKeyCredential", {
      value: function PublicKeyCredential() {},
      configurable: true,
    });
    try {
      renderForm();
      const checkbox = screen.getByRole("checkbox", { name: catalogs.en.auth.rememberLabel });
      const passkeyBtn = screen.getByRole("button", { name: catalogs.en.auth.passkeyButton });
      const divider = screen.getByText(catalogs.en.auth.orUseEmail);
      const emailInput = screen.getByLabelText(catalogs.en.auth.emailLabel);

      expect(checkbox.compareDocumentPosition(passkeyBtn) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(passkeyBtn.compareDocumentPosition(divider) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(divider.compareDocumentPosition(emailInput) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    } finally {
      if (original) Object.defineProperty(window, "PublicKeyCredential", original);
      else Reflect.deleteProperty(window, "PublicKeyCredential");
    }
  });

  it("signs in with a passkey without 30-day remember and redirects safely", async () => {
    const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
    const originalLocation = window.location;
    const assign = vi.fn();
    Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true });
    Object.defineProperty(window, "location", { value: { ...originalLocation, assign }, configurable: true });
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);
    signInWithPasskey.mockResolvedValue({
      data: { session: { access_token: "pk-tok" }, user: { id: "u1" } },
      error: null,
    });
    try {
      const user = userEvent.setup();
      renderForm("/holdings?tab=1");
      await user.click(await screen.findByRole("button", { name: /sign in with a passkey/i }));
      await waitFor(() => expect(assign).toHaveBeenCalledWith("/holdings?tab=1"));
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
      else Reflect.deleteProperty(window, "PublicKeyCredential");
      Object.defineProperty(window, "location", { value: originalLocation, configurable: true });
    }
  });

  it("calls remember endpoint when 30-day box is on and falls back to /portfolio for unsafe next", async () => {
    const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
    const originalLocation = window.location;
    const assign = vi.fn();
    Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true });
    Object.defineProperty(window, "location", { value: { ...originalLocation, assign }, configurable: true });
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    signInWithPasskey.mockResolvedValue({
      data: { session: { access_token: "pk-tok" }, user: { id: "u1" } },
      error: null,
    });
    try {
      const user = userEvent.setup();
      renderForm("//evil.example");
      await user.click(screen.getByRole("checkbox", { name: /30 days/i }));
      await user.click(await screen.findByRole("button", { name: /stay signed in/i }));
      await user.click(await screen.findByRole("button", { name: /sign in with a passkey/i }));
      await waitFor(() => expect(assign).toHaveBeenCalledWith("/portfolio"));
      expect(fetchMock).toHaveBeenCalledWith("/api/me/sessions/current/remember", { method: "POST" });
    } finally {
      if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
      else Reflect.deleteProperty(window, "PublicKeyCredential");
      Object.defineProperty(window, "location", { value: originalLocation, configurable: true });
    }
  });

  it("shows one error message when the passkey prompt is cancelled or fails", async () => {
    const originalPkc = Object.getOwnPropertyDescriptor(window, "PublicKeyCredential");
    Object.defineProperty(window, "PublicKeyCredential", { value: function PublicKeyCredential() {}, configurable: true });
    login.mockResolvedValue({ error: "Invalid email or password." });
    signInWithPasskey.mockResolvedValue({
      data: { session: null, user: null },
      error: new Error("NotAllowedError"),
    });
    try {
      const user = userEvent.setup();
      renderForm();
      await user.type(screen.getByLabelText(catalogs.en.auth.emailLabel), "a@b.com");
      await user.type(screen.getByLabelText(catalogs.en.auth.passwordLabel), "wrong");
      await user.click(screen.getByRole("button", { name: catalogs.en.auth.loginButton }));
      expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");

      await user.click(screen.getByRole("button", { name: catalogs.en.auth.passkeyButton }));
      await waitFor(() => {
        const alerts = screen.getAllByRole("alert");
        expect(alerts).toHaveLength(1);
        expect(alerts[0]).toHaveTextContent(catalogs.en.auth.passkeyError);
      });
    } finally {
      if (originalPkc) Object.defineProperty(window, "PublicKeyCredential", originalPkc);
      else Reflect.deleteProperty(window, "PublicKeyCredential");
    }
  });

  it("hides Google button when disabled and shows it with next, remember, and error codes when enabled", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <LocaleProvider routeLocale={null}>
        <LoginForm next="/holdings" googleEnabled={false} googleCode="unknown_code" />
      </LocaleProvider>,
    );
    expect(screen.queryByRole("link", { name: catalogs.en.auth.googleButton })).not.toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    rerender(
      <LocaleProvider routeLocale={null}>
        <LoginForm next="/holdings" googleEnabled={true} googleCode="google_connect_in_profile" />
      </LocaleProvider>,
    );
    const link = screen.getByRole("link", { name: catalogs.en.auth.googleButton });
    expect(link).toHaveAttribute("href", "/auth/google/start?intent=signin&next=%2Fholdings&locale=en");
    expect(screen.getByRole("alert")).toHaveTextContent(catalogs.en.auth.googleConnectInProfile);

    await user.click(screen.getByRole("checkbox", { name: /30 days/i }));
    await user.click(await screen.findByRole("button", { name: /stay signed in/i }));
    expect(screen.getByRole("link", { name: catalogs.en.auth.googleButton })).toHaveAttribute(
      "href",
      "/auth/google/start?intent=signin&next=%2Fholdings&remember=1&locale=en",
    );
  });

});
