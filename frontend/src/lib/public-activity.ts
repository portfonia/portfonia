import { splitLocalePrefix } from "@/lib/seo";

export const VISITOR_COOKIE_NAME = "pf_vid";
export const VISITOR_COOKIE_MAX_AGE_SECONDS = 86_400;
export const VISITOR_ID_HEADER = "x-portfonia-visitor-id";
export const MONITOR_MARKER = "PortfoniaSEOMonitor";

const VISITOR_ID_RE = /^[A-Za-z0-9_-]{16,64}$/;

// Matches tools/seo_monitor/seo_monitor/access_log.py verbatim.
const CRAWLER_TOKENS = [
  "OAI-SearchBot",
  "ChatGPT-User",
  "GPTBot",
  "Claude-SearchBot",
  "Claude-User",
  "ClaudeBot",
  "Perplexity-User",
  "PerplexityBot",
  "Googlebot",
  "bingbot",
  "Applebot",
  "CCBot",
  "Bytespider",
  "meta-externalagent",
  "Amazonbot",
] as const;

const REFERRERS: ReadonlyArray<readonly [string, string]> = [
  ["chatgpt.com", "ChatGPT"],
  ["chat.openai.com", "ChatGPT"],
  ["perplexity.ai", "Perplexity"],
  ["claude.ai", "Claude"],
  ["gemini.google.com", "Gemini"],
  ["copilot.microsoft.com", "Copilot"],
  ["bing.com", "Bing"],
  ["duckduckgo.com", "DuckDuckGo"],
  ["github.com", "GitHub"],
];

const STATIC_SUFFIXES = [
  ".js",
  ".css",
  ".png",
  ".jpg",
  ".jpeg",
  ".gif",
  ".svg",
  ".ico",
  ".webp",
  ".woff",
  ".woff2",
  ".map",
  ".json",
  ".xml",
] as const;

export function isValidVisitorId(value: string | null | undefined): value is string {
  return typeof value === "string" && VISITOR_ID_RE.test(value.trim());
}

export function extractVisitorIdFromCookieHeader(cookieHeader: string | null): string | null {
  if (!cookieHeader) return null;
  for (const part of cookieHeader.split(";")) {
    const eqIdx = part.indexOf("=");
    if (eqIdx < 0) continue;
    const name = part.slice(0, eqIdx).trim();
    if (name !== VISITOR_COOKIE_NAME) continue;
    const raw = part.slice(eqIdx + 1).trim();
    return isValidVisitorId(raw) ? raw : null;
  }
  return null;
}

export function classifyCrawler(userAgent: string | null | undefined): string | null {
  if (!userAgent) return null;
  const lowered = userAgent.toLowerCase();
  for (const token of CRAWLER_TOKENS) {
    if (lowered.includes(token.toLowerCase())) {
      return token;
    }
  }
  return null;
}

export function classifyReferrer(referer: string | null | undefined, ownHost: string): string | null {
  if (!referer) return null;
  let host: string;
  try {
    host = new URL(referer).hostname.toLowerCase();
  } catch {
    return null;
  }
  const normalizedOwn = ownHost.toLowerCase();
  if (!host || host === normalizedOwn || host.endsWith(`.${normalizedOwn}`)) {
    return null;
  }
  for (const [suffix, name] of REFERRERS) {
    if (host === suffix || host.endsWith(`.${suffix}`)) {
      return name;
    }
  }
  if (host.split(".").includes("google")) {
    return "Google";
  }
  return "Other";
}

export function normalizePublicPath(pathname: string): string {
  const stripped = pathname.length > 1 && pathname.endsWith("/") ? pathname.slice(0, -1) : pathname;
  return splitLocalePrefix(stripped).path;
}

export function isTrackablePublicNavigation(
  method: string,
  pathname: string,
  headers: Headers,
): boolean {
  if (method !== "GET") return false;
  if (
    pathname === "/api" ||
    pathname.startsWith("/api/") ||
    pathname.startsWith("/_next/") ||
    pathname === "/og" ||
    pathname.startsWith("/og/") ||
    pathname === "/robots.txt"
  ) {
    return false;
  }
  const loweredPath = pathname.toLowerCase();
  if (STATIC_SUFFIXES.some((suffix) => loweredPath.endsWith(suffix))) {
    return false;
  }
  const purpose = (headers.get("purpose") ?? "").toLowerCase();
  const secPurpose = (headers.get("sec-purpose") ?? "").toLowerCase();
  if (
    purpose.includes("prefetch") ||
    secPurpose.includes("prefetch") ||
    headers.get("next-router-prefetch") === "1" ||
    headers.has("next-router-segment-prefetch") ||
    headers.get("x-middleware-prefetch") === "1" ||
    headers.has("next-action")
  ) {
    return false;
  }
  const ua = headers.get("user-agent") ?? "";
  if (ua.includes(MONITOR_MARKER)) {
    return false;
  }
  return true;
}
