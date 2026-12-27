import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { login, markPendingLogin, clearPendingLogin } = vi.hoisted(() => ({
  login: vi.fn(),
  markPendingLogin: vi.fn(),
  clearPendingLogin: vi.fn(),
}));

vi.mock("./actions", () => ({ login }));
vi.mock("@/hooks/use-session", () => ({ markPendingLogin, clearPendingLogin }));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import { LoginForm } from "./login-form";

function renderForm() {
  return render(
    <LocaleProvider routeLocale={null}>
      <LoginForm />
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

});
