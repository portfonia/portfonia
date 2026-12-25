"use client";
import { LanguageLinks } from "../_components/language-links";
import Link from "next/link";
import { useTranslations } from "next-intl";
import { useLocalizedHref } from "../_components/locale-provider";
import type { Messages } from "@/locales";
export function AboutBody() {
  const t = useTranslations("about");
  const href = useLocalizedHref();
  const sections: Messages["about"]["sections"] = t.raw("sections");
  const faq: Messages["about"]["faq"] = t.raw("faq");
  return <main className="mx-auto w-full max-w-2xl px-6 py-12">
    <h1 className="font-serif text-3xl">{t("title")}</h1>
    <p className="mt-6 text-sm leading-relaxed text-foreground/80">{t("intro")}</p>
    <div className="mt-10 flex flex-col gap-8">{sections.map((section) => <section key={section.heading}>
      <h2 className="font-serif text-lg">{section.heading}</h2>
      <div className="mt-2 flex flex-col gap-3">{section.body.map((paragraph) => <p key={paragraph} className="text-sm leading-relaxed text-foreground/70">{paragraph}</p>)}</div>
    </section>)}
    <section>
      <h2 className="font-serif text-lg">{faq.heading}</h2>
      <div className="mt-4 flex flex-col gap-5">{faq.items.map((item) => <div key={item.q}>
        <h3 className="text-sm font-medium">{item.q}</h3>
        <p className="mt-1 text-sm leading-relaxed text-foreground/70">{item.a}</p>
      </div>)}</div>
    </section></div>
    <nav className="mt-12 flex flex-wrap gap-4 border-t border-border pt-6 text-sm text-muted-foreground">
      <Link href="/signup" className="underline">{t("cta.signup")}</Link>
      <Link href={href("/pricing")} className="underline">{t("cta.pricing")}</Link>
    </nav>
      <LanguageLinks />
  </main>;
}
