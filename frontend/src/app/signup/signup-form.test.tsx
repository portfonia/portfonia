import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { signup, markPendingLogin, clearPendingLogin } = vi.hoisted(() => ({
  signup: vi.fn(),
  markPendingLogin: vi.fn(),
  clearPendingLogin: vi.fn(),
}));

vi.mock("./actions", () => ({ signup }));
vi.mock("@/hooks/use-session", () => ({ markPendingLogin, clearPendingLogin }));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { SignupForm } from "./signup-form";
import { catalogs } from "@/locales";

function renderForm(inviteToken: string, lockedEmail: string | null = null) {
  return render(
    <LocaleProvider routeLocale={null}>
      <SignupForm inviteToken={inviteToken} lockedEmail={lockedEmail} />
    </LocaleProvider>,
  );
}

const email = () => screen.getByLabelText(/^email$/i);
const password = () => screen.getByLabelText(/^password$/i);
const confirmPassword = () => screen.getByLabelText(/^confirm password$/i);

const tosCheckbox = () => screen.getByRole("checkbox", { name: /terms of service/i });

async function fillForm(user: ReturnType<typeof userEvent.setup>, pw: string) {
  await user.type(email(), "a@b.com");
  await user.type(password(), pw);
  await user.type(confirmPassword(), pw);
  await user.click(tosCheckbox());
}

describe("SignupForm", () => {
  it("offers signup without an invitation only after rejection", async () => {
    signup.mockResolvedValueOnce({ error: catalogs.en.auth.signupThrownError });
    signup.mockResolvedValueOnce({ error: catalogs.en.auth.signupRejected, rejected: true });
    const user = userEvent.setup();
    const first = renderForm("tok-abc");
    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: catalogs.en.auth.signupButton }));
    await screen.findByText(catalogs.en.auth.signupThrownError);
    expect(screen.queryByRole("link", { name: catalogs.en.auth.signupWithoutInvite })).not.toBeInTheDocument();
    first.unmount();

    renderForm("tok-abc");
    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: catalogs.en.auth.signupButton }));
    expect(await screen.findByRole("link", { name: catalogs.en.auth.signupWithoutInvite })).toHaveAttribute("href", "/signup");
  });

  it("keeps a bound email read-only and includes it in submitted FormData", async () => {
    signup.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm("tok-bound", "a@b.com");
    expect(email()).toHaveValue("a@b.com");
    expect(email()).toHaveAttribute("readonly");
    await user.type(password(), "correcthorse");
    await user.type(confirmPassword(), "correcthorse");
    await user.click(tosCheckbox());
    await user.click(screen.getByRole("button", { name: /create account/i }));
    await waitFor(() => expect(signup).toHaveBeenCalled());
    expect((signup.mock.calls[0][1] as FormData).get("email")).toBe("a@b.com");
  });

  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("renders public signup fields and Altcha without an invitation", () => {
    const { container } = renderForm("");
    expect(email()).toBeInTheDocument();
    expect(password()).toBeInTheDocument();
    expect(container.querySelector('altcha-widget')).toHaveAttribute("challengeurl", "/api/auth/signup/altcha-challenge");
  });

  it("926 renders the signup Altcha widget with auto=onload and the existing challenge URL", () => {
    const { container } = renderForm("");
    const widget = container.querySelector("altcha-widget");
    expect(widget).toHaveAttribute("challengeurl", "/api/auth/signup/altcha-challenge");
    expect(widget).toHaveAttribute("auto", "onload");
  });

  it("submits the invite token, email, password, and tos_accepted to the signup action", async () => {
    signup.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => expect(signup).toHaveBeenCalled());
    const submittedForm = signup.mock.calls[0][1] as FormData;
    expect(submittedForm.get("invite_token")).toBe("tok-abc");
    expect(submittedForm.get("email")).toBe("a@b.com");
    expect(submittedForm.get("password")).toBe("correcthorse");
    expect(submittedForm.get("tos_accepted")).toBe("on");
  });

  it("blocks submit when the ToS checkbox is unchecked and shows the required message", async () => {
    signup.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await user.type(email(), "a@b.com");
    await user.type(password(), "correcthorse");
    await user.type(confirmPassword(), "correcthorse");
    // Deliberately not checking the ToS box.
    await user.click(screen.getByRole("button", { name: /create account/i }));

    expect(await screen.findByText(/must agree to the Terms of Service/i)).toBeInTheDocument();
    expect(signup).not.toHaveBeenCalled();
    expect(markPendingLogin).not.toHaveBeenCalled();
  });

  it("blocks submit when the passwords do not match and shows the mismatch message", async () => {
    signup.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await user.type(email(), "a@b.com");
    await user.type(password(), "correcthorse");
    await user.type(confirmPassword(), "wronghorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    expect(await screen.findByText("Passwords do not match.")).toBeInTheDocument();
    expect(signup).not.toHaveBeenCalled();
    // Arming the pending-login signal here would leave it stuck: the action
    // never runs, so settle-auth-action can never disarm it.
    expect(markPendingLogin).not.toHaveBeenCalled();
  });

  it("clears the mismatch flag and submits once the values agree again", async () => {
    signup.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await user.type(email(), "a@b.com");
    await user.type(password(), "correcthorse");
    await user.type(confirmPassword(), "wronghorse");
    await user.click(tosCheckbox());
    await user.click(screen.getByRole("button", { name: /create account/i }));
    await screen.findByText("Passwords do not match.");

    await user.clear(confirmPassword());
    await user.type(confirmPassword(), "correcthorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => expect(signup).toHaveBeenCalled());
    expect(screen.queryByText("Passwords do not match.")).not.toBeInTheDocument();
  });

  it("shows the error message returned by the action (e.g. an expired invite)", async () => {
    signup.mockResolvedValue({ error: "This invite is no longer valid." });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    expect(await screen.findByText("This invite is no longer valid.")).toBeInTheDocument();
  });

  it("marks the session as pending on submit, same signal as login (post-signup redirect to /questionnaire)", async () => {
    signup.mockResolvedValue({ error: null });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    expect(markPendingLogin).toHaveBeenCalled();
  });

  it("clears the pending-login signal when the action returns an error", async () => {
    signup.mockResolvedValue({ error: "This invite is no longer valid." });
    const user = userEvent.setup();
    renderForm("tok-abc");

    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await screen.findByText("This invite is no longer valid.");
    expect(clearPendingLogin).toHaveBeenCalled();
  });

  it("clears the pending-login signal when the action throws, not only when it returns { error }", async () => {
    signup.mockRejectedValue(new Error("backend unreachable"));
    const user = userEvent.setup();
    renderForm("tok-abc");

    await fillForm(user, "correcthorse");
    await user.click(screen.getByRole("button", { name: /create account/i }));

    await waitFor(() => expect(clearPendingLogin).toHaveBeenCalled());
  });

  it("renders Google button with invite token only when googleEnabled is true", () => {
    const { rerender } = render(
      <LocaleProvider routeLocale={null}>
        <SignupForm inviteToken="inv-7" lockedEmail={null} googleEnabled={false} />
      </LocaleProvider>,
    );
    expect(screen.queryByRole("link", { name: /continue with google/i })).not.toBeInTheDocument();

    rerender(
      <LocaleProvider routeLocale={null}>
        <SignupForm inviteToken="inv-7" lockedEmail={null} googleEnabled={true} />
      </LocaleProvider>,
    );
    const link = screen.getByRole("link", { name: /continue with google/i });
    expect(link).toHaveAttribute("href", "/auth/google/start?intent=signin&invite=inv-7&locale=en");
    expect(screen.getByText(/or use your email/i)).toBeInTheDocument();
  });
});
