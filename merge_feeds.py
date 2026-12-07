#!/usr/bin/env python3
"""
Fetch all RSS/Atom feeds listed in feeds.opml concurrently and generate:
  - public/feed.xml   (single merged RSS 2.0 feed)
  - public/index.html (status page & feed link)
"""

from __future__ import annotations

import calendar
import concurrent.futures
import html
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any

import feedparser
import requests

OPML_PATH = Path("feeds.opml")
OUTPUT_DIR = Path("public")
FEED_TITLE = "Combined Digital Reading Library"
FEED_DESCRIPTION = "Merged RSS feed generated automatically from feeds.opml."
MAX_ITEMS_PER_FEED = 5
MAX_TOTAL_ITEMS = 200
REQUEST_TIMEOUT = 15
MAX_WORKERS = 12

# Realistic browser headers to avoid 406 Not Acceptable and simple User-Agent blocks
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

_INVALID_XML_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]")
_UNESCAPED_AMP_RE = re.compile(r"&(?!#\d+;|#x[0-9a-fA-F]+;|[a-zA-Z][a-zA-Z0-9]+;)")


def clean_xml_text(value: str | None) -> str:
    if not value:
        return ""
    return _INVALID_XML_RE.sub("", value).strip()


def load_feeds_from_opml(path: Path) -> list[dict[str, str]]:
    tree = ET.parse(path)
    root = tree.getroot()
    body = root.find("body")
    if body is None:
        return []

    feeds: list[dict[str, str]] = []

    def walk(node: ET.Element, category: str = "General") -> None:
        for outline in node.findall("outline"):
            xml_url = outline.attrib.get("xmlUrl")
            if xml_url:
                feeds.append(
                    {
                        "title": outline.attrib.get("text")
                        or outline.attrib.get("title")
                        or xml_url,
                        "xmlUrl": xml_url,
                        "htmlUrl": outline.attrib.get("htmlUrl", ""),
                        "category": category,
                    }
                )
            else:
                subcat = outline.attrib.get("text") or outline.attrib.get("title") or category
                walk(outline, subcat)

    walk(body)
    return feeds


def parse_entry_datetime(entry: Any) -> datetime:
    for attr in ("published_parsed", "updated_parsed", "created_parsed"):
        ts = entry.get(attr)
        if ts:
            try:
                epoch = calendar.timegm(ts)
                dt = datetime.fromtimestamp(epoch, tz=timezone.utc)
                now = datetime.now(timezone.utc)
                return min(dt, now)
            except (OverflowError, OSError, ValueError):
                pass
    return datetime(1970, 1, 1, tzinfo=timezone.utc)


def extract_summary(entry: Any) -> str:
    if entry.get("summary"):
        return clean_xml_text(entry["summary"])
    content = entry.get("content")
    if isinstance(content, list) and content:
        return clean_xml_text(content[0].get("value", ""))
    return clean_xml_text(entry.get("description", ""))


def fetch_with_retry(url: str) -> requests.Response:
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            return resp
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.0)
    assert last_exc is not None
    raise last_exc


def fetch_single_feed(feed_info: dict[str, str]) -> dict[str, Any]:
    url = feed_info["xmlUrl"]
    try:
        resp = fetch_with_retry(url)
        raw = resp.content
        parsed = feedparser.parse(raw)

        # Fallback for mildly malformed XML (e.g., stray unescaped ampersands)
        if not parsed.entries:
            text = raw.decode(resp.encoding or "utf-8", errors="replace")
            sanitized = _UNESCAPED_AMP_RE.sub("&amp;", _INVALID_XML_RE.sub("", text))
            parsed = feedparser.parse(sanitized)

        if not parsed.entries:
            reason = "No entries currently published"
            if parsed.bozo and parsed.bozo_exception:
                reason = f"Parse error: {parsed.bozo_exception}"
            return {"feed": feed_info, "ok": False, "error": reason, "items": []}

        items = []
        for entry in parsed.entries[:MAX_ITEMS_PER_FEED]:
            link = clean_xml_text(entry.get("link") or feed_info["htmlUrl"] or url)
            title = clean_xml_text(entry.get("title") or "Untitled")
            guid = clean_xml_text(entry.get("id") or link or f"{url}::{title}")
            dt = parse_entry_datetime(entry)
            summary = extract_summary(entry)
            author = clean_xml_text(entry.get("author", ""))

            items.append(
                {
                    "title": f"[{feed_info['title']}] {title}",
                    "link": link,
                    "guid": guid,
                    "pub_dt": dt,
                    "summary": summary,
                    "source_title": feed_info["title"],
                    "source_url": url,
                    "category": feed_info["category"],
                    "author": author,
                }
            )

        return {"feed": feed_info, "ok": True, "error": "", "items": items}
    except Exception as exc:
        return {"feed": feed_info, "ok": False, "error": str(exc), "items": []}


def build_rss_xml(items: list[dict[str, Any]], site_url: str) -> bytes:
    ET.register_namespace("atom", "http://www.w3.org/2005/Atom")
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    now = datetime.now(timezone.utc)
    feed_self_url = f"{site_url.rstrip('/')}/feed.xml" if site_url else "feed.xml"

    ET.SubElement(channel, "title").text = FEED_TITLE
    ET.SubElement(channel, "link").text = site_url or "https://github.com"
    ET.SubElement(channel, "description").text = FEED_DESCRIPTION
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(now)
    ET.SubElement(channel, "generator").text = "merge_feeds.py"
    ET.SubElement(
        channel,
        "{http://www.w3.org/2005/Atom}link",
        {"href": feed_self_url, "rel": "self", "type": "application/rss+xml"},
    )

    for item in items:
        el = ET.SubElement(channel, "item")
        ET.SubElement(el, "title").text = item["title"]
        ET.SubElement(el, "link").text = item["link"]
        guid_el = ET.SubElement(el, "guid", {"isPermaLink": "false"})
        guid_el.text = item["guid"]
        ET.SubElement(el, "pubDate").text = format_datetime(item["pub_dt"])
        ET.SubElement(el, "category").text = item["category"]
        src_el = ET.SubElement(el, "source", {"url": item["source_url"]})
        src_el.text = item["source_title"]
        if item["summary"]:
            ET.SubElement(el, "description").text = item["summary"]

    tree = ET.ElementTree(rss)
    ET.indent(tree, space="  ")
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def build_status_html(
    results: list[dict[str, Any]], total_items: int, site_url: str
) -> str:
    now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    ok_count = sum(1 for r in results if r["ok"])
    fail_count = len(results) - ok_count
    feed_url = f"{site_url.rstrip('/')}/feed.xml" if site_url else "feed.xml"

    rows = []
    for r in results:
        status = "OK" if r["ok"] else "Failed"
        badge_cls = "ok" if r["ok"] else "fail"
        detail = f"{len(r['items'])} items" if r["ok"] else html.escape(r["error"])
        rows.append(
            f"<tr>"
            f"<td>{html.escape(r['feed']['title'])}</td>"
            f"<td>{html.escape(r['feed']['category'])}</td>"
            f"<td><span class='{badge_cls}'>{status}</span></td>"
            f"<td>{detail}</td>"
            f"</tr>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{html.escape(FEED_TITLE)}</title>
  <link rel="alternate" type="application/rss+xml" title="{html.escape(FEED_TITLE)}" href="feed.xml">
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 960px; margin: 2rem auto; padding: 0 1rem; line-height: 1.5; color: #1f2937; }}
    .card {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 10px; padding: 1.25rem; margin-bottom: 1.5rem; }}
    code {{ background: #e2e8f0; padding: 0.2rem 0.45rem; border-radius: 4px; word-break: break-all; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.92rem; }}
    th, td {{ text-align: left; padding: 0.6rem; border-bottom: 1px solid #e2e8f0; }}
    .ok {{ color: #15803d; font-weight: 600; }}
    .fail {{ color: #b91c1c; font-weight: 600; }}
  </style>
</head>
<body>
  <h1>{html.escape(FEED_TITLE)}</h1>
  <div class="card">
    <p><strong>Merged RSS URL:</strong> <a href="feed.xml"><code>{html.escape(feed_url)}</code></a></p>
    <p><strong>Last Updated:</strong> {now_str} &middot; <strong>Items:</strong> {total_items} &middot; <strong>Sources OK:</strong> {ok_count}/{len(results)} ({fail_count} failed)</p>
  </div>
  <table>
    <thead>
      <tr><th>Source</th><th>Category</th><th>Status</th><th>Details</th></tr>
    </thead>
    <tbody>
      {"".join(rows)}
    </tbody>
  </table>
</body>
</html>
"""


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    site_url = os.environ.get("SITE_URL", "").strip()

    feeds = load_feeds_from_opml(OPML_PATH)
    print(f"Loaded {len(feeds)} feeds from {OPML_PATH}")

    results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = [executor.submit(fetch_single_feed, f) for f in feeds]
        for future in concurrent.futures.as_completed(futures):
            results.append(future.result())

    order = {f["xmlUrl"]: idx for idx, f in enumerate(feeds)}
    results.sort(key=lambda r: order.get(r["feed"]["xmlUrl"], 9999))

    seen: set[str] = set()
    merged_items: list[dict[str, Any]] = []
    for r in results:
        for item in r["items"]:
            key = item["link"] or item["guid"]
            if key not in seen:
                seen.add(key)
                merged_items.append(item)

    merged_items.sort(key=lambda x: x["pub_dt"], reverse=True)
    merged_items = merged_items[:MAX_TOTAL_ITEMS]

    rss_bytes = build_rss_xml(merged_items, site_url)
    (OUTPUT_DIR / "feed.xml").write_bytes(rss_bytes)

    status_html = build_status_html(results, len(merged_items), site_url)
    (OUTPUT_DIR / "index.html").write_text(status_html, encoding="utf-8")

    ok_count = sum(1 for r in results if r["ok"])
    print(f"Done: {ok_count}/{len(results)} feeds succeeded, {len(merged_items)} items written to {OUTPUT_DIR / 'feed.xml'}")


if __name__ == "__main__":
    main()
