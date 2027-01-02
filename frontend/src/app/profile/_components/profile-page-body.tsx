"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";
import { useLocale } from "@/app/_components/locale-provider";
import { useState } from "react";
import { Input } from "@/components/ui/input";
import { AlertDialog, AlertDialogContent, AlertDialogHeader, AlertDialogTitle, AlertDialogFooter, AlertDialogCancel } from "@/components/ui/alert-dialog";

import { BASE_CURRENCIES, type BaseCurrency } from "@/app/portfolio/_components/currencies";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import type { Me, SubscriptionType } from "@/lib/api";
import { serviceLocale, REPORT_LANGUAGES, type ReportLanguage } from "@/locales";
import { ChangeAccountEmailDialog } from "./change-account-email-dialog";
import { DeleteAccountDialog } from "./delete-account-dialog";
import { PasskeysCard } from "./passkeys-card";
import { PendingVerificationsList } from "./pending-verifications-list";
import { SessionsCard } from "./sessions-card";
import { CreditPurchase } from "./credit-purchase";
import { EmailRecipientSection } from "./email-recipient-section";
import { EmailSectionsControl } from "./email-sections-control";
import { NewsFlashControl } from "./news-flash-control";
import { useReportCurrency } from "./use-report-currency";
import { SubscriptionDialog } from "./subscription-dialog";
import { useSubscription } from "./use-subscription";
import { useReportLanguage } from "./use-report-language";
import { useVerificationSend } from "./use-verification-send";

const planLabelKeys: Record<SubscriptionType, string> = {
  weekly: "reportScheduleOptions.weekly",
  mwf: "reportScheduleOptions.everyOtherDay",
  daily: "subscriptionTitle.daily",
  jade: "subscriptionTitle.jade",
};

// Split out from page.tsx (issue #220), same reasoning as
// questionnaire-page-body.tsx: whether the page renders at all depends on
// translated content (the load-error message), so it isn't worth carving
// that condition back into the Server Component just to keep this file
// heading-only.
export function ProfilePageBody({ me, hadLoadError }: { me: Me | null; hadLoadError: boolean }) {
  const t = useTranslations("profile");
  const tAuth = useTranslations("auth");
  const { locale } = useLocale();
  const [referralEmail, setReferralEmail] = useState("");
  const [referralPending, setReferralPending] = useState(false);
  const [referralError, setReferralError] = useState<string | null>(null);
  const [referralThanks, setReferralThanks] = useState(false);

  async function submitReferral(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!referralEmail.trim() || referralPending) return;
    setReferralPending(true);
    setReferralError(null);
    try {
      const response = await fetch("/api/me/referrals", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email: referralEmail, locale: serviceLocale(locale) }),
      });
      if (response.ok) {
        setReferralEmail("");
        setReferralThanks(true);
      } else {
        setReferralError(response.status === 422 ? "referralEmailRequired" : response.status === 429 ? "referralDailyLimit" : "referralError");
      }
    } catch {
      setReferralError("referralError");
    } finally {
      setReferralPending(false);
    }
  }
  // Issue #107 review (blacktomb42, PR #271): the landing-page footer is the
  // only other place these link from, so a signed-in user — the population
  // actually governed by them — had no in-app path to either document after
  // the moment they ticked the signup checkbox.
  const tLegalNav = useTranslations("legal.nav");
  // Issue #289 §10: the noVerifiedRecipient gap card's "Send verification"
  // button — creates a fresh record for the account address.
  const send = useVerificationSend();
  // Issue #308: the new Report Language control's save-immediately flow.
  const reportLanguage = useReportLanguage();
  // Issue #350 item 1: the Report Currency control's save-immediately flow,
  // sharing the same card as Report Language.
  const reportCurrency = useReportCurrency();
  const subscription = useSubscription(me?.subscription);

  if (hadLoadError || !me) {
    return (
      <p className="text-sm text-destructive" role="alert">
        {t("errorLoadFailed")}
      </p>
    );
  }

  // Gap card (issue #221 §2.6): guidance only, never forced — renders
  // nothing when `missing` is empty. Buttons never carry ?onboarding=1
  // (that query string has exactly one trigger, the post-signup redirect).
  const missingLinks: Record<"questionnaire" | "holdings", { href: string; label: string }> = {
    questionnaire: { href: "/questionnaire", label: t("missingSetupQuestionnaire") },
    holdings: { href: "/holdings", label: t("missingSetupHoldings") },
  };

  const isJade = me.subscription.status === "active" && me.subscription.type === "jade";
  const noVerifiedRecipient = me.email_verified_at == null && me.delivery_email_verified_at == null;
  const accountPendingVerifications = me.pending_email_verifications.filter(
    (v) => v.purpose === "account_email" || v.purpose === "new_account_email",
  );
  const showEmailVerification = accountPendingVerifications.length > 0 || noVerifiedRecipient;

  const hasActionableAccountRow = accountPendingVerifications.some(
    (v) => v.purpose === "account_email" && v.email === me.email,
  );

  return (
    <div className="flex flex-col gap-6">
      <SubscriptionDialog state={subscription} />
      <header>
        <h1 className="font-heading text-2xl font-semibold">{t("pageTitle")}</h1>
      </header>

      {me.missing.length > 0 && (
        <Card variant="urgent">
          <CardHeader>
            <CardTitle>{t("missingSetupHeading")}</CardTitle>
          </CardHeader>
          <CardContent className="flex flex-wrap gap-2 px-4">
            {me.missing.map((item) => {
              const link = missingLinks[item as "questionnaire" | "holdings"];
              if (!link) return null;
              return (
                <Button key={item} variant="outline" render={<Link href={link.href} />}>
                  {link.label}
                </Button>
              );
            })}
          </CardContent>
        </Card>
      )}

      {/* Issue #269 §1/§2: second section on the page, right after the gap
          card slot (whether or not that slot renders). Urgency styling per
          §2 — incomplete-setup nudge, same language as the gap card. */}
      {showEmailVerification && (
        <Card variant="urgent">
          <CardHeader>
            <CardTitle>{t("emailVerificationHeading")}</CardTitle>
            <CardDescription>{t("emailVerificationBody")}</CardDescription>
          </CardHeader>
          <CardContent className="flex flex-col gap-3 px-4">
            {noVerifiedRecipient && (
              <div className="flex flex-col gap-3">
                <p className="text-sm">{t("emailVerificationNoRecipient")}</p>
                {/* Issue #289 §10: list every address the account actually
                    holds (email + delivery_email when set) — each with a
                    Send verification action, UNLESS an actionable row
                    already exists for it (see hasActionableRow — Send
                    would supersede the live token; Resend is the only
                    action there). Never accepts a new address; the server
                    resolves the target from the account's own fields.
                    delivery_email == email renders two rows deliberately:
                    the two fields verify independently. */}
                <div className="flex flex-col gap-2">
                  {!hasActionableAccountRow && (
                    <div className="flex items-center justify-between gap-3">
                      <div className="flex flex-col">
                        <span className="text-xs text-muted-foreground">
                          {t("emailVerificationPurposeAccount")}
                        </span>
                        <span className="text-sm">{me.email}</span>
                      </div>
                      <Button
                        variant="outline"
                        disabled={send.pendingPurpose !== null}
                        onClick={() => void send.handleSend("account_email")}
                      >
                        {send.pendingPurpose === "account_email"
                          ? t("emailVerificationResending")
                          : t("emailVerificationSendButton")}
                      </Button>
                    </div>
                  )}
                </div>
                {send.error && (
                  <p className="text-sm text-destructive" role="alert">
                    {send.error}
                  </p>
                )}
              </div>
            )}
            <PendingVerificationsList verifications={accountPendingVerifications} />
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>{t("accountHeading")}</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4 px-4">
          <div className="flex flex-col gap-1.5">
            <span className="text-sm text-foreground/80">{t("accountEmailLabel")}</span>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm">{me.email}</span>
              <ChangeAccountEmailDialog emailDelivery={me.email_delivery} />
            </div>
          </div>
          <div className="flex flex-col gap-1.5">
            <span className="text-sm text-foreground/80">{t("accountCreditsLabel")}</span>
            <span className="text-sm">{me.credit_balance}</span>
          </div>
          <div className="flex flex-col gap-1.5">
            <span className="text-sm text-foreground/80">{t("subscriptionLabel")}</span>
            {me.subscription.status === "active" ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm">{t(me.subscription.cancel_pending ? "subscriptionEnds" : "subscriptionRenews", {
                  plan: t(planLabelKeys[me.subscription.type ?? "mwf"]),
                  expires_on: me.subscription.expires_on ?? "",
                })}</span>
                {isJade ? <Link href="/jade" className="text-sm underline underline-offset-2">{t("jadeManage")}</Link> : <Button variant="outline" disabled={subscription.pending} onClick={() => {
                  if (me.subscription.cancel_pending && me.subscription.type) void subscription.choose(me.subscription.type);
                  else void subscription.choose("cancel");
                }}>{t(me.subscription.cancel_pending ? "subscriptionResume" : "subscriptionCancel")}</Button>}
              </div>
            ) : (
              <Badge className="h-auto whitespace-normal">{me.subscription.status === "expired"
                ? t("subscriptionExpired", { expires_on: me.subscription.expires_on ?? "" })
                : t("subscriptionNone")}</Badge>
            )}
          </div>
          <CreditPurchase />
        </CardContent>
      </Card>

      {/* Issue #390: one Holdings card replaces the standalone Investment
          style + Portfolio overview cards. Four existing-page links; wrap
          on narrow viewports is allowed. */}
      <Card>
        <CardHeader>
          <CardTitle>{t("holdingsHeading")}</CardTitle>
        </CardHeader>
        <CardContent className="grid grid-cols-2 gap-2 px-4 sm:grid-cols-4">
          <Button className="w-full" variant="outline" render={<Link href="/portfolio" />}>
            {t("holdingsNavOverview")}
          </Button>
          <Button
            className="w-full"
            variant="outline"
            render={<Link href="/portfolio/performance" />}
          >
            {t("holdingsNavPerformance")}
          </Button>
          <Button className="w-full" variant="outline" render={<Link href="/holdings" />}>
            {t("holdingsNavManagement")}
          </Button>
          <Button className="w-full" variant="outline" render={<Link href="/questionnaire" />}>
            {t("holdingsNavInvestmentStyle")}
          </Button>
        </CardContent>
      </Card>

      {/* Report preferences and subscription share Report management. */}
      <Card>
        <CardHeader>
          <CardTitle>{t("reportManagementHeading")}</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-4 px-4">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
            <div className="flex flex-col gap-1.5">
              <select
                aria-label={t("reportLanguageLabel")}
                className="w-full rounded-md border border-border bg-transparent px-2 py-1.5 text-sm"
                value={me.report_language}
                disabled={reportLanguage.pending}
                onChange={(e) =>
                  void reportLanguage.handleChange(e.target.value as ReportLanguage)
                }
              >
                {REPORT_LANGUAGES.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
              {reportLanguage.error && (
                <p className="text-sm text-destructive" role="alert">
                  {reportLanguage.error}
                </p>
              )}
            </div>
            <div className="flex flex-col gap-1.5">
              <select
                aria-label={t("reportCurrencyLabel")}
                className="w-full rounded-md border border-border bg-transparent px-2 py-1.5 text-sm"
                value={me.report_currency}
                disabled={reportCurrency.pending}
                onChange={(e) =>
                  void reportCurrency.handleChange(e.target.value as BaseCurrency)
                }
              >
                {BASE_CURRENCIES.map((code) => (
                  <option key={code} value={code}>
                    {code}
                  </option>
                ))}
              </select>
              {reportCurrency.error && (
                <p className="text-sm text-destructive" role="alert">
                  {reportCurrency.error}
                </p>
              )}
            </div>
            <div className="flex flex-col gap-1.5">
              <select
                disabled={isJade || subscription.pending}
                aria-label={t("reportScheduleHeading")}
                className="w-full rounded-md border border-border bg-transparent px-2 py-1.5 text-sm"
                value={isJade ? me.subscription.cadence : me.subscription.status === "active" ? me.subscription.type ?? "" : ""}
                onChange={(e) => void subscription.choose(e.target.value as SubscriptionType | "cancel")}
              >
                <option value="" disabled>{t("subscriptionNoneOption")}</option>
                <option value="weekly">{t("reportScheduleOptions.weekly")}</option>
                <option value="mwf">{t("reportScheduleOptions.everyOtherDay")}</option>
                <option value="daily">{t("reportScheduleOptions.daily")}</option>
                {!isJade && me.subscription.status === "active" && !me.subscription.cancel_pending && (
                  <option value="cancel">{t("subscriptionCancel")}</option>
                )}
              </select>
              {isJade && <p className="text-sm text-muted-foreground">{t("jadeScheduleNote")} <Link href="/jade" className="underline underline-offset-2">{t("jadeManage")}</Link></p>}
              {subscription.error && !subscription.dialog && <p className="text-sm text-destructive" role="alert">{subscription.error}</p>}
              {noVerifiedRecipient && <p className="text-sm text-muted-foreground">{t("subscriptionVerifyEmail")}</p>}
            </div>
          </div>
          <EmailSectionsControl initialSections={me.email_sections} />
          {isJade && <NewsFlashControl initialEnabled={me.news_flash_enabled} />}
          <EmailRecipientSection
            emailDelivery={me.email_delivery}
            pendingVerifications={me.pending_email_verifications}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>{t("inviteHeading")}</CardTitle>
          <CardDescription>{t("inviteBody")}</CardDescription>
        </CardHeader>
        <CardContent className="px-4">
          <form onSubmit={(event) => void submitReferral(event)} className="flex flex-col gap-3">
            <label htmlFor="referral-email" className="text-sm font-medium">{tAuth("emailLabel")}</label>
            <Input id="referral-email" type="email" value={referralEmail} disabled={referralPending} onChange={(event) => setReferralEmail(event.target.value)} />
            <Button type="submit" disabled={!referralEmail.trim() || referralPending}>{t("subscriptionConfirm")}</Button>
            {referralError && <p role="alert" className="text-sm text-destructive">{t(referralError)}</p>}
          </form>
          <AlertDialog open={referralThanks} onOpenChange={setReferralThanks}>
            <AlertDialogContent aria-describedby={undefined}>
              <AlertDialogHeader><AlertDialogTitle>{t("referralThanks")}</AlertDialogTitle></AlertDialogHeader>
              <AlertDialogFooter><AlertDialogCancel>{t("subscriptionConfirm")}</AlertDialogCancel></AlertDialogFooter>
            </AlertDialogContent>
          </AlertDialog>
        </CardContent>
      </Card>

      <SessionsCard />

      <PasskeysCard />

      {/* Issue #269 §4: Change password stays just before Delete account.
          Issue #393: the inline form moved to /profile/change-password;
          this card keeps only a link. */}
      <Card>
        <CardHeader>
          <CardTitle>{t("passwordHeading")}</CardTitle>
        </CardHeader>
        <CardContent className="px-4">
          <Button
            variant="outline"
            render={<Link href="/profile/change-password" />}
          >
            {t("changePasswordLink")}
          </Button>
        </CardContent>
      </Card>

      {/* Issue #269 §5: GitHub-style danger zone — thin red border only, no
          fill. Distinct from the pink-fill urgency treatment above:
          "destructive, be careful" vs "complete this soon". Section itself
          enables the self-service deletion flow (issue #644). */}
      <Card variant="danger">
        <CardHeader>
          <CardTitle>{t("deleteAccountHeading")}</CardTitle>
          <CardDescription>{t("deleteAccountBody")}</CardDescription>
        </CardHeader>
        <CardContent className="px-4">
          <DeleteAccountDialog email={me.email} />
        </CardContent>
      </Card>

      <div className="flex items-center gap-4 text-xs text-muted-foreground">
        <Link href="/pricing" className="underline underline-offset-2 hover:text-foreground/70">
          {tLegalNav("pricing")}
        </Link>
        <Link href="/terms" className="underline underline-offset-2 hover:text-foreground/70">
          {tLegalNav("terms")}
        </Link>
        <Link href="/privacy" className="underline underline-offset-2 hover:text-foreground/70">
          {tLegalNav("privacy")}
        </Link>
        <Link href="/refund" className="underline underline-offset-2 hover:text-foreground/70">
          {tLegalNav("refund")}
        </Link>
      </div>
    </div>
  );
}
