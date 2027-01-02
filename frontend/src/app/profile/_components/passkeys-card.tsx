"use client";

import type { PasskeyListItem } from "@supabase/supabase-js";
import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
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
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { logout } from "@/lib/auth-actions";
import { createClient } from "@/lib/supabase/browser";
import { formatSessionTime } from "./sessions-card";

const subscribeNoop = () => () => {};
const getPasskeySupport = () =>
  typeof window !== "undefined" && typeof window.PublicKeyCredential !== "undefined";
const getServerPasskeySupport = () => false;

export function PasskeysCard() {
  const t = useTranslations("profile");
  const tAuth = useTranslations("auth");
  const [passkeys, setPasskeys] = useState<PasskeyListItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [cardError, setCardError] = useState<string | null>(null);
  const passkeySupported = useSyncExternalStore(
    subscribeNoop,
    getPasskeySupport,
    getServerPasskeySupport,
  );

  const [deleteTarget, setDeleteTarget] = useState<PasskeyListItem | null>(null);
  const [deletePending, setDeletePending] = useState(false);

  const [addOpen, setAddOpen] = useState(false);
  const [addStep, setAddStep] = useState<"password" | "create">("password");
  const [password, setPassword] = useState("");
  const [addPending, setAddPending] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);

  const loadPasskeys = useCallback(async () => {
    try {
      const { data, error } = await createClient().auth.passkey.list();
      if (error || !data) {
        setCardError(t("passkeyLoadError"));
        return;
      }
      setPasskeys(data);
    } catch {
      setCardError(t("passkeyLoadError"));
    }
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const { data, error } = await createClient().auth.passkey.list();
        if (cancelled) return;
        if (error || !data) {
          setCardError(t("passkeyLoadError"));
        } else {
          setPasskeys(data);
        }
      } catch {
        if (!cancelled) setCardError(t("passkeyLoadError"));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [t]);

  function closeAddDialog() {
    setAddOpen(false);
    setAddStep("password");
    setPassword("");
    setAddError(null);
  }

  async function confirmDelete() {
    if (!deleteTarget || deletePending) return;
    setDeletePending(true);
    setCardError(null);
    const targetId = deleteTarget.id;
    try {
      const { error } = await createClient().auth.passkey.delete({ passkeyId: targetId });
      if (error) {
        setCardError(t("passkeyDeleteError"));
      } else {
        setPasskeys((prev) => prev.filter((item) => item.id !== targetId));
      }
      setDeleteTarget(null);
    } catch {
      setCardError(t("passkeyDeleteError"));
      setDeleteTarget(null);
    } finally {
      setDeletePending(false);
    }
  }

  async function verifyPassword() {
    if (!password || addPending) return;
    setAddPending(true);
    setAddError(null);
    try {
      const res = await fetch("/api/me/password-check", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      if (res.status === 401) {
        await logout("expired");
        return;
      }
      if (res.status === 204) {
        setPassword("");
        setAddStep("create");
        return;
      }
      if (res.status === 403) {
        setAddError(t("deleteAccountPasswordIncorrect"));
      } else if (res.status === 429) {
        setAddError(tAuth("tooManyAttempts"));
      } else {
        setAddError(tAuth("temporarilyUnavailable"));
      }
    } catch {
      setAddError(tAuth("temporarilyUnavailable"));
    } finally {
      setAddPending(false);
    }
  }

  async function createPasskey() {
    if (addPending) return;
    setAddPending(true);
    setAddError(null);
    try {
      const { error } = await createClient().auth.registerPasskey();
      if (error) {
        setAddError(t("passkeyAddError"));
        return;
      }
      await loadPasskeys();
      closeAddDialog();
    } catch {
      setAddError(t("passkeyAddError"));
    } finally {
      setAddPending(false);
    }
  }

  return (
    <Card id="passkeys">
      <CardHeader>
        <CardTitle>{t("passkeysHeading")}</CardTitle>
        <CardDescription>{t("passkeysDescription")}</CardDescription>
      </CardHeader>
      <CardContent className="flex flex-col gap-4 px-4">
        {loading ? (
          <p className="text-sm text-muted-foreground">{t("passkeysLoading")}</p>
        ) : passkeys.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t("passkeysEmpty")}</p>
        ) : (
          <ul className="flex flex-col gap-3">
            {passkeys.map((item) => (
              <li
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border p-3"
              >
                <div className="flex flex-col gap-1">
                  <span className="text-sm font-medium">
                    {item.friendly_name?.trim() || t("passkeyDefaultName")}
                  </span>
                  <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                    <span>
                      {t("passkeyAdded", { time: formatSessionTime(item.created_at) })}
                    </span>
                    <span>
                      {t("passkeyLastUsed", {
                        time: item.last_used_at
                          ? formatSessionTime(item.last_used_at)
                          : t("passkeyNeverUsed"),
                      })}
                    </span>
                  </div>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={deletePending}
                  onClick={() => setDeleteTarget(item)}
                >
                  {t("passkeyDelete")}
                </Button>
              </li>
            ))}
          </ul>
        )}
        {cardError && (
          <p role="alert" className="text-sm text-destructive">
            {cardError}
          </p>
        )}
        {passkeySupported && (
          <div>
            <Button
              variant="outline"
              onClick={() => {
                setAddStep("password");
                setPassword("");
                setAddError(null);
                setAddOpen(true);
              }}
            >
              {t("passkeyAddButton")}
            </Button>
          </div>
        )}

        <AlertDialog
          open={deleteTarget !== null}
          onOpenChange={(open) => {
            if (!open && !deletePending) setDeleteTarget(null);
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{t("passkeyDeleteConfirmTitle")}</AlertDialogTitle>
              <AlertDialogDescription>{t("passkeyDeleteConfirmBody")}</AlertDialogDescription>
            </AlertDialogHeader>
            <AlertDialogFooter>
              <AlertDialogCancel disabled={deletePending}>
                {t("subscriptionDismiss")}
              </AlertDialogCancel>
              <Button
                variant="destructive"
                disabled={deletePending}
                onClick={() => void confirmDelete()}
              >
                {t("passkeyDelete")}
              </Button>
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>

        <AlertDialog
          open={addOpen}
          onOpenChange={(open) => {
            if (!open && !addPending) closeAddDialog();
          }}
        >
          <AlertDialogContent>
            <AlertDialogHeader>
              <AlertDialogTitle>{t("passkeyAddTitle")}</AlertDialogTitle>
              <AlertDialogDescription>
                {addStep === "password"
                  ? t("passkeyAddPasswordBody")
                  : t("passkeyAddReadyBody")}
              </AlertDialogDescription>
            </AlertDialogHeader>
            {addStep === "password" && (
              <div className="space-y-2">
                <label htmlFor="passkey-current-password" className="text-sm font-medium">
                  {tAuth("passwordLabel")}
                </label>
                <Input
                  id="passkey-current-password"
                  type="password"
                  autoComplete="current-password"
                  value={password}
                  disabled={addPending}
                  onChange={(event) => setPassword(event.target.value)}
                />
              </div>
            )}
            {addError && (
              <p role="alert" className="text-sm text-destructive">
                {addError}
              </p>
            )}
            <AlertDialogFooter>
              <AlertDialogCancel disabled={addPending} onClick={closeAddDialog}>
                {t("subscriptionDismiss")}
              </AlertDialogCancel>
              {addStep === "password" ? (
                <Button
                  disabled={addPending || !password}
                  onClick={() => void verifyPassword()}
                >
                  {t("deleteAccountContinue")}
                </Button>
              ) : (
                <Button disabled={addPending} onClick={() => void createPasskey()}>
                  {t("passkeyCreateButton")}
                </Button>
              )}
            </AlertDialogFooter>
          </AlertDialogContent>
        </AlertDialog>
      </CardContent>
    </Card>
  );
}
