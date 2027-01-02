import type { Metadata } from "next";
import { cookies } from "next/headers";
import { notFound, redirect } from "next/navigation";

import {
  GOOGLE_PENDING_COOKIE,
  isGoogleSignInEnabled,
  parseGooglePendingCookie,
} from "@/lib/google-auth";
import { NOINDEX_METADATA } from "@/lib/seo";
import { GoogleSignupForm } from "./google-signup-form";

export default async function GoogleSignupPage({
  searchParams,
}: {
  searchParams: Promise<{ without_invite?: string }>;
}) {
  if (!isGoogleSignInEnabled()) {
    notFound();
  }

  const cookieStore = await cookies();
  const pending = parseGooglePendingCookie(cookieStore.get(GOOGLE_PENDING_COOKIE)?.value);
  if (!pending) {
    redirect("/signup");
  }

  const { without_invite } = await searchParams;
  const omitInvite = without_invite === "1";

  return (
    <main className="mx-auto flex max-w-lg flex-col gap-8 px-4 py-24">
      <GoogleSignupForm
        email={pending.email}
        hasInvite={Boolean(pending.invite)}
        omitInvite={omitInvite}
      />
    </main>
  );
}

export const metadata: Metadata = { ...NOINDEX_METADATA };
