import { ImageResponse } from "next/og";
import { catalogs, type Locale } from "@/locales";
import { loadOgFonts } from "@/lib/og-font";
import { OG_PALETTE_DARK as palette } from "../og-image";

const DIM = "#2a424b";

function icon(body: string): string {
  return `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="240" height="240" viewBox="0 0 120 120" fill="none" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`)}`;
}

const AGENT_ICON = icon(`<path d="M24 18h72a12 12 0 0 1 12 12v46a12 12 0 0 1-12 12H58L36 106V88H24a12 12 0 0 1-12-12V30a12 12 0 0 1 12-12z" stroke="${palette.brand}" stroke-width="7"/><path d="M60 32c3 14 7 18 21 21-14 3-18 7-21 21-3-14-7-18-21-21 14-3 18-7 21-21z" fill="${palette.brand}"/>`);
const NEWS_ICON = icon(`<path d="M14 20h92M14 44h64M14 100h78" stroke="${DIM}" stroke-width="11"/><path d="M14 72h92" stroke="${palette.brand}" stroke-width="17"/>`);
const RISK_ICON = icon(`<g fill="${DIM}"><rect x="42" y="58" width="13" height="48" rx="3"/><rect x="59" y="22" width="13" height="84" rx="3"/><rect x="76" y="40" width="13" height="66" rx="3"/><rect x="93" y="76" width="13" height="30" rx="3"/></g><g fill="${palette.brand}"><rect x="8" y="92" width="13" height="14" rx="3"/><rect x="25" y="80" width="13" height="26" rx="3"/></g>`);

export async function renderShareImage(locale: Locale) {
  const catalog = catalogs[locale];
  const brand = catalog.common.brandName;
  const { headline, share } = catalog.seo.og;
  const chinese = locale === "zh-Hans" || locale === "zh-Hant";
  // The Chinese headline breaks after its full-width comma instead of mid-phrase.
  const headlineLines = headline.split(/(?<=\uff0c)/);
  const tiles = [
    { icon: AGENT_ICON, label: share.agent },
    { icon: NEWS_ICON, label: share.news },
    { icon: RISK_ICON, label: share.risk },
  ];
  const fonts = await loadOgFonts(locale, [brand, headline, ...tiles.map(tile => tile.label)].join(" "));
  return new ImageResponse(
    // The bottom 115px stays empty: X overlays the page title there.
    <div style={{ display: "flex", flexDirection: "column", width: "100%", height: "100%", padding: "30px 60px 115px", backgroundColor: palette.background, color: palette.foreground, fontFamily: "Sans" }}>
      <div style={{ display: "flex", color: palette.brand, fontSize: 38, fontWeight: 600 }}>{brand}</div>
      <div style={{ display: "flex", flexDirection: "column", maxWidth: 1000, marginTop: chinese ? 4 : 14, fontFamily: "Serif", fontSize: chinese ? 72 : 80, lineHeight: chinese ? 1.12 : 1.05 }}>
        {headlineLines.map(line => <div key={line} style={{ display: "flex" }}>{line}</div>)}
      </div>
      <div style={{ display: "flex", flex: 1, gap: 28, alignItems: "flex-end" }}>
        {tiles.map(tile => (
          <div key={tile.label} style={{ display: "flex", flex: 1, height: 236, flexDirection: "column", justifyContent: "space-between", padding: "24px 28px", borderRadius: 24, backgroundColor: palette.card }}>
            {/* ImageResponse renders a nested SVG image directly. */}
            {/* eslint-disable-next-line @next/next/no-img-element, jsx-a11y/alt-text */}
            <img src={tile.icon} width={84} height={84} />
            <div style={{ display: "flex", fontSize: chinese ? 44 : 39, fontWeight: 600, lineHeight: 1.15 }}>{tile.label}</div>
          </div>
        ))}
      </div>
    </div>,
    { width: 1200, height: 630, fonts },
  );
}
