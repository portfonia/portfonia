import type { Metadata } from "next";
import { buildPageMetadata } from "@/lib/seo";
import { getRouteLocale } from "@/lib/seo-server";
import { AgentBody } from "./agent-body";

export async function generateMetadata(): Promise<Metadata> {
  return buildPageMetadata("agent", (await getRouteLocale()) ?? "en");
}

export default function AgentPage() {
  return <main className="mx-auto w-full max-w-3xl px-6 py-10"><AgentBody /></main>;
}
