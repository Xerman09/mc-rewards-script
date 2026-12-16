"""Full Microsoft Rewards dashboard sweeper for Daily Set, Streaks, Level-Up, More Activities & Punch Cards."""

from __future__ import annotations

import logging
import random
import re
import time
from dataclasses import dataclass

from playwright.sync_api import Locator, Page

from src.quizzes import solve_activity

logger = logging.getLogger(__name__)

REWARDS_HOME_URL = "https://rewards.bing.com/dashboard"
REWARDS_EARN_URL = "https://rewards.bing.com/earn"


@dataclass
class DashboardSweepResult:
    """Summary of a full Microsoft Rewards dashboard sweep."""

    daily_set_completed: int = 0
    level_up_completed: int = 0
    more_activities_completed: int = 0
    punch_cards_completed: int = 0
    incomplete_remaining: int = 0

    @property
    def total_completed(self) -> int:
        return (
            self.daily_set_completed
            + self.level_up_completed
            + self.more_activities_completed
            + self.punch_cards_completed
        )


def _is_card_incomplete(card: Locator) -> bool:
    """Determine if a mee-card element represents an incomplete, clickable activity."""
    try:
        # Completed cards typically display a green checkmark icon
        if card.locator(".mee-icon-SkypeCircleCheck, span[aria-label*='completed' i]").count() > 0:
            return False
        # Incomplete cards commonly display a plus icon (.mee-icon-AddMedium)
        if card.locator(".mee-icon-AddMedium").count() > 0:
            return True
        # Fallback: check if card has a points badge and no lock/checkmark
        text = (card.inner_text(timeout=800) or "").lower()
        if not text:
            return False
        if "locked" in text or "redeem" in text or "set as goal" in text:
            return False
        if "points" in text or "+5" in text or "+10" in text or "+15" in text or "+30" in text:
            return True
    except Exception:
        return False
    return False


def _card_title(card: Locator) -> str:
    try:
        for sel in ("h3", ".c-heading", "a"):
            loc = card.locator(sel).first
            if loc.count() > 0:
                text = " ".join((loc.inner_text(timeout=500) or "").split())
                if text:
                    return text[:70]
        return " ".join((card.inner_text(timeout=500) or "").split())[:70]
    except Exception:
        return "Rewards Card"


def _open_and_complete_card(page: Page, card: Locator, llm_api_key: str = "") -> bool:
    """Click a dashboard card, solve any quiz/poll in the opened tab, wait 4-7s, and close it."""
    title = _card_title(card)
    context = page.context
    pages_before = list(context.pages)

    try:
        clickable = card.locator("a").first
        if clickable.count() == 0:
            clickable = card

        try:
            clickable.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass

        logger.info("Opening dashboard card: %s", title)
        clickable.click(timeout=6000)
        time.sleep(random.uniform(1.5, 2.5))

        new_pages = [p for p in context.pages if p not in pages_before]
        if new_pages:
            tab = new_pages[-1]
            try:
                outcome = solve_activity(tab, llm_api_key=llm_api_key)
                wait_sec = random.uniform(4.0, 7.0)
                logger.info("Card '%s' handled (%s); waiting %.1fs for points...", title, outcome, wait_sec)
                time.sleep(wait_sec)
            finally:
                try:
                    tab.close()
                except Exception:
                    pass
        else:
            # Card navigated in the same tab or opened a modal
            if REWARDS_HOME_URL not in (page.url or "").lower():
                outcome = solve_activity(page, llm_api_key=llm_api_key)
                wait_sec = random.uniform(4.0, 7.0)
                logger.info("Card '%s' handled in-tab (%s); waiting %.1fs...", title, outcome, wait_sec)
                time.sleep(wait_sec)
                page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded", timeout=25000)
            else:
                time.sleep(random.uniform(4.0, 6.0))
        return True
    except Exception as exc:
        logger.warning("Failed processing card '%s': %s", title, exc)
        # Ensure we return to the rewards dashboard
        try:
            for extra in list(context.pages):
                if extra != page:
                    extra.close()
        except Exception:
            pass
        return False


def _sweep_card_group(
    page: Page,
    cards_locator: Locator,
    group_name: str,
    llm_api_key: str = "",
    max_cards: int = 20,
) -> int:
    """Iterate through incomplete cards in a section and complete them."""
    completed = 0
    try:
        total = min(cards_locator.count(), max_cards)
    except Exception:
        return 0

    for idx in range(total):
        try:
            card = cards_locator.nth(idx)
            if not card.is_visible(timeout=500):
                continue
            if _is_card_incomplete(card):
                if _open_and_complete_card(page, card, llm_api_key=llm_api_key):
                    completed += 1
                    time.sleep(random.uniform(1.0, 2.0))
        except Exception as exc:
            logger.debug("Skipping %s card #%d: %s", group_name, idx, exc)
            continue

    if completed:
        logger.info("Completed %d card(s) in %s.", completed, group_name)
    return completed


def _sweep_punch_cards(page: Page, llm_api_key: str = "") -> int:
    """Detect and click through multi-step punch card / 2026 Quest links if available."""
    completed = 0
    try:
        punch_links = page.locator("a[href*='punchcard'], a[href*='/earn/quest/']")
        hrefs: list[str] = []
        for i in range(min(punch_links.count(), 8)):
            href = punch_links.nth(i).get_attribute("href")
            if href and href not in hrefs:
                hrefs.append(href)

        for href in hrefs:
            full_url = href if href.startswith("http") else f"https://rewards.bing.com{href}"
            logger.info("Checking quest/punch card: %s", full_url)
            tab = page.context.new_page()
            try:
                tab.goto(full_url, wait_until="domcontentloaded", timeout=18000)
                try:
                    tab.wait_for_load_state("networkidle", timeout=4000)
                except Exception:
                    pass
                time.sleep(random.uniform(0.6, 1.0))

                # Tag 2026 Quest task links (Bing search/RewardsDO links or Explore/Activate CTAs)
                # plus legacy punch card CTAs, excluding header/footer chrome links.
                tasks = tab.evaluate(
                    r"""() => {
                        const out = [];
                        const seen = new Set();
                        let idx = 0;
                        const els = Array.from(document.querySelectorAll('a[href], button'));
                        for (const el of els) {
                            el.removeAttribute('data-mc-quest');
                            if (el.offsetParent === null) continue;
                            const href = el.getAttribute('href') || '';
                            const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
                            const lower = text.toLowerCase();
                            const hlow = href.toLowerCase();
                            if (!text || lower === 'bing' || lower === 'english') continue;
                            if (hlow.includes('rwgbopen=1') || hlow.includes('/account/general') || hlow.includes('privacy') || hlow.includes('terms')) continue;
                            if (lower.includes('completed') || lower.includes('locked')) continue;

                            const isRewardLink = hlow.includes('publ=rewardsdo') || hlow.includes('bing.com/search');
                            const isLegacyCta = el.matches('a.offer-cta, button.offer-cta, .punchcard-row a');
                            const isActionBtn = /^(explore now|activate|start quest|claim)$/i.test(lower);
                            if (!isRewardLink && !isLegacyCta && !isActionBtn) continue;

                            const key = href || text;
                            if (seen.has(key)) continue;
                            seen.add(key);
                            el.setAttribute('data-mc-quest', String(idx));
                            out.push({ idx: String(idx), text: text.slice(0, 70) });
                            idx++;
                        }
                        return out;
                    }"""
                )

                for item in tasks[:6]:
                    idx = item["idx"]
                    label = item["text"]
                    btn = tab.locator(f"[data-mc-quest='{idx}']").first
                    if btn.count() == 0:
                        continue
                    try:
                        logger.info("Clicking quest task: %s", label)
                        btn.scroll_into_view_if_needed(timeout=3000)
                        pages_before = list(page.context.pages)
                        child = None
                        try:
                            with page.context.expect_page(timeout=6000) as child_info:
                                btn.click(timeout=5000)
                            child = child_info.value
                        except Exception:
                            new_pages = [p for p in page.context.pages if p not in pages_before]
                            child = new_pages[-1] if new_pages else None

                        if child is not None:
                            solve_activity(child, llm_api_key=llm_api_key)
                            time.sleep(random.uniform(2.5, 4.0))
                            try:
                                child.close()
                            except Exception:
                                pass
                        else:
                            time.sleep(random.uniform(2.0, 3.2))
                            if full_url not in (tab.url or ""):
                                tab.goto(full_url, wait_until="domcontentloaded", timeout=18000)
                        completed += 1
                    except Exception as exc:
                        logger.debug("Quest task '%s' skipped: %s", label, exc)
            except Exception as exc:
                logger.debug("Punch card error on %s: %s", full_url, exc)
            finally:
                try:
                    tab.close()
                except Exception:
                    pass
    except Exception as exc:
        logger.debug("Punch card scan skipped: %s", exc)
    return completed


def _count_incomplete_cards(page: Page) -> int:
    """Count remaining incomplete mee-card items on the dashboard."""
    remaining = 0
    try:
        cards = page.locator("mee-card")
        for i in range(min(cards.count(), 40)):
            card = cards.nth(i)
            if card.is_visible(timeout=200) and _is_card_incomplete(card):
                remaining += 1
    except Exception:
        pass
    return remaining


def _claim_ready_points(page: Page) -> int:
    """Open 'Ready to claim' on /dashboard and click 'Claim points' inside the modal."""
    claimed = 0
    try:
        ready_btn = page.locator("button:has-text('Ready to claim')").first
        if ready_btn.count() == 0 or not ready_btn.is_visible(timeout=1500):
            return 0
        text = " ".join((ready_btn.inner_text(timeout=800) or "").split())
        # Skip if 0 points ready to claim
        num_match = re.search(r"Ready to claim\s+(\d+)", text, re.IGNORECASE)
        if num_match and int(num_match.group(1)) == 0:
            return 0

        logger.info("Opening '%s' modal to claim pending points...", text[:60])
        ready_btn.click(timeout=5000)
        time.sleep(random.uniform(1.8, 2.8))

        claim_modal_btn = page.locator(
            "button:has-text('Claim points'), button:has-text('Claim all')"
        ).first
        if claim_modal_btn.count() > 0 and claim_modal_btn.is_visible(timeout=2500):
            logger.info("Clicking 'Claim points' in modal...")
            claim_modal_btn.click(timeout=5000)
            time.sleep(random.uniform(2.5, 4.0))
            claimed += 1

        try:
            page.keyboard.press("Escape")
            time.sleep(0.6)
        except Exception:
            pass
    except Exception as exc:
        logger.debug("Ready-to-claim check skipped: %s", exc)
    return claimed


def _sweep_dashboard_plus_sections(page: Page) -> int:
    """Click collapsible +5 onboarding/progress section buttons on /dashboard."""
    completed = 0
    try:
        buttons = page.evaluate(
            r"""() => {
                const out = [];
                let idx = 0;
                for (const b of document.querySelectorAll('button')) {
                    b.removeAttribute('data-mc-sec');
                    const text = (b.innerText || '').replace(/\s+/g, ' ').trim();
                    const lower = text.toLowerCase();
                    if (!/\+\s*\d+/.test(text)) continue;
                    if (lower.includes('ready to claim') || lower.includes('level required') || lower.includes('locked')) continue;
                    // Match section header buttons like "Your progress +5", "Your activity +5", etc.
                    if (text.length > 60) continue;
                    b.setAttribute('data-mc-sec', String(idx));
                    out.push({ idx: String(idx), text });
                    idx++;
                }
                return out;
            }"""
        )
        for item in buttons[:10]:
            idx = item["idx"]
            label = item["text"]
            btn = page.locator(f"button[data-mc-sec='{idx}']").first
            if btn.count() == 0:
                continue
            try:
                btn.scroll_into_view_if_needed(timeout=3000)
                logger.info("Expanding dashboard bonus section: %s", label)
                btn.click(timeout=5000)
                time.sleep(random.uniform(1.8, 3.0))
                completed += 1
            except Exception as exc:
                logger.debug("Section '%s' click skipped: %s", label, exc)
    except Exception as exc:
        logger.debug("Dashboard +5 sections sweep skipped: %s", exc)
    return completed


def _find_and_tag_bing_offer_cards(page: Page, attr_name: str = "data-mc-offer") -> list[dict[str, str]]:
    """Find unlocked, non-completed Bing +N point cards on the current page and tag them for safe clicking."""
    try:
        return page.evaluate(
            r"""(attr) => {
                const links = Array.from(document.querySelectorAll('a[href]'));
                const results = [];
                const seen = new Set();
                let idx = 0;
                for (const a of links) {
                    a.removeAttribute(attr);
                    if (a.offsetParent === null) continue;
                    const href = a.getAttribute('href') || '';
                    const text = (a.innerText || '').replace(/\s+/g, ' ').trim();
                    const lower = text.toLowerCase();
                    if (!href.startsWith('https://www.bing.com/')) continue;
                    if (!/\+\s*\d+/.test(text)) continue;
                    if (lower.includes('completed') || lower.includes('level required') || lower.includes('locked')) continue;
                    if (seen.has(href)) continue;
                    seen.add(href);
                    a.setAttribute(attr, String(idx));
                    results.push({ idx: String(idx), href, title: text.slice(0, 75) });
                    idx++;
                }
                return results;
            }""",
            attr_name,
        )
    except Exception:
        return []


def _click_tagged_offer_cards(
    page: Page,
    return_url: str,
    group_label: str,
    llm_api_key: str = "",
    attr_name: str = "data-mc-offer",
    max_cards: int = 12,
) -> int:
    """Click each tagged offer card directly so Microsoft Rewards records the Referer & click event."""
    completed = 0
    offers = _find_and_tag_bing_offer_cards(page, attr_name=attr_name)
    for offer in offers[:max_cards]:
        idx = offer.get("idx", "")
        title = offer.get("title", group_label)
        card = page.locator(f"a[{attr_name}='{idx}']").first
        if card.count() == 0:
            continue

        logger.info("Clicking %s card: %s", group_label, title)
        try:
            card.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass

        context = page.context
        pages_before = list(context.pages)
        tab = None
        try:
            try:
                with context.expect_page(timeout=8000) as new_page_info:
                    card.click(timeout=5000)
                tab = new_page_info.value
            except Exception as click_exc:
                new_pages = [p for p in context.pages if p not in pages_before]
                if new_pages:
                    tab = new_pages[-1]
                else:
                    logger.debug("%s normal click failed (%s); retrying with force=True", group_label, click_exc)
                    try:
                        with context.expect_page(timeout=8000) as new_page_info:
                            card.click(force=True, timeout=5000)
                        tab = new_page_info.value
                    except Exception:
                        new_pages = [p for p in context.pages if p not in pages_before]
                        tab = new_pages[-1] if new_pages else None

            if tab is not None:
                outcome = solve_activity(tab, llm_api_key=llm_api_key)
                wait_sec = random.uniform(3.0, 4.5)
                logger.info("%s '%s' handled (%s); waiting %.1fs for points...", group_label, title, outcome, wait_sec)
                time.sleep(wait_sec)
                completed += 1
            elif return_url not in (page.url or "").lower():
                outcome = solve_activity(page, llm_api_key=llm_api_key)
                wait_sec = random.uniform(3.0, 4.5)
                logger.info("%s '%s' handled in-tab (%s); waiting %.1fs...", group_label, title, outcome, wait_sec)
                time.sleep(wait_sec)
                completed += 1
                page.goto(return_url, wait_until="domcontentloaded", timeout=20000)
        except Exception as exc:
            logger.warning("Failed %s '%s': %s", group_label, title, exc)
        finally:
            if tab is not None:
                try:
                    tab.close()
                except Exception:
                    pass
            time.sleep(random.uniform(0.5, 1.0))
    return completed


def _sweep_redesigned_daily_set(page: Page, llm_api_key: str = "") -> int:
    """Expand and sweep the redesigned 2026 Daily Set (+10 x 3) on /dashboard."""
    try:
        # Expand Daily set section if currently collapsed
        existing = _find_and_tag_bing_offer_cards(page, attr_name="data-mc-daily")
        if not existing:
            daily_btn = page.locator("button:has-text('Daily set')").first
            if daily_btn.count() > 0 and daily_btn.is_visible(timeout=2000):
                logger.info("Expanding 'Daily set' section on dashboard...")
                daily_btn.click(timeout=5000)
                time.sleep(random.uniform(1.5, 2.5))

        return _click_tagged_offer_cards(
            page,
            return_url=REWARDS_HOME_URL,
            group_label="Daily Set",
            llm_api_key=llm_api_key,
            attr_name="data-mc-daily",
            max_cards=6,
        )
    except Exception as exc:
        logger.debug("Redesigned Daily Set sweep skipped: %s", exc)
        return 0


def _sweep_redesigned_earn_offers(page: Page, llm_api_key: str = "") -> int:
    """Click unlocked +N point offer cards directly on the redesigned 2026 /earn page."""
    try:
        page.goto(REWARDS_EARN_URL, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        time.sleep(random.uniform(1.0, 2.0))

        return _click_tagged_offer_cards(
            page,
            return_url=REWARDS_EARN_URL,
            group_label="/earn offer",
            llm_api_key=llm_api_key,
            attr_name="data-mc-earn",
            max_cards=12,
        )
    except Exception as exc:
        logger.debug("Redesigned /earn sweep skipped: %s", exc)
        return 0


def sweep_dashboard(page: Page, llm_api_key: str = "") -> DashboardSweepResult:
    """Sweep Daily Set, Level-Up tasks, More Activities, Earn offers, and Punch Cards."""
    logger.info("Navigating to Microsoft Rewards dashboard for full activity sweep...")
    page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded", timeout=30000)
    try:
        page.wait_for_load_state("networkidle", timeout=12000)
    except Exception:
        pass
    time.sleep(random.uniform(1.5, 2.5))

    result = DashboardSweepResult()

    # 0. Claim any 'Ready to claim' points on /dashboard
    result.level_up_completed += _claim_ready_points(page)

    # 1. Redesigned 2026 Daily Set (+10 x 3) FIRST before expanding other sections
    result.daily_set_completed += _sweep_redesigned_daily_set(page, llm_api_key=llm_api_key)

    # 1a. Expand any remaining +5 dashboard onboarding/progress sections
    result.level_up_completed += _sweep_dashboard_plus_sections(page)

    # 1b. Classic Daily Set & Streak Protection (prioritize first 3 Daily Set cards)
    daily_set_cards = page.locator("#daily-sets mee-card, mee-card-group#daily-sets mee-card")
    if daily_set_cards.count() > 0:
        result.daily_set_completed += _sweep_card_group(
            page,
            daily_set_cards,
            "Daily Set",
            llm_api_key=llm_api_key,
            max_cards=6,
        )

    # 2. Classic Monthly Tier Level-Up Activities (for reaching/maintaining Gold tier)
    level_up_cards = page.locator(
        "mee-card:has-text('Gold'), mee-card:has-text('Silver'), "
        "mee-card:has-text('Level'), mee-card:has-text('streak'), mee-card:has-text('puzzle')"
    )
    if level_up_cards.count() > 0:
        result.level_up_completed += _sweep_card_group(
            page,
            level_up_cards,
            "Level-Up & Streak Tasks",
            llm_api_key=llm_api_key,
            max_cards=10,
        )

    # 3. Classic More Activities & Promotional Tiles
    more_cards = page.locator("#more-activities mee-card, mee-card")
    if more_cards.count() > 0:
        result.more_activities_completed = _sweep_card_group(
            page,
            more_cards,
            "More Activities & Promo Tiles",
            llm_api_key=llm_api_key,
            max_cards=30,
        )

    # 4. Redesigned 2026 /earn offer cards (+5 / +10 / +15 unlocked activities)
    result.more_activities_completed += _sweep_redesigned_earn_offers(page, llm_api_key=llm_api_key)

    # 5. Punch Cards
    result.punch_cards_completed = _sweep_punch_cards(page, llm_api_key=llm_api_key)

    # Reload dashboard to claim any newly unlocked points & count remaining classic cards
    try:
        page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded", timeout=25000)
        time.sleep(random.uniform(1.5, 2.5))
        result.level_up_completed += _claim_ready_points(page)
        result.incomplete_remaining = _count_incomplete_cards(page)
    except Exception:
        result.incomplete_remaining = 0

    logger.info(
        "Dashboard sweep complete | Completed: %d (Daily Set: %d, Level-Up: %d, More: %d, Punch Cards: %d) | "
        "Incomplete remaining: %d",
        result.total_completed,
        result.daily_set_completed,
        result.level_up_completed,
        result.more_activities_completed,
        result.punch_cards_completed,
        result.incomplete_remaining,
    )
    return result
