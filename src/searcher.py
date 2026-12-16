"""Organic human-like Bing search runner optimized for Bing Star Bonus."""

from __future__ import annotations

import logging
import random
import time
from pathlib import Path
from typing import Sequence

from playwright.sync_api import Page

from src.topics import USED_QUERIES_FILE, get_search_queries, make_followup_query, mark_query_used

logger = logging.getLogger(__name__)

BING_HOME_URL = "https://www.bing.com"
SEARCH_BOX_SELECTOR = "textarea[name='q'], input[name='q']"
ORGANIC_RESULT_SELECTOR = "li.b_algo h2 a"


def _dismiss_bing_banners(page: Page) -> None:
    """Dismiss optional cookie/consent popups on Bing if present."""
    for selector in ("#bnp_btn_accept", "button:has-text('Accept')"):
        try:
            btn = page.locator(selector).first
            if btn.is_visible(timeout=1000):
                btn.click(timeout=2000)
                time.sleep(random.uniform(0.3, 0.8))
                break
        except Exception:
            continue


def _human_scroll(page: Page, min_px: int = 200, max_px: int = 700) -> None:
    """Perform natural randomized scrolling on the current page."""
    try:
        scroll_steps = random.randint(2, 4)
        for _ in range(scroll_steps):
            delta = random.randint(min_px, max_px)
            page.mouse.wheel(0, delta)
            time.sleep(random.uniform(0.6, 1.8))
        # Occasionally scroll back up slightly
        if random.random() < 0.4:
            page.mouse.wheel(0, -random.randint(150, 350))
            time.sleep(random.uniform(0.4, 1.0))
    except Exception as exc:
        logger.debug("Scroll skipped: %s", exc)


def _simulate_organic_click(page: Page) -> None:
    """Click a legitimate organic search result, dwell 5-12s with scrolling, then return."""
    try:
        links = page.locator(ORGANIC_RESULT_SELECTOR)
        count = links.count()
        if count == 0:
            return

        pick_idx = random.randint(0, min(count - 1, 4))
        target = links.nth(pick_idx)
        href = target.get_attribute("href") or ""
        logger.info("Simulating organic click on result #%d (%s)", pick_idx + 1, href[:80])

        context = page.context
        pages_before = len(context.pages)

        try:
            target.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass

        target.click(timeout=5000)
        time.sleep(random.uniform(1.5, 2.5))

        dwell_sec = random.uniform(5.0, 12.0)
        if len(context.pages) > pages_before:
            # Result opened in a new tab
            new_tab = context.pages[-1]
            try:
                new_tab.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            _human_scroll(new_tab, min_px=180, max_px=550)
            remaining = max(1.0, dwell_sec - 3.0)
            time.sleep(remaining)
            try:
                new_tab.close()
            except Exception:
                pass
        else:
            # Result navigated in the same tab
            try:
                page.wait_for_load_state("domcontentloaded", timeout=10000)
            except Exception:
                pass
            _human_scroll(page, min_px=180, max_px=550)
            remaining = max(1.0, dwell_sec - 3.0)
            time.sleep(remaining)
            try:
                page.go_back(wait_until="domcontentloaded", timeout=10000)
            except Exception:
                page.goto(BING_HOME_URL, wait_until="domcontentloaded", timeout=15000)
    except Exception as exc:
        logger.debug("Organic click simulation skipped: %s", exc)


def _perform_single_search(
    page: Page,
    query: str,
    organic_click_chance: float = 0.35,
    used_queries_path: Path = USED_QUERIES_FILE,
) -> bool:
    """Type and submit one Bing search with human keystroke delays and organic scrolling."""
    try:
        if "bing.com" not in (page.url or "").lower():
            page.goto(BING_HOME_URL, wait_until="domcontentloaded", timeout=25000)
            _dismiss_bing_banners(page)

        search_box = page.locator(SEARCH_BOX_SELECTOR).first
        search_box.wait_for(state="visible", timeout=10000)
        search_box.click()
        time.sleep(random.uniform(0.2, 0.5))

        # Clear any existing text naturally
        page.keyboard.press("Control+A")
        time.sleep(random.uniform(0.05, 0.15))
        page.keyboard.press("Backspace")
        time.sleep(random.uniform(0.15, 0.35))

        # Type with randomized human keystroke delays (50ms-140ms)
        for char in query:
            page.keyboard.type(char, delay=random.randint(50, 140))

        time.sleep(random.uniform(0.3, 0.8))
        page.keyboard.press("Enter")
        page.wait_for_load_state("domcontentloaded", timeout=20000)
        time.sleep(random.uniform(1.2, 2.5))

        _human_scroll(page, min_px=200, max_px=700)

        if random.random() < organic_click_chance:
            _simulate_organic_click(page)

        mark_query_used(query, path=used_queries_path)
        return True
    except Exception as exc:
        logger.warning("Search failed for query '%s': %s", query, exc)
        try:
            page.goto(BING_HOME_URL, wait_until="domcontentloaded", timeout=20000)
        except Exception:
            pass
        return False


def run_search_batch(
    page: Page,
    batch_size: int = 4,
    *,
    organic_click_chance: float = 0.35,
    min_delay_sec: float = 6.0,
    max_delay_sec: float = 14.0,
    mode_label: str = "Desktop",
    queries: Sequence[str] | None = None,
    used_queries_path: Path = USED_QUERIES_FILE,
) -> int:
    """Execute a cooldown-safe batch of organic Bing searches.

    Returns the number of searches completed successfully.
    """
    if batch_size <= 0:
        return 0

    query_list = (
        list(queries)
        if queries is not None
        else get_search_queries(batch_size, used_queries_path=used_queries_path)
    )
    if not query_list:
        logger.warning("No search queries available for %s batch.", mode_label)
        return 0

    logger.info("Starting %s organic search batch (%d queries)...", mode_label, len(query_list))
    page.goto(BING_HOME_URL, wait_until="domcontentloaded", timeout=25000)
    _dismiss_bing_banners(page)

    completed = 0
    idx = 0
    last_query = ""
    while completed < batch_size and idx < len(query_list):
        # Occasionally replace next query with a natural follow-up to the previous query
        if completed > 0 and last_query and random.random() < 0.22:
            current_query = make_followup_query(last_query)
            logger.info(
                "[%s %d/%d] Follow-up search: '%s'",
                mode_label,
                completed + 1,
                batch_size,
                current_query,
            )
        else:
            current_query = query_list[idx]
            idx += 1
            logger.info(
                "[%s %d/%d] Searching: '%s'",
                mode_label,
                completed + 1,
                batch_size,
                current_query,
            )

        if _perform_single_search(
            page,
            current_query,
            organic_click_chance=organic_click_chance,
            used_queries_path=used_queries_path,
        ):
            completed += 1
            last_query = current_query

        if completed < batch_size:
            pause = random.uniform(min_delay_sec, max_delay_sec)
            logger.debug("Pausing %.1fs before next %s search...", pause, mode_label)
            time.sleep(pause)

    logger.info("Completed %d/%d %s searches.", completed, batch_size, mode_label)
    return completed
