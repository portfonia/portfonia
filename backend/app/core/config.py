"""Typed configuration loaded from .env.local (dev) or process env (prod)."""

import re
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from cryptography.fernet import Fernet
from pydantic import AliasChoices, Field, PrivateAttr, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Project root contains .env.local (one level above backend/)
PROJECT_ROOT = Path(__file__).resolve().parents[3]

# OpenRouter attribution headers, so calls show up tagged "Portfonia" in the
# OpenRouter dashboard/logs instead of unattributed. HTTP-Referer MUST be a
# valid URL (https://openrouter.ai/docs/app-attribution) — a bare string is
# silently dropped by OpenRouter, which also disables X-OpenRouter-Title.
# Merge into every OpenRouter client/request's headers via
# **OR_ATTRIBUTION_HEADERS — never hardcode these as literals at a call site.
OR_ATTRIBUTION_HEADERS: dict[str, str] = {
    "HTTP-Referer": "https://github.com/portfonia/portfonia",
    "X-OpenRouter-Title": "Portfonia",
}


def _require_fernet_key(v: SecretStr) -> SecretStr:
    """Shared check for the two HOLDINGS_ENCRYPTION_KEY* validators below —
    v must decode as a well-formed Fernet key. Callers decide separately
    whether a blank value is an error or means "unset"."""
    try:
        Fernet(v.get_secret_value().encode())
    except ValueError as exc:
        raise ValueError(
            "must be a valid Fernet key (Fernet.generate_key(), 44-char "
            "url-safe base64) — see app/core/encryption.py"
        ) from exc
    return v


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env.local",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    # App
    APP_ENV: str = "development"
    SIGNUP_GRANT_CREDITS: Decimal = Decimal("5.00")
    REFERRAL_FIRST_SUBSCRIPTION_RATE: Decimal = Field(default=Decimal("0.20"), ge=0, le=1)
    REFERRAL_RECHARGE_RATE: Decimal = Field(default=Decimal("0.15"), ge=0, le=1)
    REFERRAL_DAILY_LIMIT: int = Field(default=50, ge=0)
    PADDLE_ENVIRONMENT: Literal["sandbox", "production"] | None = None
    PADDLE_API_KEY: SecretStr | None = None
    PADDLE_CLIENT_SIDE_TOKEN: str | None = None
    PADDLE_WEBHOOK_SECRET: SecretStr | None = None
    PADDLE_CREDIT_PACKS: dict[str, Decimal] = Field(default_factory=dict)

    @field_validator("PADDLE_CREDIT_PACKS")
    @classmethod
    def _validate_paddle_packs(cls, packs: dict[str, Decimal]) -> dict[str, Decimal]:
        for price_id, credits in packs.items():
            exponent = credits.as_tuple().exponent
            if (
                not price_id.startswith("pri_")
                or not credits.is_finite()
                or credits <= 0
                or not isinstance(exponent, int)
                or exponent < -2
            ):
                raise ValueError("PADDLE_CREDIT_PACKS has an invalid price or credit amount")
        return packs

    @model_validator(mode="after")
    def _validate_paddle_environment(self) -> "Settings":
        if self.PADDLE_ENVIRONMENT:
            api_prefix = "pdl_live_" if self.PADDLE_ENVIRONMENT == "production" else "pdl_sdbx_"
            token_prefix = "live_" if self.PADDLE_ENVIRONMENT == "production" else "test_"
            if self.PADDLE_API_KEY and not self.PADDLE_API_KEY.get_secret_value().startswith(
                api_prefix
            ):
                raise ValueError("PADDLE_API_KEY does not match PADDLE_ENVIRONMENT")
            if self.PADDLE_CLIENT_SIDE_TOKEN and not self.PADDLE_CLIENT_SIDE_TOKEN.startswith(
                token_prefix
            ):
                raise ValueError("PADDLE_CLIENT_SIDE_TOKEN does not match PADDLE_ENVIRONMENT")
        return self

    @field_validator("SIGNUP_GRANT_CREDITS")
    @classmethod
    def _validate_signup_grant_credits(cls, value: Decimal) -> Decimal:
        exponent = value.as_tuple().exponent
        if not value.is_finite() or value < 0 or not isinstance(exponent, int) or exponent < -2:
            raise ValueError(
                "SIGNUP_GRANT_CREDITS must be nonnegative with at most 2 decimal places"
            )
        return value

    APP_SECRET_KEY: SecretStr
    APP_BASE_URL: str
    FRONTEND_URL: str
    # Issue #672. Counts every invitation letter sent on the current ET date. 0 pauses.
    WAITLIST_AUTO_INVITE_DAILY_LIMIT: int = Field(default=10, ge=0)

    # Database
    DB_HOST: str
    DB_PORT: int = 5432
    DB_NAME: str
    DB_USER: str
    DB_PASSWORD: SecretStr

    # Redis
    REDIS_HOST: str
    REDIS_PORT: int = 6379

    # LLM (OpenRouter)
    LLM_PROVIDER: str = "openrouter"
    OPENROUTER_API_KEY: SecretStr
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    # Non-Jade Pass 2 and regenerate: Haiku, deny, unpinned (#793).
    PRIMARY_LLM_MODEL: str
    PRIMARY_LLM_REASONING_EFFORT: str = "medium"
    # Issue #725: Pass 2 + analyze regenerate for Jade subscribers only.
    JADE_PASS2_MODEL: str = "anthropic/claude-haiku-5.5"
    JADE_PASS2_REASONING_EFFORT: str = "high"
    # Report translation: Luna, deny, flex with one standard-tier fallback (#793).
    # No call site uses BYOK; structured extraction uses STRUCTURED_LLM_MODEL.
    LOW_COST_LLM_MODEL: str
    LOW_COST_LLM_REASONING_EFFORT: str = "none"
    # Optional provider preference for callers that request pinning.
    # Pass 2 and translation are unpinned and do not use this order (#793).
    OPENROUTER_PROVIDER_ORDER: str = ""
    OPENROUTER_ALLOW_FALLBACKS: bool = True
    # Data-collection policy for OpenRouter provider routing. Portfonia is a
    # multi-tenant SaaS handling user holdings, so any call carrying holdings data
    # (parsing, personalized reports, follow-ups) must route ONLY to providers
    # that do not retain or train on the payload. "deny" makes OpenRouter exclude
    # data-collecting providers, so every call meets the "not used for training"
    # requirement. See §8.8. Set to empty
    # only to disable this guard (not recommended for holdings-bearing calls).
    # Applied to every LLM call, including translation (#793).
    OPENROUTER_DATA_COLLECTION: str = "deny"
    # The only model used for structured (JSON schema-required) extraction —
    # currently holdings parsing only. Uniformly routed here (not a fallback tier
    # under LOW_COST_LLM_MODEL any more — issue #78).
    #
    # Was google/gemma-4-31b-it pinned to the OpenInference bf16 endpoint
    # (verified at 100% / 210/210 on the PC611-homepage eval case set — see
    # the PC611-homepage project's "LLM No-Reasoning Eval" design/implementation
    # notes §19-21) until issue
    # #84 (2026-08-06): direct production probing found the OpenInference
    # bf16 endpoint itself was the bottleneck (371s worst case on a 30-row
    # holdings file — pinning it made every variant *slower*, not more
    # accurate-per-second), causing real uploads to blow through the Celery
    # task's time_limit and get SIGKILLed before ever writing a result.
    # openai/gpt-5.6-luna (routed through OpenAI's own infra, not a
    # third-party quantized marketplace reseller — no equivalent
    # precision-pin concern) measured 10.9-13.8s on the same file with a
    # full manual accuracy audit (30/30 rows correct), with
    # reasoning_effort=none (app/services/holding_parser.py —
    # _STRUCTURED_REASONING_EFFORT; provider routing itself is
    # app/core/llm.py:structured_provider, which does not touch reasoning).
    # One manual run, not yet a systematic eval on the scale that qualified
    # the previous model — worth a broader pass before treating this as
    # fully validated long-term.
    STRUCTURED_LLM_MODEL: str = "openai/gpt-5.6-luna"
    # Report output language. The LLM reasons in English (higher quality), then
    # the assembled report is translated to this language at render time. "en"
    # skips translation. English is the fallback only when no user record is found.
    OUTPUT_LANG: str = "en"

    # Search
    TAVILY_API_KEY: SecretStr
    PARALLEL_API_KEY: SecretStr | None = None
    EXA_API_KEY: SecretStr | None = None
    EXA_MONTHLY_USD_LIMIT: Decimal = Decimal("5.00")
    TAVILY_MONTHLY_CREDIT_LIMIT: int = 1000
    TAVILY_RUN_CREDIT_CAP: int = 20
    PARALLEL_MONTHLY_USD_LIMIT: Decimal = Decimal("5.00")
    PARALLEL_RUN_USD_CAP: Decimal = Decimal("0.50")
    TAVILY_WEEKEND_RUN_CREDIT_CAP: int = 8
    PARALLEL_WEEKEND_RUN_USD_CAP: Decimal = Decimal("0.20")
    INTEL_PAID_WORKERS: int = 4
    PAID_API_WARN_RATIO: float = 0.8
    INTEL_AB_MODE: Literal["ab", "tavily", "parallel"] = "ab"

    # Forward calendar (#1). Optional: when unset, the macro release dates from
    # FRED are skipped and the forward block falls back to FOMC + earnings only.
    FRED_API_KEY: SecretStr | None = None

    # Price-fetch resilience (#56). Both optional: when unset, the
    # corresponding fallback is silently skipped, same convention as
    # FRED_API_KEY above. FINNHUB_API_KEY is shared with the unrelated
    # Daily_Intelligence project's production use (same free-tier
    # rate-limit bucket, 60 req/min) — a deliberate, accepted coupling,
    # not something to give this project its own key for.
    INTEL_COLLECT_WORKERS: int = 6
    INTEL_COLLECT_BUDGET_PRE_OPEN_S: int = 1800
    INTEL_COLLECT_BUDGET_POST_CLOSE_S: int = 900
    INTEL_CLASSIFIER_MODEL: str = "openai/gpt-6-luna"
    # Issue #700: first-stage screen ahead of INTEL_CLASSIFIER_MODEL.
    INTEL_SCREEN_MODEL: str = "anthropic/claude-haiku-5.5"
    INTEL_CLASSIFIER_BATCH: int = 100
    INTEL_GOOGLE_NEWS_ENABLED: bool = False
    FINNHUB_API_KEY: SecretStr | None = None
    # Massive.com (formerly Polygon.io) free tier: US-only EOD aggregates
    # (T-1 onward), no same-day data. Used as a close-node OHLCV fallback.
    MASSIVE_API_KEY: SecretStr | None = None

    # Operational China fund-NAV lag tolerance (issue #389). Count of
    # completed XSHG sessions behind the latest closed session that still
    # count as fresh. Capture/alert policy, not a disclosure deadline.
    FUND_NAV_MAX_LAG_SESSIONS: int = 2

    # yfinance rate-limit jitter (Concept & Design §6.8, issue #132): random
    # inter-batch pause between consecutive yf.download() calls in
    # app/services/_yfinance.py. HK gets its own (longer) range because it
    # throttles more readily than other markets.
    YFINANCE_DELAY_MIN: float = 1.0
    YFINANCE_DELAY_MAX: float = 3.0
    YFINANCE_HK_DELAY_MIN: float = 2.0
    YFINANCE_HK_DELAY_MAX: float = 4.0

    @field_validator("FUND_NAV_MAX_LAG_SESSIONS")
    @classmethod
    def _validate_fund_nav_max_lag_sessions(cls, v: int) -> int:
        if v < 0:
            raise ValueError("FUND_NAV_MAX_LAG_SESSIONS must be >= 0")
        return v

    # Twelve Data (issue #406, widened by #426): yfinance only returns ~1
    # month of USDCNH history (Yahoo classifies this specific cross as a
    # limited-history quote type), unlike every other _PAIRS entry.
    # Confirmed live that Twelve Data's free tier has full multi-year
    # USD/CNH daily history. Originally used ONLY by the one-off
    # app/scripts/backfill_usdcnh_history.py gap fill.
    #
    # Issue #426 (2026-09-11, product owner decision): also used by
    # fx_fetcher.fx_catchup() as the fallback source when a pair still lacks
    # its prior day's rate after one retry. Routine daily capture
    # (capture_fx_task/update_fx_rates, 17:15 ET) stays yfinance-only for
    # every pair — this key backs the 00:05 ET next-day recovery path only,
    # not a general yfinance replacement. Widening it further than that is a
    # separate decision, not made here.
    TWELVEDATA_API_KEY: SecretStr | None = None

    # Email
    EMAIL_PROVIDER: str = "resend"
    RESEND_API_KEY: SecretStr
    EMAIL_FROM: str
    EMAIL_REPLY_TO: str
    # Separate `full_access`-scoped Resend key (issue #260, Ring 1-Email
    # Validation design doc §3.3 step 6 / §六): RESEND_API_KEY above is
    # `sending_access`-only and cannot call Resend's GET /emails/{id}
    # (confirmed against Resend's own docs — a sending_access key gets a
    # permission error, not the email). Deliberately a separate key, not an
    # upgrade of RESEND_API_KEY — the send path has no reason to hold a key
    # that can read/write arbitrary Resend resources. Optional: when unset,
    # the delivery-status poll task skips silently (no webhook/poll
    # infrastructure required for the verification flow's core click-confirm
    # path to work).
    RESEND_ALL_ACCESS_API_KEY: SecretStr | None = None
    # Ops alert recipient — receives failure/needs_review notifications.
    ADMIN_EMAIL: str = "portfonia@gmail.com"

    # GitHub issue creation for bug tracking. Optional: when unset, issue
    # creation is skipped silently. Token needs repo scope (issues:write).
    GITHUB_TOKEN: SecretStr | None = None
    GITHUB_REPO: str = "portfonia/portfonia"

    # Non-account root actor representing info@portfonia.com (issue #672).
    ADMIN_ID: str
    DEV_USER_EMAIL: str

    # Holdings field-level encryption at rest (issue #31). Fernet key
    # (Fernet.generate_key(), url-safe base64, 44 chars). _PREV is optional —
    # set during key rotation only (see app/core/encryption.py for the
    # rotation mechanics); leave unset otherwise.
    HOLDINGS_ENCRYPTION_KEY: SecretStr
    HOLDINGS_ENCRYPTION_KEY_PREV: SecretStr | None = None

    @field_validator("HOLDINGS_ENCRYPTION_KEY")
    @classmethod
    def _validate_primary_fernet_key(cls, v: SecretStr) -> SecretStr:
        """Required key — blank or malformed must fail at boot.

        Unlike HOLDINGS_ENCRYPTION_KEY_PREV below, a blank value here is NOT
        treated as "unset" — there's no unset state for the required active
        key, so a blank env value (HOLDINGS_ENCRYPTION_KEY=) is a
        misconfiguration and must fail loudly now, not on first holdings
        read via HoldingsDecryptionError (PR #111 re-review — sharing one
        validator with the optional PREV field let a blank primary key
        silently pass settings load).
        """
        return _require_fernet_key(v)

    @field_validator("HOLDINGS_ENCRYPTION_KEY_PREV")
    @classmethod
    def _validate_prev_fernet_key(cls, v: SecretStr | None) -> SecretStr | None:
        """Optional rotation key — a blank env value means unset, not malformed.

        Matches the runtime handling in app/core/encryption.py's
        _build_fernet, which also treats "" as absent.
        """
        if v is None or not v.get_secret_value():
            return v
        return _require_fernet_key(v)

    # Macro keyword config
    # Empty string = use the default path: backend/config/macro_keywords.yml
    # Override via .env.local to point at a different file.
    MACRO_KEYWORDS_PATH: str = ""

    # Holding-relevant news recall config (R-3)
    # Empty string = use the default path: backend/config/holding_news_keywords.yml
    HOLDING_NEWS_KEYWORDS_PATH: str = ""

    # asset_class anomaly + concentration thresholds (admin-editable, #35)
    # Empty string = use the default path: backend/config/asset_class_thresholds.yml
    ASSET_CLASS_CONFIG_PATH: str = ""

    # Locale-keyed glossary of fixed non-English terms (#90)
    # Empty string = use the default path: backend/config/i18n_glossary.yml
    I18N_GLOSSARY_PATH: str = ""

    # Chinese-language compliance vocabulary data (#90)
    # Empty string = use the default path: backend/config/compliance_vocab.yml
    COMPLIANCE_VOCAB_PATH: str = ""

    # LLM call retry/backoff tuning (admin-editable, #38)
    # Empty string = use the default path: backend/config/llm_retry.yml
    LLM_RETRY_CONFIG_PATH: str = ""

    # System default analysis framework — house investment-analysis stance
    # injected into every Pass 2 / assembly system prompt (issue #129 Ring 1
    # stage B, checkpoint B1). Empty string = use the default path:
    # backend/config/analysis_framework.yml
    ANALYSIS_FRAMEWORK_CONFIG_PATH: str = ""

    # Chinese-language example/vocabulary data for the holdings-extraction prompt (#90)
    # Empty string = use the default path: backend/config/holding_parser_vocab.yml
    HOLDING_PARSER_VOCAB_PATH: str = ""

    # ticker/fund_code → asset_class mapping (issue #296). Hot-reloadable so an
    # admin can add a real production instrument without a code deploy.
    # Empty string = use the default path: backend/config/ticker_asset_class.yml
    TICKER_ASSET_CLASS_CONFIG_PATH: str = ""

    # watch_tier -> §3 target-weight mapping (issue #421). Hot-reloadable.
    # Empty string = use the default path: backend/config/watch_tier_weights.yml
    WATCH_TIER_WEIGHTS_CONFIG_PATH: str = ""

    # Ops API token channel (issue #129 Ring 1 stage B, checkpoint B2) —
    # bearer secret guarding /admin/* routes, deliberately independent of the
    # user auth system (must still work if that system itself is what's
    # broken). Required everywhere, no unset state — a missing value fails
    # Settings load in every environment, same discipline as
    # HOLDINGS_ENCRYPTION_KEY; production's own .env carries its own
    # generated value, never copied from a dev .env.local (Ring 1-B design
    # doc §4.4/§4.7). _PREV is optional, for a no-downtime rotation window —
    # same double-key pattern as HOLDINGS_ENCRYPTION_KEY/_PREV.
    ADMIN_API_TOKEN: SecretStr
    ADMIN_API_TOKEN_PREV: SecretStr | None = None
    OPS_AGENT_TOKENS: SecretStr = SecretStr("")
    _ops_agent_tokens: list[tuple[str, Literal["standard", "elevated"], str]] = PrivateAttr(
        default_factory=list
    )

    @property
    def ops_agent_tokens(self) -> list[tuple[str, Literal["standard", "elevated"], str]]:
        return self._ops_agent_tokens

    @model_validator(mode="after")
    def _parse_ops_agent_tokens(self) -> "Settings":
        raw = self.OPS_AGENT_TOKENS.get_secret_value().strip()
        parsed: list[tuple[str, Literal["standard", "elevated"], str]] = []
        names: set[str] = set()
        tokens: set[str] = set()
        for index, entry in enumerate(raw.split(",") if raw else [], start=1):
            parts = [part.strip() for part in entry.split(":")]
            if len(parts) != 3:
                raise ValueError(f"OPS_AGENT_TOKENS entry {index} is malformed")
            name, tier, token = parts
            if (
                not re.fullmatch(r"[a-z0-9][a-z0-9-]*", name)
                or name == "admin"
                or tier not in ("standard", "elevated")
                or not token
                or name in names
                or token in tokens
            ):
                raise ValueError(f"OPS_AGENT_TOKENS entry {index} is invalid or duplicated")
            names.add(name)
            tokens.add(token)
            if tier == "standard":
                parsed.append((name, "standard", token))
            else:
                parsed.append((name, "elevated", token))
        self._ops_agent_tokens = parsed
        return self

    # Hosted Auth (Supabase). Required — B4 is the first wiring of these
    # fields; a missing value must fail Settings load, same as
    # HOLDINGS_ENCRYPTION_KEY / ADMIN_API_TOKEN. Verification uses the
    # project's JWKS (ES256/RS256), derived from SUPABASE_URL — there is
    # no JWT_SECRET setting. See Ring 1-B design.md §6.5.
    #
    # Dashboard names (2026): publishable key / secret key. Env aliases
    # accept both the dashboard names and the older anon / service_role
    # names. Do not store the JWT signing secret — we never verify HS256.
    SUPABASE_URL: str
    SUPABASE_ANON_KEY: SecretStr = Field(
        validation_alias=AliasChoices("SUPABASE_ANON_KEY", "SUPABASE_PUBLISHABLE_KEY")
    )
    SUPABASE_SERVICE_ROLE_KEY: SecretStr = Field(
        validation_alias=AliasChoices("SUPABASE_SERVICE_ROLE_KEY", "SUPABASE_SECRET_KEY")
    )
    # Optional Google sign-in credentials (#1000). When either is unset, Google
    # sign-in routes return 404.
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: SecretStr | None = None

    @field_validator("GOOGLE_CLIENT_ID")
    @classmethod
    def _validate_google_client_id(cls, v: str | None) -> str | None:
        if v is None or not v.strip():
            return None
        return v.strip()

    @field_validator("GOOGLE_CLIENT_SECRET")
    @classmethod
    def _validate_google_client_secret(cls, v: SecretStr | None) -> SecretStr | None:
        if v is None or not v.get_secret_value().strip():
            return None
        return SecretStr(v.get_secret_value().strip())

    @field_validator("SUPABASE_URL")
    @classmethod
    def _validate_supabase_url(cls, v: str) -> str:
        stripped = v.strip().rstrip("/")
        if not stripped.startswith("https://"):
            raise ValueError("SUPABASE_URL must be an https URL")
        return stripped

    @field_validator("ADMIN_API_TOKEN")
    @classmethod
    def _validate_admin_api_token(cls, v: SecretStr) -> SecretStr:
        """Required secret — blank must fail at boot, not on first admin call.

        Stored stripped: a stray leading/trailing space in .env previously
        passed this blank check (`.strip()`) but was kept in the stored
        value, silently producing a token that could never match a real
        client's Authorization header (PR #177 review round 2).
        """
        stripped = v.get_secret_value().strip()
        if not stripped:
            raise ValueError("ADMIN_API_TOKEN must not be blank")
        return SecretStr(stripped)

    @field_validator("ADMIN_API_TOKEN_PREV")
    @classmethod
    def _validate_admin_api_token_prev(cls, v: SecretStr | None) -> SecretStr | None:
        """Optional rotation token — blank OR whitespace-only means unset, not
        malformed (matches HOLDINGS_ENCRYPTION_KEY_PREV's handling for blank;
        extended to whitespace after PR #177 review round 2 found that a
        bare space could otherwise become a live matchable credential, since
        `Authorization: Bearer  ` — two trailing spaces — parses to a
        single-space token)."""
        if v is None or not v.get_secret_value().strip():
            return None
        return SecretStr(v.get_secret_value().strip())

    # Daily Postgres -> OCI Object Storage backup (issue #106). Empty
    # namespace disables the scheduled task entirely — local dev never has
    # this set, so a locally-started Beat never uploads dev dumps anywhere.
    # Retention is enforced by the bucket's Object Lifecycle Policy, not by
    # this app — see Obsidian `Hermes/Portfonia/Portfonia Environment
    # Config.md` for the current policy (do not copy the retention number
    # here; it would drift out of sync with the actual bucket config).
    BACKUP_OCI_NAMESPACE: str = ""
    BACKUP_OCI_BUCKET: str = "portfonia-db-backups"

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.DB_USER}:{self.DB_PASSWORD.get_secret_value()}"
            f"@{self.DB_HOST}:{self.DB_PORT}/{self.DB_NAME}"
        )

    @property
    def redis_url(self) -> str:
        return f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/0"


@lru_cache
def get_settings() -> Settings:
    return Settings()
