import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";

const { getMeServer } = vi.hoisted(() => ({ getMeServer: vi.fn() }));
vi.mock("@/lib/server-api", () => ({
  getMeServer,
  listHoldingsServer: vi.fn().mockResolvedValue([]),
}));
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));
vi.mock("next/navigation", () => ({ usePathname: () => "/holdings", useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }) }));

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import HoldingsPage from "./page";

it.each([
  ["active", true],
  ["inactive", false],
  ["expired", false],
])("932 subscription status %s shows the file input: %s", async (status, shown) => {
  getMeServer.mockResolvedValue({ subscription: { status } });
  const page = await HoldingsPage({ searchParams: Promise.resolve({}) });
  const view = render(<LocaleProvider routeLocale={null}>{page}</LocaleProvider>);

  expect(view.container.querySelector('input[type="file"]') !== null).toBe(shown);
  const planLink = screen.queryByRole("link", { name: catalogs.en.holdings.uploadChoosePlan });
  expect(planLink !== null).toBe(!shown);
});
