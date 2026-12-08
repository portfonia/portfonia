import { describe, expect, it } from "vitest";
import en from "@/locales/en.json";
import { calculateExample } from "./example";
import { stressExample, styleExample, trackingExample } from "./example-batch2";
import { whatIfExample } from "./example-what-if";
import { batch2Values, replayVarValues, whatIfValues, type GuideLabels } from "./guide-values";

const labels: GuideLabels = {
  exampleLabel: en.guides.common.exampleLabel,
  portfolio: (values) => `portfolio(${values.spyStart}/${values.aggStart})`,
};

type GuideText = { intro: string; sections: Record<string, Record<string, string>> };

function placeholders(guide: GuideText): string[] {
  const texts = [guide.intro, ...Object.values(guide.sections).flatMap((s) => Object.values(s))];
  return [...new Set(texts.flatMap((text) => [...text.matchAll(/\{(\w+)[,}]/g)].map((m) => m[1])))];
}

describe("issue #912 guide value maps", () => {
  const cases: [string, GuideText, () => Record<string, string>][] = [
    ["replay", en.guides.replay, () => replayVarValues(calculateExample(), "en", labels)],
    ["var", en.guides.var, () => replayVarValues(calculateExample(), "en", labels)],
    ["stress", en.guides.stress, () => batch2Values({ kind: "stress", example: stressExample() }, "en", labels)],
    ["style", en.guides.style, () => batch2Values({ kind: "style", example: styleExample() }, "en", labels)],
    ["tracking", en.guides.tracking, () => batch2Values({ kind: "tracking", example: trackingExample() }, "en", labels)],
    ["whatIf", en.guides.whatIf, () => whatIfValues(whatIfExample(), "en", labels)],
  ];

  it.each(cases)("%s covers every placeholder in its English intro and sections", (_kind, guide, build) => {
    const values = build();
    const names = placeholders(guide);
    expect(names.length).toBeGreaterThan(0);
    for (const name of names) expect(values[name], name).toEqual(expect.any(String));
  });

  it("uses the labels for exampleLabel and portfolio", () => {
    const values = replayVarValues(calculateExample(), "en", labels);
    expect(values.exampleLabel).toBe(en.guides.common.exampleLabel);
    expect(values.portfolio).toBe(`portfolio(${values.spyStart}/${values.aggStart})`);
  });
});
