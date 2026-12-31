import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
const { refresh, getSubscriptionQuote, setSubscription, cancelSubscription, revalidateSession } = vi.hoisted(() => ({ refresh: vi.fn(), getSubscriptionQuote: vi.fn(), setSubscription: vi.fn(), cancelSubscription: vi.fn(), revalidateSession: vi.fn() }));
vi.mock("@/hooks/use-session", () => ({ revalidateSession }));
vi.mock("next/navigation", () => ({ usePathname: () => window.location.pathname, useRouter: () => ({ refresh }) }));
vi.mock("@/app/_components/locale-provider", () => ({ useLocale: () => ({ locale: "en" }) }));
vi.mock("next-intl", () => ({ useLocale: () => "en", useTranslations: () => (key: string, values?: object) => key + (values ? JSON.stringify(values) : "") }));
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      passkey: { list: vi.fn(async () => ({ data: [], error: null })), delete: vi.fn() },
    },
  }),
}));
vi.mock("@/lib/api", async () => ({ ...await vi.importActual<typeof import("@/lib/api")>("@/lib/api"), getSubscriptionQuote, setSubscription, cancelSubscription }));
vi.mock("./credit-purchase", () => ({ CreditPurchase: () => null }));
import type { Me, Subscription } from "@/lib/api";
import { ProfilePageBody } from "./profile-page-body";
const subscription: Subscription = { status: "inactive", type: null, cadence: "none", expires_on: null, cancel_pending: false, next_adjustment_at: null };
const me: Me = { email: "a@example.com", credit_balance: "4.01", delivery_email: null, email_verified_at: "2026-09-30T12:00:00Z", delivery_email_verified_at: null, tos_accepted_at: null, has_questionnaire: true, has_holdings: false, missing: [], pending_email_verifications: [], report_language: "en", report_currency: "USD", email_sections: ["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"], news_flash_enabled: false, email_delivery: { account_email: "a@example.com", account_email_verified: true, backup_email: null, backup_email_status: "none", recipient: "account", paused: false, next_steps: [] }, subscription };
function show(s: Partial<Subscription> = {}, verified = true) {
  render(<ProfilePageBody me={{ ...me, email_verified_at: verified ? me.email_verified_at : null, subscription: { ...subscription, ...s } }} hadLoadError={false} />);
  return screen.getByRole("combobox", { name: "reportScheduleHeading" });
}
const active = { status: "active", type: "weekly", cadence: "weekly", expires_on: "2026-11-15" } as const;
beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("fetch", vi.fn(async () => Response.json([])));
});
describe("subscription selector and account", () => {
  it.each(["inactive", "expired", "cancelled"] as const)("selector uses non-selectable placeholder for %s", (status) => {
    const select = show({ status, expires_on: "2026-11-15" });
    expect(select).toBeEnabled(); expect(select).toHaveValue("");
    expect(within(select).getByRole("option", { name: "subscriptionNoneOption" })).toBeDisabled();
    expect(within(select).getAllByRole("option")).toHaveLength(4);
    expect(within(select).queryByRole("option", { name: "subscriptionCancel" })).not.toBeInTheDocument();
  });
  it.each([false, true])("active selector preserves server type, cancel pending %s", (cancel_pending) => {
    const select = show({ ...active, cancel_pending });
    expect(select).toHaveValue("weekly"); expect(select).toBeEnabled();
    expect(within(select).getAllByRole("option")).toHaveLength(cancel_pending ? 4 : 5);
    expect(screen.getByText(`subscription${cancel_pending ? "Ends" : "Renews"}{"plan":"reportScheduleOptions.weekly","expires_on":"2026-11-15"}`)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: cancel_pending ? "subscriptionResume" : "subscriptionCancel" })).toBeEnabled();
  });
  it("unverified active subscription has an enabled selector and cancel option", () => {
    const select = show(active, false); expect(select).toBeEnabled();
    expect(select).toHaveValue("weekly");
    expect(screen.getByText("subscriptionVerifyEmail")).toBeInTheDocument();
    expect(within(select).getByRole("option", { name: "subscriptionCancel" })).toBeInTheDocument();
  });
  it.each(["inactive", "cancelled", "expired"] as const)("account highlights %s without a button", (status) => {
    show({ status, expires_on: "2026-11-15" });
    const notice = screen.getByText(status === "expired" ? 'subscriptionExpired{"expires_on":"2026-11-15"}' : "subscriptionNone");
    expect(notice).toHaveAttribute("data-slot", "badge");
    expect(screen.queryByRole("button", { name: "subscriptionCancel" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "subscriptionResume" })).not.toBeInTheDocument();
  });
});

import { ApiError, type SubscriptionQuote } from "@/lib/api";
const quote: SubscriptionQuote = { cadence: "mwf", action: "subscribe", type: "mwf", fee: "1.99", returned: "0.50", balance: "4.01", balance_after: "2.52", sufficient: true, period_start: "2026-10-31", expires_on: "2026-11-30", first_report_at: "2026-11-02T17:00:00-05:00", needs_holdings: false, blocked: null };
async function choose(q: Partial<SubscriptionQuote> = {}) {
  getSubscriptionQuote.mockResolvedValue({ ...quote, ...q });
  const select = show(); fireEvent.change(select, { target: { value: "mwf" } });
  expect(select).toHaveValue("");
  return screen.findByRole("alertdialog");
}
describe("subscription dialogs and writes", () => {
  it.each(["subscribe", "change", "resume"] as const)("renders quote lines for %s in order with holdings warning", async (action) => {
    const dialog = await choose({ action, needs_holdings: true });
    const lines = Array.from(dialog.querySelectorAll("p")).map(p => p.textContent);
    expect(lines).toEqual([
      "subscriptionDescription.mwf",
      ...(action === "resume" ? ['subscriptionContinues{"expires_on":"2026-11-30"}'] : ['subscriptionFee{"fee":"1.99"}', 'subscriptionBalance{"balance":"4.01"}']),
      ...(action === "change" ? ['subscriptionReturned{"returned":"0.50"}', "subscriptionStartsToday"] : []),
      ...(action === "resume" ? [] : ['subscriptionBalanceAfter{"balance_after":"2.52"}', 'subscriptionPaidThrough{"expires_on":"2026-11-30"}']),
      'subscriptionFirstReport{"first_report_at":"2026-11-02 17:00 ET"}', "subscriptionNeedsHoldings", "subscriptionDailyRule",
    ]);
    if (action === "resume") {
      expect(within(dialog).getAllByText('subscriptionContinues{"expires_on":"2026-11-30"}')).toHaveLength(1);
      expect(within(dialog).queryByText(/^subscriptionBalanceAfter/)).not.toBeInTheDocument();
      expect(within(dialog).queryByText(/^subscriptionPaidThrough/)).not.toBeInTheDocument();
    }
    expect(within(dialog).getByRole("heading")).toHaveTextContent("subscriptionTitle.mwf");
    expect(within(dialog).getByRole("button", { name: "subscriptionConfirm" })).toBeEnabled();
    expect(getSubscriptionQuote).toHaveBeenCalledExactlyOnceWith("mwf");
  });
  it("disables insufficient Confirm and shows the top-up key", async () => {
    const dialog = await choose({ sufficient: false });
    expect(within(dialog).getByRole("button", { name: "subscriptionConfirm" })).toBeDisabled();
    expect(within(dialog).getByText("subscriptionTopUp")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionConfirm" }));
    expect(setSubscription).not.toHaveBeenCalled();
  });
  it("labels a discounted Jade fee as a limited-time offer, but not other quotes", async () => {
    const jade = await choose({ type: "jade", fee: "6.99" });
    expect(within(jade).getByText("subscriptionLimitedOffer")).toBeInTheDocument();
    cleanup();
    const other = await choose();
    expect(within(other).queryByText("subscriptionLimitedOffer")).not.toBeInTheDocument();
  });
  it("explains why an insufficient free Jade upgrade is blocked", async () => {
    const dialog = await choose({ type: "jade", action: "change", fee: "0.00", sufficient: false });
    expect(within(dialog).getByText("subscriptionFreeUpgradeTopUp")).toBeInTheDocument();
    expect(within(dialog).queryByText("subscriptionTopUp")).not.toBeInTheDocument();
    expect(within(dialog).getByRole("button", { name: "subscriptionConfirm" })).toBeDisabled();
  });
  it("confirms once, disables while pending, closes and refreshes on success", async () => {
    let resolve: (value: Subscription) => void = () => {};
    setSubscription.mockImplementation(() => new Promise<Subscription>(done => { resolve = done; }));
    const dialog = await choose(); const confirm = within(dialog).getByRole("button", { name: "subscriptionConfirm" });
    fireEvent.click(confirm); expect(confirm).toBeDisabled(); fireEvent.click(confirm);
    expect(setSubscription).toHaveBeenCalledExactlyOnceWith("mwf"); expect(cancelSubscription).not.toHaveBeenCalled();
    resolve(subscription);
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(revalidateSession).toHaveBeenCalledExactlyOnceWith();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });
  it.each(["daily_limit", "insufficient_credits", "no_change", "no_subscription"])("shows distinct 409 %s inside plan dialogs", async (code) => {
    setSubscription.mockRejectedValue(new ApiError(409, code));
    const dialog = await choose(); fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionConfirm" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(`subscriptionErrors.${code}`);
    expect(refresh).not.toHaveBeenCalled(); expect(revalidateSession).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionDismiss" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });
  it("none quotes open no dialog; failed quotes show the generic key", async () => {
    getSubscriptionQuote.mockResolvedValue({ ...quote, action: "none" });
    const select = show(active); fireEvent.change(select, { target: { value: "mwf" } });
    await waitFor(() => expect(select).toBeEnabled()); expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
    getSubscriptionQuote.mockRejectedValue(new Error("provider")); fireEvent.change(select, { target: { value: "mwf" } });
    expect(await screen.findByRole("alert")).toHaveTextContent("subscriptionError");
  });
  it("other write errors show the generic key", async () => {
    setSubscription.mockRejectedValue(new ApiError(500, "internal"));
    const dialog = await choose(); fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionConfirm" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("subscriptionError");
  });
  it.each(["selector", "cancel", "resume"])("daily lock blocks %s and displays 7h 12m", async (entry) => {
    const now = Date.now(); vi.spyOn(Date, "now").mockReturnValue(now);
    const select = show({ ...active, cancel_pending: entry === "resume", next_adjustment_at: new Date(now + (7 * 60 + 12) * 60000).toISOString() });
    if (entry === "selector") fireEvent.change(select, { target: { value: "mwf" } });
    else fireEvent.click(screen.getByRole("button", { name: entry === "resume" ? "subscriptionResume" : "subscriptionCancel" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent('subscriptionDailyLock{"hours":7,"minutes":12}');
    expect(select.nextElementSibling).toBe(alert);
    expect(alert.closest('[data-slot="card"]')).toBe(select.closest('[data-slot="card"]'));
    expect(screen.getByRole("heading", { level: 1 }).compareDocumentPosition(alert) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(getSubscriptionQuote).not.toHaveBeenCalled(); expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument(); vi.restoreAllMocks();
  });
  it.each(["selector", "account"])("cancel from %s shows expiry and calls cancelSubscription", async (entry) => {
    getSubscriptionQuote.mockResolvedValue({ ...quote, action: "none", expires_on: "2026-11-15" });
    cancelSubscription.mockResolvedValue(subscription); const select = show(active);
    if (entry === "selector") fireEvent.change(select, { target: { value: "cancel" } });
    else fireEvent.click(screen.getByRole("button", { name: "subscriptionCancel" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(within(dialog).getByText('subscriptionCancelBody{"expires_on":"2026-11-15"}')).toBeInTheDocument();
    expect(within(dialog).getByText("subscriptionDailyRule")).toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionConfirmCancellation" }));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(revalidateSession).toHaveBeenCalledExactlyOnceWith();
    expect(cancelSubscription).toHaveBeenCalledExactlyOnceWith(); expect(setSubscription).not.toHaveBeenCalled();
    await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  });
  it.each(["resume", "subscribe"] as const)("Account Resume confirms %s quote using setSubscription current type", async (action) => {
    getSubscriptionQuote.mockResolvedValue({ ...quote, type: "weekly", action }); setSubscription.mockResolvedValue(subscription);
    show({ ...active, cancel_pending: true, expires_on: action === "resume" ? "2026-11-15" : "2026-09-15" });
    fireEvent.click(screen.getByRole("button", { name: "subscriptionResume" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(getSubscriptionQuote).toHaveBeenCalledExactlyOnceWith("weekly");
    expect(within(dialog).queryByText('subscriptionContinues{"expires_on":"2026-11-30"}') !== null).toBe(action === "resume");
    expect(within(dialog).queryByText('subscriptionFee{"fee":"1.99"}') !== null).toBe(action === "subscribe");
    fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionConfirm" }));
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
    expect(revalidateSession).toHaveBeenCalledExactlyOnceWith(); expect(setSubscription).toHaveBeenCalledExactlyOnceWith("weekly"); expect(cancelSubscription).not.toHaveBeenCalled();
  });
});

it.each(["daily_limit", "insufficient_credits", "no_change", "no_subscription"])("cancel dialog shows 409 %s and re-enables confirmation", async code => {
  getSubscriptionQuote.mockResolvedValue({ ...quote, action: "none", expires_on: "2026-11-15" });
  cancelSubscription.mockRejectedValue(new ApiError(409, code)); show(active);
  fireEvent.click(screen.getByRole("button", { name: "subscriptionCancel" }));
  const dialog = await screen.findByRole("alertdialog");
  const confirm = within(dialog).getByRole("button", { name: "subscriptionConfirmCancellation" });
  fireEvent.click(confirm);
  expect(await within(dialog).findByRole("alert")).toHaveTextContent(`subscriptionErrors.${code}`);
  expect(confirm).toBeEnabled(); expect(refresh).not.toHaveBeenCalled(); expect(revalidateSession).not.toHaveBeenCalled();
  expect(cancelSubscription).toHaveBeenCalledExactlyOnceWith();
});
it("closing a plan dialog performs no write and hides conditional lines", async () => {
  const dialog = await choose();
  expect(within(dialog).queryByText("subscriptionNeedsHoldings")).not.toBeInTheDocument();
  expect(within(dialog).queryByText("subscriptionStartsToday")).not.toBeInTheDocument();
  fireEvent.click(within(dialog).getByRole("button", { name: "subscriptionDismiss" }));
  await waitFor(() => expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument());
  expect(setSubscription).not.toHaveBeenCalled(); expect(cancelSubscription).not.toHaveBeenCalled(); expect(refresh).not.toHaveBeenCalled(); expect(revalidateSession).not.toHaveBeenCalled();
});
