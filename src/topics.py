"""Dynamic Philippines & global search query fetcher with weekly deduplication."""

from __future__ import annotations

import json
import logging
import random
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path

import requests

logger = logging.getLogger(__name__)

GOOGLE_TRENDS_PH_RSS = "https://trends.google.com/trending/rss?geo=PH"
WIKIPEDIA_RANDOM_SUMMARY_API = "https://en.wikipedia.org/api/rest_v1/page/random/summary"
USED_QUERIES_FILE = Path("logs") / "used_queries.json"
DEDUP_WINDOW_DAYS = 7

HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    )
}

# 110+ natural PH and global fallback search queries
FALLBACK_QUERIES: list[str] = [
    "weather forecast Manila today",
    "PAGASA latest weather update",
    "best coffee shops in Makati",
    "how to cook chicken adobo",
    "sinigang na baboy recipe",
    "LRT 1 operating hours",
    "MRT 3 schedule today",
    "Philippine peso to US dollar exchange rate",
    "BSP interest rate announcement",
    "PSEi stock market today",
    "best budget smartphones Philippines",
    "fiber internet plans Philippines comparison",
    "how to renew Philippine passport online",
    "LTO driver license renewal requirements",
    "SSS contribution table Philippines",
    "PhilHealth online registration guide",
    "Pag-IBIG MP2 dividend rate",
    "BGC weekend food market",
    "Tagaytay day trip itinerary",
    "Baguio tourist spots guide",
    "Siargao surfing season months",
    "Palawan El Nido travel tips",
    "Cebu lechon best restaurants",
    "Iloilo batchoy original recipe",
    "Davao durian festival schedule",
    "best laptop for students Philippines",
    "mechanical keyboard switches comparison",
    "how to speed up Windows 11",
    "Python virtual environment tutorial",
    "JavaScript async await examples",
    "best noise cancelling headphones",
    "ergonomic office chair recommendations",
    "home workout routine without equipment",
    "intermittent fasting beginner guide",
    "healthy high protein Filipino meals",
    "best running shoes for flat feet",
    "how to brew pour over coffee",
    "cold brew coffee ratio guide",
    "best electric fans energy saving Philippines",
    "inverter aircon electricity consumption",
    "solar panel installation cost Philippines",
    "how to save money on groceries",
    "Puregold grocery price list",
    "SM Supermarket online delivery",
    "best credit cards for cashback Philippines",
    "digital banks highest interest rate Philippines",
    "GCash vs Maya features comparison",
    "how to start emergency fund",
    "personal finance budgeting 50 30 20 rule",
    "compound interest calculator explained",
    "best sci-fi movies of the decade",
    "top rated anime series to watch",
    "NBA standings today",
    "PBA game schedule this week",
    "UAAP basketball results",
    "Gilas Pilipinas roster updates",
    "Premier League table today",
    "Formula 1 next race schedule",
    "esports Mobile Legends tournament schedule",
    "Valorant patch notes summary",
    "best cozy PC games on Steam",
    "Nintendo Switch upcoming releases",
    "how to clean laptop fan safely",
    "SSD vs NVMe speed difference",
    "WiFi 6 router benefits explained",
    "how to improve home WiFi signal",
    "best free password managers",
    "two factor authentication best practices",
    "how to spot phishing emails",
    "artificial intelligence trends this year",
    "how quantum computing works simply",
    "James Webb Space Telescope discoveries",
    "next lunar eclipse visibility Philippines",
    "best stargazing spots near Manila",
    "indoor plants easy to care for",
    "how to grow basil at home",
    "best dog food brands Philippines",
    "cat care tips for apartment living",
    "how to learn guitar chords fast",
    "beginner piano songs sheet music",
    "best books on productivity and habits",
    "atomic habits key takeaways",
    "Pomodoro technique study tips",
    "how to improve sleep quality naturally",
    "stretching exercises for lower back pain",
    "best sunscreen for humid weather",
    "minimalist skincare routine steps",
    "how to iron dress shirt properly",
    "stain removal tips for white clothes",
    "easy meal prep ideas for busy week",
    "air fryer chicken wings recipe",
    "baked sushi recipe easy",
    "mango graham cake ingredients",
    "halo halo classic ingredients",
    "beef pares street style recipe",
    "tapsilog marinade secret",
    "pancit canton guisado recipe",
    "lumpiang shanghai dipping sauce",
    "how to make iced Spanish latte",
    "matcha latte recipe at home",
    "best podcasts for self improvement",
    "history of Intramuros Manila",
    "UNESCO World Heritage sites in the Philippines",
    "chocolate hills Bohol geological origin",
    "Mount Apo hiking difficulty guide",
    "Batanes best months to visit",
    "how volcanoes form geography",
    "ocean currents and climate explained",
    "renewable energy sources pros and cons",
    "electric vehicle charging stations Manila",
    "hybrid cars available in the Philippines",
    "motorcycle maintenance checklist",
]

FOLLOWUP_SUFFIXES: list[str] = [
    "news",
    "review",
    "meaning",
    "today",
    "guide",
    "explained",
    "updates",
    "tips",
]


def _load_used_queries(path: Path = USED_QUERIES_FILE) -> dict[str, str]:
    """Load query->ISO-timestamp map and prune entries older than DEDUP_WINDOW_DAYS."""
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}
    except Exception as exc:
        logger.debug("Could not read used queries file: %s", exc)
        return {}

    cutoff = datetime.now() - timedelta(days=DEDUP_WINDOW_DAYS)
    pruned: dict[str, str] = {}
    for query, ts in raw.items():
        try:
            dt = datetime.fromisoformat(ts)
            if dt >= cutoff:
                pruned[query] = ts
        except Exception:
            continue
    return pruned


def _save_used_queries(used: dict[str, str], path: Path = USED_QUERIES_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(used, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not save used queries file: %s", exc)


def mark_query_used(query: str, path: Path = USED_QUERIES_FILE) -> None:
    """Record a query as used now so it is not repeated within 7 days."""
    normalized = query.strip().lower()
    if not normalized:
        return
    used = _load_used_queries(path)
    used[normalized] = datetime.now().isoformat(timespec="seconds")
    _save_used_queries(used, path)


def fetch_google_trends_ph(timeout: int = 10) -> list[str]:
    """Fetch trending search topics from Google Trends Philippines RSS."""
    queries: list[str] = []
    try:
        resp = requests.get(GOOGLE_TRENDS_PH_RSS, headers=HTTP_HEADERS, timeout=timeout)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        for item in root.findall(".//item"):
            title_el = item.find("title")
            if title_el is not None and title_el.text:
                text = title_el.text.strip()
                if text and text not in queries:
                    queries.append(text)
        logger.info("Fetched %d trending topics from Google Trends PH.", len(queries))
    except Exception as exc:
        logger.warning("Google Trends PH RSS unavailable (%s); using other sources.", exc)
    return queries


def fetch_wikipedia_topics(count: int = 6, timeout: int = 8) -> list[str]:
    """Fetch random informational topics from Wikipedia's Random Summary REST API."""
    queries: list[str] = []
    wiki_headers = {
        "User-Agent": "MCRewardsAgent/1.0 (https://github.com/Xerman09/mc-rewards-script)"
    }
    for _ in range(count):
        try:
            resp = requests.get(
                WIKIPEDIA_RANDOM_SUMMARY_API,
                headers=wiki_headers,
                timeout=timeout,
            )
            resp.raise_for_status()
            data = resp.json()
            title = (data.get("title") or "").strip()
            if title and len(title) <= 60 and title not in queries:
                queries.append(title)
        except Exception as exc:
            logger.debug("Wikipedia random summary fetch failed: %s", exc)
            break
    if queries:
        logger.info("Fetched %d topics from Wikipedia Random Summary API.", len(queries))
    return queries


def make_followup_query(base_query: str) -> str:
    """Create a natural follow-up query from an existing search query."""
    words = base_query.strip().split()
    stem = " ".join(words[:4]) if len(words) > 4 else base_query.strip()
    suffix = random.choice(FOLLOWUP_SUFFIXES)
    if suffix.lower() in stem.lower():
        return f"{stem} Philippines"
    return f"{stem} {suffix}"


def get_search_queries(
    count: int,
    used_queries_path: Path = USED_QUERIES_FILE,
) -> list[str]:
    """Return `count` fresh, unused natural search queries from PH Trends, Wikipedia, and fallback."""
    if count <= 0:
        return []

    used = _load_used_queries(used_queries_path)
    used_set = set(used.keys())

    candidates: list[str] = []
    candidates.extend(fetch_google_trends_ph())
    if len(candidates) < count * 2:
        candidates.extend(fetch_wikipedia_topics(count=max(4, count)))

    fallback_pool = list(FALLBACK_QUERIES)
    random.shuffle(fallback_pool)
    candidates.extend(fallback_pool)

    # Deduplicate while preserving source priority (Trends -> Wikipedia -> Fallback)
    selected: list[str] = []
    seen_local: set[str] = set()
    for q in candidates:
        cleaned = " ".join(q.split())
        key = cleaned.lower()
        if not cleaned or key in used_set or key in seen_local:
            continue
        seen_local.add(key)
        selected.append(cleaned)
        if len(selected) >= count:
            break

    # If everything in the pool was used this week, generate fresh variations
    if len(selected) < count:
        random.shuffle(fallback_pool)
        for base in fallback_pool:
            variant = make_followup_query(base)
            key = variant.lower()
            if key not in seen_local:
                seen_local.add(key)
                selected.append(variant)
                if len(selected) >= count:
                    break

    return selected[:count]
