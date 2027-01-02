// /llms-full.txt (issue #912): llms.txt, agent.md and the English public
// About, Pricing and guide texts in one file. Everything is derived from the
// two public files and the English catalog, so it cannot drift from the pages.
import { createTranslator, type AbstractIntlMessages } from "next-intl";
import type { Messages } from "@/locales";
import { calculateExample } from "@/app/guides/_lib/example";
import { stressExample, styleExample, trackingExample } from "@/app/guides/_lib/example-batch2";
import { correlationExample } from "@/app/guides/_lib/example-correlation";
import { whatIfExample } from "@/app/guides/_lib/example-what-if";
import { batch2Values, correlationValues, replayVarValues, whatIfValues, type GuideLabels } from "@/app/guides/_lib/guide-values";

const SITE = "https://portfonia.com";
const RULE = "\n\n---\n\n";
const GUIDES = [
  { key: "replay", slug: "replay" },
  { key: "var", slug: "var" },
  { key: "stress", slug: "stress" },
  { key: "style", slug: "style" },
  { key: "correlation", slug: "correlation" },
  { key: "tracking", slug: "tracking" },
  { key: "whatIf", slug: "what-if" },
] as const;
type GuideKey = (typeof GUIDES)[number]["key"];
type Translate = (key: string, values?: Record<string, string>) => string;

const stripTags = (text: string) => text.replace(/<\/?[a-zA-Z]+>/g, "");

function about(m: Messages): string {
  const lines = [`# ${m.about.title}`, `Source: ${SITE}/about`, m.about.intro];
  for (const section of m.about.sections) lines.push(`## ${section.heading}`, ...section.body);
  lines.push(`## ${m.about.faq.heading}`);
  for (const { q, a } of m.about.faq.items) lines.push(`### ${q}`, a);
  return lines.join("\n\n");
}

function pricing(m: Messages): string {
  const doc = m.legal.pricing;
  const fill = (text: string) => text.replaceAll("{resellerNotice}", m.legal.resellerNotice);
  const lines = [
    `# ${doc.title}`,
    `Source: ${SITE}/pricing`,
    doc.lastUpdated,
    fill(doc.intro),
    `## ${m.pricingPlans.heading}`,
    `### ${m.pricingPlans.withoutSubscriptionHeading}`,
    m.pricingPlans.withoutSubscriptionBody,
  ];
  for (const plan of m.pricingPlans.plans) {
    lines.push(`### ${plan.name}`, plan.prices.join("\n"));
    if (plan.lead) lines.push(plan.lead);
    lines.push(plan.features.map((feature) => `- ${stripTags(feature)}`).join("\n"));
  }
  lines.push(m.pricingPlans.footnote);
  for (const section of doc.sections) lines.push(`## ${section.heading}`, ...section.body.map(fill));
  return lines.join("\n\n");
}

function guideValues(key: GuideKey, labels: GuideLabels): Record<string, string> {
  switch (key) {
    case "replay":
    case "var":
      return replayVarValues(calculateExample(), "en", labels);
    case "stress":
      return batch2Values({ kind: "stress", example: stressExample() }, "en", labels);
    case "style":
      return batch2Values({ kind: "style", example: styleExample() }, "en", labels);
    case "correlation":
      return correlationValues(correlationExample(), "en", labels);
    case "tracking":
      return batch2Values({ kind: "tracking", example: trackingExample() }, "en", labels);
    case "whatIf":
      return whatIfValues(whatIfExample(), "en", labels);
  }
}

function guides(m: Messages): string[] {
  // Keys are built from GUIDES and the catalog's own section keys, so the
  // translator is used untyped; a missing key throws at build time.
  const t = createTranslator({ locale: "en", messages: m as unknown as AbstractIntlMessages, namespace: "guides" }) as unknown as Translate;
  const labels: GuideLabels = {
    exampleLabel: t("common.exampleLabel"),
    portfolio: (values) => t("common.portfolio", values),
  };
  const index = [`# ${t("index.title")}`, `Source: ${SITE}/guides`, t("index.intro", { exampleLabel: labels.exampleLabel })];
  index.push(GUIDES.map(({ key }) => `- ${t(`${key}.title`)}: ${t(`index.summaries.${key}`)}`).join("\n"));
  const blocks = [index.join("\n\n")];
  for (const { key, slug } of GUIDES) {
    const values = guideValues(key, labels);
    const lines = [`# ${t(`${key}.title`)}`, `Source: ${SITE}/guides/jade-${slug}`, t(`${key}.intro`, values)];
    const sections = m.guides[key].sections as Record<string, Record<string, string>>;
    for (const [sectionKey, section] of Object.entries(sections)) {
      lines.push(`## ${t(`${key}.sections.${sectionKey}.heading`)}`);
      for (const paragraph of Object.keys(section).filter((k) => k !== "heading")) {
        lines.push(t(`${key}.sections.${sectionKey}.${paragraph}`, values));
      }
    }
    blocks.push(lines.join("\n\n"));
  }
  return blocks;
}

export function buildLlmsFull(llmsTxt: string, agentMd: string, messages: Messages): string {
  return [llmsTxt.trimEnd(), agentMd.trimEnd(), about(messages), pricing(messages), ...guides(messages)].join(RULE) + "\n";
}
