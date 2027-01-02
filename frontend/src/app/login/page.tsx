import type { Metadata } from "next";
import { isGoogleSignInEnabled } from "@/lib/google-auth";
import { NOINDEX_METADATA } from "@/lib/seo";

import { ExpiredSessionBanner } from "@/components/expired-session-banner";
import { LoginHeading } from "./login-heading";
import { LoginForm } from "./login-form";

export default async function LoginPage({
  searchParams,
}: {
  searchParams: Promise<{ reason?: string; next?: string; google?: string }>;
}) {
  const { reason, next, google } = await searchParams;
  const googleEnabled = isGoogleSignInEnabled();

  return (
    <main className="mx-auto flex max-w-lg flex-col gap-8 px-4 py-24">
      <LoginHeading />
      <ExpiredSessionBanner reason={reason} />
      <LoginForm next={next} googleEnabled={googleEnabled} googleCode={google} />
    </main>
  );
}

export const metadata: Metadata = { ...NOINDEX_METADATA };
