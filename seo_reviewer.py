#!/usr/bin/env python3
"""
SEO Reviewer — analyze any webpage URL for comprehensive SEO issues.
Usage: python seo_reviewer.py <URL>
Requires: pip install requests beautifulsoup4 anthropic
"""

import json
import re
import sys
import time
from urllib.parse import urljoin, urlparse

import anthropic
import requests
from bs4 import BeautifulSoup


# ── helpers ──────────────────────────────────────────────────────────────────

def fetch_page(url: str) -> tuple[requests.Response, float]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (compatible; SEO-Reviewer/1.0; "
            "+https://github.com/smetycode/marketing)"
        )
    }
    start = time.time()
    resp = requests.get(url, headers=headers, timeout=15, allow_redirects=True)
    elapsed = time.time() - start
    resp.raise_for_status()
    return resp, elapsed


def fetch_robots_txt(base_url: str) -> str | None:
    robots_url = urljoin(base_url, "/robots.txt")
    try:
        r = requests.get(robots_url, timeout=5)
        return r.text if r.ok else None
    except Exception:
        return None


def fetch_sitemap(base_url: str) -> bool:
    for path in ("/sitemap.xml", "/sitemap_index.xml"):
        try:
            r = requests.get(urljoin(base_url, path), timeout=5)
            if r.ok and "xml" in r.headers.get("content-type", ""):
                return True
        except Exception:
            pass
    return False


# ── extractors ───────────────────────────────────────────────────────────────

def extract_seo_data(url: str, resp: requests.Response, load_time: float) -> dict:
    soup = BeautifulSoup(resp.text, "html.parser")
    parsed = urlparse(resp.url)  # final URL after redirects
    base_url = f"{parsed.scheme}://{parsed.netloc}"

    # ── Title ──
    title_tag = soup.find("title")
    title = title_tag.get_text(strip=True) if title_tag else ""

    # ── Meta tags ──
    def meta(name=None, prop=None, http_equiv=None):
        if name:
            tag = soup.find("meta", attrs={"name": re.compile(f"^{name}$", re.I)})
        elif prop:
            tag = soup.find("meta", attrs={"property": re.compile(f"^{prop}$", re.I)})
        elif http_equiv:
            tag = soup.find("meta", attrs={"http-equiv": re.compile(f"^{http_equiv}$", re.I)})
        else:
            return ""
        return tag["content"].strip() if tag and tag.get("content") else ""

    description    = meta(name="description")
    keywords       = meta(name="keywords")
    robots_meta    = meta(name="robots")
    viewport       = meta(name="viewport")
    canonical_tag  = soup.find("link", attrs={"rel": "canonical"})
    canonical_href = canonical_tag["href"].strip() if canonical_tag and canonical_tag.get("href") else ""

    # ── Open Graph ──
    og = {
        "title":       meta(prop="og:title"),
        "description": meta(prop="og:description"),
        "image":       meta(prop="og:image"),
        "url":         meta(prop="og:url"),
        "type":        meta(prop="og:type"),
        "site_name":   meta(prop="og:site_name"),
    }

    # ── Twitter Card ──
    tw = {
        "card":        meta(name="twitter:card"),
        "title":       meta(name="twitter:title"),
        "description": meta(name="twitter:description"),
        "image":       meta(name="twitter:image"),
    }

    # ── Headings ──
    headings: dict[str, list[str]] = {}
    for level in range(1, 7):
        headings[f"h{level}"] = [
            h.get_text(strip=True) for h in soup.find_all(f"h{level}")
        ]

    # ── Images ──
    images = soup.find_all("img")
    images_data = []
    for img in images:
        src  = img.get("src", "")
        alt  = img.get("alt", None)   # None = attribute missing
        images_data.append({
            "src": src,
            "alt_present": alt is not None,
            "alt_empty": alt is not None and alt.strip() == "",
            "alt_text": alt,
        })
    images_missing_alt   = [i for i in images_data if not i["alt_present"]]
    images_empty_alt     = [i for i in images_data if i["alt_present"] and i["alt_empty"]]

    # ── Links ──
    links = soup.find_all("a", href=True)
    internal, external, nofollow = [], [], []
    for a in links:
        href = a["href"].strip()
        if not href or href.startswith("#") or href.startswith("mailto:") or href.startswith("tel:"):
            continue
        absolute = urljoin(resp.url, href)
        link_parsed = urlparse(absolute)
        rel = a.get("rel", [])
        if isinstance(rel, str):
            rel = [rel]
        is_external = link_parsed.netloc and link_parsed.netloc != parsed.netloc
        if is_external:
            external.append(absolute)
        else:
            internal.append(absolute)
        if "nofollow" in rel:
            nofollow.append(absolute)

    # ── Structured data ──
    json_ld_scripts = soup.find_all("script", attrs={"type": "application/ld+json"})
    json_ld = []
    for s in json_ld_scripts:
        try:
            json_ld.append(json.loads(s.string or "{}"))
        except Exception:
            pass

    # ── Word count / text ──
    body_text = soup.get_text(separator=" ", strip=True)
    words = re.findall(r"\b\w+\b", body_text.lower())
    word_count = len(words)

    # Top keywords (exclude common stop words)
    stop_words = {
        "the","a","an","and","or","but","in","on","at","to","for","of","with",
        "by","from","is","are","was","were","be","been","has","have","had","it",
        "this","that","these","those","i","we","you","he","she","they","not",
        "as","if","so","do","did","all","more","also","its","their","our",
        "can","will","would","should","could","may","might","shall","must",
    }
    freq: dict[str, int] = {}
    for w in words:
        if len(w) > 3 and w not in stop_words:
            freq[w] = freq.get(w, 0) + 1
    top_keywords = sorted(freq.items(), key=lambda x: -x[1])[:20]

    # ── Hreflang ──
    hreflang_tags = [
        {"hreflang": t.get("hreflang"), "href": t.get("href")}
        for t in soup.find_all("link", attrs={"hreflang": True})
    ]

    # ── Pagination ──
    rel_next = soup.find("link", attrs={"rel": "next"})
    rel_prev = soup.find("link", attrs={"rel": "prev"})

    # ── Page size ──
    content_length = len(resp.content)

    # ── HTTP headers ──
    headers_info = {
        "content_type":     resp.headers.get("content-type", ""),
        "cache_control":    resp.headers.get("cache-control", ""),
        "x_frame_options":  resp.headers.get("x-frame-options", ""),
        "content_encoding": resp.headers.get("content-encoding", ""),
        "server":           resp.headers.get("server", ""),
        "status_code":      resp.status_code,
        "final_url":        resp.url,
        "redirect_count":   len(resp.history),
    }

    # ── Robots.txt / sitemap ──
    robots_txt   = fetch_robots_txt(base_url)
    sitemap_found = fetch_sitemap(base_url)

    return {
        "url": url,
        "final_url": resp.url,
        "is_https": parsed.scheme == "https",
        "load_time_s": round(load_time, 2),
        "page_size_bytes": content_length,
        "status_code": resp.status_code,
        "redirect_count": len(resp.history),
        "title": title,
        "title_length": len(title),
        "description": description,
        "description_length": len(description),
        "keywords": keywords,
        "robots_meta": robots_meta,
        "viewport": viewport,
        "canonical": canonical_href,
        "open_graph": og,
        "twitter_card": tw,
        "headings": headings,
        "h1_count": len(headings.get("h1", [])),
        "images_total": len(images_data),
        "images_missing_alt": len(images_missing_alt),
        "images_empty_alt": len(images_empty_alt),
        "images_missing_alt_srcs": [i["src"] for i in images_missing_alt[:10]],
        "internal_links": len(set(internal)),
        "external_links": len(set(external)),
        "nofollow_links": len(set(nofollow)),
        "word_count": word_count,
        "top_keywords": top_keywords,
        "structured_data": json_ld,
        "hreflang": hreflang_tags,
        "pagination": {
            "next": rel_next["href"] if rel_next else None,
            "prev": rel_prev["href"] if rel_prev else None,
        },
        "robots_txt_found": robots_txt is not None,
        "robots_txt_preview": (robots_txt or "")[:500],
        "sitemap_found": sitemap_found,
        "http_headers": headers_info,
    }


# ── Claude analysis ───────────────────────────────────────────────────────────

SYSTEM_PROMPT = """You are a senior SEO specialist. You receive raw technical
SEO data extracted from a webpage and produce a clear, actionable audit report.

Structure your report exactly as follows:

## SEO Score
Give an overall score out of 100 with a one-line verdict.

## Critical Issues
Bugs or omissions that directly harm ranking (list each as a bullet with a fix).

## Warnings
Sub-optimal settings worth improving (bullet + recommendation).

## Passed Checks
Brief list of what is working well.

## Quick Wins
Top 3 highest-impact, lowest-effort improvements.

## Detailed Analysis
Cover each category in depth:
- Title & Meta Tags
- Headings Structure
- Content & Keywords
- Images & Media
- Links (internal/external)
- Technical SEO (HTTPS, speed, redirects, canonical, robots, sitemap)
- Social / Open Graph / Twitter Card
- Structured Data / Schema
- Mobile & Accessibility
- HTTP Headers & Caching

Be specific: quote the actual values found (e.g., "Title is 87 chars — trim to 50–60").
End with a prioritized action list numbered 1–10."""


def analyze_with_claude(seo_data: dict) -> str:
    client = anthropic.Anthropic()

    prompt = f"""Please audit this webpage for SEO.

URL: {seo_data['url']}

=== RAW SEO DATA ===
{json.dumps(seo_data, indent=2, default=str)}
"""

    with client.messages.stream(
        model="claude-opus-4-6",
        max_tokens=4096,
        thinking={"type": "adaptive"},
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": prompt}],
    ) as stream:
        result = stream.get_final_message()

    # Return just the text blocks (skip thinking blocks)
    parts = [b.text for b in result.content if b.type == "text"]
    return "\n".join(parts)


# ── main ─────────────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 2:
        print("Usage: python seo_reviewer.py <URL>")
        sys.exit(1)

    url = sys.argv[1]
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    print(f"⏳ Fetching {url} …")
    try:
        resp, load_time = fetch_page(url)
    except requests.RequestException as e:
        print(f"❌ Failed to fetch page: {e}")
        sys.exit(1)

    print(f"✅ Page fetched in {load_time:.2f}s  ({len(resp.content):,} bytes, HTTP {resp.status_code})")
    print("🔍 Extracting SEO data …")
    seo_data = extract_seo_data(url, resp, load_time)

    print("🤖 Analysing with Claude …\n")
    report = analyze_with_claude(seo_data)

    print("=" * 72)
    print(f"SEO AUDIT REPORT — {url}")
    print("=" * 72)
    print(report)
    print("=" * 72)


if __name__ == "__main__":
    main()
