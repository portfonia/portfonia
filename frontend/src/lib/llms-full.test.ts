import { readFile } from "node:fs/promises";
import { describe, expect, it } from "vitest";
import en from "@/locales/en.json";
import { calculateExample } from "@/app/guides/_lib/example";
import { replayVarValues } from "@/app/guides/_lib/guide-values";
import { buildLlmsFull } from "./llms-full";

async function sources() {
  const llms = await readFile(`${process.cwd()}/public/llms.txt`, "utf8");
  const agent = await readFile(`${process.cwd()}/public/agent.md`, "utf8");
  return { llms, agent, text: buildLlmsFull(llms, agent, en) };
}

describe("issue #912 llms-full.txt builder", () => {
  it("starts with llms.txt, then agent.md, separated by a rule", async () => {
    const { llms, agent, text } = await sources();
    expect(text.startsWith(`${llms.trimEnd()}\n\n---\n\n${agent.trimEnd()}\n\n---\n\n`)).toBe(true);
  });

  it("includes About, every plan name and price, and every guide title", async () => {
    const { text } = await sources();
    expect(text).toContain(`# ${en.about.title}`);
    expect(text).toContain("Source: https://portfonia.com/about");
    for (const { q, a } of en.about.faq.items) expect(text).toContain(`### ${q}\n\n${a}`);
    expect(text).toContain(`# ${en.legal.pricing.title}`);
    for (const plan of en.pricingPlans.plans) {
      expect(text).toContain(`### ${plan.name}`);
      for (const price of plan.prices) expect(text).toContain(price);
    }
    expect(text).toContain(en.legal.resellerNotice);
    expect(text).toContain(`# ${en.guides.index.title}`);
    for (const kind of ["replay", "var", "stress", "style", "tracking", "whatIf"] as const) {
      expect(text).toContain(`# ${en.guides[kind].title}`);
    }
    for (const slug of ["replay", "var", "stress", "style", "tracking", "what-if"]) {
      expect(text).toContain(`Source: https://portfonia.com/guides/jade-${slug}`);
    }
  });

  it("fills guide figures and leaves no placeholder or rich-text tag", async () => {
    const { llms, agent, text } = await sources();
    const derived = text.slice(`${llms.trimEnd()}\n\n---\n\n${agent.trimEnd()}`.length);
    expect(derived).not.toMatch(/\{\w+[,}]/);
    expect(derived).not.toMatch(/<\/?[a-zA-Z]+>/);
    const values = replayVarValues(calculateExample(), "en", { exampleLabel: "", portfolio: () => "" });
    expect(derived).toContain(values.cumulative);
  });

  it("ends with exactly one newline", async () => {
    const { text } = await sources();
    expect(text.endsWith("\n")).toBe(true);
    expect(text.endsWith("\n\n")).toBe(false);
  });
});
