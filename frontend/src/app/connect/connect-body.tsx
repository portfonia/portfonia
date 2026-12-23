"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useTranslations } from "next-intl";

import { Button } from "@/components/ui/button";
import {
  ApiError,
  approveAgentConnection,
  denyAgentConnection,
  getAgentConnection,
  type AgentConnectionInfo,
  type ApiTokenPermission,
} from "@/lib/api";
import { isNextRedirectError } from "@/lib/next-redirect-error";

export function ConnectBody({ requestId }: { requestId: string }) {
  const t = useTranslations("connect");
  const tAgent = useTranslations("agent");

  const [loading, setLoading] = useState(Boolean(requestId));
  const [info, setInfo] = useState<AgentConnectionInfo | null>(null);
  const [expired, setExpired] = useState(!requestId);
  const [permission, setPermission] = useState<ApiTokenPermission>("holdings_write");
  const [pending, setPending] = useState(false);
  const [tokenLimit, setTokenLimit] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!requestId) return;
    let cancelled = false;
    void getAgentConnection(requestId)
      .then((data) => {
        if (!cancelled) setInfo(data);
      })
      .catch((err) => {
        // The sign-in redirect for an expired session is already on its way.
        if (cancelled || isNextRedirectError(err)) return;
        if (err instanceof ApiError && err.status === 404) {
          setExpired(true);
        } else {
          setError(tAgent("error"));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [requestId, tAgent]);

  async function handleAllow() {
    if (pending || !requestId) return;
    setPending(true);
    setError(null);
    setTokenLimit(false);
    try {
      const result = await approveAgentConnection(requestId, permission);
      window.location.assign(result.redirect_url);
    } catch (err) {
      if (isNextRedirectError(err)) throw err;
      if (err instanceof ApiError && err.status === 409) {
        setTokenLimit(true);
      } else if (err instanceof ApiError && err.status === 404) {
        setExpired(true);
      } else {
        setError(tAgent("error"));
      }
      setPending(false);
    }
  }

  async function handleCancel() {
    if (pending || !requestId) return;
    setPending(true);
    setError(null);
    setTokenLimit(false);
    try {
      const result = await denyAgentConnection(requestId);
      window.location.assign(result.redirect_url);
    } catch (err) {
      if (isNextRedirectError(err)) throw err;
      if (err instanceof ApiError && err.status === 404) {
        setExpired(true);
      } else {
        setError(tAgent("error"));
      }
      setPending(false);
    }
  }

  if (loading) {
    return <p className="text-sm text-muted-foreground">{t("loading")}</p>;
  }

  if (expired) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {t("expired")}
      </p>
    );
  }

  if (!info) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {error ?? tAgent("error")}
      </p>
    );
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-2">
        <h1 className="font-heading text-2xl font-medium">
          {t("title", { client: info.client_name })}
        </h1>
        <p className="text-sm text-muted-foreground">
          {t("intro", { client: info.client_name })}
        </p>
      </div>

      <fieldset disabled={pending} className="flex flex-col gap-4 rounded-lg border border-border p-4">
        <div className="flex flex-col gap-1">
          <label className="flex items-center gap-2.5 text-sm">
            <input
              type="radio"
              name="connect-permission"
              value="holdings_write"
              checked={permission === "holdings_write"}
              onChange={() => setPermission("holdings_write")}
            />
            <span className="font-medium">{t("permissionWrite")}</span>
          </label>
          <p className="pl-6 text-xs text-muted-foreground">{t("permissionWriteNote")}</p>
        </div>
        <label className="flex items-center gap-2.5 text-sm">
          <input
            type="radio"
            name="connect-permission"
            value="read_only"
            checked={permission === "read_only"}
            onChange={() => setPermission("read_only")}
          />
          <span className="font-medium">{t("permissionRead")}</span>
        </label>
      </fieldset>

      <p className="text-sm text-foreground/80">{t("hostNotice", { host: info.redirect_host })}</p>

      {tokenLimit && (
        <div role="alert" className="flex flex-col gap-2 text-sm text-destructive">
          <p>{tAgent("tokenLimit")}</p>
          <Link href="/agent" className="underline">
            {t("agentPageLink")}
          </Link>
        </div>
      )}

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      <div className="flex gap-3">
        <Button type="button" disabled={pending} onClick={() => void handleAllow()}>
          {t("allow")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={pending}
          onClick={() => void handleCancel()}
        >
          {t("cancel")}
        </Button>
      </div>

      <p className="text-xs text-muted-foreground">{t("disconnectNote")}</p>
    </div>
  );
}
