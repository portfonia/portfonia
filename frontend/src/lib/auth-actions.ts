"use server";

import { redirect } from "next/navigation";

import { createClient } from "@/lib/supabase/server";

const BACKEND_URL = process.env.BACKEND_URL ?? "http://localhost:8000";

// Shared logout Server Action — called directly from SiteHeader (a Client
// Component; Next.js compiles imported Server Actions into a fetch for
// client callers automatically) so the logout button works on every route,
// not just inside a page-scoped form. `reason` is appended to the redirect
// so /login can explain WHY the logout happened (e.g. the idle auto-logout
// passes "expired"; manual logout passes nothing).
export async function logout(reason?: string): Promise<void> {
  const supabase = await createClient();
  const {
    data: { session },
  } = await supabase.auth.getSession();
  if (session?.access_token) {
    try {
      await fetch(`${BACKEND_URL}/me/sessions/current`, {
        method: "DELETE",
        headers: { authorization: `Bearer ${session.access_token}` },
      });
    } catch {
      // Ignore revocation failures so local sign-out always completes.
    }
  }
  await supabase.auth.signOut({ scope: "local" });
  redirect(reason ? `/login?reason=${encodeURIComponent(reason)}` : "/login");
}

