import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
const { refresh, setJadeCadence, getSubscriptionQuote, setSubscription, cancelSubscription } = vi.hoisted(() => ({ refresh: vi.fn(), setJadeCadence: vi.fn(), getSubscriptionQuote: vi.fn(), setSubscription: vi.fn(), cancelSubscription: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh }) }));
vi.mock("@/hooks/use-session", () => ({ revalidateSession: vi.fn() }));
vi.mock("next-intl", () => ({ useTranslations: () => (key: string, values?: object) => key + (values ? JSON.stringify(values) : "") }));
vi.mock("@/lib/api", async () => ({ ...await vi.importActual<typeof import("@/lib/api")>("@/lib/api"), setJadeCadence, getSubscriptionQuote, setSubscription, cancelSubscription }));
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("./correlation-section", () => ({ CorrelationSection: () => <div data-testid="correlation-section" /> }));
vi.mock("./style-section", () => ({ StyleSection: () => <div data-testid="style-section" /> }));
vi.mock("./stress-section", () => ({ StressSection: () => <div data-testid="stress-section" /> }));
vi.mock("./tail-risk-section", () => ({ TailRiskSection: () => <div data-testid="tail-risk-section" /> }));
vi.mock("./replay-section", () => ({ ReplaySection: () => <div data-testid="replay-section" /> }));
vi.mock("@/app/_components/locale-provider", () => ({ useLocalizedHref: () => (path: string) => path, useLocale: () => ({ locale: "en" }) }));
import type { Me } from "@/lib/api";
import { JadePageBody } from "./jade-page-body";
const me: Me = { email: "jade@example.com", credit_balance: "10.00", delivery_email: null, email_verified_at: "2026-10-01T12:00:00Z", delivery_email_verified_at: null, tos_accepted_at: null, has_questionnaire: true, has_holdings: false, missing: [], pending_email_verifications: [], report_language: "en", report_currency: "USD", email_sections: ["key_changes", "portfolio", "macro", "calendar", "holdings", "exposure"], news_flash_enabled: false, email_delivery: { account_email: "jade@example.com", account_email_verified: true, backup_email: null, backup_email_status: "none", recipient: "account", paused: false, next_steps: [] }, subscription: { status: "inactive", type: null, cadence: "none", expires_on: null, cancel_pending: false, next_adjustment_at: null } };
const active: Me = { ...me, subscription: { ...me.subscription, status: "active", type: "jade", cadence: "weekly", expires_on: "2026-11-16" } };
beforeEach(() => { vi.clearAllMocks(); });
it("A9 inactive offers subscription without schedule", () => {
  render(<JadePageBody guest={false} demo={null} me={me} hadLoadError={false} />);
  expect(screen.getByRole("button", { name: "subscribe" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "subscribe" })).not.toHaveClass("h-auto");
  expect(screen.getByRole("button", { name: "subscribe" })).toHaveClass("h-8");
  expect(screen.queryByRole("combobox")).not.toBeInTheDocument();
});
it("A9 unverified allows subscription and shows verification note", () => {
  render(<JadePageBody guest={false} demo={null} me={{ ...me, email_verified_at: null }} hadLoadError={false} />);
  expect(screen.getByRole("button", { name: "subscribe" })).toBeEnabled();
  expect(screen.getByText("subscriptionVerifyEmail")).toBeInTheDocument();
});
it("A9 active shows cancel and current schedule; cadence writes bypass dialog and daily lock", async () => {
  setJadeCadence.mockResolvedValue({ ...active.subscription, cadence: "mwf" });
  render(<JadePageBody guest={false} demo={null} me={{ ...active, subscription: { ...active.subscription, next_adjustment_at: "2099-10-17T00:00:00-04:00" } }} hadLoadError={false} />);
  expect(screen.getByRole("button", { name: "subscriptionCancel" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "subscriptionCancel" })).not.toHaveClass("h-auto");
  expect(screen.getByRole("button", { name: "subscriptionCancel" })).toHaveClass("h-8");
  const select = screen.getByRole("combobox"); expect(select).toHaveValue("weekly");
  fireEvent.change(select, { target: { value: "mwf" } });
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce());
  expect(setJadeCadence).toHaveBeenCalledExactlyOnceWith("mwf");
  expect(getSubscriptionQuote).not.toHaveBeenCalled();
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(screen.getByText("subscriptionNeedsHoldings")).toBeInTheDocument();
});
it("A9 pending cancellation offers resume", () => {
  render(<JadePageBody guest={false} demo={null} me={{ ...active, subscription: { ...active.subscription, cancel_pending: true } }} hadLoadError={false} />);
  expect(screen.getByRole("button", { name: "subscriptionResume" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "subscriptionCancel" })).not.toBeInTheDocument();
});
it("A9 cadence failure keeps server value and shows error", async () => {
  setJadeCadence.mockRejectedValue(new Error("unavailable"));
  render(<JadePageBody guest={false} demo={null} me={active} hadLoadError={false} />);
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "daily" } });
  expect(await screen.findByRole("alert")).toHaveTextContent("cadenceError");
  expect(screen.getByRole("combobox")).toHaveValue("weekly");
  expect(refresh).not.toHaveBeenCalled();
});
it("Jade subscription quote uses the shared dialog and shows cadence", async () => {
  getSubscriptionQuote.mockResolvedValue({ action: "subscribe", type: "jade", cadence: "daily", fee: "9.99", balance: "10.00", returned: "0.00", balance_after: "0.01", sufficient: true, expires_on: "2026-11-16", first_report_at: "2026-10-16T17:00:00-04:00", needs_holdings: true });
  render(<JadePageBody guest={false} demo={null} me={me} hadLoadError={false} />);
  fireEvent.click(screen.getByRole("button", { name: "subscribe" }));
  expect(await screen.findByRole("alertdialog")).toHaveTextContent('subscriptionJadeCadence{"cadence":"reportScheduleOptions.daily"}');
  expect(getSubscriptionQuote).toHaveBeenCalledExactlyOnceWith("jade");
});
it("load failure uses existing Profile error copy", () => {
  render(<JadePageBody guest={false} demo={null} me={null} hadLoadError />);
  expect(screen.getByRole("alert")).toHaveTextContent("errorLoadFailed");
});
it("375px component check keeps schedule full width and subscription controls wrapping", () => {
  vi.stubGlobal("innerWidth", 375);
  const { container } = render(<div style={{ width: 375 }}><JadePageBody guest={false} demo={null} me={active} hadLoadError={false} /></div>);
  expect(window.innerWidth).toBe(375);
  expect(screen.getByRole("combobox")).toHaveClass("w-full", "min-w-0");
  const cancel = screen.getByRole("button", { name: "subscriptionCancel" });
  expect(cancel).toHaveClass("h-8");
  expect(cancel).not.toHaveClass("h-auto");
  expect(cancel).not.toHaveClass("max-w-full");
  expect(cancel).not.toHaveClass("whitespace-normal");
  expect(cancel.parentElement).toHaveClass("flex-wrap");
  expect(container.querySelector(".min-w-0")).toBeInTheDocument();
  vi.unstubAllGlobals();
});

it.each(["jade", "daily", "weekly"] as const)("A11 replay is Jade-only for %s", (plan) => {
  render(<JadePageBody guest={false} demo={null} me={{ ...active, subscription: { ...active.subscription, type: plan } }} hadLoadError={false} />);
  expect(screen.queryByTestId("replay-section") !== null).toBe(plan === "jade");
  expect(screen.queryByTestId("tail-risk-section") !== null).toBe(plan === "jade");
});

it.each(["jade", "daily", "weekly"] as const)("A23 stress is Jade-only for %s", plan => {
  render(<JadePageBody guest={false} demo={null} me={{ ...active, subscription: { ...active.subscription, type: plan } }} hadLoadError={false} />);
  expect(screen.queryByTestId("stress-section") !== null).toBe(plan === "jade");
});

it.each(["jade", "daily", "weekly"] as const)("B16 style is Jade-only for active %s", plan => {
  render(<JadePageBody guest={false} demo={null} me={{ ...active, subscription: { ...active.subscription, type: plan } }} hadLoadError={false} />);
  expect(screen.queryByTestId("style-section") !== null).toBe(plan === "jade");
});
it.each(["inactive", "expired"] as const)("B16 style hidden for %s Jade", status => {
  render(<JadePageBody guest={false} demo={null} me={{ ...active, subscription: { ...active.subscription, status } }} hadLoadError={false} />);
  expect(screen.queryByTestId("style-section")).not.toBeInTheDocument();
});

vi.mock("./tracking-section", () => ({ TrackingSection: () => <div data-testid="tracking-section" /> }));
it("808 A1 tracking CTA replaces the card only for active Jade", () => {
  const users: Me[] = [active, ...(["daily", "weekly"] as const).map(type => ({ ...active, subscription: { ...active.subscription, type } })), ...(["inactive", "expired"] as const).map(status => ({ ...active, subscription: { ...active.subscription, status } }))];
  for (const user of users) {
    render(<JadePageBody guest={false} demo={null} me={user} hadLoadError={false} />);
    expect(screen.queryByTestId("tracking-section")).not.toBeInTheDocument();
    if (user === active) {
      const cta = screen.getByTestId("tracking-cta");
      expect(cta.querySelector('a[href="/jade/tracking"]')).toBeInTheDocument();
      expect(cta.querySelector('a[href="/guides/jade-tracking"]')).toBeInTheDocument();
      expect(screen.getByTestId("style-section").compareDocumentPosition(cta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(cta.compareDocumentPosition(screen.getByTestId("what-if-cta")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    } else expect(screen.queryByTestId("tracking-cta")).not.toBeInTheDocument();
    cleanup();
  }
});

it("801 A8 guest and non-Jade see seven demo figures while Jade has no demo", async () => {
 const { calculateExample } = await import("@/app/guides/_lib/example");
 const { stressExample, styleExample, trackingExample } = await import("@/app/guides/_lib/example-batch2");
 const { correlationExample } = await import("@/app/guides/_lib/example-correlation");
 const { whatIfExample } = await import("@/app/guides/_lib/example-what-if");
 const demo = { example: calculateExample(), stress: stressExample(), style: styleExample(), correlation: correlationExample(), tracking: trackingExample(), whatIf: whatIfExample() };
 for (const user of [null, me, active]) {
  const { container } = render(<JadePageBody me={user} guest={!user} demo={demo} hadLoadError={false} />);
  if (user === active) expect(screen.queryByText("demo.notice")).not.toBeInTheDocument();
  else {
   expect(screen.getByText("demo.notice")).toBeInTheDocument();
   expect(container.querySelectorAll("figure")).toHaveLength(7);
   expect(container.querySelectorAll("[data-guide-chart]")).toHaveLength(6);
  }
  expect(screen.queryByRole("button", { name: "subscribe" }) !== null).toBe(user === me);
  if (!user) {
   expect(screen.getByRole("link", { name: "guest.signup" })).toHaveAttribute("href", "/signup");
   expect(screen.getByRole("link", { name: "guest.login" })).toHaveAttribute("href", "/login");
   expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  }
  cleanup();
 }
});
