import { afterEach, describe, expect, it, vi } from "vitest";

const { logout } = vi.hoisted(() => ({
  logout: vi.fn(),
}));

vi.mock("@/lib/auth-actions", () => ({ logout }));

import {
  ApiError,
  getSubscriptionQuote,
  setSubscription,
  cancelSubscription,
  exportHoldings,
  exportPortfolio,
  getPortfolioPerformance,
  getPurchaseStatus,
  listHoldings,
  approveAgentConnection,
  denyAgentConnection,
  getAgentConnection,
} from "./api";

const originalFetch = global.fetch;

// redirect() always throws internally (a NEXT_REDIRECT digest the Next.js
// runtime intercepts) — logout() never resolves normally in production, so
// the mock mirrors that instead of resolving.
function makeRedirectError(): Error & { digest: string } {
  return Object.assign(new Error("NEXT_REDIRECT"), {
    digest: "NEXT_REDIRECT;replace;/login?reason=expired;307;",
  });
}

describe("listHoldings", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  it("still throws ApiError on a non-401 non-ok response", async () => {
    global.fetch = vi.fn().mockResolvedValue(new Response("", { status: 500 }));

    await expect(listHoldings()).rejects.toThrow(ApiError);
    expect(logout).not.toHaveBeenCalled();
  });

  it("routes a 401 through the shared logout() Server Action (issue #235/#240)", async () => {
    // A 401 here can be the server-side idle timeout firing on a reopened,
    // previously-idle tab — before any client-side idle timer has run.
    // This must drive the same logout()+redirect() the client timer uses,
    // not leave the caller to throw a generic ApiError nothing recovers from.
    global.fetch = vi.fn().mockResolvedValue(new Response("", { status: 401 }));
    const redirectError = makeRedirectError();
    logout.mockRejectedValue(redirectError);

    await expect(listHoldings()).rejects.toBe(redirectError);
    expect(logout).toHaveBeenCalledWith("expired");
  });
});

describe("exportHoldings", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  it("uses the Content-Disposition filename from GET /holdings/export", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      new Response("##### export\n", {
        status: 200,
        headers: {
          "Content-Type": "text/markdown",
          "Content-Disposition": 'attachment; filename="holdings-20260902-051530Z.md"',
        },
      }),
    );
    const result = await exportHoldings();
    expect(result.filename).toBe("holdings-20260902-051530Z.md");
    expect(await result.blob.text()).toContain("##### export");
  });
});

describe("exportPortfolio", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  it("uses the Content-Disposition filename from GET /portfolio/export", async () => {
    global.fetch = vi.fn().mockResolvedValue(
      new Response("| Ticker |\n", {
        status: 200,
        headers: {
          "Content-Type": "text/markdown",
          "Content-Disposition": 'attachment; filename="portfolio-20260902-051530Z.md"',
        },
      }),
    );
    const result = await exportPortfolio("md", "USD");
    expect(result.filename).toBe("portfolio-20260902-051530Z.md");
    expect(await result.blob.text()).toContain("Ticker");
  });

  it("passes format/base_currency/locale as query params", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("", { status: 200, headers: {} }));
    global.fetch = fetchMock;

    await exportPortfolio("xlsx", "CNY", "zh");

    const calledUrl = fetchMock.mock.calls[0][0] as string;
    expect(calledUrl).toContain("/api/portfolio/export?");
    expect(calledUrl).toContain("format=xlsx");
    expect(calledUrl).toContain("base_currency=CNY");
    expect(calledUrl).toContain("locale=zh");
  });

  it("omits locale from the query string when not given", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("", { status: 200, headers: {} }));
    global.fetch = fetchMock;

    await exportPortfolio("md", "USD");

    const calledUrl = fetchMock.mock.calls[0][0] as string;
    expect(calledUrl).not.toContain("locale=");
  });

  it("still throws ApiError on a non-ok response", async () => {
    global.fetch = vi.fn().mockResolvedValue(new Response("", { status: 500 }));

    await expect(exportPortfolio("md", "USD")).rejects.toThrow(ApiError);
  });
});

describe("getPurchaseStatus", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  it("returns null when the status body cannot be read", async () => {
    global.fetch = vi.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.reject(new Error("invalid json")),
    });

    await expect(getPurchaseStatus("txn_A")).resolves.toBeNull();
  });
});

describe("getPortfolioPerformance", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    vi.resetAllMocks();
  });

  function stubOk() {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({}), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    global.fetch = fetchMock;
    return fetchMock;
  }

  it("sends the chip list as repeated benchmarks keys (issue #382)", async () => {
    const fetchMock = stubOk();
    await getPortfolioPerformance({
      range: "1M",
      twr: true,
      benchmarks: ["sp500", "dow30"],
      markets: [],
      groups: [],
      brokers: [],
      accounts: [],
      baseCurrency: "USD",
      monthlyBenchmark: "sp500",
      monthlyRange: "1Y",
    });
    const calledUrl = fetchMock.mock.calls[0][0] as string;
    expect(calledUrl).toContain("range=1M");
    expect(calledUrl).toContain("benchmarks=sp500");
    expect(calledUrl).toContain("benchmarks=dow30");
    expect(calledUrl).not.toContain("benchmarks=nasdaq");
  });

  it("omits benchmarks keys when the chip list is empty (portfolio-only)", async () => {
    const fetchMock = stubOk();
    await getPortfolioPerformance({
      range: "1M",
      twr: true,
      benchmarks: [],
      markets: [],
      groups: [],
      brokers: [],
      accounts: [],
      baseCurrency: "USD",
      monthlyBenchmark: "sp500",
      monthlyRange: "1Y",
    });
    const calledUrl = fetchMock.mock.calls[0][0] as string;
    expect(calledUrl).toContain("/api/portfolio/performance?");
    expect(calledUrl).toContain("range=1M");
    expect(calledUrl).not.toContain("benchmarks=");
  });

  it("sends monthly_benchmark independently of the benchmarks chip list (issue #433)", async () => {
    const fetchMock = stubOk();
    await getPortfolioPerformance({
      range: "1M",
      twr: true,
      benchmarks: ["sp500", "nasdaq"],
      markets: [],
      groups: [],
      brokers: [],
      accounts: [],
      baseCurrency: "USD",
      monthlyBenchmark: "csi300",
      monthlyRange: "3Y",
    });
    const calledUrl = fetchMock.mock.calls[0][0] as string;
    expect(calledUrl).toContain("monthly_benchmark=csi300");
    expect(calledUrl).toContain("monthly_range=3Y");
    expect(calledUrl).toContain("benchmarks=sp500");
    expect(calledUrl).toContain("benchmarks=nasdaq");
  });
});



describe("subscription API helpers", () => {
  afterEach(() => { global.fetch = originalFetch; vi.resetAllMocks(); });
  it("quotes without caching, sets a plan, and cancels through the existing proxy", async () => {
    const body = { status: "active", type: "weekly" };
    const fetchMock = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify(body))));
    global.fetch = fetchMock;
    await expect(getSubscriptionQuote("mwf")).resolves.toEqual(body);
    expect(fetchMock).toHaveBeenLastCalledWith("/api/me/subscription/quote?type=mwf", { cache: "no-store" });
    await setSubscription("weekly");
    expect(fetchMock).toHaveBeenLastCalledWith("/api/me/subscription", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ type: "weekly" }) });
    await cancelSubscription();
    expect(fetchMock).toHaveBeenLastCalledWith("/api/me/subscription/cancel", { method: "POST" });
    expect(fetchMock.mock.calls.flat().join(" ")).not.toContain("/resume");
  });
  it.each(["daily_limit", "insufficient_credits", "no_change", "no_subscription"])("preserves 409 %s for translated UI handling", async code => {
    global.fetch = vi.fn().mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ detail: code }), { status: 409 })));
    await expect(setSubscription("weekly")).rejects.toMatchObject({ status: 409, message: code });
    await expect(cancelSubscription()).rejects.toMatchObject({ status: 409, message: code });
  });
});

describe("agent connection requests with an expired session (#927)", () => {
  afterEach(() => {
    global.fetch = originalFetch;
    logout.mockReset();
  });

  it.each([
    ["load", () => getAgentConnection("req-1")],
    ["approve", () => approveAgentConnection("req-1", "read_only")],
    ["deny", () => denyAgentConnection("req-1")],
  ])("%s signs out with the way back to the same request", async (_name, run) => {
    logout.mockRejectedValue(makeRedirectError());
    global.fetch = vi.fn().mockResolvedValue(new Response("{}", { status: 401 }));
    await expect(run()).rejects.toMatchObject({ digest: expect.stringContaining("NEXT_REDIRECT") });
    expect(logout).toHaveBeenCalledWith("expired", "/connect?request=req-1");
  });
});
