import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { LocaleProvider } from "@/app/_components/locale-provider";
import { catalogs } from "@/locales";
import { SiteHeader } from "./site-header";

const { usePathname, getUser } = vi.hoisted(() => ({
  usePathname: vi.fn(),
  getUser: vi.fn(),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }), usePathname }));

// GetStartedMenu calls the browser Supabase client on mount — stub it so
// these route-chrome tests don't depend on real env vars or network.
// Defaults to a pending (never-resolving) promise so the menu stays in its
// "checking" (renders nothing) state for chrome tests that aren't about
// session state itself (see get-started-menu.test.tsx for that).
vi.mock("@/lib/supabase/browser", () => ({
  createClient: () => ({
    auth: {
      getUser,
      onAuthStateChange: () => ({ data: { subscription: { unsubscribe: vi.fn() } } }),
    },
  }),
}));

// The menu's Log out imports this Server Action directly (Next compiles that
// into a client-safe fetch stub in a real build — vitest has no such
// compiler pass, so importing the real module would drag in
// lib/supabase/server.ts's `server-only` guard, which throws outside Next's
// own bundler).
vi.mock("@/lib/auth-actions", () => ({ logout: vi.fn() }));

function renderHeader() {
  return render(
    <LocaleProvider routeLocale={null}>
      <SiteHeader />
    </LocaleProvider>,
  );
}

const ANCHOR_HREFS = ["#boundary", "#how", "#preview", "#faq"];

describe("SiteHeader", () => {
  beforeEach(() => {
    vi.stubGlobal("matchMedia", () => ({
      matches: false,
      addEventListener: () => {},
      removeEventListener: () => {},
    }));
    getUser.mockReturnValue(new Promise(() => {}));
  });

  it.each(["/", "/holdings"])(
    "renders the same unified bar shape on %s: banner landmark, pill nav, brand, Get Started trigger",
    async (route) => {
      // Resolve the session check so the menu trigger renders (the suite
      // default keeps it pending/"checking").
      getUser.mockResolvedValue({ data: { user: null } });
      usePathname.mockReturnValue(route);
      const { container } = renderHeader();

      expect(screen.getByRole("banner")).toBeInTheDocument();
      expect(container.querySelector("nav")).toHaveClass("rounded-full", "backdrop-blur-md");
      expect(
        container.querySelector('a[href="#top"], a[href="/"]'),
      ).not.toBeNull();
      expect(
        await screen.findByRole("button", { name: /get started/i }),
      ).toBeInTheDocument();
    },
  );

  it.each(["/", "/holdings"])("keeps zero marketing anchor links on %s", (route) => {
    usePathname.mockReturnValue(route);
    const { container } = renderHeader();

    for (const href of ANCHOR_HREFS) {
      expect(container.querySelector(`a[href="${href}"]`)).not.toBeInTheDocument();
    }
  });

  it.each(["/", "/holdings"])(
    "keeps no standalone Holdings button in the bar on %s (it lives inside the menu)",
    (route) => {
      usePathname.mockReturnValue(route);
      renderHeader();

      expect(
        screen.queryByRole("link", { name: /holdings/i }),
      ).not.toBeInTheDocument();
    },
  );

  it("shows the brand link pointing home, with an in-page #top jump on the home route itself", () => {
    usePathname.mockReturnValue("/");
    renderHeader();

    expect(screen.getByRole("link", { name: /portfonia/i })).toHaveAttribute(
      "href",
      "#top",
    );
  });

  it("shows the brand link pointing to / on non-home routes", () => {
    usePathname.mockReturnValue("/holdings");
    renderHeader();

    expect(screen.getByRole("link", { name: /portfonia/i })).toHaveAttribute(
      "href",
      "/",
    );
  });

  it.each(["/", "/holdings"])(
    "shows the locale switcher on %s (issue #209: no longer home-only)",
    (route) => {
      usePathname.mockReturnValue(route);
      renderHeader();

      // Issue #350 item 4: rebuilt as a Menu-based trigger (matching Get
      // Started's styling), not a native <select>/combobox anymore.
      expect(screen.getByRole("button", { name: /language/i })).toBeInTheDocument();
    },
  );

  it("offers all three locales, including zh-Hant (issue #350 item 4: gate lifted)", async () => {
    usePathname.mockReturnValue("/");
    const user = userEvent.setup();
    renderHeader();

    await user.click(screen.getByRole("button", { name: /language/i }));

    await waitFor(() => expect(screen.getByRole("menu")).toBeInTheDocument());
    expect(screen.getByRole("menuitem", { name: "English" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "简体中文" })).toBeInTheDocument();
    expect(screen.getByRole("menuitem", { name: "繁體中文" })).toBeInTheDocument();
  });

  it.each(["zh-Hans", "zh-Hant"] as const)("keeps the brand #top anchor on the %s home URL", (locale) => {
    usePathname.mockReturnValue(`/${locale}`);
    render(<LocaleProvider routeLocale={locale}><SiteHeader /></LocaleProvider>);
    expect(screen.getByRole("link", { name: /portfonia/i })).toHaveAttribute("href", "#top");
  });

  it("keeps the localized home link on /zh-Hans/pricing", () => {
    usePathname.mockReturnValue("/zh-Hans/pricing");
    render(<LocaleProvider routeLocale="zh-Hans"><SiteHeader /></LocaleProvider>);
    expect(screen.getByRole("link", { name: /portfonia/i })).toHaveAttribute("href", "/zh-Hans");
  });

  it("952 brand link holds the decorative app icon image, hides the label below sm, and keeps its accessible name", () => {
    usePathname.mockReturnValue("/holdings");
    renderHeader();
    const link = screen.getByRole("link", { name: /portfonia/i });
    expect(link.querySelector("img")).toHaveAttribute("src", "/icon-192.png");
    expect(link.querySelector("span")).toHaveClass("sr-only", "sm:not-sr-only");
    expect(link).toHaveAccessibleName(catalogs.en.common.brandName);
  });

  it("911 R3 places the Follow system theme button immediately left of the language dropdown", () => {
    usePathname.mockReturnValue("/");
    renderHeader();
    const { theme, themeSystem } = catalogs.en.menu;
    const button = screen.getByRole("button", { name: `${theme}: ${themeSystem}` });
    expect(button.nextElementSibling).toBe(screen.getByRole("button", { name: /language/i }));
    expect(button).not.toHaveClass("hidden");
  });
});
