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


WELCOME_QUEST_URL = "https://rewards.bing.com/earn/quest/WW_pcparent_redesign_newuser_onboarding_offer_punchcard"


def _try_set_rewards_goal(page: Page) -> bool:
    """Set a Rewards goal on /redeem (prefers Puregold SKU, else first available SKU)."""
    try:
        try:
            page.wait_for_load_state("networkidle", timeout=6000)
        except Exception:
            pass
        time.sleep(1.2)

        def _click_set_goal_btn() -> bool:
            for sel in (
                "button:has-text('Set as goal')",
                "a:has-text('Set as goal')",
                "button:has-text('Set goal')",
                "button[aria-label*='goal' i]",
                "a[aria-label*='goal' i]",
                "[title*='goal' i]",
            ):
                btn = page.locator(sel).first
                if btn.count() > 0 and btn.is_visible(timeout=1500):
                    logger.info("Clicking '%s' to complete 'Set a Rewards goal' task...", sel)
                    btn.click(timeout=5000)
                    time.sleep(2.5)
                    return True
            return False

        if _click_set_goal_btn():
            return True

        # On /redeem landing page, open Puregold (or the first /redeem/sku/ card) to reach 'Set as goal'
        sku = page.locator("a[href*='/redeem/sku/']:has-text('Puregold')").first
        if sku.count() == 0:
            sku = page.locator("a[href*='/redeem/sku/']").first
        if sku.count() > 0:
            href = sku.get_attribute("href") or ""
            logger.info("Opening reward card (%s) to set goal...", href[:60])
            sku.scroll_into_view_if_needed(timeout=3000)
            sku.click(timeout=5000)
            try:
                page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:
                pass
            time.sleep(1.5)
            return _click_set_goal_btn()
    except Exception as exc:
        logger.debug("Set-goal helper skipped: %s", exc)
    return False


def _read_welcome_quest_progress(page: Page) -> str:
    """Return e.g. '5/7 tasks' from the Welcome Quest page, or '' if not present."""
    try:
        body = page.inner_text("body")
        m = re.search(r"\b(\d+\s*/\s*\d+\s+tasks)\b", body, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return ""


def run_welcome_quest(page: Page, llm_api_key: str = "") -> dict[str, object]:
    """Run all web-completable steps of the +1,320 'Get started with Rewards' Welcome Quest."""
    logger.info("Checking Welcome Quest (+1,320 pts): %s", WELCOME_QUEST_URL)
    page.goto(WELCOME_QUEST_URL, wait_until="domcontentloaded", timeout=25000)
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        pass
    time.sleep(1.2)

    body_lower = (page.inner_text("body") or "").lower()
    if "get started with rewards" not in body_lower:
        logger.info("This account does not have the new-user '+1,320' Welcome Quest (existing Rewards member).")
        return {"has_quest": False, "before": "", "after": "", "actions": 0}

    before = _read_welcome_quest_progress(page)
    logger.info("Welcome Quest status before: %s", before or "unknown")

    actions = 0
    # 1. Click all actionable CTAs directly on the Welcome Quest page
    cta_labels = ["Set a Goal", "Earn now", "Learn more", "Explore now", "Search now"]
    for label in cta_labels:
        btn = page.locator(f"a:has-text('{label}'), button:has-text('{label}')").first
        if btn.count() == 0 or not btn.is_visible(timeout=800):
            continue
        logger.info("Welcome Quest -> clicking '%s'...", label)
        pages_before = list(page.context.pages)
        child = None
        try:
            btn.scroll_into_view_if_needed(timeout=3000)
            try:
                with page.context.expect_page(timeout=4500) as child_info:
                    btn.click(timeout=5000)
                child = child_info.value
            except Exception:
                new_pages = [p for p in page.context.pages if p not in pages_before]
                child = new_pages[-1] if new_pages else None

            if child is not None:
                if label.lower() == "set a goal":
                    _try_set_rewards_goal(child)
                else:
                    solve_activity(child, llm_api_key=llm_api_key)
                time.sleep(random.uniform(2.0, 3.2))
                try:
                    child.close()
                except Exception:
                    pass
            else:
                if label.lower() == "set a goal":
                    _try_set_rewards_goal(page)
                time.sleep(random.uniform(2.0, 3.0))
                if WELCOME_QUEST_URL not in (page.url or ""):
                    page.goto(WELCOME_QUEST_URL, wait_until="domcontentloaded", timeout=20000)
                    try:
                        page.wait_for_load_state("networkidle", timeout=4000)
                    except Exception:
                        pass
                    time.sleep(0.8)
            actions += 1
        except Exception as exc:
            logger.debug("Welcome Quest CTA '%s' skipped: %s", label, exc)

    # 2. Also sweep /dashboard (Daily Set + +5 onboarding sections + Ready to claim)
    page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded", timeout=25000)
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        pass
    time.sleep(1.0)
    _dismiss_dashboard_modals(page)
    actions += _claim_ready_points(page)
    actions += _sweep_redesigned_daily_set(page, llm_api_key=llm_api_key)
    actions += _sweep_dashboard_plus_sections(page)
    actions += _claim_ready_points(page)

    # 3. Re-read Welcome Quest progress
    page.goto(WELCOME_QUEST_URL, wait_until="domcontentloaded", timeout=25000)
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except Exception:
        pass
    time.sleep(1.0)
    after = _read_welcome_quest_progress(page)
    logger.info("Welcome Quest status after: %s (was %s)", after or "unknown", before or "unknown")
    return {"has_quest": True, "before": before, "after": after, "actions": actions}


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
                    tab.wait_for_load_state("networkidle", timeout=6000)
                except Exception:
                    pass
                time.sleep(random.uniform(1.2, 1.8))
                _dismiss_dashboard_modals(tab)

                # Tag 2026 Quest task links (Bing search/RewardsDO links or Explore/Activate CTAs)
                # plus legacy punch card CTAs, excluding header/footer chrome links.
                # Retry up to 3 times because React quest cards can mount slightly after networkidle.
                task_scan_js = r"""() => {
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
                            const isActionBtn = /^(explore now|activate|start quest|claim|earn now|learn more|search now|set a goal)$/i.test(lower);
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
                tasks: list[dict[str, str]] = []
                for scan_try in range(3):
                    tasks = tab.evaluate(task_scan_js)
                    if tasks:
                        break
                    if scan_try < 2:
                        time.sleep(1.5)

                for item in tasks[:6]:
                    label = item["text"]
                    btn = tab.locator(f"a:has-text('{label}'), button:has-text('{label}')").first
                    if btn.count() == 0:
                        continue
                    try:
                        logger.info("Clicking quest task: %s", label)
                        btn.scroll_into_view_if_needed(timeout=3000)
                        pages_before = list(page.context.pages)
                        child = None
                        try:
                            with page.context.expect_page(timeout=5000) as child_info:
                                btn.click(timeout=5000)
                            child = child_info.value
                        except Exception:
                            new_pages = [p for p in page.context.pages if p not in pages_before]
                            child = new_pages[-1] if new_pages else None

                        if child is not None:
                            if label.lower() == "set a goal":
                                _try_set_rewards_goal(child)
                            else:
                                solve_activity(child, llm_api_key=llm_api_key)
                            time.sleep(random.uniform(2.5, 4.0))
                            try:
                                child.close()
                            except Exception:
                                pass
                        else:
                            if label.lower() == "set a goal":
                                _try_set_rewards_goal(tab)
                            time.sleep(random.uniform(2.0, 3.2))
                            if full_url not in (tab.url or ""):
                                tab.goto(full_url, wait_until="domcontentloaded", timeout=18000)
                                try:
                                    tab.wait_for_load_state("networkidle", timeout=6000)
                                except Exception:
                                    pass
                                time.sleep(1.5)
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
    """Count remaining incomplete classic mee-card items AND redesigned Daily Set tasks."""
    remaining = 0
    try:
        cards = page.locator("mee-card")
        for i in range(min(cards.count(), 40)):
            card = cards.nth(i)
            if card.is_visible(timeout=200) and _is_card_incomplete(card):
                remaining += 1
    except Exception:
        pass

    # Also check redesigned 2026 Daily Set counter (e.g. "Daily Set Activity: 2/3")
    done, total = _read_redesigned_daily_set_progress(page)
    if total > 0 and done < total:
        remaining += total - done
    return remaining


def _dismiss_dashboard_modals(page: Page) -> int:
    """Dismiss any celebratory/announcement modal dialogs (e.g. 'Nice work ... Close') that make the page inert."""
    dismissed = 0
    try:
        for _ in range(4):
            dialog = page.locator("[role='dialog'], [aria-modal='true']").first
            if dialog.count() == 0 or not dialog.is_visible(timeout=800):
                break
            dialog_text = " ".join((dialog.inner_text(timeout=800) or "").split())
            clicked = False
            for sel in (
                "button:has-text('Claim points')",
                "button:has-text('Claim all')",
                "button:has-text('Close')",
                "button:has-text('Got it')",
                "button:has-text('Done')",
                "button:has-text('OK')",
                "button:has-text('Continue')",
                "button:has-text('Dismiss')",
                "button[aria-label*='close' i]",
            ):
                btn = dialog.locator(sel).first
                if btn.count() > 0 and btn.is_visible(timeout=600):
                    logger.info("Dismissing dashboard modal (%s) via '%s'...", dialog_text[:60], sel)
                    btn.click(timeout=4000)
                    time.sleep(random.uniform(0.9, 1.5))
                    dismissed += 1
                    clicked = True
                    break
            if not clicked:
                page.keyboard.press("Escape")
                time.sleep(0.8)
                if dialog.count() == 0 or not dialog.is_visible(timeout=500):
                    dismissed += 1
                else:
                    break
    except Exception as exc:
        logger.debug("Modal dismissal check skipped: %s", exc)
    return dismissed


def _claim_ready_points(page: Page) -> int:
    """Open 'Ready to claim' on /dashboard and click 'Claim points' inside the modal."""
    claimed = 0
    try:
        _dismiss_dashboard_modals(page)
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

        _dismiss_dashboard_modals(page)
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


def _read_redesigned_daily_set_progress(page: Page) -> tuple[int, int]:
    """Read redesigned 2026 Daily Set progress (e.g. 'Daily Set Activity: 2/3' -> (2, 3))."""
    try:
        res = page.evaluate(
            r"""() => {
                const body = (document.body && document.body.innerText) || '';
                const m = body.match(/Daily\s+Set\s+Activity\s*:\s*(\d+)\s*\/\s*(\d+)/i);
                if (m) return [parseInt(m[1], 10), parseInt(m[2], 10)];
                const m2 = body.match(/Finish\s+a\s+Daily\s+Set[\s\S]{0,120}?(\d+)\s*\/\s*(\d+)/i);
                if (m2) return [parseInt(m2[1], 10), parseInt(m2[2], 10)];
                return [0, 0];
            }"""
        )
        if isinstance(res, list) and len(res) == 2:
            return int(res[0]), int(res[1])
    except Exception:
        pass
    return 0, 0


def _find_and_tag_bing_offer_cards(
    page: Page,
    attr_name: str = "data-mc-offer",
    *,
    skip_hrefs: set[str] | None = None,
) -> list[dict[str, str]]:
    """Find unlocked, non-completed +N point offer cards on the current page and tag them for safe clicking.

    Matches Bing search/quiz cards AND non-Bing Microsoft offer cards (e.g. rewards.bing.com/referandearn
    with PUBL=RewardsDO, microsoftedgewelcome.microsoft.com, msn.com, microsoft.com, xbox.com), while
    excluding internal navigation links, quest links (handled separately), and header/footer chrome.
    """
    skip_list = list(skip_hrefs) if skip_hrefs else []
    try:
        return page.evaluate(
            r"""([attr, skipList]) => {
                const skipSet = new Set(skipList || []);
                const links = Array.from(document.querySelectorAll('a[href]'));
                const results = [];
                const seen = new Set();
                let idx = 0;
                for (const a of links) {
                    a.removeAttribute(attr);
                    if (a.offsetParent === null) continue;
                    const href = (a.getAttribute('href') || '').trim();
                    const hlow = href.toLowerCase();
                    const text = (a.innerText || '').replace(/\s+/g, ' ').trim();
                    const lower = text.toLowerCase();

                    // Must be an external https:// offer link (relative /redeem, /earn, /dashboard, /earn/quest are nav/quests)
                    if (!hlow.startsWith('https://')) continue;
                    if (!/\+\s*\d+/.test(text)) continue;
                    if (lower.includes('completed') || lower.includes('level required') || lower.includes('locked')) continue;

                    // Exclude header/footer chrome and non-activity links
                    if (
                        hlow.includes('rwgbopen=1') ||
                        hlow.includes('/account/general') ||
                        hlow.includes('/earn/quest/') ||
                        hlow.includes('/redeem') ||
                        hlow.includes('privacy.microsoft.com') ||
                        hlow.includes('/privacystatement') ||
                        hlow.includes('servicesagreement') ||
                        hlow.includes('support.microsoft.com')
                    ) continue;

                    // Exclude plain rewards.bing.com links unless they carry a Rewards offer tracking param
                    if (hlow.startsWith('https://rewards.bing.com/')) {
                        const isTrackedOffer = (
                            hlow.includes('publ=rewardsdo') ||
                            hlow.includes('ocid=') ||
                            hlow.includes('form=') ||
                            hlow.includes('crea=')
                        );
                        if (!isTrackedOffer) continue;
                    }

                    if (seen.has(href) || skipSet.has(href)) continue;
                    seen.add(href);
                    a.setAttribute(attr, String(idx));
                    results.push({ idx: String(idx), href, title: text.slice(0, 75) });
                    idx++;
                }
                return results;
            }""",
            [attr_name, skip_list],
        )
    except Exception:
        return []


def _click_tagged_offer_cards(
    page: Page,
    return_url: str,
    group_label: str,
    llm_api_key: str = "",
    attr_name: str = "data-mc-offer",
    max_cards: int = 20,
    dwell_min: float = 3.5,
    dwell_max: float = 5.0,
    skip_hrefs: set[str] | None = None,
) -> tuple[int, set[str]]:
    """Click each tagged offer card directly so Microsoft Rewards records the Referer & click event."""
    completed = 0
    clicked_hrefs: set[str] = set()
    attempted_hrefs: set[str] = set(skip_hrefs) if skip_hrefs else set()

    for _ in range(max_cards):
        offers = _find_and_tag_bing_offer_cards(page, attr_name=attr_name, skip_hrefs=attempted_hrefs)
        if not offers:
            break
        offer = offers[0]
        idx = offer.get("idx", "")
        href = offer.get("href", "")
        title = offer.get("title", group_label)
        if href:
            attempted_hrefs.add(href)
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
                wait_sec = random.uniform(dwell_min, dwell_max)
                logger.info("%s '%s' handled (%s); waiting %.1fs for points...", group_label, title, outcome, wait_sec)
                time.sleep(wait_sec)
                completed += 1
                if href:
                    clicked_hrefs.add(href)
            elif return_url not in (page.url or "").lower():
                outcome = solve_activity(page, llm_api_key=llm_api_key)
                wait_sec = random.uniform(dwell_min, dwell_max)
                logger.info("%s '%s' handled in-tab (%s); waiting %.1fs...", group_label, title, outcome, wait_sec)
                time.sleep(wait_sec)
                completed += 1
                if href:
                    clicked_hrefs.add(href)
                page.goto(return_url, wait_until="domcontentloaded", timeout=20000)
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
        except Exception as exc:
            logger.warning("Failed %s '%s': %s", group_label, title, exc)
        finally:
            if tab is not None:
                try:
                    tab.close()
                except Exception:
                    pass
            time.sleep(random.uniform(0.6, 1.2))
    return completed, clicked_hrefs


def _sweep_redesigned_daily_set(page: Page, llm_api_key: str = "") -> int:
    """Expand, sweep, and verify the redesigned 2026 Daily Set (+10 x 3) until 3/3 complete."""
    total_completed = 0
    try:
        for attempt in range(1, 3):
            _dismiss_dashboard_modals(page)
            done, total = _read_redesigned_daily_set_progress(page)
            if total > 0 and done >= total:
                logger.info("Daily Set already %d/%d complete!", done, total)
                return total_completed

            existing = _find_and_tag_bing_offer_cards(page, attr_name="data-mc-daily")
            if not existing:
                # Expand Daily Set section via button or ?section=dailyset anchor
                daily_btn = page.locator("button:has-text('Daily Set'), button:has-text('Daily set')").first
                if daily_btn.count() > 0 and daily_btn.is_visible(timeout=2000):
                    logger.info("Expanding 'Daily Set' section on dashboard (attempt %d)...", attempt)
                    try:
                        daily_btn.click(timeout=5000)
                        time.sleep(random.uniform(1.5, 2.5))
                    except Exception:
                        pass
                existing = _find_and_tag_bing_offer_cards(page, attr_name="data-mc-daily")

            if not existing and attempt == 1:
                # Fallback: load /dashboard?section=dailyset directly
                page.goto(f"{REWARDS_HOME_URL}?section=dailyset", wait_until="domcontentloaded", timeout=25000)
                try:
                    page.wait_for_load_state("networkidle", timeout=8000)
                except Exception:
                    pass
                time.sleep(random.uniform(1.5, 2.5))

            clicked, _ = _click_tagged_offer_cards(
                page,
                return_url=REWARDS_HOME_URL,
                group_label="Daily Set",
                llm_api_key=llm_api_key,
                attr_name="data-mc-daily",
                max_cards=8,
                dwell_min=4.0,
                dwell_max=6.0,
            )
            total_completed += clicked

            # Reload dashboard to verify Daily Set hit 3/3 (preserves streak!)
            page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded", timeout=25000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            time.sleep(random.uniform(1.5, 2.2))
            _dismiss_dashboard_modals(page)

            done_after, total_after = _read_redesigned_daily_set_progress(page)
            if total_after > 0 and done_after >= total_after:
                logger.info("Verified Daily Set %d/%d complete!", done_after, total_after)
                break
            if total_after > 0 and done_after < total_after:
                logger.warning(
                    "Daily Set still %d/%d after attempt %d — %s",
                    done_after,
                    total_after,
                    attempt,
                    "retrying..." if attempt < 2 else "manual check recommended.",
                )
            elif clicked == 0:
                break
    except Exception as exc:
        logger.debug("Redesigned Daily Set sweep skipped: %s", exc)
    return total_completed


def _sweep_redesigned_earn_offers(page: Page, llm_api_key: str = "") -> int:
    """Click unlocked +N point offer cards directly on the redesigned 2026 /earn page."""
    total_completed = 0
    tried_hrefs: set[str] = set()
    try:
        page.goto(REWARDS_EARN_URL, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
        time.sleep(random.uniform(1.2, 2.0))

        # Scroll down once and back up so any lazy-loaded More Activities cards mount
        try:
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(1.0)
            page.evaluate("window.scrollTo(0, 0)")
            time.sleep(0.8)
        except Exception:
            pass

        for _pass in range(2):
            clicked, pass_hrefs = _click_tagged_offer_cards(
                page,
                return_url=REWARDS_EARN_URL,
                group_label="/earn offer",
                llm_api_key=llm_api_key,
                attr_name="data-mc-earn",
                max_cards=25,
                dwell_min=3.5,
                dwell_max=5.0,
                skip_hrefs=tried_hrefs,
            )
            total_completed += clicked
            tried_hrefs.update(pass_hrefs)
            if clicked == 0:
                break
            # Reload /earn once to catch any newly unlocked activities
            page.goto(REWARDS_EARN_URL, wait_until="domcontentloaded", timeout=25000)
            try:
                page.wait_for_load_state("networkidle", timeout=8000)
            except Exception:
                pass
            time.sleep(random.uniform(1.0, 1.8))
    except Exception as exc:
        logger.debug("Redesigned /earn sweep skipped: %s", exc)
    return total_completed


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

    # 0. Dismiss any blocking popup modal (e.g. 'Nice work' quest completion) & claim pending points
    _dismiss_dashboard_modals(page)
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
