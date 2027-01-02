"use client";

import { Fragment } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { LanguageLinks } from "@/app/_components/language-links";
import { useLocale, useLocalizedHref } from "@/app/_components/locale-provider";
import { formatTickPct } from "@/app/portfolio/performance/_components/performance-format";
import type { CorrelationExample } from "../_lib/example-correlation";
import { correlationValues } from "../_lib/guide-values";

export function CorrelationGuide({ example, figureOnly = false }: { example: CorrelationExample; figureOnly?: boolean }) {
  const t = useTranslations("guides.correlation");
  const common = useTranslations("guides.common");
  const { locale } = useLocale();
  const href = useLocalizedHref();
  const values = correlationValues(example, locale, {
    exampleLabel: common("exampleLabel"),
    portfolio: (v) => common("portfolio", v),
  });
  const cell = "break-words border-b border-foreground/10 px-1.5 py-2 text-right align-top font-normal tabular-nums";

  function groupsFigure() {
    return (
      <figure className="my-4 min-w-0">
        <div data-testid="correlation-example-groups" className="flex min-w-0 flex-col gap-3">
          {example.groups.map((group) => (
            <div
              key={group.members.map((m) => m.symbol).join(",")}
              className="rounded-lg border border-foreground/10 p-3 text-sm"
            >
              <p className="font-medium">{t("groupShare", { share: formatTickPct(group.share) })}</p>
              <ul className="mt-2 flex flex-col gap-1.5 text-xs sm:text-sm">
                {group.members.map((member) => (
                  <li key={member.symbol} className="flex min-w-0 items-baseline justify-between gap-2">
                    <span className="min-w-0 break-words">
                      {member.name} ({member.symbol})
                    </span>
                    <span className="shrink-0 tabular-nums text-foreground/70">{formatTickPct(member.share)}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </div>
        <figcaption className="mt-3 break-words text-xs leading-relaxed text-foreground/70">
          {t("groupsCaption", values)}
        </figcaption>
      </figure>
    );
  }

  function matrixTable() {
    return (
      <div className="my-4 max-w-full overflow-x-auto">
        <table className="w-full border-collapse text-xs sm:text-sm">
          <caption className="mb-3 text-left leading-relaxed">{t("tableCaption", values)}</caption>
          <thead>
            <tr>
              <th scope="col" className="border-b border-foreground/10 px-1.5 py-2 text-left font-normal" />
              {example.holdings.map((h) => (
                <th scope="col" key={h.symbol} className={cell}>
                  {h.symbol}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {example.holdings.map((row, i) => (
              <tr key={row.symbol}>
                <th scope="row" className="border-b border-foreground/10 px-1.5 py-2 text-left font-normal">
                  {row.symbol}
                </th>
                {example.matrix[i].map((val, j) => (
                  <td key={example.holdings[j].symbol} className={cell}>
                    {val.toFixed(2)}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (figureOnly) return groupsFigure();

  const sections = t.raw("sections") as Record<string, Record<string, string>>;
  return (
    <main className="mx-auto w-full max-w-2xl px-6 py-12">
      <h1 className="font-serif text-3xl">{t("title")}</h1>
      <p className="mt-6 break-words text-sm leading-relaxed text-foreground/80">{t("intro", values)}</p>
      <div className="mt-10 flex min-w-0 flex-col gap-8">
        {Object.entries(sections).map(([key, section]) => (
          <section key={key} className="min-w-0">
            <h2 className="font-serif text-lg">{t(`sections.${key}.heading`)}</h2>
            <div className="mt-2 flex min-w-0 flex-col gap-3">
              {Object.keys(section)
                .filter((paragraph) => paragraph.startsWith("p"))
                .map((paragraph) => (
                  <Fragment key={paragraph}>
                    <p className="break-words text-sm leading-relaxed text-foreground/70">
                      {t(`sections.${key}.${paragraph}`, values)}
                    </p>
                    {key === "s1" && paragraph === "p1" && groupsFigure()}
                    {key === "s2" && paragraph === "p1" && matrixTable()}
                  </Fragment>
                ))}
            </div>
          </section>
        ))}
      </div>
      <nav className="mt-12 flex flex-wrap gap-4 border-t border-foreground/10 pt-6 text-sm text-muted-foreground">
        <Link className="underline" href={href("/pricing")}>
          {common("pricingLink")}
        </Link>
        <Link className="underline" href={href("/guides")}>
          {common("guidesLink")}
        </Link>
      </nav>
      <LanguageLinks />
    </main>
  );
}
