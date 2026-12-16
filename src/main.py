"""CLI entry point and background daemon for the PH Microsoft Rewards Automation Agent."""

from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

# Ensure project root is on sys.path when invoked as `python src/main.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.browser import get_or_create_page, open_browser_context, run_login_flow
from src.dashboard import DashboardSweepResult, sweep_dashboard
from src.searcher import run_search_batch
from src.tracker import RewardsStatus, fetch_rewards_status, log_goal_progress

DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
LOG_FILE_PATH = PROJECT_ROOT / "logs" / "agent.log"

DEFAULT_CONFIG: dict[str, Any] = {
    "headless": True,
    "goal_name": "PHP 500 Puregold Gift Card",
    "goal_points": 11965,
    "batch_size_desktop": 4,
    "batch_size_mobile": 4,
    "cooldown_minutes": 20,
    "cooldown_jitter_minutes": 5,
    "organic_click_chance": 0.35,
    "min_delay_sec": 6,
    "max_delay_sec": 14,
    "profile_dir": "./ms_profile",
    "llm_api_key": "",
}

READ_TO_EARN_REMINDER = (
    "Reminder: Complete 'Read to Earn' (+30 pts) on the Bing Mobile App "
    "to reach your ₱500 Puregold card ~15 days faster."
)

logger = logging.getLogger("mc_rewards")


def setup_logging(log_file: Path = LOG_FILE_PATH) -> None:
    """Configure console and daily rotating file logging to logs/agent.log."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.handlers.clear()

    file_handler = TimedRotatingFileHandler(
        filename=str(log_file),
        when="midnight",
        interval=1,
        backupCount=14,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    root_logger.addHandler(file_handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(fmt)
    root_logger.addHandler(console_handler)


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load user settings from config.json merged over safe defaults."""
    config = dict(DEFAULT_CONFIG)
    if config_path.exists():
        try:
            loaded = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                config.update(loaded)
        except Exception as exc:
            logger.warning("Failed to parse %s (%s); using defaults.", config_path, exc)
    else:
        logger.warning("Config file %s not found; using defaults.", config_path)
    return config


def _resolve_profile_path(config: dict[str, Any]) -> Path:
    raw = Path(config.get("profile_dir", "./ms_profile"))
    if not raw.is_absolute():
        return (PROJECT_ROOT / raw).resolve()
    return raw.resolve()


def execute_single_cycle(
    config: dict[str, Any],
    *,
    headless_override: bool | None = None,
) -> tuple[RewardsStatus, DashboardSweepResult]:
    """Run one full cycle: status check -> dashboard sweep -> desktop & mobile search batches -> final status."""
    headless = bool(config.get("headless", True)) if headless_override is None else headless_override
    profile_dir = _resolve_profile_path(config)
    llm_api_key = str(config.get("llm_api_key", "") or "")
    organic_chance = float(config.get("organic_click_chance", 0.35))
    min_delay = float(config.get("min_delay_sec", 6))
    max_delay = float(config.get("max_delay_sec", 14))
    desktop_batch_limit = int(config.get("batch_size_desktop", 4))
    mobile_batch_limit = int(config.get("batch_size_mobile", 4))

    sweep_result = DashboardSweepResult()

    # Phase 1: Desktop context (status check, dashboard sweep, desktop searches)
    with open_browser_context(profile_dir=profile_dir, headless=headless, mobile=False) as context:
        page = get_or_create_page(context)
        before_status = fetch_rewards_status(page)
        if not before_status.is_authenticated:
            logger.error("Microsoft account is not signed in. Please run `python src/main.py --login` first.")
            return before_status, sweep_result

        log_goal_progress(
            before_status,
            goal_name=str(config.get("goal_name", DEFAULT_CONFIG["goal_name"])),
            goal_points=int(config.get("goal_points", DEFAULT_CONFIG["goal_points"])),
        )

        # Sweep Daily Set, Level-Up tasks, More Activities, and Punch Cards
        sweep_result = sweep_dashboard(page, llm_api_key=llm_api_key)

        # Determine how many desktop searches to run in this batch
        desktop_needed = before_status.searches_remaining_desktop
        if desktop_needed == 0 and before_status.mobile_search_max == 0:
            # Combined PH search cap (no separate mobile counter)
            desktop_needed = before_status.searches_remaining_total

        desktop_count = min(desktop_batch_limit, desktop_needed)
        if desktop_count > 0:
            run_search_batch(
                page,
                batch_size=desktop_count,
                organic_click_chance=organic_chance,
                min_delay_sec=min_delay,
                max_delay_sec=max_delay,
                mode_label="Desktop",
            )
        else:
            logger.info("Desktop search cap already reached for today.")

    # Phase 2: Mobile emulation context (if mobile search points remain)
    mobile_needed = before_status.searches_remaining_mobile
    mobile_count = min(mobile_batch_limit, mobile_needed)
    if mobile_count > 0:
        with open_browser_context(profile_dir=profile_dir, headless=headless, mobile=True) as mob_context:
            mob_page = get_or_create_page(mob_context)
            run_search_batch(
                mob_page,
                batch_size=mobile_count,
                organic_click_chance=organic_chance,
                min_delay_sec=min_delay,
                max_delay_sec=max_delay,
                mode_label="Mobile",
            )

    # Phase 3: Post-cycle status verification & goal tracking
    with open_browser_context(profile_dir=profile_dir, headless=headless, mobile=False) as check_context:
        check_page = get_or_create_page(check_context)
        after_status = fetch_rewards_status(check_page)
        log_goal_progress(
            after_status,
            goal_name=str(config.get("goal_name", DEFAULT_CONFIG["goal_name"])),
            goal_points=int(config.get("goal_points", DEFAULT_CONFIG["goal_points"])),
        )

    return after_status, sweep_result


def _is_daily_complete(status: RewardsStatus, sweep: DashboardSweepResult) -> bool:
    return status.remaining_search_points <= 0 and sweep.incomplete_remaining == 0


def run_daemon(
    config: dict[str, Any],
    *,
    headless_override: bool | None = None,
    max_cycles: int = 24,
) -> None:
    """Continuously run jittered cooldown cycles until 100% of daily caps and tasks are complete."""
    cooldown_min = float(config.get("cooldown_minutes", 20))
    jitter_min = float(config.get("cooldown_jitter_minutes", 5))
    logger.info(
        "Starting background daemon mode (cooldown=%.1f +/- %.1f min).",
        cooldown_min,
        jitter_min,
    )

    for cycle in range(1, max_cycles + 1):
        logger.info("=== Daemon Cycle %d/%d ===", cycle, max_cycles)
        try:
            status, sweep = execute_single_cycle(config, headless_override=headless_override)
        except KeyboardInterrupt:
            logger.info("Daemon stopped by user (KeyboardInterrupt).")
            return
        except Exception as exc:
            logger.exception("Cycle %d encountered an unexpected error: %s", cycle, exc)
            status = RewardsStatus(is_authenticated=True, remaining_search_points=1)
            sweep = DashboardSweepResult()

        if not status.is_authenticated:
            logger.error("Stopping daemon because session is not authenticated.")
            return

        if _is_daily_complete(status, sweep):
            logger.info("100%% of daily web-accessible Microsoft Rewards points & tasks are complete!")
            logger.info(READ_TO_EARN_REMINDER)
            return

        sleep_minutes = max(1.0, cooldown_min + random.uniform(-jitter_min, jitter_min))
        logger.info(
            "Remaining: %d search pts, %d dashboard card(s). Sleeping %.1f minutes before next cycle...",
            status.remaining_search_points,
            sweep.incomplete_remaining,
            sleep_minutes,
        )
        try:
            time.sleep(sleep_minutes * 60.0)
        except KeyboardInterrupt:
            logger.info("Daemon interrupted during cooldown sleep. Exiting cleanly.")
            return

    logger.warning("Reached max daemon cycles (%d). Exiting cleanly.", max_cycles)
    logger.info(READ_TO_EARN_REMINDER)


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="mc-rewards-agent",
        description=(
            "Full-Point Microsoft Rewards Automation Agent (PH Optimized) — "
            "tracks Member/Silver/Gold tiers, simulates organic Bing searches, "
            "solves quizzes/polls, and tracks your PHP 500 Puregold Gift Card goal."
        ),
    )
    mode_group = parser.add_mutually_exclusive_group(required=True)
    mode_group.add_argument(
        "--login",
        action="store_true",
        help="Launch a visible browser window to sign in manually (supports 2FA/Passkeys).",
    )
    mode_group.add_argument(
        "--run",
        action="store_true",
        help="Sweep the dashboard and run one cooldown-safe batch of organic searches.",
    )
    mode_group.add_argument(
        "--daemon",
        action="store_true",
        help=(
            "Run continuously in the background with jittered cooldowns until "
            "100%% of daily search caps and dashboard tasks are complete."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="Path to config.json (default: ./config.json).",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Force visible browser window (overrides headless=true in config.json).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    setup_logging()
    config = load_config(args.config)
    headless_override = False if args.headed else None

    if args.login:
        run_login_flow(profile_dir=_resolve_profile_path(config))
        return 0

    if args.run:
        status, sweep = execute_single_cycle(config, headless_override=headless_override)
        if not status.is_authenticated:
            return 1
        if _is_daily_complete(status, sweep):
            logger.info("All daily tasks and search caps completed!")
            logger.info(READ_TO_EARN_REMINDER)
        return 0

    if args.daemon:
        run_daemon(config, headless_override=headless_override)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
