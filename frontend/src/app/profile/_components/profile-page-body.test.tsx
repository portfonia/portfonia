import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

const { routerRefresh } = vi.hoisted(() => ({ routerRefresh: vi.fn() }));
vi.mock("next/navigation", () => ({
  usePathname: () => "/profile",
  useRouter: () => ({ refresh: routerRefresh }),
}));
// ProfilePageBody now (indirectly) imports lib/api.ts's resendEmailVerification
// (issue #262), whose module pulls logout() from the server-only-guarded
// Supabase server client — mock it like holdings-manager.test.tsx does.
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      signOut: vi.fn(async () => ({ error: null })),
      registerPasskey: vi.fn(async () => ({ data: null, error: null })),
      passkey: {
        list: vi.fn(async () => ({ data: [], error: null })),
        delete: vi.fn(async () => ({ data: null, error: null })),
      },
    },
  }),
  createPasskeyCheckClient: () => ({
    auth: {
      signInWithPasskey: vi.fn(async () => ({ data: { session: null, user: null }, error: null })),
      signOut: vi.fn(async () => ({ error: null })),
    },
  }),
}));
// Partial mock of lib/api.ts so the resend success path can be exercised
// (PR #270 review: no test covered a successful resend re-enabling the
// buttons) — same importActual pattern as questionnaire-form.test.tsx.
// createEmailVerification is the issue #289 sibling flow (fresh verification
// for an account's own known address, no existing record required).
const {
  resendEmailVerification,
  createEmailVerification,
  updateReportLanguage,
  updateReportCurrency,
  updateEmailSections,
  updateNewsFlash,
} = vi.hoisted(() => ({
  resendEmailVerification: vi.fn(),
  createEmailVerification: vi.fn(),
  updateReportLanguage: vi.fn(),
  updateReportCurrency: vi.fn(),
  updateEmailSections: vi.fn(),
  updateNewsFlash: vi.fn(),
}));
vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    resendEmailVerification,
    createEmailVerification,
    updateReportLanguage,
    updateReportCurrency,
    updateEmailSections,
    updateNewsFlash,
  };
});

import { LocaleProvider } from "@/app/_components/locale-provider";
import type { Me, PendingEmailVerification } from "@/lib/api";
import { ApiError } from "@/lib/api";
import en from "@/locales/en.json";
import zhHans from "@/locales/zh-Hans.json";
import zhHant from "@/locales/zh-Hant.json";
import { ProfilePageBody } from "./profile-page-body";

beforeEach(() => {
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
    if (String(input) === "/api/me/sessions") return Response.json([]);
    return new Response(null, { status: 204 });
  }));
});

function renderBody(me: Me | null, hadLoadError = false) {
  return render(
    <LocaleProvider routeLocale={null}>
      <ProfilePageBody me={me} hadLoadError={hadLoadError} />
    </LocaleProvider>,
  );
}

it("does not render a purchase notice from a completed purchase query", () => {
  renderBody(BASE_ME);
  expect(screen.queryByText(
    "Payment received. Your credits will appear here shortly; refresh this page in a minute.",
  )).not.toBeInTheDocument();
});

// Section titles render as divs (CardTitle), so order is asserted on
// `data-slot="card-title"` nodes rather than heading roles.
function sectionTitles(): string[] {
  return Array.from(document.querySelectorAll('[data-slot="card-title"]')).map(
    (el) => el.textContent ?? "",
  );
}

function reportManagementCard(): HTMLElement {
  // Issue #390: delivery email lives inside Report management, whose
  // CardTitle is unique. The gap card still renders a "Report delivery
  // email" purpose label (a span), so that string is not unique.
  const title = screen
    .getAllByText("Report management")
    .find((el) => el.closest('[data-slot="card-title"]') !== null);
  if (!title) throw new Error("report-management card title not found");
  const card = title.closest('[data-slot="card"]');
  if (!(card instanceof HTMLElement)) {
    throw new Error("report-management card not found");
  }
  return card;
}

function deliveryCard(): HTMLElement {
  return reportManagementCard();
}

const PENDING: PendingEmailVerification = {
  id: "v-1",
  purpose: "account_email",
  email: "new-user@example.com",
  status: "pending",
  expires_at: "2026-09-01T00:00:00Z",
  last_sent_at: "2026-08-30T00:00:00Z",
};

const BASE_ME: Me = {
  email: "user@example.com",
  subscription: { status: "inactive", type: null, cadence: "none", expires_on: null, cancel_pending: false, next_adjustment_at: null },
  credit_balance: "5.00",
  delivery_email: null,
  email_verified_at: null,
  delivery_email_verified_at: null,
  tos_accepted_at: null,
  has_questionnaire: false,
  has_holdings: false,
  missing: ["questionnaire", "holdings"],
  pending_email_verifications: [],
  report_language: "en",
  report_currency: "USD",
  email_sections: ["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"],
  news_flash_enabled: false,
  email_delivery: { account_email: "user@example.com", account_email_verified: false, backup_email: null, backup_email_status: "none", recipient: "none", paused: false, next_steps: [] },
};

describe("ProfilePageBody", () => {
  beforeEach(() => {
    resendEmailVerification.mockReset();
    createEmailVerification.mockReset();
    updateReportLanguage.mockReset();
    updateReportCurrency.mockReset();
    updateEmailSections.mockReset();
    routerRefresh.mockReset();
  });

  it("shows a load error and nothing else when the fetch failed", () => {
    renderBody(null, true);

    expect(screen.getByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("user@example.com")).not.toBeInTheDocument();
  });

  it("shows the account email read-only", () => {
    renderBody(BASE_ME);

    // BASE_ME has no delivery_email, so the account email legitimately
    // appears twice (account row + delivery-email fallback row).
    expect(screen.getAllByText("user@example.com").length).toBeGreaterThanOrEqual(1);
  });

  it("shows credits as a plain read-only balance in the Account card", () => {
    renderBody(BASE_ME);
    const title = screen.getByText("Account");
    const card = title.closest('[data-slot="card"]');
    if (!(card instanceof HTMLElement)) throw new Error("Account card not found");
    expect(within(card).getByText("Credits")).toBeInTheDocument();
    expect(within(card).getByText("5.00")).toBeInTheDocument();
    expect(card.textContent).not.toMatch(/\$|USD/);
  });

  it("keeps the Credits label in English in all three locales", () => {
    expect([en, zhHans, zhHant].map((catalog) => catalog.profile.accountCreditsLabel)).toEqual([
      "Credits",
      "Credits",
      "Credits",
    ]);
  });

  it("shows the account email and backup email input when no backup is set (#979)", () => {
    renderBody({ ...BASE_ME, delivery_email: null });

    const card = reportManagementCard();
    expect(within(card).getByText(en.profile.receivingEmailHeading)).toBeInTheDocument();
    expect(within(card).getByText("user@example.com")).toBeInTheDocument();
    expect(within(card).getByRole("textbox", { name: en.profile.backupEmailGroup })).toBeInTheDocument();
  });

  it("shows the backup email when it is set (#979)", () => {
    renderBody({
      ...BASE_ME,
      delivery_email: "reports@example.com",
      email_delivery: {
        ...BASE_ME.email_delivery,
        backup_email: "reports@example.com",
        backup_email_status: "verified",
        recipient: "backup",
      },
    });

    expect(within(deliveryCard()).getByText("reports@example.com")).toBeInTheDocument();
  });

  it("links the Holdings investment-style control to /questionnaire in default mode (no onboarding query)", () => {
    renderBody(BASE_ME);

    expect(screen.getByRole("link", { name: en.profile.holdingsNavInvestmentStyle })).toHaveAttribute(
      "href",
      "/questionnaire",
    );
  });

  it("allows unverified subscription selection and account deletion", () => {
    renderBody(BASE_ME);

    expect(screen.getByRole("combobox", { name: /report schedule/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Delete account" })).toBeEnabled();
    expect(screen.getByLabelText("Email")).toHaveAttribute("type", "email");
    expect(screen.getByRole("button", { name: "Confirm" })).toBeDisabled();
    const danger = screen.getByRole("button", { name: "Delete account" }).closest('[data-slot="card"]');
    expect(danger).not.toHaveTextContent(/not implemented yet/i);
  });

  it("renders the Holdings section with four existing-page links (issue #390)", () => {
    renderBody(BASE_ME);

    expect(screen.getByRole("link", { name: /^portfolio overview$/i })).toHaveAttribute(
      "href",
      "/portfolio",
    );
    expect(screen.getByRole("link", { name: /^performance$/i })).toHaveAttribute(
      "href",
      "/portfolio/performance",
    );
    expect(screen.getByRole("link", { name: /^holdings management$/i })).toHaveAttribute(
      "href",
      "/holdings",
    );
    expect(screen.getByRole("link", { name: en.profile.holdingsNavInvestmentStyle })).toHaveAttribute(
      "href",
      "/questionnaire",
    );
    expect(
      screen.queryByText(/see your total value, p&l, and breakdowns/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/update the preferences that shape which facts/i),
    ).not.toBeInTheDocument();
  });

  it("puts language, currency, cadence, and receiving email in Report management (issue #390/#979)", () => {
    renderBody(BASE_ME);

    const card = reportManagementCard();
    expect(within(card).getByRole("combobox", { name: /report language/i })).toBeEnabled();
    expect(within(card).getByRole("combobox", { name: /report currency/i })).toBeEnabled();
    expect(within(card).getByRole("combobox", { name: /report schedule/i })).toBeEnabled();
    expect(within(card).getByText(en.profile.subscriptionVerifyEmail)).toBeInTheDocument();
    expect(within(card).getByText(en.profile.receivingEmailHeading)).toBeInTheDocument();
  });

  it("renders a Change password link and no inline password fields (issue #393)", () => {
    renderBody(BASE_ME);

    expect(screen.getByRole("link", { name: /^change password$/i })).toHaveAttribute(
      "href",
      "/profile/change-password",
    );
    expect(screen.queryByLabelText(/current password/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/^new password$/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/confirm new password/i)).not.toBeInTheDocument();
  });

  it("renders a gap card with a button per missing item, neither carrying ?onboarding=1 (issue #221 §2.6)", () => {
    renderBody({ ...BASE_ME, missing: ["questionnaire", "holdings"] });

    const questionnaireLink = screen.getByRole("link", { name: en.profile.missingSetupQuestionnaire });
    expect(questionnaireLink).toHaveAttribute("href", "/questionnaire");
    const holdingsLink = screen.getByRole("link", { name: /add your holdings/i });
    expect(holdingsLink).toHaveAttribute("href", "/holdings");
  });

  it("shows only the button for the item still missing when one is already done", () => {
    renderBody({ ...BASE_ME, has_questionnaire: true, missing: ["holdings"] });

    expect(
      screen.queryByRole("link", { name: en.profile.missingSetupQuestionnaire }),
    ).not.toBeInTheDocument();
    expect(screen.getByRole("link", { name: /add your holdings/i })).toBeInTheDocument();
  });

  it("renders no gap card at all when `missing` is empty", () => {
    renderBody({ ...BASE_ME, has_questionnaire: true, has_holdings: true, missing: [] });

    expect(
      screen.queryByRole("link", { name: en.profile.missingSetupQuestionnaire }),
    ).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /add your holdings/i })).not.toBeInTheDocument();
    // The rest of the page still renders — an empty `missing` doesn't hide
    // anything else.
    expect(screen.getByRole("link", { name: /^portfolio overview$/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Delete account" })).toBeEnabled();
  });
});

describe("Section order (issue #269 §1/§4, issue #308)", () => {
  it("orders Holdings before Report management, and Change password before Delete account", () => {
    renderBody({ ...BASE_ME, pending_email_verifications: [PENDING] });

    const titles = sectionTitles();
    expect(titles).toEqual([
      "Finish setting up your account",
      "Email verification",
      "Account",
      "Holdings",
      "Report management",
      "Refer someone",
      "Where you're signed in",
      "Passkeys",
      "Change password",
      "Delete account",
    ]);
  });

  it("keeps Email Verification as the first section when the gap card does not render", () => {
    renderBody({
      ...BASE_ME,
      has_questionnaire: true,
      has_holdings: true,
      missing: [],
      pending_email_verifications: [PENDING],
    });

    const titles = sectionTitles();
    expect(titles[0]).toBe("Email verification");
    expect(titles[1]).toBe("Account");
  });
});

describe("Urgency + danger zone styling (issue #269 §2/§5)", () => {
  it("gives the gap card the urgent (pink) variant", () => {
    renderBody(BASE_ME);

    const link = screen.getByRole("link", { name: en.profile.missingSetupQuestionnaire });
    expect(link.closest('[data-variant="urgent"]')).not.toBeNull();
  });

  it("gives the Email Verification section the urgent (pink) variant", () => {
    renderBody({ ...BASE_ME, pending_email_verifications: [PENDING] });

    const title = screen.getByText("Email verification");
    expect(title.closest('[data-variant="urgent"]')).not.toBeNull();
  });

  it("wraps Delete account in the danger (red border) variant, not the urgent fill", () => {
    renderBody(BASE_ME);

    const deleteButton = screen.getByRole("button", { name: "Delete account" });
    const dangerCard = deleteButton.closest('[data-variant="danger"]');
    expect(dangerCard).not.toBeNull();
    // The danger zone is a border-only treatment — no pink fill.
    expect(deleteButton.closest('[data-variant="urgent"]')).toBeNull();
  });
});

describe("Email Verification section render condition (issue #269 §1/§3)", () => {
  it("shows the no-valid-recipient warning when nothing is verified, even with an empty list", () => {
    renderBody(BASE_ME);

    // Issue #290: the full new string — first sentence plus the send-stop.
    expect(
      screen.getByText(
        /no verified receiving email address\. reports will not be sent until an address is verified\./i,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /resend/i })).not.toBeInTheDocument();
  });

  it("renders nothing when nothing is pending and at least one address is verified", () => {
    renderBody({ ...BASE_ME, email_verified_at: "2026-08-30T00:00:00Z" });

    expect(screen.queryByText(/email verification/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/no verified receiving email address/i)).not.toBeInTheDocument();
  });

  it("lists each pending record with email, purpose and status", () => {
    renderBody({ ...BASE_ME, pending_email_verifications: [PENDING] });

    expect(screen.getByText("new-user@example.com")).toBeInTheDocument();
    expect(
      screen.getByText(/^waiting for your confirmation$/i),
    ).toBeInTheDocument();
    expect(screen.getByText(/^used for: account email$/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /resend/i })).toBeEnabled();
  });

  it("shows the no-valid-recipient warning in addition to the pending list when both apply (issue #269 §3)", () => {
    renderBody({ ...BASE_ME, pending_email_verifications: [PENDING] });

    // "in addition to (not instead of)" — the warning renders alongside the
    // list rows, not instead of them (PR #270 review: no test pinned this).
    expect(
      screen.getByText(/no verified receiving email address/i),
    ).toBeInTheDocument();
    expect(screen.getByText("new-user@example.com")).toBeInTheDocument();
  });

  it("marks an undeliverable record with the delivery-failed wording", () => {
    renderBody({
      ...BASE_ME,
      pending_email_verifications: [
        {
          ...PENDING,
          id: "v-2",
          purpose: "account_email",
          email: "typo@example.com",
          status: "undeliverable",
        },
      ],
    });

    expect(screen.getByText(/delivery failed/i)).toBeInTheDocument();
  });
});

describe("Resend success path (PR #270 review finding 1)", () => {
  it("re-enables the inline resend button after a successful resend", async () => {
    resendEmailVerification.mockResolvedValue(undefined);
    renderBody({
      ...BASE_ME,
      pending_email_verifications: [
        {
          ...PENDING,
          id: "v-3",
          purpose: "account_email",
          email: "user@example.com",
        },
      ],
    });
    const card = deliveryCard();

    const button = within(card).getByRole("button", { name: /resend/i });
    expect(button).toBeEnabled();
    await userEvent.click(button);
    expect(resendEmailVerification).toHaveBeenCalledWith("v-3");

    await waitFor(() => {
      const after = within(card).getByRole("button", { name: /resend/i });
      expect(after).toBeEnabled();
    });
  });

  it("re-enables the list resend button after a successful resend", async () => {
    resendEmailVerification.mockResolvedValue(undefined);
    renderBody({ ...BASE_ME, pending_email_verifications: [PENDING] });

    const button = screen.getByRole("button", { name: /resend/i });
    await userEvent.click(button);

    await waitFor(() => {
      const after = screen.getByRole("button", { name: /resend/i });
      expect(after).toBeEnabled();
    });
  });
});

describe("Receiving email section status treatment (#979)", () => {
  it("renders backup address with pending status and Resend/Remove buttons", () => {
    renderBody({
      ...BASE_ME,
      delivery_email: "reports@example.com",
      email_verified_at: "2026-08-30T00:00:00Z",
      email_delivery: {
        ...BASE_ME.email_delivery,
        account_email_verified: true,
        backup_email: "reports@example.com",
        backup_email_status: "pending",
        recipient: "account",
      },
    });

    const card = deliveryCard();
    expect(within(card).getByText("reports@example.com")).toBeInTheDocument();
    expect(within(card).getByText(en.profile.emailStatusPending)).toBeInTheDocument();
    expect(within(card).getByRole("button", { name: en.profile.resendBackupButton })).toBeEnabled();
    expect(within(card).getByRole("button", { name: en.profile.removeBackupButton })).toBeEnabled();
  });

  it("marks unverified account email as not verified", () => {
    renderBody(BASE_ME);

    const card = deliveryCard();
    expect(within(card).getByText("user@example.com")).toBeInTheDocument();
    expect(within(card).getByText(en.profile.emailStatusUnverified)).toBeInTheDocument();
  });

  it("renders verified backup with no resend button and checked radio", () => {
    renderBody({
      ...BASE_ME,
      delivery_email: "reports@example.com",
      email_verified_at: "2026-08-30T00:00:00Z",
      delivery_email_verified_at: "2026-08-30T00:00:00Z",
      email_delivery: {
        ...BASE_ME.email_delivery,
        account_email_verified: true,
        backup_email: "reports@example.com",
        backup_email_status: "verified",
        recipient: "backup",
      },
    });

    const card = deliveryCard();
    expect(within(card).getByText("reports@example.com")).toBeInTheDocument();
    expect(within(card).queryByRole("button", { name: en.profile.resendBackupButton })).not.toBeInTheDocument();
    const radios = within(card).getAllByRole("radio");
    expect(radios[1]).toBeChecked();
  });
});

describe("No-verified-recipient self-service recovery (issue #289 item 3)", () => {
  beforeEach(() => {
    createEmailVerification.mockReset();
    routerRefresh.mockReset();
  });

  function verificationCard(): HTMLElement {
    const heading = screen.getByText(en.profile.emailVerificationHeading);
    const card = heading.closest('[data-slot="card"]');
    if (!card) throw new Error("Email verification card not found");
    return card as HTMLElement;
  }

  it("shows a Send verification button for the account email when nothing is verified", () => {
    renderBody(BASE_ME);

    const card = verificationCard();
    expect(within(card).getByText("user@example.com")).toBeInTheDocument();
    const accountButton = within(card).getByRole("button", { name: en.profile.emailVerificationSendButton });
    expect(accountButton).toBeEnabled();
    expect(within(card).getAllByRole("button", { name: en.profile.emailVerificationSendButton })).toHaveLength(1);
  });

  it("keeps backup email out of the Email verification card (#979)", () => {
    renderBody({
      ...BASE_ME,
      delivery_email: "reports@example.com",
      email_delivery: {
        ...BASE_ME.email_delivery,
        backup_email: "reports@example.com",
        backup_email_status: "unverified",
      },
    });

    const card = verificationCard();
    expect(within(card).queryByText("reports@example.com")).not.toBeInTheDocument();
    expect(within(card).getAllByRole("button", { name: en.profile.emailVerificationSendButton })).toHaveLength(1);
  });

  it("calls createEmailVerification with account_email for the account row", async () => {
    createEmailVerification.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderBody(BASE_ME);

    await user.click(
      within(verificationCard()).getByRole("button", { name: en.profile.emailVerificationSendButton }),
    );

    expect(createEmailVerification).toHaveBeenCalledWith("account_email");
  });

  it("refreshes the page data after a successful send (router.refresh, never a hard reload)", async () => {
    createEmailVerification.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderBody(BASE_ME);

    await user.click(
      within(verificationCard()).getByRole("button", { name: en.profile.emailVerificationSendButton }),
    );

    await waitFor(() => expect(routerRefresh).toHaveBeenCalled());
  });

  it("shows translated error copy on 429/503/other failures", async () => {
    const user = userEvent.setup();
    renderBody(BASE_ME);
    const button = () =>
      within(verificationCard()).getByRole("button", { name: en.profile.emailVerificationSendButton });

    createEmailVerification.mockRejectedValue(new ApiError(429, "too many"));
    await user.click(button());
    expect(await within(verificationCard()).findByRole("alert")).toHaveTextContent(
      /too many verification requests/i,
    );

    createEmailVerification.mockRejectedValue(new ApiError(503, "unavailable"));
    await user.click(button());
    expect(await within(verificationCard()).findByRole("alert")).toHaveTextContent(
      /temporarily unavailable/i,
    );

    createEmailVerification.mockRejectedValue(new ApiError(500, "boom"));
    await user.click(button());
    expect(await within(verificationCard()).findByRole("alert")).toHaveTextContent(
      /could not send the verification email/i,
    );
  });

});

describe("Report language (issue #308)", () => {
  it("renders a real, non-disabled selector defaulted to the account's current value", () => {
    renderBody({ ...BASE_ME, report_language: "zh" });

    const select = screen.getByRole("combobox", { name: /report language/i });
    expect(select).toBeEnabled();
    expect(select).toHaveValue("zh");
  });

  it("offers all three report languages in their own native script", () => {
    renderBody(BASE_ME);

    const select = screen.getByRole("combobox", { name: /report language/i });
    const options = within(select)
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(options).toEqual(["English", "\u7b80\u4f53\u4e2d\u6587", "\u7e41\u9ad4\u4e2d\u6587"]);
  });

  it("calls updateReportLanguage immediately on change, then router.refresh (no Save button, no hard reload)", async () => {
    updateReportLanguage.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, report_language: "en" });

    const select = screen.getByRole("combobox", { name: /report language/i });
    await user.selectOptions(select, "zh-Hant");

    expect(updateReportLanguage).toHaveBeenCalledWith("zh-Hant");
    await waitFor(() => expect(routerRefresh).toHaveBeenCalled());
    expect(
      screen.queryByRole("button", { name: /save/i }),
    ).not.toBeInTheDocument();
  });

  it("shows an error and leaves the control enabled when the update fails", async () => {
    updateReportLanguage.mockRejectedValue(new ApiError(500, "boom"));
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, report_language: "en" });

    const select = screen.getByRole("combobox", { name: /report language/i });
    await user.selectOptions(select, "zh");

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(select).toBeEnabled();
  });
});

describe("Email sections (issue #967)", () => {
  it("renders six checkboxes reflecting me.email_sections and hides all-off notice when any is on", () => {
    renderBody({ ...BASE_ME, email_sections: ["macro", "exposure"] });
    const card = reportManagementCard();
    const checkboxes = within(card).getAllByRole("checkbox");
    expect(checkboxes).toHaveLength(6);
    expect(checkboxes.map((cb) => (cb as HTMLInputElement).checked)).toEqual([
      false,
      false,
      true,
      false,
      false,
      true,
    ]);
    expect(within(card).queryByText(en.profile.emailSectionsAllOff)).not.toBeInTheDocument();
  });

  it("sends the full new list on click and updates local state from the PATCH response", async () => {
    updateEmailSections
      .mockResolvedValueOnce({ email_sections: ["portfolio", "macro"] })
      .mockResolvedValueOnce({ email_sections: [] });
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, email_sections: ["macro", "exposure"] });
    const card = reportManagementCard();
    const checkboxes = within(card).getAllByRole("checkbox");

    await user.click(checkboxes[5]);
    expect(updateEmailSections).toHaveBeenNthCalledWith(1, ["macro"]);
    await waitFor(() =>
      expect(checkboxes.map((cb) => (cb as HTMLInputElement).checked)).toEqual([
        false,
        true,
        true,
        false,
        false,
        false,
      ]),
    );

    await user.click(checkboxes[2]);
    expect(updateEmailSections).toHaveBeenNthCalledWith(2, ["portfolio"]);
    await waitFor(() =>
      expect(checkboxes.map((cb) => (cb as HTMLInputElement).checked)).toEqual([
        false,
        false,
        false,
        false,
        false,
        false,
      ]),
    );
    expect(within(card).getByText(en.profile.emailSectionsAllOff)).toBeInTheDocument();
  });

  it("keeps previous state and shows an error when the update fails", async () => {
    updateEmailSections.mockRejectedValue(new ApiError(500, "boom"));
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, email_sections: ["macro"] });
    const card = reportManagementCard();
    const checkboxes = within(card).getAllByRole("checkbox");

    await user.click(checkboxes[2]);
    expect(await within(card).findByRole("alert")).toHaveTextContent(
      en.profile.emailSectionsError,
    );
    expect((checkboxes[2] as HTMLInputElement).checked).toBe(true);
    expect(within(card).queryByText(en.profile.emailSectionsAllOff)).not.toBeInTheDocument();
  });

  it("shows the all-off text when me.email_sections is empty", () => {
    renderBody({ ...BASE_ME, email_sections: [] });
    const card = reportManagementCard();
    const checkboxes = within(card).getAllByRole("checkbox");
    expect(checkboxes.map((cb) => (cb as HTMLInputElement).checked)).toEqual([
      false,
      false,
      false,
      false,
      false,
      false,
    ]);
    expect(within(card).getByText(en.profile.emailSectionsAllOff)).toBeInTheDocument();
  });

  it("News Flash control appears for active Jade only, follows response, and reverts with error on failure", async () => {
    const jadeSub = {
      status: "active",
      type: "jade",
      cadence: "daily",
      expires_on: "2027-01-29",
      cancel_pending: false,
      next_adjustment_at: null,
    } as const;
    // Active non-Jade hides control
    const { unmount: unmountDaily } = renderBody({
      ...BASE_ME,
      subscription: { ...jadeSub, type: "daily" },
    });
    expect(screen.queryByRole("checkbox", { name: en.profile.newsFlashLabel })).not.toBeInTheDocument();
    unmountDaily();

    // Inactive Jade hides control
    const { unmount: unmountInactiveJade } = renderBody({
      ...BASE_ME,
      subscription: { ...jadeSub, status: "inactive" },
    });
    expect(screen.queryByRole("checkbox", { name: en.profile.newsFlashLabel })).not.toBeInTheDocument();
    unmountInactiveJade();

    // Saved true starts checked
    const { unmount: unmountTrue } = renderBody({
      ...BASE_ME,
      subscription: jadeSub,
      news_flash_enabled: true,
    });
    expect(
      (screen.getByRole("checkbox", { name: en.profile.newsFlashLabel }) as HTMLInputElement).checked,
    ).toBe(true);
    unmountTrue();

    // Response differing from request wins, and error keeps previous state
    updateNewsFlash
      .mockResolvedValueOnce({ news_flash_enabled: false })
      .mockResolvedValueOnce({ news_flash_enabled: true })
      .mockRejectedValueOnce(new ApiError(500, "boom"));
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, subscription: jadeSub, news_flash_enabled: false });
    const card = reportManagementCard();
    const flashCheckbox = within(card).getByRole("checkbox", {
      name: en.profile.newsFlashLabel,
    }) as HTMLInputElement;
    expect(flashCheckbox.checked).toBe(false);

    await user.click(flashCheckbox);
    expect(updateNewsFlash).toHaveBeenNthCalledWith(1, true);
    await waitFor(() => expect(flashCheckbox.checked).toBe(false));

    await user.click(flashCheckbox);
    expect(updateNewsFlash).toHaveBeenNthCalledWith(2, true);
    await waitFor(() => expect(flashCheckbox.checked).toBe(true));

    await user.click(flashCheckbox);
    expect(updateNewsFlash).toHaveBeenNthCalledWith(3, false);
    expect(await within(card).findByRole("alert")).toHaveTextContent(en.profile.newsFlashError);
    expect(flashCheckbox.checked).toBe(true);
  });

  it("initializes six checked boxes when rerendering from load error to a valid me", () => {
    const { rerender } = renderBody(null, true);
    rerender(
      <LocaleProvider routeLocale={null}>
        <ProfilePageBody me={BASE_ME} hadLoadError={false} />
      </LocaleProvider>,
    );
    const card = reportManagementCard();
    const checkboxes = within(card).getAllByRole("checkbox");
    expect(checkboxes).toHaveLength(6);
    expect(checkboxes.map((cb) => (cb as HTMLInputElement).checked)).toEqual([
      true,
      true,
      true,
      true,
      true,
      true,
    ]);
  });
});

describe("Report currency (issue #350 item 1)", () => {
  it("renders a real, non-disabled selector defaulted to the account's current value", () => {
    renderBody({ ...BASE_ME, report_currency: "CNY" });

    const select = screen.getByRole("combobox", { name: /report currency/i });
    expect(select).toBeEnabled();
    expect(select).toHaveValue("CNY");
  });

  it("offers all 15 VALID_CURRENCIES", () => {
    renderBody(BASE_ME);

    const select = screen.getByRole("combobox", { name: /report currency/i });
    const options = within(select)
      .getAllByRole("option")
      .map((o) => o.textContent);
    expect(options).toHaveLength(15);
    expect(options).toContain("USD");
    expect(options).toContain("CNY");
  });

  it("calls updateReportCurrency immediately on change, then router.refresh", async () => {
    updateReportCurrency.mockResolvedValue(undefined);
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, report_currency: "USD" });

    const select = screen.getByRole("combobox", { name: /report currency/i });
    await user.selectOptions(select, "CNY");

    expect(updateReportCurrency).toHaveBeenCalledWith("CNY");
    await waitFor(() => expect(routerRefresh).toHaveBeenCalled());
  });

  it("shows an error and leaves the control enabled when the update fails", async () => {
    updateReportCurrency.mockRejectedValue(new ApiError(500, "boom"));
    const user = userEvent.setup();
    renderBody({ ...BASE_ME, report_currency: "USD" });

    const select = screen.getByRole("combobox", { name: /report currency/i });
    await user.selectOptions(select, "CNY");

    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(select).toBeEnabled();
  });
});

describe("Send verification button hiding", () => {
  it("hides Send verification in the Email verification card when account_email has an actionable row (PR #292 review)", () => {
    renderBody({
      ...BASE_ME,
      pending_email_verifications: [{ ...PENDING, id: "v-4", email: "user@example.com" }],
    });

    const card = screen.getByText(en.profile.emailVerificationHeading).closest('[data-slot="card"]') as HTMLElement;
    expect(within(card).queryByRole("button", { name: /send verification/i })).not.toBeInTheDocument();
    expect(within(card).getAllByRole("button", { name: /resend/i }).length).toBeGreaterThanOrEqual(1);
  });
});


it("polish_660_acceptance_3 retranslates the lock with frozen countdown values", async () => {
  const { NextIntlClientProvider } = await import("next-intl");
  const { fireEvent } = await import("@testing-library/react");
  const now = Date.now();
  const clock = vi.spyOn(Date, "now").mockReturnValue(now);
  try {
    const me: Me = { ...BASE_ME, email_verified_at: "2026-10-04T12:00:00Z", subscription: { status: "active", type: "weekly", cadence: "weekly", expires_on: "2026-11-15", cancel_pending: false, next_adjustment_at: new Date(now + 40 * 60000).toISOString() } };
    const view = render(<LocaleProvider routeLocale={null}><NextIntlClientProvider locale="en" messages={en}><ProfilePageBody me={me} hadLoadError={false} /></NextIntlClientProvider></LocaleProvider>);
    fireEvent.change(screen.getByRole("combobox", { name: en.profile.reportScheduleHeading }), { target: { value: "mwf" } });
    expect(screen.getByRole("alert")).toHaveTextContent(en.profile.subscriptionDailyLock.replace("{hours}", "0").replace("{minutes}", "40"));
    clock.mockReturnValue(now + 2 * 60000);
    view.rerender(<LocaleProvider routeLocale={null}><NextIntlClientProvider locale="zh-Hans" messages={zhHans}><ProfilePageBody me={me} hadLoadError={false} /></NextIntlClientProvider></LocaleProvider>);
    expect(screen.getByRole("alert")).toHaveTextContent(zhHans.profile.subscriptionDailyLock.replace("{hours}", "0").replace("{minutes}", "40"));
  } finally {
    clock.mockRestore();
  }
});

describe("referrals (#675)", () => {
  it.each([
    ["en", en],
    ["zh-Hans", zhHans],
    ["zh-Hant", zhHant],
  ])("renders the referral card in %s without rates or amounts", async (locale, messages) => {
    const { NextIntlClientProvider } = await import("next-intl");
    render(<LocaleProvider routeLocale={null}><NextIntlClientProvider locale={locale} messages={messages}><ProfilePageBody me={BASE_ME} hadLoadError={false} /></NextIntlClientProvider></LocaleProvider>);
    const title = await screen.findByText(messages.profile.inviteHeading);
    const card = title.closest('[data-slot="card"]');
    expect(card).not.toBeNull();
    expect((card?.textContent ?? "").replace(/\b90\b/, "")).not.toMatch(/\d|%/);
    expect(card?.querySelector('input[type="email"]')).toBeInTheDocument();
  });

  it("submits the email and locale, thanks the user, and clears the input", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ status: 200, ok: true });
    vi.stubGlobal("fetch", fetchMock);
    renderBody(BASE_ME);
    const input = screen.getByLabelText("Email");
    const user = userEvent.setup();
    const button = screen.getByRole("button", { name: "Confirm" });
    expect(button).toBeDisabled();
    await user.type(input, "friend@example.com");
    await user.click(button);
    await screen.findByText("Thank you for your referral");
    expect(input).toHaveValue("");
    expect(fetchMock).toHaveBeenCalledWith("/api/me/referrals", expect.objectContaining({ method: "POST", body: JSON.stringify({ email: "friend@example.com", locale: "en" }) }));
    expect(screen.getByRole("alertdialog")).toHaveTextContent("Thank you for your referral");
    vi.unstubAllGlobals();
  });

  it.each([
    [422, "Please enter an email address."],
    [429, "You've reached today's referral limit. Please try again tomorrow."],
  ])("shows the %s submission message", async (status, message) => {
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      if (String(input) === "/api/me/sessions") return Response.json([]);
      return { status, ok: false };
    }));
    renderBody(BASE_ME);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Email"), "friend@example.com");
    await user.click(screen.getByRole("button", { name: "Confirm" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    vi.unstubAllGlobals();
  });
});

it.each([["es", "en"], ["zh-Hant", "zh-Hant"]] as const)("acceptance_10 referral posts %s as %s", async (locale, expected) => {
  const fetchMock = vi.fn().mockResolvedValue({ status: 200, ok: true });
  const original = global.fetch;
  global.fetch = fetchMock;
  try {
    const user = userEvent.setup();
    render(<LocaleProvider routeLocale={locale}><ProfilePageBody me={BASE_ME} hadLoadError={false} /></LocaleProvider>);
    const input = document.querySelector<HTMLInputElement>("#referral-email");
    if (!input) throw new Error("Referral input missing");
    await user.type(input, "friend@example.com");
    const form = input.closest("form");
    if (!form) throw new Error("Referral form missing");
    await user.click(within(form).getByRole("button"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith("/api/me/referrals", expect.objectContaining({ body: JSON.stringify({ email: "friend@example.com", locale: expected }) })));
  } finally { global.fetch = original; }
});
