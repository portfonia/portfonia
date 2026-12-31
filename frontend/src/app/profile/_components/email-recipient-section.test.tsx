import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { NextIntlClientProvider } from "next-intl";

import en from "@/locales/en.json";
import { ApiError, type EmailDelivery } from "@/lib/api";
import { EmailRecipientSection } from "./email-recipient-section";

vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
const refreshMock = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ refresh: refreshMock }),
}));

const selectMock = vi.fn();
const addMock = vi.fn();
const removeMock = vi.fn();
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    selectEmailRecipient: (...args: unknown[]) => selectMock(...args),
    addBackupEmail: (...args: unknown[]) => addMock(...args),
    removeBackupEmail: (...args: unknown[]) => removeMock(...args),
  };
});

function renderSection(delivery: EmailDelivery) {
  return render(
    <NextIntlClientProvider locale="en" messages={en}>
      <EmailRecipientSection emailDelivery={delivery} pendingVerifications={[]} />
    </NextIntlClientProvider>,
  );
}

describe("EmailRecipientSection (Acceptance 13)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("rejects an invalid backup address without sending a request", async () => {
    const user = userEvent.setup();
    renderSection({
      account_email: "acct@example.com",
      account_email_verified: true,
      backup_email: null,
      backup_email_status: "none",
      recipient: "account",
      paused: false,
      next_steps: [],
    });

    const input = screen.getByRole("textbox");
    await user.type(input, "not-an-email");
    await user.click(screen.getByRole("button", { name: en.profile.sendVerificationButton }));
    expect(screen.getByRole("alert")).toHaveTextContent(en.profile.invalidEmailError);
    expect(addMock).not.toHaveBeenCalled();

    await user.clear(input);
    await user.type(input, "a@b..com");
    await user.click(screen.getByRole("button", { name: en.profile.sendVerificationButton }));
    expect(screen.getByRole("alert")).toHaveTextContent(en.profile.invalidEmailError);
    expect(addMock).not.toHaveBeenCalled();
  });

  it("resends backup verification when clicking Resend on an unverified backup", async () => {
    const user = userEvent.setup();
    addMock.mockResolvedValue({
      account_email: "acct@example.com",
      account_email_verified: true,
      backup_email: "bak@example.com",
      backup_email_status: "pending",
      recipient: "account",
      paused: false,
      next_steps: [],
    });
    renderSection({
      account_email: "acct@example.com",
      account_email_verified: true,
      backup_email: "bak@example.com",
      backup_email_status: "pending",
      recipient: "account",
      paused: false,
      next_steps: [],
    });

    await user.click(screen.getByRole("button", { name: en.profile.resendBackupButton }));
    await waitFor(() => {
      expect(addMock).toHaveBeenCalledWith("bak@example.com");
      expect(refreshMock).toHaveBeenCalled();
    });
  });

  it("calls selectEmailRecipient when choosing a verified address", async () => {
    const user = userEvent.setup();
    selectMock.mockResolvedValue({
      account_email: "acct@example.com",
      account_email_verified: true,
      backup_email: "bak@example.com",
      backup_email_status: "verified",
      recipient: "backup",
      paused: false,
      next_steps: [],
    });
    renderSection({
      account_email: "acct@example.com",
      account_email_verified: true,
      backup_email: "bak@example.com",
      backup_email_status: "verified",
      recipient: "account",
      paused: false,
      next_steps: [],
    });

    const radios = screen.getAllByRole("radio");
    await user.click(radios[1]);

    await waitFor(() => {
      expect(selectMock).toHaveBeenCalledWith("backup");
      expect(refreshMock).toHaveBeenCalled();
    });
  });

  it("opens confirmation dialog on confirmation_required and repeats with confirm=true", async () => {
    const user = userEvent.setup();
    removeMock
      .mockRejectedValueOnce(new ApiError(409, "confirmation_required"))
      .mockResolvedValueOnce({
        account_email: "acct@example.com",
        account_email_verified: false,
        backup_email: null,
        backup_email_status: "none",
        recipient: "none",
        paused: false,
        next_steps: [],
      });
    renderSection({
      account_email: "acct@example.com",
      account_email_verified: false,
      backup_email: "bak@example.com",
      backup_email_status: "verified",
      recipient: "backup",
      paused: false,
      next_steps: [],
    });

    await user.click(screen.getByRole("button", { name: en.profile.removeBackupButton }));
    await waitFor(() => {
      expect(removeMock).toHaveBeenCalledWith(false);
      expect(screen.getByText(en.profile.removeBackupConfirmBody)).toBeInTheDocument();
    });

    await user.click(screen.getByRole("button", { name: en.profile.removeBackupConfirmAction }));
    await waitFor(() => {
      expect(removeMock).toHaveBeenCalledWith(true);
      expect(refreshMock).toHaveBeenCalled();
    });
  });

  it("shows paused message with no radio checked when emails are paused", () => {
    renderSection({
      account_email: "acct@example.com",
      account_email_verified: true,
      backup_email: "bak@example.com",
      backup_email_status: "verified",
      recipient: "none",
      paused: true,
      next_steps: [],
    });

    expect(screen.getByText(en.profile.emailPausedNotice)).toBeInTheDocument();
    const radios = screen.getAllByRole("radio");
    expect(radios[0]).not.toBeChecked();
    expect(radios[1]).not.toBeChecked();
  });
});
