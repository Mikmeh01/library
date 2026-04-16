"""
Parse a WhatsApp chat export (.txt) or a Zotero CSV export and extract URLs.

WhatsApp export formats vary by locale, but are typically:
  [DD/MM/YYYY, HH:MM:SS] Name: message text
  [M/D/YY, H:MM:SS AM] Name: message text
  DD/MM/YYYY, HH:MM - Name: message text   (older format, no brackets)

Zotero CSV: exported via File → Export Library → CSV.
Relevant columns: DOI, Url, Title, Abstract Note, Date Added.
"""

import csv
import io
import re
from urllib.parse import urlparse

# Matches any http/https URL (including those inside angle brackets or parentheses)
URL_RE = re.compile(
    r'https?://[^\s<>"\')\]]+',
    re.IGNORECASE
)

# Matches timestamps at the start of a WhatsApp line
DATE_RE = re.compile(
    r'[\[﻿]?(\d{1,2}[\/\.\-]\d{1,2}[\/\.\-]\d{2,4})'   # date part
    r'[,\s]+'
    r'(\d{1,2}:\d{2}(?::\d{2})?(?:\s?[AP]M)?)'           # time part
    r'\]?'
)

# Domains to skip (system messages, media placeholders, Twitter/X, etc.)
SKIP_DOMAINS = {"wa.me", "whatsapp.com", "twitter.com", "x.com", "t.co"}


def parse_zotero_csv(text: str) -> list[dict]:
    """
    Parse a Zotero CSV export and return a list of dicts:
      {
        "url": str,
        "date_sent": str | None,
        "domain": str,
        "title": str,       # from Zotero — works for paywalled papers
        "abstract": str,    # from Zotero — works for paywalled papers
      }

    Priority for URL: DOI (as https://doi.org/{doi}) → Url field.
    Items with neither are skipped.
    """
    seen = {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        row = {k.strip().lower(): (v.strip() if v else "") for k, v in row.items() if k}

        doi = row.get("doi", "")
        raw_url = row.get("url", "")
        date_added = row.get("date added", "") or row.get("date", "") or None
        title = row.get("title", "")
        abstract = row.get("abstract note", "") or row.get("abstract", "")

        if doi:
            url = f"https://doi.org/{doi}"
        elif raw_url:
            url = raw_url
        else:
            continue

        if url in seen:
            continue

        domain = urlparse(url).netloc.lower().removeprefix("www.")
        seen[url] = {
            "url": url,
            "date_sent": date_added,
            "domain": domain,
            "title": title,
            "abstract": abstract,
        }

    return list(seen.values())


def parse_export(text: str) -> list[dict]:
    """
    Return a list of {"url": str, "date_sent": str} dicts, deduplicated by URL.
    """
    seen = {}
    current_date = None

    for line in reversed(text.splitlines()):
        date_match = DATE_RE.search(line)
        if date_match:
            current_date = f"{date_match.group(1)} {date_match.group(2)}"

        for url in URL_RE.findall(line):
            # Strip trailing punctuation that may have been captured
            url = url.rstrip(".,;:!?)")
            domain = urlparse(url).netloc.lower().removeprefix("www.")
            if any(domain == skip or domain.endswith("." + skip) for skip in SKIP_DOMAINS):
                continue
            if url not in seen:
                seen[url] = {"url": url, "date_sent": current_date, "domain": domain}

    return list(seen.values())
