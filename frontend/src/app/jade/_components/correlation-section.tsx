"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";
import { CalculatingOverlay } from "@/components/calculating-overlay";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useLocalizedHref } from "@/app/_components/locale-provider";
import { formatTickPct } from "@/app/portfolio/performance/_components/performance-format";
import { getJadeCorrelation, type JadeCorrelation } from "@/lib/api";

const DEFAULT_DAYS = 120;
const DEFAULT_THRESHOLD = "0.80";

export function CorrelationSection() {
  const t = useTranslations("jade.correlation");
  const replay = useTranslations("jade.replay");
  const common = useTranslations("common");
  const jade = useTranslations("jade");
  const href = useLocalizedHref();
  const [data, setData] = useState<JadeCorrelation | null>(null);
  const [pending, setPending] = useState(true);
  const [error, setError] = useState(false);

  useEffect(() => {
    let alive = true;
    getJadeCorrelation()
      .then((result) => {
        if (alive) setData(result);
      })
      .catch(() => {
        if (alive) setError(true);
      })
      .finally(() => {
        if (alive) setPending(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  const days = data?.return_count ?? DEFAULT_DAYS;
  const threshold = data?.threshold ?? DEFAULT_THRESHOLD;
  const ok = data?.status === "ok";

  return (
    <Card className="min-w-0">
      <CardHeader>
        <CardTitle>{t("title")}</CardTitle>
      </CardHeader>
      <CardContent className="flex min-w-0 flex-col gap-4 px-4 text-sm">
        <p className="min-w-0 break-words">{t("intro", { days, threshold })}</p>
        <Link className="underline" href={href("/guides/jade-correlation")}>
          {jade("guideLink")}
        </Link>
        <CalculatingOverlay active={pending} label={common("calculating")}>
          <div className="flex min-w-0 flex-col gap-4">
            {ok && data.groups.length > 0 && (
              <div data-testid="correlation-groups" className="flex min-w-0 flex-col gap-3">
                {data.groups.map((group, idx) => (
                  <div
                    key={group.members.map((m) => m.symbol).join(",")}
                    data-testid={`correlation-group-${idx}`}
                    className="rounded-lg border border-foreground/10 p-3"
                  >
                    <p className="font-medium">
                      {t("groupShare", { share: formatTickPct(Number(group.share)) })}
                    </p>
                    <ul className="mt-2 flex flex-col gap-1.5 text-xs sm:text-sm">
                      {group.members.map((member) => (
                        <li key={member.symbol} className="flex min-w-0 items-baseline justify-between gap-2">
                          <span className="min-w-0 break-words">
                            {member.name} ({member.symbol})
                          </span>
                          <span className="shrink-0 tabular-nums text-foreground/70">
                            {formatTickPct(Number(member.share))}
                          </span>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            )}
            {ok && data.groups.length === 0 && (
              <p data-testid="correlation-no-groups">
                {t("noGroups", { count: data.included_count, threshold })}
              </p>
            )}
            {data && !ok && (
              <p>
                {data.status === "insufficient"
                  ? t("insufficient", { days })
                  : replay(data.status === "no_holdings" ? "noHoldings" : data.status)}
              </p>
            )}
            <details className="min-w-0 break-words">
              <summary className="cursor-pointer font-medium">{t("details")}</summary>
              <div className="mt-3 flex min-w-0 flex-col gap-3">
                {data && (
                  <p>
                    {t("windowText", {
                      start: data.window_start,
                      end: data.window_end,
                      count: data.return_count,
                    })}
                  </p>
                )}
                <p>{t("methodText")}</p>
                <p>{t("limitations")}</p>
                {data && data.not_included.length > 0 && (
                  <p data-testid="correlation-not-included">
                    {t("notIncluded", { days })} {data.not_included.join(", ")}
                  </p>
                )}
              </div>
            </details>
          </div>
        </CalculatingOverlay>
        {error && (
          <p role="alert" className="text-destructive">
            {t("loadError")}
          </p>
        )}
      </CardContent>
    </Card>
  );
}
