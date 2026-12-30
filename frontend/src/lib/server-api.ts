// Server-side data access. Server Components cannot use the browser `/api`
// rewrite proxy, so they call the backend directly via BACKEND_URL. Client-side
// mutations still go through the same-origin `/api` proxy (see lib/api.ts).
//
// This runs in Node, not the browser, so it never automatically carries the
// Supabase session cookie the way a same-origin browser fetch does (Ring
// 1-B design doc §7.3(1)) — it must derive its own Authorization header,
// same reasoning as the upload Route Handler (see
// app/api/holdings/upload/route.ts).
import { headers } from "next/headers";

import type { TechnicalTableOut, HoldingOut, InvestmentContext, Me, PortfolioSummary, ReportListPage, ReportDetail } from "@/lib/api";
import { logout } from "@/lib/auth-actions";
import { extractVisitorIdFromCookieHeader } from "@/lib/public-activity";
import { currentAccessToken } from "@/lib/supabase/server";

const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";

export async function forwardedClientHeaders(): Promise<Record<string, string>> {
  const incoming = await headers();
  const out: Record<string, string> = {};
  const xff = incoming.get("x-forwarded-for");
  const ua = incoming.get("user-agent");
  const vid = extractVisitorIdFromCookieHeader(incoming.get("cookie"));
  if (xff) out["X-Forwarded-For"] = xff;
  if (ua) out["User-Agent"] = ua;
  if (vid) out["X-Portfonia-Visitor-Id"] = vid;
  return out;
}

async function authHeaders(): Promise<HeadersInit> {
  const token = await currentAccessToken();
  return token ? { ...(await forwardedClientHeaders()), authorization: `Bearer ${token}` } : await forwardedClientHeaders();
}

// Same rationale as lib/api.ts's throwOnHttpError: a 401 here can be the
// server-side idle timeout (issue #235) firing on the very first request
// of a reopened, previously-idle tab — before any client-side code has run
// at all. Route it through the same logout() the client idle timer uses so
// the reader lands on /login?reason=expired instead of a bare render error.
async function throwOnHttpError(res: Response): Promise<never> {
  if (res.status === 401) {
    await logout("expired");
  }
  throw new Error(`Backend returned ${res.status}`);
}

export async function listHoldingsServer(): Promise<HoldingOut[]> {
  const res = await fetch(`${BACKEND_URL}/holdings`, {
    cache: "no-store",
    headers: await authHeaders(),
  });
  if (!res.ok) {
    await throwOnHttpError(res);
  }
  return res.json() as Promise<HoldingOut[]>;
}

// §8.4: 404 means "never answered" — not an error the caller should surface.
export async function getInvestmentContextServer(): Promise<InvestmentContext | null> {
  const res = await fetch(`${BACKEND_URL}/investment-context`, {
    cache: "no-store",
    headers: await authHeaders(),
  });
  if (res.status === 404) return null;
  if (!res.ok) {
    await throwOnHttpError(res);
  }
  return res.json() as Promise<InvestmentContext>;
}

// `baseCurrency` omitted (issue #350 item 1): the backend defaults
// GET /portfolio/summary's base_currency to the caller's own persisted
// users.base_currency preference when the query param is absent — passing
// nothing here (rather than a hardcoded DEFAULT_BASE_CURRENCY) is what lets
// the very first server-rendered load reflect that preference instead of
// always seeding "USD".
export async function getPortfolioSummaryServer(
  baseCurrency?: string,
): Promise<PortfolioSummary> {
  const query = baseCurrency ? `?base_currency=${encodeURIComponent(baseCurrency)}` : "";
  const res = await fetch(`${BACKEND_URL}/portfolio/summary${query}`, {
    cache: "no-store",
    headers: await authHeaders(),
  });
  if (!res.ok) {
    await throwOnHttpError(res);
  }
  return res.json() as Promise<PortfolioSummary>;
}

export async function getMeServer(): Promise<Me> {
  const res = await fetch(`${BACKEND_URL}/me`, {
    cache: "no-store",
    headers: await authHeaders(),
  });
  if (!res.ok) {
    await throwOnHttpError(res);
  }
  return res.json() as Promise<Me>;
}

export async function getReportsServer(): Promise<ReportListPage> {
  const res = await fetch(`${BACKEND_URL}/reports`, { cache: "no-store", headers: await authHeaders() });
  if (!res.ok) await throwOnHttpError(res);
  return res.json() as Promise<ReportListPage>;
}
export async function getReportServer(id: string): Promise<ReportDetail | null> {
  const res = await fetch(`${BACKEND_URL}/reports/${encodeURIComponent(id)}`, { cache: "no-store", headers: await authHeaders() });
  if (res.status === 404) return null;
  if (!res.ok) await throwOnHttpError(res);
  return res.json() as Promise<ReportDetail>;
}


export async function getTechnicalTableServer(): Promise<TechnicalTableOut> {
  const res = await fetch(`${BACKEND_URL}/portfolio/technical`, {
    cache: "no-store",
    headers: await authHeaders(),
  });
  if (!res.ok) await throwOnHttpError(res);
  return res.json() as Promise<TechnicalTableOut>;
}
