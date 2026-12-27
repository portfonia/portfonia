"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { useTranslations } from "next-intl";

import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { logout } from "@/lib/auth-actions";
import { createClient } from "@/lib/supabase/browser";

interface UserSession {
  id: string;
  browser: string | null;
  os: string | null;
  signed_in_at: string;
  last_seen_at: string;
  remembered: boolean;
  current: boolean;
}

export function formatSessionTime(value: string): string {
  return (
    new Intl.DateTimeFormat("en-CA", {
      timeZone: "America/New_York",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(new Date(value)) + " ET"
  );
}

export function SessionsCard() {
  const t = useTranslations("profile");
  const router = useRouter();
  const [sessions, setSessions] = useState<UserSession[]>([]);
  const [loading, setLoading] = useState(true);
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [signOutAllOpen, setSignOutAllOpen] = useState(false);
  const [signOutAllPending, setSignOutAllPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    void fetch("/api/me/sessions", { cache: "no-store" })
      .then(async (res) => {
        if (res.status === 401) {
          await logout("expired");
          return null;
        }
        if (!res.ok) throw new Error("failed");
        return (await res.json()) as UserSession[];
      })
      .then((rows) => {
        if (!cancelled && rows !== null) setSessions(rows);
      })
      .catch(() => {
        if (!cancelled) setError(t("sessionsLoadError"));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  async function signOutOne(id: string) {
    if (pendingId !== null || signOutAllPending) return;
    setPendingId(id);
    setError(null);
    try {
      const res = await fetch(`/api/me/sessions/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      if (res.status === 401) {
        await logout("expired");
        return;
      }
      if (!res.ok) throw new Error("failed");
      setSessions((prev) => prev.filter((item) => item.id !== id));
    } catch {
      setError(t("sessionsSignOutError"));
    } finally {
      setPendingId(null);
    }
  }

  async function signOutAll() {
    if (signOutAllPending) return;
    setSignOutAllPending(true);
    setError(null);
    try {
      const res = await fetch("/api/me/sessions", { method: "DELETE" });
      if (res.status === 401) {
        await logout("expired");
        return;
      }
      if (!res.ok) throw new Error("failed");
      setSignOutAllOpen(false);
      await createClient().auth.signOut({ scope: "global" });
      router.replace("/login");
    } catch {
      setError(t("sessionsSignOutError"));
    } finally {
      setSignOutAllPending(false);
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("sessionsHeading")}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-4 px-4">
        {loading ? (
          <p className="text-sm text-muted-foreground">{t("sessionsLoading")}</p>
        ) : sessions.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("sessionsEmpty")}</p>
        ) : (
          <ul className="flex flex-col gap-3">
            {sessions.map((item) => (
              <li
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border p-3"
              >
                <div className="flex flex-col gap-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium">
                      {item.browser && item.os
                        ? t("sessionDevice", { browser: item.browser, os: item.os })
                        : t("sessionUnknownDevice")}
                    </span>
                    {item.current && <Badge>{t("sessionThisDevice")}</Badge>}
                    {item.remembered && <Badge variant="outline">{t("sessionRemembered")}</Badge>}
                  </div>
                  <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                    <span>
                      {t("sessionSignedIn", { time: formatSessionTime(item.signed_in_at) })}
                    </span>
                    <span>
                      {t("sessionLastUsed", { time: formatSessionTime(item.last_seen_at) })}
                    </span>
                  </div>
                </div>
                {!item.current && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={pendingId !== null || signOutAllPending}
                    onClick={() => void signOutOne(item.id)}
                  >
                    {t("sessionSignOut")}
                  </Button>
                )}
              </li>
            ))}
          </ul>
        )}
        {error && (
          <p role="alert" className="text-sm text-destructive">
            {error}
          </p>
        )}
        <div>
          <Button
            variant="outline"
            disabled={signOutAllPending}
            onClick={() => setSignOutAllOpen(true)}
          >
            {t("sessionsSignOutAll")}
          </Button>
        </div>
        <AlertDialog
          open={signOutAllOpen}
          onOpenChange={(open) => {
            if (!open && !signOutAllPending) setSignOutAllOpen(false);
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{t("sessionsSignOutAll")}</AlertDialogTitle>
              <AlertDialogDescription>
                {t("sessionsSignOutAllBodyPrefix")}
                <Link href="/agent" className="underline underline-offset-2">
                  {t("sessionsSignOutAllBodyLink")}
                </Link>
                {t("sessionsSignOutAllBodySuffix")}
              </AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={signOutAllPending}>
                {t("subscriptionDismiss")}
              </AlertDialogCancel>
              <Button
                variant="destructive"
                disabled={signOutAllPending}
                onClick={() => void signOutAll()}
              >
                {t("sessionsSignOutAll")}
              </Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </CardContent>
    </Card>
  );
}
