"""Shared result types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

SourceStatus = Literal["ok", "failed", "not_configured"]
SITE_SCOPE = "site"


@dataclass(frozen=True)
class Finding:
    rule_id: str
    scope: str  # a URL, or SITE_SCOPE
    detail: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)

    @property
    def key(self) -> tuple[str, str]:
        return (self.rule_id, self.scope)


@dataclass
class SourceResult:
    """One data source's outcome for a run.

    ``evaluated`` lists every (rule_id, scope) pair whose check actually ran,
    so a finding that is absent but never re-checked is not reported resolved.
    """

    name: str
    status: SourceStatus
    error: str | None = None
    findings: list[Finding] = field(default_factory=list)
    evaluated: set[tuple[str, str]] = field(default_factory=set)
    data: dict[str, Any] = field(default_factory=dict)

    def check(self, rule_id: str, scope: str, failed: bool, **detail: Any) -> None:
        self.evaluated.add((rule_id, scope))
        if failed:
            self.findings.append(Finding(rule_id, scope, detail))


def not_configured(name: str) -> SourceResult:
    return SourceResult(name=name, status="not_configured")


def failed(name: str, error: BaseException | str) -> SourceResult:
    message = error if isinstance(error, str) else f"{type(error).__name__}: {error}"
    return SourceResult(name=name, status="failed", error=message[:500])
