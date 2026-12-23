"use client";

import Link from "next/link";
import { useTranslations } from "next-intl";

// Split out from page.tsx (issue #209) — see login-heading.tsx for why.
export function SignupHeading() {
  const t = useTranslations("auth");
  return (
    <div className="text-center">
      <h1 className="font-serif text-3xl">{t("signupHeading")}</h1>
      <p className="mt-2 text-sm text-muted-foreground">{t("signupSubtitle")}</p>
      <p className="mt-3 text-sm text-muted-foreground">
        {t("signupAgentLead")}{" "}
        <Link href="/llms.txt" className="underline underline-offset-2 hover:text-foreground/70">
          {t("signupAgentLink")}
        </Link>
      </p>
    </div>
  );
}
