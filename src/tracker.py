"""Tier, daily search cap, and Puregold Gift Card goal tracker for PH Microsoft Rewards."""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

from playwright.sync_api import Page

logger = logging.getLogger(__name__)

POINTS_BREAKDOWN_URL = "https://rewards.bing.com/pointsbreakdown"
REWARDS_HOME_URL = "https://rewards.bing.com/dashboard"
REWARDS_EARN_URL = "https://rewards.bing.com/earn"
REWARDS_USERINFO_API = "https://rewards.bing.com/api/getuserinfo?type=1"

# Philippines Microsoft Rewards tier daily search caps
PH_TIER_CAPS: dict[str, int] = {
    "Member": 15,
    "Silver": 30,
    "Gold": 60,
}

# Standard PH points per search
POINTS_PER_SEARCH = 3
GOAL_HISTORY_FILE = Path("logs") / "goal_history.json"


@dataclass
class RewardsStatus:
    """Snapshot of the user's Microsoft Rewards account and daily progress."""

    total_points: int = 0
    points_earned_today: int = 0
    tier: str = "Member"
    daily_search_cap: int = 15
    desktop_search_earned: int = 0
    desktop_search_max: int = 0
    mobile_search_earned: int = 0
    mobile_search_max: int = 0
    total_search_earned: int = 0
    total_search_max: int = 15
    remaining_search_points: int = 15
    remaining_desktop_points: int = 0
    remaining_mobile_points: int = 0
    is_authenticated: bool = True

    @property
    def searches_remaining_total(self) -> int:
        if self.remaining_search_points <= 0:
            return 0
        return math.ceil(self.remaining_search_points / POINTS_PER_SEARCH)

    @property
    def searches_remaining_desktop(self) -> int:
        if self.remaining_desktop_points <= 0:
            return 0
        return math.ceil(self.remaining_desktop_points / POINTS_PER_SEARCH)

    @property
    def searches_remaining_mobile(self) -> int:
        if self.remaining_mobile_points <= 0:
            return 0
        return math.ceil(self.remaining_mobile_points / POINTS_PER_SEARCH)


def _normalize_tier(raw_tier: str | None, detected_cap: int = 0) -> tuple[str, int]:
    """Map raw Bing tier text or detected cap to PH tier name and daily cap."""
    text = (raw_tier or "").strip().lower()
    if "gold" in text:
        return "Gold", max(detected_cap, PH_TIER_CAPS["Gold"])
    if "silver" in text:
        return "Silver", max(detected_cap, PH_TIER_CAPS["Silver"])
    if "member" in text or "bronze" in text:
        return "Member", max(detected_cap, PH_TIER_CAPS["Member"])

    # Fallback inference from detected cap
    if detected_cap >= 60:
        return "Gold", detected_cap
    if detected_cap >= 30:
        return "Silver", detected_cap
    if detected_cap > 0:
        return "Member", detected_cap
    return "Member", PH_TIER_CAPS["Member"]


def _fetch_dashboard_json(page: Page) -> dict[str, Any] | None:
    """Attempt to read Microsoft Rewards dashboard JSON via authenticated in-page fetch."""
    try:
        data = page.evaluate(
            """async (url) => {
                try {
                    const resp = await fetch(url, { credentials: 'include' });
                    if (!resp.ok) return null;
                    return await resp.json();
                } catch (e) {
                    return null;
                }
            }""",
            REWARDS_USERINFO_API,
        )
        if isinstance(data, dict):
            return data
    except Exception as exc:
        logger.debug("Could not fetch getuserinfo API: %s", exc)
    return None


def _parse_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^\d]", "", value)
        if cleaned:
            return int(cleaned)
    return default


def _extract_from_api_payload(payload: dict[str, Any]) -> RewardsStatus | None:
    """Parse RewardsStatus from Microsoft Rewards getuserinfo JSON payload."""
    dashboard = payload.get("dashboard") if isinstance(payload.get("dashboard"), dict) else payload
    user_status = dashboard.get("userStatus") if isinstance(dashboard, dict) else None
    if not isinstance(user_status, dict):
        return None

    total_points = _parse_int(user_status.get("availablePoints"))
    counters = user_status.get("counters") or {}
    daily_points_list = counters.get("dailyPoint") or []
    points_today = 0
    if isinstance(daily_points_list, list) and daily_points_list:
        points_today = _parse_int(daily_points_list[0].get("pointProgress"))

    pc_search_list = counters.get("pcSearch") or []
    mobile_search_list = counters.get("mobileSearch") or []

    pc_earned = sum(_parse_int(item.get("pointProgress")) for item in pc_search_list if isinstance(item, dict))
    pc_max = sum(_parse_int(item.get("pointProgressMax")) for item in pc_search_list if isinstance(item, dict))
    mob_earned = sum(_parse_int(item.get("pointProgress")) for item in mobile_search_list if isinstance(item, dict))
    mob_max = sum(_parse_int(item.get("pointProgressMax")) for item in mobile_search_list if isinstance(item, dict))

    level_info = user_status.get("levelInfo") or {}
    raw_tier = level_info.get("activeLevelName") or level_info.get("activeLevel") or ""

    total_search_max = pc_max + mob_max
    total_search_earned = pc_earned + mob_earned
    tier_name, cap = _normalize_tier(str(raw_tier), total_search_max)

    if total_search_max == 0:
        total_search_max = cap
        pc_max = cap

    remaining_pc = max(0, pc_max - pc_earned)
    remaining_mob = max(0, mob_max - mob_earned)
    remaining_total = max(0, total_search_max - total_search_earned)

    return RewardsStatus(
        total_points=total_points,
        points_earned_today=points_today,
        tier=tier_name,
        daily_search_cap=cap,
        desktop_search_earned=pc_earned,
        desktop_search_max=pc_max,
        mobile_search_earned=mob_earned,
        mobile_search_max=mob_max,
        total_search_earned=total_search_earned,
        total_search_max=total_search_max,
        remaining_search_points=remaining_total,
        remaining_desktop_points=remaining_pc,
        remaining_mobile_points=remaining_mob,
        is_authenticated=True,
    )


def _extract_from_dom(page: Page) -> RewardsStatus:
    """Fallback DOM scraper for rewards.bing.com/pointsbreakdown and main dashboard."""
    body_text = ""
    try:
        body_text = page.inner_text("body")
    except Exception as exc:
        logger.debug("Failed reading body text on %s: %s", page.url, exc)

    status = RewardsStatus()

    # Detect unauthenticated state
    lower_text = body_text.lower()
    current_url = (page.url or "").lower()
    if (
        "login.live.com" in current_url
        or "login.microsoftonline.com" in current_url
        or "/about" in current_url
        or ("sign in" in lower_text and ("join now" in lower_text or "create account" in lower_text) and "points breakdown" not in lower_text)
    ):
        status.is_authenticated = False
        return status

    # Parse available / total points
    total_match = re.search(
        r"(?:Available points|Your points)\s*[\r\n]+\s*([\d,]+)",
        body_text,
        re.IGNORECASE,
    )
    if total_match:
        status.total_points = _parse_int(total_match.group(1))

    # Parse points earned today
    today_match = re.search(
        r"(?:Today's points|Points earned today)\s*[\r\n]+\s*([\d,]+)",
        body_text,
        re.IGNORECASE,
    )
    if today_match:
        status.points_earned_today = _parse_int(today_match.group(1))

    # Parse PC / Desktop search progress e.g. "PC search ... 12 / 30"
    pc_match = re.search(
        r"(?:PC search|Desktop search|Bing search)[^\d]{0,60}(\d+)\s*/\s*(\d+)",
        body_text,
        re.IGNORECASE,
    )
    if pc_match:
        status.desktop_search_earned = _parse_int(pc_match.group(1))
        status.desktop_search_max = _parse_int(pc_match.group(2))

    # Parse Mobile search progress e.g. "Mobile search ... 6 / 30"
    mob_match = re.search(
        r"Mobile search[^\d]{0,60}(\d+)\s*/\s*(\d+)",
        body_text,
        re.IGNORECASE,
    )
    if mob_match:
        status.mobile_search_earned = _parse_int(mob_match.group(1))
        status.mobile_search_max = _parse_int(mob_match.group(2))

    # Detect tier text
    tier_match = re.search(r"\b(Gold|Silver|Member)\b(?:\s+tier|\s+level|\s+status)?", body_text, re.IGNORECASE)
    raw_tier = tier_match.group(1) if tier_match else ""

    detected_max = status.desktop_search_max + status.mobile_search_max
    tier_name, cap = _normalize_tier(raw_tier, detected_max)
    status.tier = tier_name
    status.daily_search_cap = cap

    if detected_max == 0:
        status.desktop_search_max = cap
        detected_max = cap

    status.total_search_max = detected_max
    status.total_search_earned = status.desktop_search_earned + status.mobile_search_earned
    status.remaining_desktop_points = max(0, status.desktop_search_max - status.desktop_search_earned)
    status.remaining_mobile_points = max(0, status.mobile_search_max - status.mobile_search_earned)
    status.remaining_search_points = max(0, status.total_search_max - status.total_search_earned)
    return status


def fetch_rewards_status(page: Page) -> RewardsStatus:
    """Navigate to Microsoft Rewards dashboard & earn page and scrape account status."""
    logger.info("Checking Microsoft Rewards status and daily caps...")
    try:
        page.goto(REWARDS_HOME_URL, wait_until="domcontentloaded", timeout=30000)
        try:
            page.wait_for_load_state("networkidle", timeout=10000)
        except Exception:
            pass
    except Exception as exc:
        logger.warning("Failed to load dashboard directly: %s", exc)
        page.goto(POINTS_BREAKDOWN_URL, wait_until="domcontentloaded", timeout=30000)

    # Check if redirected to Microsoft login page or unauthenticated /about page
    current_url = (page.url or "").lower()
    if (
        "login.live.com" in current_url
        or "login.microsoftonline.com" in current_url
        or "/about" in current_url
    ):
        logger.error("Session is not authenticated (redirected to %s). Run with --login first.", page.url)
        return RewardsStatus(is_authenticated=False)

    # Primary: structured API payload inside authenticated context (classic Rewards)
    payload = _fetch_dashboard_json(page)
    if payload:
        api_status = _extract_from_api_payload(payload)
        if api_status is not None:
            return api_status

    # Redesigned 2026 PH Rewards UI: read total points & tier from /dashboard,
    # then read Today's points & Bing search cap from /earn -> Points breakdown modal.
    dom_status = _extract_from_dom(page)
    if not dom_status.is_authenticated:
        return dom_status

    try:
        page.goto(REWARDS_EARN_URL, wait_until="domcontentloaded", timeout=25000)
        try:
            page.wait_for_load_state("networkidle", timeout=8000)
        except Exception:
            pass

        # Open "Points breakdown" modal on /earn if present to expose exact Bing search X/Y
        pb_btn = page.locator("button:has-text('Points breakdown'), a:has-text('Points breakdown')").first
        if pb_btn.count() > 0 and pb_btn.is_visible(timeout=2000):
            pb_btn.click(timeout=4000)
            page.wait_for_timeout(1500)

        earn_status = _extract_from_dom(page)
        if earn_status.points_earned_today > 0:
            dom_status.points_earned_today = earn_status.points_earned_today
        if earn_status.desktop_search_max > 0 or earn_status.mobile_search_max > 0:
            dom_status.desktop_search_earned = earn_status.desktop_search_earned
            dom_status.desktop_search_max = earn_status.desktop_search_max
            dom_status.mobile_search_earned = earn_status.mobile_search_earned
            dom_status.mobile_search_max = earn_status.mobile_search_max
            dom_status.total_search_earned = earn_status.total_search_earned
            dom_status.total_search_max = earn_status.total_search_max
            dom_status.remaining_desktop_points = earn_status.remaining_desktop_points
            dom_status.remaining_mobile_points = earn_status.remaining_mobile_points
            dom_status.remaining_search_points = earn_status.remaining_search_points
        if dom_status.total_points == 0 and earn_status.total_points > 0:
            dom_status.total_points = earn_status.total_points
    except Exception as exc:
        logger.debug("Secondary /earn points breakdown read failed: %s", exc)

    return dom_status


def _load_goal_history(history_path: Path = GOAL_HISTORY_FILE) -> list[dict[str, Any]]:
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception as exc:
        logger.debug("Could not read goal history: %s", exc)
    return []


def _save_goal_history(
    status: RewardsStatus,
    history_path: Path = GOAL_HISTORY_FILE,
) -> list[dict[str, Any]]:
    """Record today's point snapshot for rolling daily average ETA calculation."""
    history_path.parent.mkdir(parents=True, exist_ok=True)
    history = _load_goal_history(history_path)
    today_str = date.today().isoformat()
    entry = {
        "date": today_str,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "total_points": status.total_points,
        "points_earned_today": status.points_earned_today,
        "tier": status.tier,
    }

    if history and history[-1].get("date") == today_str:
        history[-1] = entry
    else:
        history.append(entry)

    # Keep last 60 days of history
    history = history[-60:]
    try:
        history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not write goal history: %s", exc)
    return history


def compute_rolling_daily_average(
    history: list[dict[str, Any]],
    fallback_daily_points: int,
    window_days: int = 14,
) -> float:
    """Compute rolling daily average points earned over recent snapshots."""
    recent = history[-window_days:]
    if len(recent) >= 2:
        try:
            first_date = date.fromisoformat(recent[0]["date"])
            last_date = date.fromisoformat(recent[-1]["date"])
            days_span = (last_date - first_date).days
            points_delta = int(recent[-1]["total_points"]) - int(recent[0]["total_points"])
            if days_span > 0 and points_delta > 0:
                return points_delta / days_span
        except Exception:
            pass

    earned_samples = [
        int(item.get("points_earned_today", 0))
        for item in recent
        if int(item.get("points_earned_today", 0)) > 0
    ]
    if earned_samples:
        return sum(earned_samples) / len(earned_samples)

    return float(max(fallback_daily_points, 15))


def log_goal_progress(
    status: RewardsStatus,
    goal_name: str = "PHP 500 Puregold Gift Card",
    goal_points: int = 11965,
    history_path: Path = GOAL_HISTORY_FILE,
    account_name: str = "",
) -> dict[str, Any]:
    """Log account status, Puregold goal progress, ETA, and redemption alert."""
    prefix = f"[{account_name}] " if account_name else ""
    history = _save_goal_history(status, history_path=history_path)
    points_remaining = max(0, goal_points - status.total_points)
    rolling_avg = compute_rolling_daily_average(
        history,
        fallback_daily_points=max(status.points_earned_today, status.daily_search_cap),
    )
    eta_days = math.ceil(points_remaining / rolling_avg) if points_remaining > 0 and rolling_avg > 0 else 0

    logger.info(
        "%sRewards Status | Tier: %s | Total: %s pts | Earned Today: %d pts | "
        "Search Progress: %d/%d (Desktop: %d/%d, Mobile: %d/%d)",
        prefix,
        status.tier,
        f"{status.total_points:,}",
        status.points_earned_today,
        status.total_search_earned,
        status.total_search_max,
        status.desktop_search_earned,
        status.desktop_search_max,
        status.mobile_search_earned,
        status.mobile_search_max,
    )

    if status.total_points >= goal_points:
        logger.warning(
            "%s*** GOAL REACHED! *** You have %s pts (>= %s pts for %s). "
            "Redeem now and remember to apply your 200-point Gold monthly redemption voucher!",
            prefix,
            f"{status.total_points:,}",
            f"{goal_points:,}",
            goal_name,
        )
    else:
        pct = (status.total_points / goal_points * 100.0) if goal_points > 0 else 0.0
        logger.info(
            "%sGoal Tracker (%s): %s / %s pts (%.1f%%) | Remaining: %s pts | "
            "Rolling Avg: %.1f pts/day | Estimated Days Left: ~%d day(s)",
            prefix,
            goal_name,
            f"{status.total_points:,}",
            f"{goal_points:,}",
            pct,
            f"{points_remaining:,}",
            rolling_avg,
            eta_days,
        )

    return {
        "status": asdict(status),
        "goal_name": goal_name,
        "goal_points": goal_points,
        "points_remaining": points_remaining,
        "rolling_daily_avg": round(rolling_avg, 2),
        "estimated_days_left": eta_days,
        "goal_reached": status.total_points >= goal_points,
    }
