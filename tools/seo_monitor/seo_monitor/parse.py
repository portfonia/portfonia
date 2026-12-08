"""Sitemap and HTML head parsing (standard library only)."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser

SM_NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
XHTML_NS = "{http://www.w3.org/1999/xhtml}"


class SitemapError(ValueError):
    pass


@dataclass
class SitemapDoc:
    urls: dict[str, dict[str, str]] = field(default_factory=dict)  # loc -> {hreflang: href}
    children: list[str] = field(default_factory=list)  # nested sitemap URLs


def parse_sitemap(xml_text: str) -> SitemapDoc:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise SitemapError(f"invalid XML: {exc}") from exc
    doc = SitemapDoc()
    if root.tag == f"{SM_NS}sitemapindex":
        for node in root.findall(f"{SM_NS}sitemap/{SM_NS}loc"):
            if node.text:
                doc.children.append(node.text.strip())
        return doc
    if root.tag != f"{SM_NS}urlset":
        raise SitemapError(f"unexpected root element {root.tag}")
    for url in root.findall(f"{SM_NS}url"):
        loc_node = url.find(f"{SM_NS}loc")
        if loc_node is None or not loc_node.text:
            continue
        alternates = {
            link.get("hreflang", ""): link.get("href", "")
            for link in url.findall(f"{XHTML_NS}link")
            if link.get("rel") == "alternate"
        }
        doc.urls[loc_node.text.strip()] = alternates
    return doc


@dataclass
class PageMeta:
    lang: str | None = None
    title: str | None = None
    description: str | None = None
    robots: list[str] = field(default_factory=list)  # meta robots + googlebot
    canonicals: list[str] = field(default_factory=list)
    hreflang: dict[str, str] = field(default_factory=dict)
    jsonld_blocks: int = 0
    jsonld_errors: list[str] = field(default_factory=list)


class _HeadParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.meta = PageMeta()
        self._in_title = False
        self._title_parts: list[str] = []
        self._in_jsonld = False
        self._jsonld_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "html" and self.meta.lang is None:
            self.meta.lang = a.get("lang") or None
        elif tag == "title" and self.meta.title is None:
            self._in_title = True
        elif tag == "meta":
            name = a.get("name", "").lower()
            if name == "description" and self.meta.description is None:
                self.meta.description = a.get("content", "").strip()
            elif name in {"robots", "googlebot"}:
                self.meta.robots.append(a.get("content", "").lower())
        elif tag == "link":
            rels = a.get("rel", "").lower().split()
            if "canonical" in rels:
                self.meta.canonicals.append(a.get("href", ""))
            elif "alternate" in rels and a.get("hreflang"):
                self.meta.hreflang[a["hreflang"]] = a.get("href", "")
        elif tag == "script" and a.get("type", "").lower() == "application/ld+json":
            self._in_jsonld = True
            self._jsonld_parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            self.meta.title = "".join(self._title_parts).strip()
        elif tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            self.meta.jsonld_blocks += 1
            try:
                json.loads("".join(self._jsonld_parts))
            except json.JSONDecodeError as exc:
                self.meta.jsonld_errors.append(str(exc))

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        elif self._in_jsonld:
            self._jsonld_parts.append(data)


def parse_html(html: str) -> PageMeta:
    parser = _HeadParser()
    parser.feed(html)
    parser.close()
    return parser.meta


def robots_noindex(values: list[str]) -> bool:
    return any("noindex" in v or "none" in [p.strip() for p in v.split(",")] for v in values)
