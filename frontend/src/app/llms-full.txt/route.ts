import { readFile } from "node:fs/promises";
import { join } from "node:path";
import en from "@/locales/en.json";
import { buildLlmsFull } from "@/lib/llms-full";

// Generated once at build time from public/llms.txt, public/agent.md and the
// English catalog (issue #912); there is no hand-maintained copy.
export const dynamic = "force-static";

export async function GET(): Promise<Response> {
  const publicDir = join(process.cwd(), "public");
  const [llmsTxt, agentMd] = await Promise.all([
    readFile(join(publicDir, "llms.txt"), "utf8"),
    readFile(join(publicDir, "agent.md"), "utf8"),
  ]);
  return new Response(buildLlmsFull(llmsTxt, agentMd, en), {
    headers: { "Content-Type": "text/plain; charset=utf-8" },
  });
}
