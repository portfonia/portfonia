"""Shared report Markdown section splitting and filtering (#652, #967)."""

from __future__ import annotations

import re

from app.schemas.agent import ReportSectionKey

SECTION_ORDER: tuple[ReportSectionKey, ...] = (
    "key_changes",
    "portfolio",
    "macro",
    "calendar",
    "holdings",
    "exposure",
)
MARKER_TO_KEY: dict[str, ReportSectionKey] = {
    "0": "key_changes",
    "1": "portfolio",
    "2": "macro",
    "2.5": "calendar",
    "3": "holdings",
    "4": "exposure",
}
SECTION_HEADING_RE = re.compile(r"^#{1,6}\s+§(0|1|2\.5|2|3|4)(?![\d.])(.*)$")


def split_report_md(
    report_md: str,
) -> tuple[str, list[tuple[ReportSectionKey, str, str, str]], str, str]:
    raw_lines = re.split(r"(?<=\n)", report_md)
    last_rule = -1
    for i, raw_line in enumerate(raw_lines):
        if raw_line.removesuffix("\n") == "---":
            last_rule = i
    if last_rule != -1:
        body_lines = raw_lines[:last_rule]
        footer_span = "".join(raw_lines[last_rule:])
        disclaimer = "".join(raw_lines[last_rule + 1 :]).strip()
    else:
        body_lines = raw_lines
        footer_span = ""
        disclaimer = ""

    preamble_raw: list[str] = []
    sections: list[tuple[ReportSectionKey, str, str, str]] = []
    cur_key: ReportSectionKey | None = None
    cur_raw: list[str] = []
    for raw_line in body_lines:
        line_text = raw_line.removesuffix("\n")
        match = SECTION_HEADING_RE.match(line_text)
        if match:
            if cur_key is not None:
                sections.append(
                    (
                        cur_key,
                        cur_raw[0].removesuffix("\n"),
                        "".join(cur_raw),
                        "".join(cur_raw[1:]),
                    )
                )
            cur_key = MARKER_TO_KEY[match.group(1)]
            cur_raw = [raw_line]
        elif cur_key is None:
            preamble_raw.append(raw_line)
        else:
            cur_raw.append(raw_line)
    if cur_key is not None:
        sections.append(
            (
                cur_key,
                cur_raw[0].removesuffix("\n"),
                "".join(cur_raw),
                "".join(cur_raw[1:]),
            )
        )
    return "".join(preamble_raw), sections, footer_span, disclaimer


def filter_report_md(report_md: str, selected: set[ReportSectionKey]) -> str:
    preamble_span, sections, footer_span, _ = split_report_md(report_md)
    return (
        preamble_span
        + "".join(span for key, _, span, _ in sections if key in selected)
        + footer_span
    )
