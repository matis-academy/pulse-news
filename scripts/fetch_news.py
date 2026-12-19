#!/usr/bin/env python3
"""
PULSE News Aggregator — RSS/Atom auto-updater for GitHub Pages.
Uses only Python 3 standard library (no pip install required).
Optionally translates English headlines/summaries to Russian if GEMINI_API_KEY env var is set.
"""

import datetime
import email.utils
import hashlib
import html
import json
import os
import pathlib
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

ROOT = pathlib.Path(__file__).resolve().parent.parent
SOURCES_PATH = ROOT / "data" / "sources.json"
NEWS_PATH = ROOT / "data" / "news.json"

USER_AGENT = "Mozilla/5.0 (compatible; PulseNewsAggregator/1.0; +https://github.com/)"
MAX_PER_FEED = 8
MAX_TOTAL_ARTICLES = 300


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<script[\s\S]*?</script>", " ", text, flags=re.I)
    text = re.sub(r"<style[\s\S]*?</style>", " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:320] + ("…" if len(text) > 320 else "")


def parse_date(raw: str) -> str:
    if not raw:
        return datetime.date.today().isoformat()
    raw = raw.strip()
    # ISO-8601 (Atom)
    m = re.match(r"(\d{4}-\d{2}-\d{2})", raw)
    if m:
        return m.group(1)
    # RFC-2822 (RSS)
    try:
        dt = email.utils.parsedate_to_datetime(raw)
        if dt:
            return dt.date().isoformat()
    except Exception:
        pass
    return datetime.date.today().isoformat()


def fetch_url(url: str, timeout: int = 18) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def parse_feed(xml_bytes: bytes, source: dict) -> list[dict]:
    items = []
    root = ET.fromstring(xml_bytes)
    # RSS 1.0 (RDF, e.g. Steam) puts its tags in a namespace: drop it so they read as plain RSS
    for el in root.iter():
        if isinstance(el.tag, str) and el.tag.startswith("{http://purl.org/rss/1.0/}"):
            el.tag = el.tag.split("}", 1)[1]

    # Detect Atom vs RSS
    tag_lower = root.tag.lower()
    if tag_lower.endswith("feed"):
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = root.findall("a:entry", ns) or root.findall("entry")
        for entry in entries[:MAX_PER_FEED]:
            title = (entry.findtext("a:title", "", ns) or entry.findtext("title", "")).strip()
            link = ""
            for ln in entry.findall("a:link", ns) + entry.findall("link"):
                href = ln.attrib.get("href")
                rel = ln.attrib.get("rel", "alternate")
                if href and rel in ("alternate", ""):
                    link = href.strip()
                    break
            if not link:
                link = (entry.findtext("a:id", "", ns) or entry.findtext("id", "")).strip()
            summary = strip_html(
                entry.findtext("a:summary", "", ns)
                or entry.findtext("a:content", "", ns)
                or entry.findtext("summary", "")
                or entry.findtext("content", "")
            )
            pub = (
                entry.findtext("a:updated", "", ns)
                or entry.findtext("a:published", "", ns)
                or entry.findtext("updated", "")
                or entry.findtext("published", "")
            )
            if title and link.startswith("http"):
                items.append(make_article(title, summary, link, parse_date(pub), source))
    else:
        channel = root.find("channel")
        rss_items = (channel.findall("item") if channel is not None else []) or root.findall(".//item")
        for item in rss_items[:MAX_PER_FEED]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = strip_html(item.findtext("description") or item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or "")
            pub = item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date") or ""
            if title and link.startswith("http"):
                items.append(make_article(title, desc, link, parse_date(pub), source))
    return items


def make_article(title: str, summary: str, url: str, date_str: str, source: dict) -> dict:
    art_id = "rss-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:12]
    is_ru = source.get("lang") == "ru"
    clean_title = html.unescape(title)
    clean_summary = summary or ("Открыть материал на " + source["name"])
    return {
        "id": art_id,
        "category": source["category"],
        "sourceId": source["id"],
        "sourceName": source["name"],
        "date": date_str,
        "url": url,
        "needsRuTranslate": not is_ru,
        "en": {"title": clean_title, "summary": clean_summary, "bullets": []},
        "ru": {"title": clean_title, "summary": clean_summary, "bullets": []},
    }


def maybe_translate_batch_with_gemini(articles: list[dict]) -> None:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return
    pending = [a for a in articles if a.get("needsRuTranslate")][:40]
    if not pending:
        return

    payload_items = [{"id": a["id"], "title": a["en"]["title"], "summary": a["en"]["summary"]} for a in pending]
    prompt = (
        "Translate each item's title and summary from English to natural, concise Russian for a tech/AI/gaming news aggregator. "
        "Keep product names, model names, and GitHub repo names intact. "
        "Return ONLY valid JSON array of objects with keys: id, title, summary.\n\n"
        + json.dumps(payload_items, ensure_ascii=False)
    )
    body = json.dumps({
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }).encode("utf-8")

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
    req = urllib.request.Request(endpoint, data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        translated = json.loads(text)
        by_id = {t["id"]: t for t in translated if isinstance(t, dict) and "id" in t}
        for a in pending:
            if a["id"] in by_id:
                t = by_id[a["id"]]
                if t.get("title"):
                    a["ru"]["title"] = t["title"]
                if t.get("summary"):
                    a["ru"]["summary"] = t["summary"]
                a["needsRuTranslate"] = False
        print(f"Translated {len(by_id)} articles via Gemini API")
    except Exception as exc:
        print(f"Optional Gemini translation skipped: {exc}")


def main() -> None:
    sources = json.loads(SOURCES_PATH.read_text(encoding="utf-8"))
    existing = {}
    if NEWS_PATH.exists():
        try:
            old_data = json.loads(NEWS_PATH.read_text(encoding="utf-8"))
            for a in old_data.get("articles", []):
                existing[a["url"]] = a
        except Exception:
            pass

    fetched = []
    for src in sources:
        if not src.get("enabled", True):
            continue
        try:
            raw = fetch_url(src["url"])
            items = parse_feed(raw, src)
            print(f"[OK] {src['name']}: {len(items)} items")
            fetched.extend(items)
        except Exception as exc:
            print(f"[WARN] {src['name']} ({src['url']}): {exc}")

    if not fetched:
        raise SystemExit("No feed returned any items: news.json left unchanged")

    # Merge preserving already-translated Russian text for existing URLs
    merged_by_url = dict(existing)
    for item in fetched:
        url = item["url"]
        if url in merged_by_url and not merged_by_url[url].get("needsRuTranslate"):
            continue
        if url in merged_by_url and merged_by_url[url].get("translateTries"):
            item["translateTries"] = merged_by_url[url]["translateTries"]
        merged_by_url[url] = item

    articles = sorted(merged_by_url.values(), key=lambda x: x.get("date", ""), reverse=True)[:MAX_TOTAL_ARTICLES]
    maybe_translate_batch_with_gemini(articles)

    out = {
        "updated_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "sources": sources,
        "articles": articles,
    }
    NEWS_PATH.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Saved {len(articles)} total articles to {NEWS_PATH}")


if __name__ == "__main__":
    main()
