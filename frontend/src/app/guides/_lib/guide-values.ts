// Placeholder value maps for the public guide texts (issue #912). The guide
// pages and /llms-full.txt both format the same catalog strings with these
// maps, so the published text always carries the figures the pages show.
import type { Locale } from "@/locales";
import { INTL_LOCALES, formatTickPct } from "@/app/portfolio/performance/_components/performance-format";
import type { Example } from "./example";
import type { StressExample, StyleExample, TrackingExample } from "./example-batch2";
import type { CorrelationExample } from "./example-correlation";
import type { WhatIfExample } from "./example-what-if";

export type GuideLabels = {
  exampleLabel: string;
  portfolio: (values: Record<string, string>) => string;
};

export type Batch2Input = { kind: "stress"; example: StressExample } | { kind: "style"; example: StyleExample } | { kind: "tracking"; example: TrackingExample };

export function replayVarValues(example: Example, locale: Locale, labels: GuideLabels): Record<string, string> {
  const percent = new Intl.NumberFormat(locale, { style: "percent", minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const wholePercent = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 });
  const integer = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const date = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" });
  const month = new Intl.DateTimeFormat(locale, { year: "numeric", month: "long", timeZone: "UTC" });
  const formatPercent = (v: number) => percent.format(v);
  const formatInteger = (v: number) => integer.format(v);
  const formatDate = (v: string) => date.format(new Date(`${v}T00:00:00Z`));
  const portfolioMetrics = example.portfolio.metrics;
  const spyMetrics = example.spy.metrics;
  const portfolioTail = example.portfolio.tail;
  const values: Record<string, string> = {
    exampleLabel: labels.exampleLabel,
    spyStart: wholePercent.format(example.constants.spyStart),
    aggStart: wholePercent.format(example.constants.aggStart),
    start: formatDate(example.start),
    end: formatDate(example.end),
    cumulative: formatPercent(portfolioMetrics.cumulative),
    spyCumulative: formatPercent(spyMetrics.cumulative),
    annualized: formatPercent(portfolioMetrics.annualized),
    spyAnnualized: formatPercent(spyMetrics.annualized),
    volatility: formatPercent(portfolioMetrics.volatility),
    spyVolatility: formatPercent(spyMetrics.volatility),
    drawdown: formatPercent(portfolioMetrics.drawdown),
    spyDrawdown: formatPercent(spyMetrics.drawdown),
    peak: formatDate(portfolioMetrics.peakDate),
    trough: formatDate(portfolioMetrics.troughDate),
    worstDay: formatPercent(portfolioMetrics.worstDay),
    spyWorstDay: formatPercent(spyMetrics.worstDay),
    worstDate: formatDate(portfolioMetrics.worstDayDate),
    worstMonth: formatPercent(portfolioMetrics.worstMonth),
    spyWorstMonth: formatPercent(spyMetrics.worstMonth),
    worstMonthLabel: month.format(new Date(`${portfolioMetrics.worstMonthLabel}-01T00:00:00Z`)),
    endSpyWeight: formatPercent(example.endSpyWeight),
    monthStart: formatDate(example.oneMonthStart),
    monthCumulative: formatPercent(example.oneMonth.cumulative),
    monthAnnualized: formatPercent(example.oneMonth.annualized),
    dailyCount: formatInteger(portfolioTail.dailyCount),
    dailyK95: formatInteger(portfolioTail.levels[0].daily.k),
    dailyK99: formatInteger(portfolioTail.levels[1].daily.k),
    monthCount: formatInteger(portfolioTail.monthCount),
    independentMonths: formatInteger(portfolioTail.independentMonths),
    dayVar: formatPercent(portfolioTail.levels[0].daily.var),
    dayCvar: formatPercent(portfolioTail.levels[0].daily.cvar),
    dayVar99: formatPercent(portfolioTail.levels[1].daily.var),
    normal95: formatPercent(portfolioTail.levels[0].normalDaily.var),
    normal99: formatPercent(portfolioTail.levels[1].normalDaily.var),
    fatCount: formatInteger(portfolioTail.fatCount),
    normalExpected: new Intl.NumberFormat(locale, { minimumFractionDigits: 1, maximumFractionDigits: 1 }).format(portfolioTail.normalExpected),
    worstLoss: formatPercent(-portfolioMetrics.worstDay),
    referenceDay: formatPercent(example.reference[0].daily),
  };
  return { ...values, portfolio: labels.portfolio(values) };
}

export function batch2Values(input: Batch2Input, locale: Locale, labels: GuideLabels): Record<string, string> {
  const percent = new Intl.NumberFormat(locale, { style: "percent", minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const whole = new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 });
  const oneDecimal = new Intl.NumberFormat(locale, { style: "percent", minimumFractionDigits: 1, maximumFractionDigits: 1 });
  const number = new Intl.NumberFormat(locale, { minimumFractionDigits: 2, maximumFractionDigits: 2, signDisplay: "always" });
  const integer = new Intl.NumberFormat(locale, { maximumFractionDigits: 0 });
  const money = new Intl.NumberFormat(locale, { style: "currency", currency: "USD", maximumFractionDigits: 0 });
  const date = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" });
  const dateString = (d: string) => date.format(new Date(`${d}T00:00:00Z`));
  const portfolio = labels.portfolio({ spyStart: whole.format(.6), aggStart: whole.format(.4) });
  const values: Record<string, string> = { portfolio, exampleLabel: labels.exampleLabel };
  if (input.kind === "stress") {
    const example = input.example;
    Object.assign(values, {
      start: dateString(example.start), end: dateString(example.end), peak: dateString(example.peak), trough: dateString(example.trough),
      shock: percent.format(example.shock), spyShock: percent.format(example.spyShock), amount: money.format(example.amount),
      drawdown: percent.format(example.portfolioMetrics.drawdown), spyDrawdown: percent.format(example.spyMetrics.drawdown),
      endReturn: percent.format(example.points[example.points.length - 1].portfolio), spyEndReturn: percent.format(example.points[example.points.length - 1].spy),
      equityContribution: number.format(example.contributions[0].value * 100), bondContribution: number.format(example.contributions[1].value * 100),
      peakWeight: oneDecimal.format(example.peakSpyWeight),
    });
  } else if (input.kind === "style") {
    const example = input.example;
    Object.assign(values, {
      start: dateString(example.start), end: dateString(example.end), samples: integer.format(example.sampleCount), levels: integer.format(example.points.length),
      equityStyles: formatTickPct(example.portfolio.weights[0] + example.portfolio.weights[1]),
      bondStyles: formatTickPct(example.portfolio.weights[7] + example.portfolio.weights[8]), bilWeight: formatTickPct(example.portfolio.displayWeights[12]),
      zeroWeight: formatTickPct(example.spy.displayWeights[7]), r2: example.portfolio.rSquaredText, spyR2: example.spy.rSquaredText,
      residualVol: formatTickPct(example.portfolio.residualVol), spyResidualVol: formatTickPct(example.spy.residualVol),
      cumulative: percent.format(example.points[example.points.length - 1].portfolio), mixCumulative: percent.format(example.points[example.points.length - 1].styleMix),
    });
  } else {
    const example = input.example;
    const points = example.points;
    Object.assign(values, {
      start: dateString(points[0].date), end: dateString(points[points.length - 1].date), oneStart: dateString(example.oneYear.dates[0]),
      balancedExcess: number.format(example.fiveYear.balanced.excessReturn * 100), spyExcess: number.format(example.fiveYear.spy.excessReturn * 100),
      oneSamples: integer.format(example.oneYear.sampleCount), fiveSamples: integer.format(example.fiveYear.sampleCount), endWeight: oneDecimal.format(example.endSpyWeight),
      oneBalancedTe: percent.format(example.oneYear.balanced.trackingError), fiveBalancedTe: percent.format(example.fiveYear.balanced.trackingError),
      oneSpyTe: percent.format(example.oneYear.spy.trackingError), fiveSpyTe: percent.format(example.fiveYear.spy.trackingError),
    });
    for (const key of ["balanced", "spy"] as const) {
      const low = points.reduce((a, b) => b[key] < a[key] ? b : a), high = points.reduce((a, b) => b[key] > a[key] ? b : a);
      values[`${key}Min`] = number.format(low[key] * 100); values[`${key}Max`] = number.format(high[key] * 100);
      values[`${key}MinDate`] = dateString(low.date); values[`${key}MaxDate`] = dateString(high.date);
    }
  }
  return values;
}

export const WHAT_IF_RULES = ["none", "monthly", "quarterly"] as const;
export const WHAT_IF_METRICS = ["cumulative", "annualized", "volatility", "drawdown"] as const;

export function whatIfValues(example: WhatIfExample, locale: Locale, labels: GuideLabels): Record<string, string> {
  const percent = new Intl.NumberFormat(INTL_LOCALES[locale], { style: "percent", minimumFractionDigits: 2, maximumFractionDigits: 2 });
  const wholePercent = new Intl.NumberFormat(INTL_LOCALES[locale], { style: "percent", maximumFractionDigits: 0 });
  const integer = new Intl.NumberFormat(INTL_LOCALES[locale], { maximumFractionDigits: 0 });
  const date = new Intl.DateTimeFormat(INTL_LOCALES[locale], { dateStyle: "medium", timeZone: "UTC" });
  const values: Record<string, string> = {
    spyStart: wholePercent.format(example.constants.spyStart),
    aggStart: wholePercent.format(example.constants.aggStart),
    start: date.format(new Date(`${example.start}T00:00:00Z`)),
    end: date.format(new Date(`${example.end}T00:00:00Z`)),
    monthlyResets: integer.format(example.monthlyResets),
    quarterlyResets: integer.format(example.quarterlyResets),
    endSpyWeight: percent.format(example.endSpyWeight),
    endAggWeight: percent.format(example.endAggWeight),
    exampleLabel: labels.exampleLabel,
  };
  values.portfolio = labels.portfolio(values);
  for (const rule of WHAT_IF_RULES) {
    for (const metric of WHAT_IF_METRICS) values[`${rule}_${metric}`] = percent.format(example[rule][metric]);
  }
  return values;
}

export function correlationValues(example: CorrelationExample, locale: Locale, labels: GuideLabels): Record<string, string> {
  const date = new Intl.DateTimeFormat(INTL_LOCALES[locale], { dateStyle: "medium", timeZone: "UTC" });
  const list = new Intl.ListFormat(INTL_LOCALES[locale], { style: "long", type: "conjunction" });
  const fmtDate = (iso: string) => date.format(new Date(`${iso}T00:00:00Z`));
  const fmtCorr = (v: number) => v.toFixed(2);
  const groupA = example.groups[0];
  const groupB = example.groups[1];
  return {
    exampleLabel: labels.exampleLabel,
    start: fmtDate(example.start),
    end: fmtDate(example.end),
    days: String(example.days),
    threshold: example.threshold.toFixed(2),
    groupA: groupA ? list.format(groupA.members.map((m) => m.symbol)) : "",
    shareA: groupA ? formatTickPct(groupA.share) : "",
    groupB: groupB ? list.format(groupB.members.map((m) => m.symbol)) : "",
    shareB: groupB ? formatTickPct(groupB.share) : "",
    alone: list.format(example.alone.map((h) => h.symbol)),
    pairHigh: list.format(example.pairHigh),
    high: fmtCorr(example.high),
    pairLow: list.format(example.pairLow),
    low: fmtCorr(example.low),
    nearMiss: fmtCorr(example.nearMiss),
  };
}
