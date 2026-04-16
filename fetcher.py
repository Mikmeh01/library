"""
Fetch page content from URLs.
- LinkedIn: uses li_at session cookie
- arXiv: uses arXiv API
- ScienceDirect + other Elsevier journals: uses CrossRef API via PII
- Other academic sites: tries CrossRef DOI lookup then standard fetch
- Others: standard requests + BeautifulSoup
"""

import os
import re
import requests
from bs4 import BeautifulSoup
from urllib.parse import urlparse, quote, urljoin, unquote, parse_qs

TIMEOUT = 15
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Encoding": "gzip, deflate",
}

CROSSREF_HEADERS = {"User-Agent": "link-aggregator/1.0 (mailto:research@tool.local)"}

# Sites that commonly block scrapers
BLOCKED_DOMAINS = {
    # Elsevier / ScienceDirect
    "sciencedirect.com", "elsevier.com",
    # Nature / Springer
    "nature.com", "springer.com", "springerlink.com",
    # Wiley
    "wiley.com", "onlinelibrary.wiley.com",
    # Taylor & Francis
    "tandfonline.com", "taylorfrancis.com",
    # SAGE
    "journals.sagepub.com", "sagepub.com",
    # IEEE / ACM
    "ieee.org", "dl.acm.org",
    # IOP
    "iopscience.iop.org",
    # Medical
    "thelancet.com", "cell.com", "nejm.org",
    # PNAS
    "pnas.org",
    # MDPI
    "mdpi.com",
    # Oxford
    "academic.oup.com", "oxfordjournals.org",
    # ASCE
    "ascelibrary.org",
    # Royal Society
    "royalsocietypublishing.org",
    # Emerald
    "emerald.com",
    # Science / AAAS
    "science.org", "sciencemag.org",
    # SSRN
    "ssrn.com",
    # Zenodo
    "zenodo.org",
    # Preprints
    "biorxiv.org", "medrxiv.org",
    # AMS journals
    "journals.ametsoc.org", "ametsoc.org",
}

EMPTY = {"title": "", "description": "", "body": "", "error": None}


def _domain(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.")


def _resolve_lnkd_in(url: str) -> str:
    """
    lnkd.in short links serve an interstitial HTML page with the real URL
    in the first external <a href>. Extract and return it.
    """
    if not urlparse(url).netloc.lower().removeprefix("www.") == "lnkd.in":
        return url
    try:
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        soup = BeautifulSoup(r.text, "lxml")
        for a in soup.find_all("a", href=True):
            href = a["href"]
            domain = urlparse(href).netloc.lower().removeprefix("www.")
            if href.startswith("http") and "linkedin.com" not in domain:
                return href
    except Exception:
        pass
    return url


def _unwrap_linkedin_redirect(url: str) -> str:
    """
    Unwrap LinkedIn redirect wrappers:
      - linkedin.com/safety/go/?url=...
      - linkedin.com/redir/redirect/?url=...
    Returns the original url unchanged if it's not a redirect wrapper.
    """
    parsed = urlparse(url)
    if parsed.netloc.lower().removeprefix("www.") == "linkedin.com" and parsed.path.startswith(
        ("/safety/go", "/redir/redirect")
    ):
        params = parse_qs(parsed.query)
        real = params.get("url", [None])[0]
        if real:
            return unquote(real)
    return url


def _is_linkedin(url: str) -> bool:
    d = _domain(url)
    return d == "linkedin.com" or d.endswith(".linkedin.com")


def _is_blocked(url: str) -> bool:
    d = _domain(url)
    return any(d == b or d.endswith("." + b) for b in BLOCKED_DOMAINS)


def _get_linkedin_cookie() -> dict:
    cookie = os.getenv("LINKEDIN_COOKIE", "").strip()
    return {"li_at": cookie} if cookie else {}


def _extract_page_data(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    title = (
        (soup.find("meta", property="og:title") or {}).get("content")
        or (soup.find("meta", attrs={"name": "twitter:title"}) or {}).get("content")
        or (soup.title.get_text(strip=True) if soup.title else None)
        or ""
    )
    description = (
        (soup.find("meta", property="og:description") or {}).get("content")
        or (soup.find("meta", attrs={"name": "description"}) or {}).get("content")
        or ""
    )
    body = " ".join(soup.get_text(separator=" ", strip=True).split())[:3000]
    return {"title": title.strip(), "description": description.strip(), "body": body, "error": None}


# ---------------------------------------------------------------------------
# Academic metadata fetchers
# ---------------------------------------------------------------------------

def _fetch_arxiv(url: str) -> dict | None:
    """Use arXiv API for arxiv.org links."""
    m = re.search(r'arxiv\.org/(?:abs|pdf)/([0-9]+\.[0-9]+)', url)
    if not m:
        return None
    arxiv_id = m.group(1)
    try:
        r = requests.get(
            f"https://export.arxiv.org/abs/{arxiv_id}",
            headers=HEADERS, timeout=TIMEOUT
        )
        if r.status_code == 200:
            return _extract_page_data(r.text)
    except Exception:
        pass
    return None


def _fetch_crossref_by_pii(pii: str) -> dict | None:
    """Look up a paper on CrossRef using its Elsevier PII."""
    try:
        r = requests.get(
            "https://api.crossref.org/works",
            params={"filter": f"alternative-id:{pii}", "select": "title,author,published,abstract"},
            headers=CROSSREF_HEADERS,
            timeout=TIMEOUT,
        )
        if r.status_code == 200:
            items = r.json().get("message", {}).get("items", [])
            if items:
                item = items[0]
                title = (item.get("title") or [""])[0]
                authors = ", ".join(
                    f"{a.get('given', '')} {a.get('family', '')}".strip()
                    for a in item.get("author", [])[:4]
                )
                year = (item.get("published", {}).get("date-parts") or [[""]])[0][0]
                abstract = BeautifulSoup(item.get("abstract") or "", "lxml").get_text()
                description = f"{authors} ({year}). {abstract[:400]}".strip(" ().")
                return {"title": title, "description": description,
                        "body": abstract[:3000], "error": None}
    except Exception:
        pass
    return None


def _fetch_crossref_by_doi(doi: str) -> dict | None:
    """
    Look up a paper on CrossRef using its DOI.
    If CrossRef has no abstract, falls back to Semantic Scholar.
    """
    try:
        r = requests.get(
            f"https://api.crossref.org/works/{quote(doi, safe='')}",
            headers=CROSSREF_HEADERS,
            timeout=TIMEOUT,
        )
        if r.status_code == 200:
            item = r.json().get("message", {})
            title = (item.get("title") or [""])[0]
            authors = ", ".join(
                f"{a.get('given', '')} {a.get('family', '')}".strip()
                for a in item.get("author", [])[:4]
            )
            year = (item.get("published", {}).get("date-parts") or [[""]])[0][0]
            abstract = BeautifulSoup(item.get("abstract") or "", "lxml").get_text()
            description = f"{authors} ({year}). {abstract[:400]}".strip(" ().")

            # CrossRef often has no abstract — enrich from Semantic Scholar
            if not abstract:
                ss = _fetch_semantic_scholar(doi)
                if ss and ss.get("body"):
                    description = ss["description"]
                    abstract = ss["body"]

            return {"title": title, "description": description,
                    "body": abstract[:3000], "error": None}
    except Exception:
        pass
    return None


def _fetch_semantic_scholar(doi: str) -> dict | None:
    """Fetch paper metadata from Semantic Scholar API (free, no key needed)."""
    try:
        r = requests.get(
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='')}",
            params={"fields": "title,abstract,year,authors"},
            headers={"User-Agent": "link-aggregator/1.0"},
            timeout=TIMEOUT,
        )
        if r.status_code == 200:
            data = r.json()
            title = data.get("title", "")
            abstract = data.get("abstract") or ""
            year = data.get("year", "")
            authors = ", ".join(
                a.get("name", "") for a in (data.get("authors") or [])[:4]
            )
            if not title:
                return None
            description = f"{authors} ({year}). {abstract[:400]}".strip(" ().")
            return {"title": title, "description": description,
                    "body": abstract[:3000], "error": None}
    except Exception:
        pass
    return None


def _fetch_zenodo(record_id: str) -> dict | None:
    """Fetch metadata from the Zenodo REST API."""
    try:
        r = requests.get(
            f"https://zenodo.org/api/records/{record_id}",
            headers=CROSSREF_HEADERS, timeout=TIMEOUT,
        )
        if r.status_code == 200:
            data = r.json()
            meta = data.get("metadata", {})
            title = meta.get("title", "")
            description = BeautifulSoup(meta.get("description") or "", "lxml").get_text()
            creators = ", ".join(
                c.get("name", "") for c in meta.get("creators", [])[:4]
            )
            year = (meta.get("publication_date") or "")[:4]
            desc = f"{creators} ({year}). {description[:400]}".strip(" ().")
            return {"title": title, "description": desc,
                    "body": description[:3000], "error": None}
    except Exception:
        pass
    return None


def _try_academic_fallback(url: str) -> dict | None:
    """Try to get metadata from academic APIs when the page blocks us."""
    # arXiv
    if "arxiv.org" in url:
        result = _fetch_arxiv(url)
        if result and result["title"]:
            return result

    # Zenodo record ID — from zenodo.org/records/ID or any 10.5281/zenodo.ID DOI
    zenodo_record = re.search(r'zenodo\.org/records?/?([\d]+)', url)
    zenodo_doi = re.search(r'10\.5281/zenodo\.([\d]+)', url)
    zenodo_id = (zenodo_record or zenodo_doi)
    if zenodo_id:
        record_id = zenodo_id.group(1)
        result = _fetch_zenodo(record_id)
        if result and result["title"]:
            return result
        result = _fetch_crossref_by_doi(f"10.5281/zenodo.{record_id}")
        if result and result["title"]:
            return result

    # ScienceDirect / Elsevier via PII
    pii_match = re.search(r'/pii/([A-Z0-9]+)', url, re.IGNORECASE)
    if pii_match:
        result = _fetch_crossref_by_pii(pii_match.group(1))
        if result and result["title"]:
            return result

    # SSRN abstract_id → DOI (10.2139/ssrn.ID)
    ssrn_match = re.search(r'abstract[_-]id=(\d+)', url, re.IGNORECASE)
    if ssrn_match:
        result = _fetch_crossref_by_doi(f"10.2139/ssrn.{ssrn_match.group(1)}")
        if result and result["title"]:
            return result

    # Royal Society Publishing: derive DOI from URL path /journal/article/vol/issue/date/id
    rsp_match = re.search(r'royalsocietypublishing\.org/(\w+)/article/\d+/\d+/\d+/(\d+)', url)
    if rsp_match:
        journal, article_id = rsp_match.group(1), rsp_match.group(2)
        # Try CrossRef title search as fallback
        try:
            r = requests.get(
                "https://api.crossref.org/works",
                params={"filter": f"member:175", "query": article_id, "rows": 1,
                        "select": "DOI,title,author,published,abstract"},
                headers=CROSSREF_HEADERS, timeout=TIMEOUT,
            )
            if r.status_code == 200:
                items = r.json().get("message", {}).get("items", [])
                if items:
                    return _fetch_crossref_by_doi(items[0]["DOI"])
        except Exception:
            pass

    # DOI embedded in URL (e.g. doi.org/10.xxx or /doi/10.xxx)
    doi_match = re.search(r'10\.\d{4,}/\S+', url)
    if doi_match:
        raw = doi_match.group(0).rstrip(".,)")
        # Try the full match first, then progressively strip trailing path segments.
        candidates = [raw]
        parts = raw.split("/")
        while len(parts) > 2 and len(candidates) <= 4:
            parts = parts[:-1]
            candidates.append("/".join(parts))
        for doi in candidates:
            result = _fetch_crossref_by_doi(doi)
            if result and result["title"]:
                return result
            # CrossRef failed entirely — try Semantic Scholar directly
            result = _fetch_semantic_scholar(doi)
            if result and result["title"]:
                return result

    return None


# ---------------------------------------------------------------------------
# Publication link extraction (for LinkedIn posts referencing papers)
# ---------------------------------------------------------------------------

# Academic domains worth following for richer paper content
_ACADEMIC_DOMAINS = {
    "arxiv.org", "doi.org", "nature.com", "science.org", "pnas.org",
    "sciencedirect.com", "springer.com", "wiley.com", "cell.com",
    "thelancet.com", "nejm.org", "bmj.com", "plos.org", "mdpi.com",
    "frontiersin.org", "biorxiv.org", "medrxiv.org", "ssrn.com",
    "researchgate.net", "tandfonline.com", "ieee.org", "dl.acm.org",
}


def _extract_publication_url(body: str) -> str | None:
    """
    Scan body text for the first DOI or academic URL and return it,
    or None if nothing found.
    """
    # Bare DOI → convert to doi.org URL
    doi_match = re.search(r'\b(10\.\d{4,}/\S+)', body)
    if doi_match:
        doi = doi_match.group(1).rstrip(".,;)")
        return f"https://doi.org/{doi}"

    # Full URL pointing to an academic domain
    url_match = re.findall(r'https?://[^\s<>"\']+', body)
    for url in url_match:
        url = url.rstrip(".,;)")
        domain = _domain(url)
        if any(domain == d or domain.endswith("." + d) for d in _ACADEMIC_DOMAINS):
            return url

    return None


def _merge_publication(base: dict, pub: dict) -> dict:
    """Enrich base LinkedIn data with publication metadata."""
    merged = dict(base)
    # Prefer the paper's real title over the LinkedIn post title
    if pub.get("title"):
        merged["title"] = pub["title"]
    # Append publication abstract/body to description so AI has full context
    extra = " ".join(filter(None, [pub.get("description"), pub.get("body", "")[:1500]]))
    if extra:
        merged["description"] = (merged.get("description") or "") + "\n\n[From linked publication]\n" + extra
    return merged


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def fetch(url: str) -> dict:
    # Unwrap LinkedIn safety redirects and short links before anything else
    url = _unwrap_linkedin_redirect(url)
    url = _resolve_lnkd_in(url)

    # doi.org links: go straight to CrossRef, skip the HTML fetch entirely
    if _domain(url) == "doi.org":
        result = _try_academic_fallback(url)
        if result:
            return result

    # Try academic APIs first for known blocked domains
    if _is_blocked(url):
        result = _try_academic_fallback(url)
        if result:
            return result

    try:
        cookies = _get_linkedin_cookie() if _is_linkedin(url) else {}
        resp = requests.get(url, headers=HEADERS, cookies=cookies,
                            timeout=TIMEOUT, allow_redirects=True)
        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "")
        if "text/html" not in content_type:
            # PDFs and other non-HTML: soft error so AI can infer from URL
            is_pdf = "pdf" in content_type.lower() or url.lower().endswith(".pdf")
            return {**EMPTY, "error": "Non-HTML content", "soft_error": is_pdf}
        data = _extract_page_data(resp.text)

        # Detect LinkedIn auth wall (cookie expired or post requires login)
        if _is_linkedin(url) and data["title"].strip().lower() in ("linkedin", ""):
            return {**EMPTY, "error": "LinkedIn auth wall — li_at cookie may be expired or missing", "soft_error": True}

        # For LinkedIn posts: chase any publication link found in the body
        if _is_linkedin(url) and data.get("body"):
            pub_url = _extract_publication_url(data["body"])
            if pub_url:
                pub = fetch(pub_url)
                if pub.get("title") and not pub.get("error"):
                    data = _merge_publication(data, pub)

        # If blocked page returned nothing, try academic fallback
        if not data["title"]:
            fallback = _try_academic_fallback(url)
            if fallback:
                return fallback

        return data

    except requests.RequestException as e:
        # Last resort: try academic fallback
        fallback = _try_academic_fallback(url)
        if fallback:
            return fallback
        return {**EMPTY, "error": str(e)}
