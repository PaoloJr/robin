"""
Hardcoded target sites and session cookies for direct-scrape mode.

When TARGET_SITES is empty, Robin runs its normal search-engine pipeline.
When TARGET_SITES has one or more entries, Robin skips dark-web search engines,
query refinement, and LLM result filtering, and scrapes only these pages using
any matching session cookies in SITE_COOKIES.
"""

from urllib.parse import urlparse

# target host
BASE_SITE = "HOSTNAME.onion"

BASE_SITES = {
    "TITLE_1": f"{BASE_SITE}/END_PATH.EXT",
    "TITLE_2": f"{BASE_SITE}/END_PATH.EXT",
}

# number of scraped pages
PAGES = 6

TARGET_SITES = [
    {
        "title": f"{name} p{i}",
        "link": url if i == 1 else f"{url}?=?page={i}",
    }
    for name, url in BASE_SITES.items()
    for i in range(1, PAGES + 1)
]

# session cookie(s) from Tor Browser here, keyed by .onion hostname:
SITE_COOKIES = {
    # "examplemarket.onion": {
    #     "session_id": "COOKIE",
    # },
}


# match the User-Agent of the Tor Browser logged in with so session cookies are not invalidated by a rotating User-Agent.
FIXED_USER_AGENT = (
    # "Mozilla/5.0 (X11; Linux x86_64; rv:153.0) Gecko/20100101 Firefox/153.0"
)


def allowed_hosts() -> set:
    """Hostnames present in TARGET_SITES, used to keep redirects on-scope."""
    return {
        (urlparse(site["link"]).hostname or "").lower()
        for site in TARGET_SITES
        if isinstance(site, dict) and site.get("link")
    }
