import { NextRequest } from "next/server";
import { describe, expect, it, vi } from "vitest";

const { getUser, getSession, createServerClient } = vi.hoisted(() => ({
  getUser: vi.fn(),
  getSession: vi.fn(),
  createServerClient: vi.fn(),
}));

// The exact headers @supabase/ssr 0.12.4 passes as setAll's second argument
// whenever it writes auth cookies (verified against
// node_modules/@supabase/ssr/dist/module/cookies.js — not invented).
const REFRESH_HEADERS = {
  "Cache-Control": "private, no-cache, no-store, must-revalidate, max-age=0",
  Expires: "0",
  Pragma: "no-cache",
};

vi.mock("@supabase/ssr", () => ({
  createServerClient: (
    _url: string,
    _key: string,
    opts: {
      cookies: {
        setAll?: (
          cookies: { name: string; value: string; options?: Record<string, unknown> }[],
          headers: Record<string, string>,
        ) => void;
      };
    },
  ) => {
    createServerClient(opts);
    return {
      auth: {
        getUser: async () => {
          // Simulate @supabase/ssr's real behavior: getUser() is what
          // triggers a token refresh and invokes the cookies.setAll
          // adapter to queue the refreshed session cookie, along with the
          // cache-prevention headers the real library always sends here.
          opts.cookies.setAll?.(
            [{ name: "sb-refreshed-session", value: "new-token-value", options: { path: "/" } }],
            REFRESH_HEADERS,
          );
          return getUser();
        },
        getSession,
      },
    };
  },
}));

import { config, proxy } from "./proxy";

function makeRequest(path: string) {
  return new NextRequest(new URL(path, "https://portfonia.com"));
}

const AUTHED_USER = { id: "11111111-1111-1111-1111-111111111111" };
const ACCESS_TOKEN = "sb-access-token-abc";

describe("proxy", () => {
  it("redirects an unauthenticated request to a protected route to /login", async () => {
    getUser.mockResolvedValue({ data: { user: null } });
    getSession.mockResolvedValue({ data: { session: null } });

    const res = await proxy(makeRequest("/holdings"));

    expect(res.status).toBe(307);
    expect(new URL(res.headers.get("location")!).pathname).toBe("/login");
  });

  it("does not redirect an authenticated request to a protected route", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({
      data: { session: { access_token: ACCESS_TOKEN } },
    });

    const res = await proxy(makeRequest("/holdings"));

    expect(res.headers.get("location")).toBeNull();
  });

  it.each([
    "/",
    "/login",
    "/signup?invite=abc",
    "/forgot-password",
    "/waitlist",
    "/reset-password",
    "/verify-email",
    "/unsubscribe",
    "/terms",
    "/privacy",
    "/pricing",
    "/refund",
    "/altcha.js",
  ])(
    "never redirects the public route %s even when unauthenticated",
    async (path) => {
      getUser.mockResolvedValue({ data: { user: null } });
      getSession.mockResolvedValue({ data: { session: null } });

      const res = await proxy(makeRequest(path));

      expect(res.headers.get("location")).toBeNull();
    },
  );

  it("sets ?next= on the /login redirect for a protected route", async () => {
    getUser.mockResolvedValue({ data: { user: null } });
    getSession.mockResolvedValue({ data: { session: null } });

    const res = await proxy(makeRequest("/holdings"));

    const location = new URL(res.headers.get("location")!);
    expect(location.searchParams.get("next")).toBe("/holdings");
  });

  it("never redirects a same-origin /api/* request even when unauthenticated (the backend enforces 401 itself)", async () => {
    getUser.mockResolvedValue({ data: { user: null } });
    getSession.mockResolvedValue({ data: { session: null } });

    const res = await proxy(makeRequest("/api/holdings"));

    expect(res.headers.get("location")).toBeNull();
  });

  it("injects Authorization: Bearer <access_token> on the forwarded request for an authenticated /api/* call", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({
      data: { session: { access_token: ACCESS_TOKEN } },
    });

    const res = await proxy(makeRequest("/api/holdings"));

    // NextResponse.next({ request: { headers } }) surfaces the rewritten
    // request headers via this response header (Next's own mechanism for
    // "headers available upstream" — see next-response#next docs).
    expect(res.headers.get("x-middleware-request-authorization")).toBe(
      `Bearer ${ACCESS_TOKEN}`,
    );
  });

  // Next only actually applies a header override if it's listed in
  // x-middleware-override-headers — checking the x-middleware-request-*
  // value alone (as the round-1 version of this test did) stays green
  // even when that list gets clobbered and the header is silently never
  // applied (PR #185 round-2 review: this is the exact regression class
  // that slipped through the round-1 test).
  it("lists authorization in x-middleware-override-headers", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({
      data: { session: { access_token: ACCESS_TOKEN } },
    });

    const res = await proxy(makeRequest("/api/holdings"));

    const overridden = (res.headers.get("x-middleware-override-headers") ?? "")
      .split(",")
      .map((s) => s.trim());
    expect(overridden).toContain("authorization");
  });

  it("sets no Authorization header for an unauthenticated /api/* call", async () => {
    getUser.mockResolvedValue({ data: { user: null } });
    getSession.mockResolvedValue({ data: { session: null } });

    const res = await proxy(makeRequest("/api/holdings"));

    expect(res.headers.get("x-middleware-request-authorization")).toBeNull();
  });

  it("keeps a refreshed session cookie (from getUser()'s setAll) on the final response even when the Authorization-injection branch rebuilds it for an /api/* request", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({
      data: { session: { access_token: ACCESS_TOKEN } },
    });

    const res = await proxy(makeRequest("/api/holdings"));

    const setCookie = res.cookies.get("sb-refreshed-session");
    expect(setCookie?.value).toBe("new-token-value");
    // And the Authorization header must still be set — this isn't an
    // either/or.
    expect(res.headers.get("x-middleware-request-authorization")).toBe(
      `Bearer ${ACCESS_TOKEN}`,
    );
  });

  it("applies the cache-prevention headers @supabase/ssr passes to setAll onto the response (a stale CDN/proxy cache must never serve one user's session to another)", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({
      data: { session: { access_token: ACCESS_TOKEN } },
    });

    const res = await proxy(makeRequest("/holdings"));

    for (const [key, value] of Object.entries(REFRESH_HEADERS)) {
      expect(res.headers.get(key)).toBe(value);
    }
  });

  it("keeps those cache-prevention headers on the final response even when the Authorization-injection branch rebuilds it for an /api/* request", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({
      data: { session: { access_token: ACCESS_TOKEN } },
    });

    const res = await proxy(makeRequest("/api/holdings"));

    for (const [key, value] of Object.entries(REFRESH_HEADERS)) {
      expect(res.headers.get(key)).toBe(value);
    }
  });
});


describe("issue #652 agent-readable documentation", () => {
  it.each(["/llms.txt", "/agent.md", "/llms-full.txt"])("acceptance_08 serves %s without sign-in", async (path) => {
    getUser.mockResolvedValue({ data: { user: null } });
    getSession.mockResolvedValue({ data: { session: null } });
    const res = await proxy(makeRequest(path));
    expect(res.status).toBe(200);
    expect(res.headers.get("location")).toBeNull();
  });
  it("acceptance_08 llms.txt links the published English API reference", async () => {
    const { readFile } = await import("node:fs/promises");
    const text = await readFile(`${process.cwd()}/public/llms.txt`, "utf8");
    expect(text).toContain("https://portfonia.com/agent.md");
    expect(text).toContain("https://api.portfonia.com/agent/openapi.json");
    expect(text).toContain("https://portfonia.com/agent");
  });
});


describe("issue #702 public SEO routing", () => {
  it.each([["/zh-Hans/pricing", "/pricing", "zh-Hans"], ["/zh-Hant", "/", "zh-Hant"], ["/zh-Hant/about", "/about", "zh-Hant"]])("rewrites %s with locale and refreshed session", async (path, target, locale) => {
    getUser.mockResolvedValue({ data: { user: null } });
    const res = await proxy(makeRequest(path));
    expect(res.headers.get("location")).toBeNull();
    expect(res.headers.get("x-middleware-rewrite")).toBe(`https://portfonia.com${target}`);
    expect(res.headers.get("x-middleware-request-x-portfonia-locale")).toBe(locale);
    expect(res.headers.get("x-middleware-override-headers")?.split(",")).toContain("x-portfonia-locale");
    expect(res.cookies.get("sb-refreshed-session")?.value).toBe("new-token-value");
    for (const [key, value] of Object.entries(REFRESH_HEADERS)) expect(res.headers.get(key)).toBe(value);
  });
  it.each(["/zh-Hans/login", "/zh-Hans/careers", "/zh-Hans/holdings"])("forwards locale for the unmatched path %s without rewriting", async (path) => {
    getUser.mockResolvedValue({ data: { user: null } });
    const res = await proxy(makeRequest(path));
    expect(res.headers.get("location")).toBeNull();
    expect(res.headers.get("x-middleware-rewrite")).toBeNull();
    expect(res.headers.get("x-middleware-request-x-portfonia-locale")).toBe("zh-Hans");
    expect(res.headers.get("x-middleware-override-headers")?.split(",")).toContain("x-portfonia-locale");
    expect(res.cookies.get("sb-refreshed-session")?.value).toBe("new-token-value");
    for (const [key, value] of Object.entries(REFRESH_HEADERS)) expect(res.headers.get(key)).toBe(value);
  });
  it.each(["/about", "/careers", "/robots.txt", "/sitemap.xml", "/og/en", "/holdingsx"])("passes anonymous %s through", async (path) => {
    getUser.mockResolvedValue({ data: { user: null } });
    expect((await proxy(makeRequest(path))).headers.get("location")).toBeNull();
  });
  it.each(["/holdings", "/portfolio/x", "/reports", "/profile", "/questionnaire", "/welcome"])("keeps anonymous %s protected", async (path) => {
    getUser.mockResolvedValue({ data: { user: null } });
    const res = await proxy(makeRequest(path));
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get("location")!);
    expect(location.origin).toBe("https://portfonia.com");
    expect(location.pathname).toBe("/login");
    expect(location.searchParams.get("next")).toBe(path);
  });
  it("does not redirect an unknown signed-in URL", async () => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    expect((await proxy(makeRequest("/careers"))).headers.get("location")).toBeNull();
  });
});


describe("issue #702 follow-up header and path boundaries", () => {
  it.each(["/%68oldings", "//holdings", "/%2Fholdings", "/holdings%2F..%2Fcareers"])("normalizes %s before protection", async (path) => {
    getUser.mockResolvedValue({ data: { user: null } });
    // A network-path reference must not change the URL host in this fixture.
    const request = new NextRequest(`https://portfonia.com${path}`);
    const res = await proxy(request);
    expect(res.status).toBe(307);
    const location = new URL(res.headers.get("location")!);
    expect(location.origin).toBe("https://portfonia.com");
    expect(location.pathname).toBe("/login");
    expect(location.searchParams.get("next")).toBe(request.nextUrl.pathname + request.nextUrl.search);
  });
  it.each(["/reports-sample", "/%2568oldings", "/zh-Hans/holdings", "/bad%escape", "/missing%2f..%2fholdings"])("7g leaves %s unprotected without a second decode or dot-segment resolution", async (path) => {
    getUser.mockResolvedValue({ data: { user: null } });
    expect((await proxy(new NextRequest(`https://portfonia.com${path}`))).headers.get("location")).toBeNull();
  });
  it.each([["/pricing", "en"], ["/login", null], ["/api/holdings", null], ["/zh-Hant/pricing", "zh-Hant"]])("trusts only the URL locale on %s and forwards the refreshed cookie", async (path, expected) => {
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({ data: { session: { access_token: ACCESS_TOKEN } } });
    const res = await proxy(new NextRequest(`https://portfonia.com${path}`, { headers: { "x-portfonia-locale": "zh-Hans" } }));
    expect(res.headers.get("x-middleware-request-x-portfonia-locale")).toBe(expected);
    const keys = res.headers.get("x-middleware-override-headers")?.split(",") ?? [];
    if (expected) expect(keys).toContain("x-portfonia-locale"); else expect(keys).not.toContain("x-portfonia-locale");
    expect(res.headers.get("x-middleware-request-cookie")).toContain("sb-refreshed-session=new-token-value");
    expect(res.cookies.get("sb-refreshed-session")?.value).toBe("new-token-value");
    for (const [key, value] of Object.entries(REFRESH_HEADERS)) expect(res.headers.get(key)).toBe(value);
  });
});


describe("7i locale headers on returned responses", () => {
  it.each([
    ["/pricing", "GET", {}, "en"],
    ["/pricing/", "GET", {}, "en"],
    ["/pricing?_rsc=x", "GET", { RSC: "1" }, "en"],
    ["/signup", "POST", { "Next-Action": "action-id" }, null],
    ["/zh-Hans/waitlist", "GET", {}, "zh-Hans"],
    ["/login", "GET", {}, null],
  ] as const)("forwards URL locale for %s %s", async (path, method, headers, expected) => {
    getUser.mockResolvedValue({ data: { user: null } });
    const res = await proxy(new NextRequest(`https://portfonia.com${path}`, { method, headers: { ...headers, "x-portfonia-locale": "zh-Hant" } }));
    expect(res.headers.get("x-middleware-request-x-portfonia-locale")).toBe(expected);
    expect(res.cookies.get("sb-refreshed-session")?.value).toBe("new-token-value");
    for (const [key, value] of Object.entries(REFRESH_HEADERS)) expect(res.headers.get(key)).toBe(value);
  });
});

it("808 A4 redirects anonymous tracking requests to login", async () => {
  getUser.mockResolvedValue({ data: { user: null } });
  getSession.mockResolvedValue({ data: { session: null } });
  const res = await proxy(makeRequest("/jade/tracking"));
  expect(res.status).toBe(307);
  const location = new URL(res.headers.get("location")!);
  expect(location.origin).toBe("https://portfonia.com");
  expect(location.pathname).toBe("/login");
  expect(location.searchParams.get("next")).toBe("/jade/tracking");
});

it("828 preserves the protected page and query through login", async () => {
  getUser.mockResolvedValue({ data: { user: null } });
  const res = await proxy(makeRequest("/portfolio?focus=currency"));
  expect(res.headers.get("location")).toBe("https://portfonia.com/login?next=%2Fportfolio%3Ffocus%3Dcurrency");
});

describe("issue #943 proxy matcher", () => {
  const matcher = new RegExp(`^${config.matcher[0]}$`);

  it.each(["/manifest.webmanifest", "/icon-192.png", "/icon-512.png", "/apple-icon.png"])(
    "does not match %s",
    (path) => {
      expect(matcher.test(path)).toBe(false);
    },
  );

  it.each(["/portfolio", "/api/holdings"])("still matches %s", (path) => {
    expect(matcher.test(path)).toBe(true);
  });
});

describe("issue #973 anonymous public page capture and internal boundary", () => {
  it("captures signed-out public navigations, normalizes locale signup path, sets 24h HttpOnly Secure Lax cookie, and forwards IP/UA", async () => {
    const originalFetch = global.fetch;
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    global.fetch = fetchMock;
    getUser.mockResolvedValue({ data: { user: null } });
    getSession.mockResolvedValue({ data: { session: null } });
    try {
      const req = new NextRequest("https://portfonia.com/zh-Hans/signup?invite=secret", {
        headers: {
          "x-forwarded-for": "203.0.113.10",
          "user-agent": "Mozilla/5.0 Chrome/130",
          referer: "https://www.google.com/search?q=portfonia",
        },
      });
      const res = await proxy(req);
      const cookie = res.cookies.get("pf_vid");
      expect(cookie?.value).toMatch(/^[A-Za-z0-9_-]{16,64}$/);
      expect(cookie?.httpOnly).toBe(true);
      expect(cookie?.secure).toBe(true);
      expect(cookie?.sameSite).toBe("lax");
      expect(cookie?.maxAge).toBe(86400);

      expect(fetchMock).toHaveBeenCalledTimes(1);
      const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
      expect(url).toMatch(/\/internal\/activity\/public-page$/);
      expect(init.method).toBe("POST");
      const headers = new Headers(init.headers);
      expect(headers.get("x-forwarded-for")).toBe("203.0.113.10");
      expect(headers.get("user-agent")).toBe("Mozilla/5.0 Chrome/130");
      const body = JSON.parse(String(init.body)) as Record<string, unknown>;
      expect(body).toEqual({
        path: "/signup",
        source: "Google",
        visitor_id: cookie?.value,
      });
    } finally {
      global.fetch = originalFetch;
    }
  });

  it("records crawlers with null visitor_id and does not set pf_vid cookie", async () => {
    const originalFetch = global.fetch;
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    global.fetch = fetchMock;
    getUser.mockResolvedValue({ data: { user: null } });
    try {
      const req = new NextRequest("https://portfonia.com/pricing", {
        headers: {
          "x-forwarded-for": "66.249.66.1",
          "user-agent": "Mozilla/5.0 (compatible; Googlebot/2.1)",
        },
      });
      const res = await proxy(req);
      expect(res.cookies.get("pf_vid")).toBeUndefined();
      expect(fetchMock).toHaveBeenCalledTimes(1);
      const body = JSON.parse(String(fetchMock.mock.calls[0][1].body)) as Record<string, unknown>;
      expect(body).toEqual({ path: "/pricing", source: null, visitor_id: null });
    } finally {
      global.fetch = originalFetch;
    }
  });

  it("excludes prefetches, SEO monitor probes, assets, and signed-in visits", async () => {
    const originalFetch = global.fetch;
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 204 }));
    global.fetch = fetchMock;
    try {
      getUser.mockResolvedValue({ data: { user: null } });
      await proxy(
        new NextRequest("https://portfonia.com/pricing", {
          headers: { "next-router-prefetch": "1", "user-agent": "Mozilla/5.0" },
        }),
      );
      await proxy(
        new NextRequest("https://portfonia.com/pricing", {
          headers: { "user-agent": "PortfoniaSEOMonitor/1.0" },
        }),
      );
      await proxy(new NextRequest("https://portfonia.com/altcha.js"));
      getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
      await proxy(new NextRequest("https://portfonia.com/pricing"));
      expect(fetchMock).not.toHaveBeenCalled();
    } finally {
      global.fetch = originalFetch;
    }
  });

  it("blocks /api/internal/* with 404 and forwards pf_vid cookie on authed /api/* calls", async () => {
    getUser.mockResolvedValue({ data: { user: null } });
    const blocked = await proxy(makeRequest("/api/internal/activity/public-page"));
    expect(blocked.status).toBe(404);

    const vid = "11111111-2222-3333-4444-555555555555";
    getUser.mockResolvedValue({ data: { user: AUTHED_USER } });
    getSession.mockResolvedValue({ data: { session: { access_token: ACCESS_TOKEN } } });
    const authed = await proxy(
      new NextRequest("https://portfonia.com/api/me/sessions/current/remember", {
        method: "POST",
        headers: {
          cookie: `pf_vid=${vid}`,
          "x-portfonia-visitor-id": "spoofed-value-12345678",
        },
      }),
    );
    expect(authed.headers.get("x-middleware-request-x-portfonia-visitor-id")).toBe(vid);
  });
});
