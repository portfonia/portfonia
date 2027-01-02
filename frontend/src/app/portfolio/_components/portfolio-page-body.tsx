"use client";

import Link from "next/link";
import { useEffect, useState, useTransition } from "react";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { getPortfolioSummary, type PortfolioSummary } from "@/lib/api";
import { BreakdownChart } from "./breakdown-chart";
import { CurrencySwitcher } from "./currency-switcher";
import { DEFAULT_BASE_CURRENCY, type BaseCurrency } from "./currencies";
import { ExportPortfolioButtons } from "./export-portfolio-buttons";
import { FxAsOfBanner } from "./fx-as-of-banner";
import { InstallHint } from "./install-hint";
import { NoLivePriceSection } from "./no-live-price-section";
import { PasskeyHint } from "./passkey-hint";
import { PnlSummaryCard } from "./pnl-summary-card";
import { RiskPanel } from "./risk-panel";
import {
  ACCOUNT_OTHER_KEY,
  formatCurrencyBreakdownRow,
  formatMoney,
  GROUP_UNGROUPED_KEY,
  nativeCurrencyBreakdown,
  partitionHoldings,
} from "./portfolio-helpers";
import { PortfolioHoldingsTable } from "./portfolio-holdings-table";
import { PriceAsOfBanner } from "./price-as-of-banner";
import { SendOverviewButton } from "./send-overview-button";

// Closed set — mirrors backend/app/services/asset_class_config.py's
// VALID_ASSET_CLASSES (13 entries, DB-constrained). Safe to translate
// directly with no existence check, same as reportScheduleOptions elsewhere
// in this catalog.
function assetClassLabel(t: ReturnType<typeof useTranslations<"portfolio">>, code: string): string {
  return t(`assetClasses.${code}`);
}

export function PortfolioPageBody({
  initialSummary,
  initialLoadError,
  focus,
}: {
  initialSummary: PortfolioSummary | null;
  initialLoadError: boolean;
  focus?: "asset-class" | "currency";
}) {
  const t = useTranslations("portfolio");
  const tMenu = useTranslations("menu");
  const [summary, setSummary] = useState(initialSummary);
  const [currency, setCurrency] = useState<BaseCurrency>(
    (initialSummary?.base_currency as BaseCurrency | undefined) ?? DEFAULT_BASE_CURRENCY,
  );
  const [loadError, setLoadError] = useState(initialLoadError);
  const [isPending, startTransition] = useTransition();

  useEffect(() => {
    if (focus) document.getElementById(focus)?.scrollIntoView({ block: "start" });
  }, [focus]);

  if (loadError && !summary) {
    return <p className="text-sm text-destructive">{t("loadError")}</p>;
  }
  if (!summary) {
    return null;
  }

  const handleCurrencyChange = (next: BaseCurrency) => {
    setCurrency(next);
    // Grok review round 1 (PR #322): the previous version fired the fetch
    // from inside a synchronous startTransition callback (`void promise.then
    // (...)`), so isPending only covered the (near-instant) scheduling call,
    // not the round-trip — disabled={isPending} was effectively a no-op, the
    // switcher stayed clickable mid-fetch, and a slower earlier response
    // could overwrite a later one. React 19's startTransition accepts an
    // async scope function directly and keeps isPending true for its whole
    // duration, so awaiting here makes the switcher genuinely single-flight
    // (a second currency can't be selected until this one settles) instead
    // of layering on a separate request-id guard.
    startTransition(async () => {
      try {
        const nextSummary = await getPortfolioSummary(next);
        setSummary(nextSummary);
        setLoadError(false);
      } catch {
        setLoadError(true);
        // Revert the switcher to the currency the displayed data actually
        // reflects — otherwise a failed refetch leaves the dropdown showing
        // the new currency while every figure on the page is still the old
        // one.
        setCurrency(summary.base_currency as BaseCurrency);
      }
    });
  };

  // Translate only the display label, not the data key it's built from — a
  // user's own group/broker named the same as the translated fallback
  // ("未分组") must not collapse into the real Ungrouped/Other slice
  // (Grok review round 2, PR #322). asset_class codes are a closed,
  // backend-derived enum (never user free text), so this specific
  // collision can't happen today, but pre-transforming the Record's keys
  // here carried the identical latent risk as the round-2 bug — round-3
  // review leftover, applying the same labelFor fix for consistency.
  const assetClassLabelFor = (code: string) => assetClassLabel(t, code);
  const groupLabelFor = (key: string) => (key === GROUP_UNGROUPED_KEY ? t("groupUngrouped") : key);
  // Shared by the by_broker (custodian) and by_account cards — both fall
  // back to the same "Other" literal (issue #330).
  const otherLabelFor = (key: string) => (key === ACCOUNT_OTHER_KEY ? t("accountOther") : key);
  const { priced, noLivePrice } = partitionHoldings(summary.holdings);

  // Issue #350 item 2: the by-currency card is now a single unified list —
  // no mode dropdown. Each row shows both figures at once ("{native amount}
  // {native currency} / {base amount} {base currency} ({share}%)"), so the
  // pie can unconditionally size from by_currency's base-currency values
  // (what "normalized" mode did before) with no incommensurable-units case
  // to special-case anymore.
  const nativeByCurrency = nativeCurrencyBreakdown(priced);
  const currencyGrandTotal = Object.values(summary.by_currency).reduce(
    (sum, value) => sum + Number(value),
    0,
  );
  const currencyRowFormat = (key: string, baseValue: number) =>
    formatCurrencyBreakdownRow(
      nativeByCurrency[key] ?? "0.00",
      key,
      baseValue,
      summary.base_currency,
      currencyGrandTotal > 0 ? (baseValue / currencyGrandTotal) * 100 : 0,
    );

  return (
    <div className="flex flex-col gap-6">
      {/* issue #679: actions sit on their own row at every width. */}
      <div className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-col items-start gap-1">
            <h1 className="font-heading text-2xl font-medium">{t("pageTitle")}</h1>
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <Link
                href="/portfolio/performance"
                className="text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground"
              >
                {t("performance.viewPerformanceLink")}
              </Link>
              <Link
                href="/holdings/edit"
                className="text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground"
              >
                {tMenu("editHoldings")}
              </Link>
              <Link
                href="/questionnaire"
                className="text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground"
              >
                {tMenu("questionnaire")}
              </Link>
            </div>
          </div>
          <CurrencySwitcher
            value={currency}
            onChange={handleCurrencyChange}
            disabled={isPending}
          />
        </div>
        <div className="flex flex-wrap items-start justify-end gap-2">
          <SendOverviewButton baseCurrency={summary.base_currency} disabled={isPending} />
          <ExportPortfolioButtons baseCurrency={summary.base_currency} disabled={isPending} />
        </div>
      </div>

      <PasskeyHint />
      <InstallHint />
      <PriceAsOfBanner priceAsOfDate={summary.price_as_of_date} />
      <FxAsOfBanner
        fxRatesAsOf={summary.fx_rates_as_of}
        staleFxPairs={summary.stale_fx_pairs}
      />

      {loadError && (
        <p role="alert" className="text-sm text-destructive">
          {t("refreshError")}
        </p>
      )}

      <Card>
        <CardHeader>
          <CardTitle>{t("totalAssetsLabel")}</CardTitle>
        </CardHeader>
        <CardContent className="px-4">
          <span className="font-heading text-3xl tabular-nums">
            {formatMoney(summary.total_base, summary.base_currency)}
          </span>
        </CardContent>
      </Card>

      <PnlSummaryCard summary={summary} />

      <RiskPanel baseCurrency={summary.base_currency} />

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <BreakdownChart
          title={t("chartByMarket")}
          data={summary.by_market}
          currency={summary.base_currency}
          emptyLabel={t("chartEmpty")}
        />
        <BreakdownChart
          title={t("chartByGroup")}
          data={summary.by_group}
          labelFor={groupLabelFor}
          currency={summary.base_currency}
          emptyLabel={t("chartEmpty")}
        />
        <BreakdownChart
          title={t("chartByCustodian")}
          data={summary.by_broker}
          labelFor={otherLabelFor}
          currency={summary.base_currency}
          emptyLabel={t("chartEmpty")}
        />
        <BreakdownChart
          title={t("chartByAccount")}
          data={summary.by_account}
          labelFor={otherLabelFor}
          currency={summary.base_currency}
          emptyLabel={t("chartEmpty")}
        />
        <div id="asset-class">
          <BreakdownChart
            title={t("chartByAssetClass")}
            data={summary.by_asset_class}
            labelFor={assetClassLabelFor}
            currency={summary.base_currency}
            emptyLabel={t("chartEmpty")}
          />
        </div>
        <div id="currency">
          <BreakdownChart
            title={t("chartByCurrency")}
            data={summary.by_currency}
            currency={summary.base_currency}
            emptyLabel={t("chartEmpty")}
            formatValue={currencyRowFormat}
            // The share is already baked into currencyRowFormat's own
            // "(NN.N%)" — the default annotation would just duplicate it.
            showShareOfTotal={false}
          />
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>{t("holdingsHeading")}</CardTitle>
          <CardDescription>{t("holdingsPnlNote")}</CardDescription>
          <CardAction>
            <Button variant="outline" size="sm" render={<Link href="/holdings/edit" />}>
              {t("editHoldingsButton")}
            </Button>
          </CardAction>
        </CardHeader>
        <CardContent className="px-4">
          <PortfolioHoldingsTable holdings={priced} baseCurrency={summary.base_currency} />
        </CardContent>
      </Card>

      <NoLivePriceSection holdings={noLivePrice} />
      <Card>
        <CardHeader><CardTitle>{t("technical.title")}</CardTitle><CardDescription>{t("technical.description")}</CardDescription></CardHeader>
        <CardContent><Button variant="outline" render={<Link href="/portfolio/technical" />}>{t("technical.open")}</Button></CardContent>
      </Card>
    </div>
  );
}
