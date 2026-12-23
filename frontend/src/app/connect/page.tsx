import type { Metadata } from "next";
import { NOINDEX_METADATA } from "@/lib/seo";

import { ConnectBody } from "./connect-body";

export default async function ConnectPage({
  searchParams,
}: {
  searchParams: Promise<{ request?: string }>;
}) {
  const { request } = await searchParams;

  return (
    <main className="mx-auto w-full max-w-lg px-6 py-12">
      <ConnectBody requestId={request ?? ""} />
    </main>
  );
}

export const metadata: Metadata = { ...NOINDEX_METADATA };
