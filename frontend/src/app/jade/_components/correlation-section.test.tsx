import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { LocaleProvider } from "@/app/_components/locale-provider";
import { correlationExample } from "@/app/guides/_lib/example-correlation";
import { calculateExample } from "@/app/guides/_lib/example";
import { stressExample, styleExample, trackingExample } from "@/app/guides/_lib/example-batch2";
import { whatIfExample } from "@/app/guides/_lib/example-what-if";
import sitemap from "@/app/sitemap";
import { buildLlmsFull } from "@/lib/llms-full";
import { localizedPath } from "@/lib/seo";
import en from "@/locales/en.json";
import type { JadeCorrelation } from "@/lib/api";

const { getJadeCorrelation } = vi.hoisted(() => ({ getJadeCorrelation: vi.fn() }));
vi.mock("@/lib/api", async () => ({
  ...(await vi.importActual<typeof import("@/lib/api")>("@/lib/api")),
  getJadeCorrelation,
}));
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("next/navigation", () => ({ useRouter: () => ({ refresh: vi.fn(), push: vi.fn() }), usePathname: () => "/jade" }));
vi.mock("recharts", () => ({
  ResponsiveContainer: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  LineChart: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  BarChart: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  AreaChart: ({ children }: { children: React.ReactNode }) => <div>{children}</div>,
  Line: () => null,
  Bar: () => null,
  Area: () => null,
  Cell: () => null,
  ReferenceLine: () => null,
  XAxis: () => null,
  YAxis: () => null,
  Tooltip: () => null,
  CartesianGrid: () => null,
}));

const baseData: JadeCorrelation = {
  status: "ok",
  window_start: "2026-04-20",
  window_end: "2026-10-09",
  return_count: 120,
  threshold: "0.80",
  included_count: 3,
  groups: [
    {
      share: "0.750000",
      members: [
        { name: "Alpha", symbol: "AAA", share: "0.400000" },
        { name: "Beta", symbol: "BBB", share: "0.350000" },
      ],
    },
  ],
  not_included: ["USD Cash"],
};

async function renderCard() {
  const { CorrelationSection } = await import("./correlation-section");
  return render(
    <LocaleProvider routeLocale={null}>
      <CorrelationSection />
    </LocaleProvider>,
  );
}

beforeEach(() => {
  getJadeCorrelation.mockReset();
});

it("A8 shows groups, not_included in closed details, and loads once", async () => {
  getJadeCorrelation.mockResolvedValue(baseData);
  const { container } = await renderCard();
  expect(await screen.findByTestId("correlation-groups")).toHaveTextContent(
    en.jade.correlation.groupShare.replace("{share}", "75.00%"),
  );
  expect(screen.getByTestId("correlation-group-0")).toHaveTextContent("Alpha (AAA)");
  expect(screen.getByTestId("correlation-group-0")).toHaveTextContent("40.00%");
  expect(screen.getByTestId("correlation-group-0")).toHaveTextContent("Beta (BBB)");
  expect(screen.getByTestId("correlation-group-0")).toHaveTextContent("35.00%");
  expect(container.querySelector("details")).not.toHaveAttribute("open");
  expect(screen.getByTestId("correlation-not-included")).toHaveTextContent("USD Cash");
  expect(getJadeCorrelation).toHaveBeenCalledTimes(1);
});

it("A8 shows no-group sentence when ok with empty groups", async () => {
  getJadeCorrelation.mockResolvedValue({ ...baseData, groups: [], included_count: 4 });
  await renderCard();
  expect(await screen.findByTestId("correlation-no-groups")).toHaveTextContent(
    en.jade.correlation.noGroups.replace("{count}", "4").replace("{threshold}", "0.80"),
  );
  expect(getJadeCorrelation).toHaveBeenCalledTimes(1);
});

it("A8 shows insufficient state", async () => {
  getJadeCorrelation.mockResolvedValue({ ...baseData, status: "insufficient", groups: [], included_count: 1 });
  await renderCard();
  expect(
    await screen.findByText(en.jade.correlation.insufficient.replace("{days}", "120")),
  ).toBeInTheDocument();
  expect(getJadeCorrelation).toHaveBeenCalledTimes(1);
});

it("A8 shows alert on load error without retry", async () => {
  getJadeCorrelation.mockRejectedValue(new Error("offline"));
  await renderCard();
  expect(await screen.findByRole("alert")).toHaveTextContent(en.jade.correlation.loadError);
  await waitFor(() => expect(screen.queryByTestId("calculating-overlay")).not.toBeInTheDocument());
  expect(getJadeCorrelation).toHaveBeenCalledTimes(1);
});

it("A9 guide function reproduces Design section 4 example", () => {
  const ex = correlationExample();
  expect(ex.start).toBe("2026-04-20");
  expect(ex.end).toBe("2026-10-09");
  expect(ex.days).toBe(120);
  expect(ex.groups).toHaveLength(2);
  expect(ex.groups[0].members.map((m) => m.symbol)).toEqual(["SPY", "QQQ", "IWF"]);
  expect(ex.groups[0].share).toBeCloseTo(0.5, 10);
  expect(ex.groups[1].members.map((m) => m.symbol)).toEqual(["AGG", "TLT"]);
  expect(ex.groups[1].share).toBeCloseTo(0.25, 10);
  expect(ex.alone.map((h) => h.symbol)).toEqual(["IWD", "GLD"]);
});

it("A10 visitor without Jade sees sample card; sitemap and llms-full contain the guide", async () => {
  const { JadePageBody } = await import("./jade-page-body");
  const demo = {
    example: calculateExample(),
    stress: stressExample(),
    style: styleExample(),
    correlation: correlationExample(),
    tracking: trackingExample(),
    whatIf: whatIfExample(),
  };
  render(
    <LocaleProvider routeLocale={null}>
      <JadePageBody guest={true} me={null} hadLoadError={false} demo={demo} />
    </LocaleProvider>,
  );
  expect(screen.getByText(en.jade.correlation.title)).toBeInTheDocument();
  expect(screen.getByTestId("correlation-example-groups")).toHaveTextContent(
    en.guides.correlation.groupShare.replace("{share}", "50.00%"),
  );
  expect(screen.getByTestId("correlation-example-groups")).toHaveTextContent(
    en.guides.correlation.groupShare.replace("{share}", "25.00%"),
  );

  const entries = sitemap();
  for (const locale of ["en", "es", "zh-Hans", "zh-Hant"] as const) {
    const expectedUrl = `https://portfonia.com${localizedPath("/guides/jade-correlation", locale)}`;
    expect(entries.some((e) => e.url === expectedUrl)).toBe(true);
  }

  const publicDir = join(process.cwd(), "public");
  const llmsFull = buildLlmsFull(
    readFileSync(join(publicDir, "llms.txt"), "utf8"),
    readFileSync(join(publicDir, "agent.md"), "utf8"),
    en,
  );
  expect(llmsFull).toContain("Source: https://portfonia.com/guides/jade-correlation");
  expect(llmsFull).toContain(`# ${en.guides.correlation.title}`);
});
