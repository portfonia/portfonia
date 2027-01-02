import type { Metadata } from "next";
import { getRouteLocale } from "@/lib/seo-server";
import { buildPageMetadata } from "@/lib/seo";
import { correlationExample } from "../_lib/example-correlation";
import { CorrelationGuide } from "../_components/correlation-guide";

export async function generateMetadata(): Promise<Metadata> {
  return buildPageMetadata("guideCorrelation", (await getRouteLocale()) ?? "en");
}

export default function Page() {
  return <CorrelationGuide example={correlationExample()} />;
}
