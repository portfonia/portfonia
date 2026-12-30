import type { NextRequest } from "next/server";
import { SITE_URL, isSeoPath, splitLocalePrefix } from "@/lib/seo";

export const VISITOR_COOKIE_NAME = "pf_vid";
export const VISITOR_COOKIE_MAX_AGE_SECONDS = 86_400;
export const VISITOR_ID_HEADER = "x-portfonia-visitor-id";

const SITE_HOST = new URL(SITE_URL).hostname.toLowerCase();
const PUBLIC_NON_SEO = new Set([
  "/jade", "/login", "/signup", "/forgot-password",
  "/reset-password", "/verify-email", "/unsubscribe", "/agent/revoke",
]);
const CRAWLERS = [
  "OAI-SearchBot", "ChatGPT-User", "GPTBot", "Claude-SearchBot", "Claude-User",
  "ClaudeBot", "Perplexity-User", "PerplexityBot", "Googlebot", "bingbot",
  "Applebot", "CCBot", "Bytespider", "meta-externalagent", "Amazonbot",
];
// The owner's own probes are never recorded.
const OWN_PROBES = ["PortfoniaSEOMonitor", "Homepage health observation"];
const GENERIC_BOTS = ["bot", "crawler", "spider", "headless", "curl", "python", "go-http-client"];
const REFERRERS: ReadonlyArray<readonly [string, string]> = [
  ["chatgpt.com", "ChatGPT"], ["chat.openai.com", "ChatGPT"], ["perplexity.ai", "Perplexity"],
  ["claude.ai", "Claude"], ["gemini.google.com", "Gemini"], ["copilot.microsoft.com", "Copilot"],
  ["bing.com", "Bing"], ["duckduckgo.com", "DuckDuckGo"], ["github.com", "GitHub"],
];

function classifyCrawler(ua: string): string | null {
  if (!ua.trim()) return "Other bot";
  const low = ua.toLowerCase();
  for (const token of CRAWLERS) {
    if (low.includes(token.toLowerCase())) return token;
  }
  // Mainstream browsers all send a "Mozilla/" prefix; scripts and link previews usually do not.
  if (!ua.startsWith("Mozilla/")) return "Other bot";
  return GENERIC_BOTS.some((token) => low.includes(token)) ? "Other bot" : null;
}

function classifyReferrer(referer: string | null): string | null {
  if (!referer) return null;
  let host = "";
  try {
    host = new URL(referer).hostname.toLowerCase();
  } catch {
    return null;
  }
  if (!host || host === SITE_HOST || host.endsWith(`.${SITE_HOST}`)) return null;
  for (const [suffix, name] of REFERRERS) {
    if (host === suffix || host.endsWith(`.${suffix}`)) return name;
  }
  return host.split(".").includes("google") ? "Google" : "Other";
}

export function trackPublicNavigation(
  request: NextRequest,
  pathname: string,
  path: string,
  backendUrl: string,
): string | null {
  const { locale } = splitLocalePrefix(pathname);
  const isPublic = locale ? isSeoPath(path) : isSeoPath(path) || PUBLIC_NON_SEO.has(path);
  const h = request.headers;
  const ua = h.get("user-agent") ?? "";
  if (
    request.method !== "GET" ||
    !isPublic ||
    h.has("next-router-prefetch") ||
    (h.get("sec-purpose") ?? "").toLowerCase().includes("prefetch") ||
    OWN_PROBES.some((probe) => ua.includes(probe))
  ) {
    return null;
  }
  const crawler = classifyCrawler(ua);
  const existing = request.cookies.get(VISITOR_COOKIE_NAME)?.value;
  const newCookieId = crawler === null && !existing ? crypto.randomUUID() : null;
  const visitorId = crawler === null ? (existing ?? newCookieId) : null;
  const fwd: Record<string, string> = {
    "Content-Type": "application/json",
    "User-Agent": ua.trim() ? ua : "",
  };
  const xff = h.get("x-forwarded-for");
  const realIp = h.get("x-real-ip");
  if (xff) fwd["X-Forwarded-For"] = xff;
  if (realIp) fwd["X-Real-IP"] = realIp;
  if (visitorId) fwd[VISITOR_ID_HEADER] = visitorId;
  void fetch(`${backendUrl}/internal/activity/public-page`, {
    method: "POST",
    headers: fwd,
    cache: "no-store",
    body: JSON.stringify({ path, source: classifyReferrer(h.get("referer")), crawler }),
  }).catch(() => undefined);
  return newCookieId;
}
