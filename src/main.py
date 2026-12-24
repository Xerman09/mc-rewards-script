"""CLI entry point and background daemon for the PH Microsoft Rewards Automation Agent."""

from __future__ import annotations

import argparse
import json
import logging
import random
import re
import sys
import time
from dataclasses import dataclass
from datetime import date
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

# Ensure project root is on sys.path when invoked as `python src/main.py`
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.browser import get_or_create_page, open_browser_context, run_login_flow
from src.dashboard import DashboardSweepResult, run_welcome_quest, sweep_dashboard
from src.mobile_app import run_mobile_app_tasks
from src.searcher import run_search_batch
from src.tracker import RewardsStatus, fetch_rewards_status, log_goal_progress

DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config.json"
LOG_FILE_PATH = PROJECT_ROOT / "logs" / "agent.log"

DEFAULT_CONFIG: dict[str, Any] = {
    "headless": True,
    "use_mobile_emulation": True,
    "enable_bluestacks_mobile_app": False,
    "mobile_adb_mode": "phone",
    "mobile_adb_target": "",
    "bluestacks_dir": r"C:\Program Files\BlueStacks_nxt",
    "bluestacks_instance": "Pie64",
    "bluestacks_adb_port": 5555,
    "mobile_read_articles": 10,
    "bluestacks_close_after_run": False,
    "goal_name": "PHP 500 Puregold Gift Card",
    "goal_points": 11965,
    "batch_size_desktop": 5,
    "batch_size_mobile": 5,
    "referral_daily_searches": 20,
    "cooldown_minutes": 20,
    "cooldown_jitter_minutes": 5,
    "account_delay_min_sec": 30,
    "account_delay_max_sec": 90,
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


@dataclass
class AccountProfile:
    """Resolved settings and isolated storage paths for one Microsoft account."""

    name: str
    profile_dir: Path
    goal_name: str
    goal_points: int
    goal_history_path: Path
    used_queries_path: Path
    llm_api_key: str = ""
    enabled: bool = True
    bluestacks_instance: str = "Pie64"
    bluestacks_adb_port: int = 5555
    referred_by: str = ""
    referral_daily_searches: int = 20

    @property
    def daily_searches_path(self) -> Path:
        return self.goal_history_path.parent / "daily_searches.json"


def _sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_")
    return cleaned or "default"


def _resolve_path(raw_path: str | Path) -> Path:
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        return (PROJECT_ROOT / path).resolve()
    return path.resolve()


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


def load_accounts(config: dict[str, Any]) -> list[AccountProfile]:
    """Build AccountProfile objects from `accounts` list or legacy single-account fields."""
    raw_accounts = config.get("accounts")
    default_goal_name = str(config.get("goal_name", DEFAULT_CONFIG["goal_name"]))
    default_goal_points = int(config.get("goal_points", DEFAULT_CONFIG["goal_points"]))
    default_llm_key = str(config.get("llm_api_key", "") or "")
    default_bs_instance = str(config.get("bluestacks_instance", "Pie64"))
    default_bs_port = int(config.get("bluestacks_adb_port", 5555))
    default_ref_searches = int(config.get("referral_daily_searches", DEFAULT_CONFIG["referral_daily_searches"]))
    base_profile_dir = _resolve_path(config.get("profile_dir", "./ms_profile"))

    profiles: list[AccountProfile] = []
    if isinstance(raw_accounts, list) and raw_accounts:
        for idx, item in enumerate(raw_accounts, start=1):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or f"account_{idx}").strip()
            safe_name = _sanitize_name(name)
            raw_prof = item.get("profile_dir")
            prof_dir = _resolve_path(raw_prof) if raw_prof else (base_profile_dir / safe_name)
            account_log_dir = PROJECT_ROOT / "logs" / safe_name
            profiles.append(
                AccountProfile(
                    name=name,
                    profile_dir=prof_dir,
                    goal_name=str(item.get("goal_name", default_goal_name)),
                    goal_points=int(item.get("goal_points", default_goal_points)),
                    goal_history_path=account_log_dir / "goal_history.json",
                    used_queries_path=account_log_dir / "used_queries.json",
                    llm_api_key=str(item.get("llm_api_key", default_llm_key) or ""),
                    enabled=bool(item.get("enabled", True)),
                    bluestacks_instance=str(item.get("bluestacks_instance", default_bs_instance)),
                    bluestacks_adb_port=int(item.get("bluestacks_adb_port", default_bs_port)),
                    referred_by=str(item.get("referred_by", "") or "").strip(),
                    referral_daily_searches=int(item.get("referral_daily_searches", default_ref_searches)),
                )
            )
    else:
        # Backward compatibility for single-account config.json without `accounts`
        profiles.append(
            AccountProfile(
                name="default",
                profile_dir=base_profile_dir,
                goal_name=default_goal_name,
                goal_points=default_goal_points,
                goal_history_path=PROJECT_ROOT / "logs" / "goal_history.json",
                used_queries_path=PROJECT_ROOT / "logs" / "used_queries.json",
                llm_api_key=default_llm_key,
                enabled=True,
                bluestacks_instance=default_bs_instance,
                bluestacks_adb_port=default_bs_port,
                referred_by="",
                referral_daily_searches=default_ref_searches,
            )
        )

    return profiles


def filter_incomplete_cap_accounts(accounts: list[AccountProfile]) -> list[AccountProfile]:
    """Return only accounts whose latest status.json shows daily search cap is not yet met today."""
    today_prefix = date.today().isoformat()
    pending: list[AccountProfile] = []
    for acc in accounts:
        status_path = acc.goal_history_path.parent / "status.json"
        if not status_path.exists():
            pending.append(acc)
            continue
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
            updated_at = str(data.get("updated_at", "") or "")
            st = data.get("status") if isinstance(data, dict) else None
            if not updated_at.startswith(today_prefix) or not isinstance(st, dict):
                pending.append(acc)
                continue
            cap_max = int(st.get("total_search_max", 0) or 0)
            rem = int(st.get("remaining_search_points", 0) or 0)
            if cap_max <= 0 or rem > 0:
                pending.append(acc)
        except Exception:
            pending.append(acc)
    return pending


def select_accounts(
    all_accounts: list[AccountProfile],
    account_name: str | None = None,
    run_all: bool = False,
    *,
    for_login: bool = False,
) -> list[AccountProfile]:
    """Select which configured account(s) to target for the current CLI invocation."""
    if account_name:
        matches = [a for a in all_accounts if a.name.lower() == account_name.strip().lower()]
        if not matches:
            available = ", ".join(a.name for a in all_accounts)
            raise ValueError(f"Account '{account_name}' not found in config.json. Available: {available}")
        return matches

    enabled_accounts = [a for a in all_accounts if a.enabled]
    if not enabled_accounts:
        raise ValueError("No enabled accounts found in config.json.")

    if for_login:
        if len(enabled_accounts) == 1:
            return enabled_accounts
        available = ", ".join(a.name for a in enabled_accounts)
        raise ValueError(
            f"Multiple accounts are configured ({available}). "
            "Specify which one to sign in to with `--account <name> --login`."
        )

    if run_all or len(enabled_accounts) >= 1:
        return enabled_accounts
    return enabled_accounts


def get_daily_searches_done(account: AccountProfile) -> int:
    """Return how many searches this account has completed today (resets daily)."""
    path = account.daily_searches_path
    today_str = date.today().isoformat()
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("date") == today_str:
            return max(0, int(data.get("completed_searches", 0)))
    except Exception:
        pass
    return 0


def record_daily_searches(account: AccountProfile, delta: int) -> int:
    """Increment today's search counter for this account and persist to disk."""
    current = get_daily_searches_done(account)
    updated = current + max(0, int(delta))
    path = account.daily_searches_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"date": date.today().isoformat(), "completed_searches": updated}, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.debug("Could not write daily searches for %s: %s", account.name, exc)
    return updated


def write_account_status(account: AccountProfile, data: dict[str, Any]) -> None:
    """Persist the latest account snapshot to logs/<name>/status.json for the GUI."""
    path = account.goal_history_path.parent / "status.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = dict(data)
        payload["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    except Exception as exc:
        logger.debug("Could not write status for %s: %s", account.name, exc)


def execute_single_cycle(
    config: dict[str, Any],
    account: AccountProfile,
    *,
    headless_override: bool | None = None,
) -> tuple[RewardsStatus, DashboardSweepResult]:
    """Run one full cycle for a single account: status -> dashboard -> desktop & mobile searches -> final status."""
    headless = bool(config.get("headless", True)) if headless_override is None else headless_override
    use_mobile = bool(config.get("use_mobile_emulation", True))
    organic_chance = float(config.get("organic_click_chance", 0.35))
    min_delay = float(config.get("min_delay_sec", 6))
    max_delay = float(config.get("max_delay_sec", 14))
    desktop_batch_limit = int(config.get("batch_size_desktop", 4))
    mobile_batch_limit = int(config.get("batch_size_mobile", 4))

    sweep_result = DashboardSweepResult()
    mobile_count = 0
    logger.info("--- Starting cycle for account '%s' (profile: %s) ---", account.name, account.profile_dir)

    # Phase 1: Desktop context (status check, dashboard sweep, desktop searches)
    with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=False) as context:
        page = get_or_create_page(context)
        before_status = fetch_rewards_status(page)
        if not before_status.is_authenticated:
            logger.error(
                "[%s] Microsoft account is not signed in. Run `python src/main.py --account %s --login` first.",
                account.name,
                account.name,
            )
            write_account_status(account, {"authenticated": False})
            return before_status, sweep_result

        log_goal_progress(
            before_status,
            goal_name=account.goal_name,
            goal_points=account.goal_points,
            history_path=account.goal_history_path,
            account_name=account.name,
        )

        # Sweep Daily Set, Level-Up tasks, More Activities, and Punch Cards
        sweep_result = sweep_dashboard(page, llm_api_key=account.llm_api_key)

        # Check referral daily search target if this account is tagged as referred
        searches_done_today = get_daily_searches_done(account)
        ref_remaining = 0
        if account.referred_by and account.referral_daily_searches > 0:
            ref_remaining = max(0, account.referral_daily_searches - searches_done_today)
            logger.info(
                "[%s] Referral tag active (referred by '%s') | Daily referral searches: %d/%d (remaining: %d)",
                account.name,
                account.referred_by,
                searches_done_today,
                account.referral_daily_searches,
                ref_remaining,
            )

        # Determine how many desktop vs. mobile searches to run in this cycle
        if before_status.mobile_search_max > 0:
            # Separate PC + Mobile caps (extend with referral searches if needed)
            desktop_needed = max(before_status.searches_remaining_desktop, ref_remaining)
            desktop_count = min(desktop_batch_limit, desktop_needed)
            mobile_count = min(mobile_batch_limit, before_status.searches_remaining_mobile) if use_mobile else 0
        else:
            # Combined PH search cap: honor the higher of own cap or referral daily search target
            total_needed = max(before_status.searches_remaining_total, ref_remaining)
            if use_mobile and mobile_batch_limit > 0 and total_needed > 1:
                desktop_target = (total_needed + 1) // 2
                desktop_count = min(desktop_batch_limit, desktop_target)
                remaining_after_desktop = max(0, total_needed - desktop_count)
                mobile_count = min(mobile_batch_limit, remaining_after_desktop)
            else:
                desktop_count = min(desktop_batch_limit, total_needed)
                mobile_count = 0

        if desktop_count > 0:
            done_desktop = run_search_batch(
                page,
                batch_size=desktop_count,
                organic_click_chance=organic_chance,
                min_delay_sec=min_delay,
                max_delay_sec=max_delay,
                mode_label=f"{account.name}/Desktop",
                used_queries_path=account.used_queries_path,
            )
            record_daily_searches(account, done_desktop)
        else:
            logger.info("[%s] Desktop search cap already reached for today.", account.name)

    # Phase 2: Edge Mobile emulation context (separate mobile cap or split PH combined cap)
    if mobile_count > 0:
        with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=True) as mob_context:
            mob_page = get_or_create_page(mob_context)
            done_mobile = run_search_batch(
                mob_page,
                batch_size=mobile_count,
                organic_click_chance=organic_chance,
                min_delay_sec=min_delay,
                max_delay_sec=max_delay,
                mode_label=f"{account.name}/Mobile",
                used_queries_path=account.used_queries_path,
            )
            record_daily_searches(account, done_mobile)

    # Phase 2b: Optional Android ADB Bing Mobile App (Real Phone USB/Wi-Fi or BlueStacks 5)
    if bool(config.get("enable_bluestacks_mobile_app", False)):
        run_mobile_app_tasks(
            mode=str(config.get("mobile_adb_mode", "phone")),
            adb_target=str(config.get("mobile_adb_target", "")),
            bluestacks_dir=str(config.get("bluestacks_dir", DEFAULT_CONFIG["bluestacks_dir"])),
            instance=account.bluestacks_instance,
            adb_port=account.bluestacks_adb_port,
            read_articles=int(config.get("mobile_read_articles", 10)),
            close_after_run=bool(config.get("bluestacks_close_after_run", False)),
            account_name=account.name,
        )

    # Phase 3: Post-cycle status verification & goal tracking
    with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=False) as check_context:
        check_page = get_or_create_page(check_context)
        after_status = fetch_rewards_status(check_page)

        # If searches are crediting (not throttled) and only 1-2 searches remain to hit the daily cap,
        # top them up immediately so a single missed/uncredited query doesn't leave the account at 27/30.
        if (
            after_status.is_authenticated
            and after_status.remaining_search_points > 0
            and after_status.searches_remaining_total <= 2
            and after_status.total_search_earned > before_status.total_search_earned
            and (after_status.mobile_search_max == 0 or after_status.remaining_desktop_points > 0)
        ):
            topup_count = (
                after_status.searches_remaining_desktop
                if after_status.mobile_search_max > 0
                else after_status.searches_remaining_total
            )
            if 0 < topup_count <= 2:
                logger.info(
                    "[%s] Only %d search(es) left (%d/%d pts) and searches are crediting — running top-up...",
                    account.name,
                    topup_count,
                    after_status.total_search_earned,
                    after_status.total_search_max,
                )
                done_topup = run_search_batch(
                    check_page,
                    batch_size=topup_count,
                    organic_click_chance=organic_chance,
                    min_delay_sec=min_delay,
                    max_delay_sec=max_delay,
                    mode_label=f"{account.name}/TopUp",
                    used_queries_path=account.used_queries_path,
                )
                record_daily_searches(account, done_topup)
                after_status = fetch_rewards_status(check_page)

        summary = log_goal_progress(
            after_status,
            goal_name=account.goal_name,
            goal_points=account.goal_points,
            history_path=account.goal_history_path,
            account_name=account.name,
        )
        summary["authenticated"] = after_status.is_authenticated
        summary["referral_searches_done"] = get_daily_searches_done(account)
        summary["referral_searches_target"] = account.referral_daily_searches if account.referred_by else 0
        write_account_status(account, summary)

    return after_status, sweep_result


def _is_daily_complete(
    status: RewardsStatus,
    sweep: DashboardSweepResult,
    account: AccountProfile | None = None,
) -> bool:
    if status.remaining_search_points > 0 or sweep.incomplete_remaining != 0:
        return False
    if account is not None and account.referred_by and account.referral_daily_searches > 0:
        if get_daily_searches_done(account) < account.referral_daily_searches:
            return False
    return True


def _stagger_between_accounts(config: dict[str, Any], next_account_name: str) -> None:
    min_s = float(config.get("account_delay_min_sec", 30))
    max_s = float(config.get("account_delay_max_sec", 90))
    delay = random.uniform(min(min_s, max_s), max(min_s, max_s))
    logger.info("Waiting %.0fs before switching to account '%s'...", delay, next_account_name)
    time.sleep(delay)


def run_single_pass(
    config: dict[str, Any],
    accounts: list[AccountProfile],
    *,
    headless_override: bool | None = None,
) -> int:
    """Run one cooldown-safe cycle across each selected account sequentially."""
    any_unauthenticated = False
    all_done = True

    for idx, account in enumerate(accounts):
        status, sweep = execute_single_cycle(config, account, headless_override=headless_override)
        if not status.is_authenticated:
            any_unauthenticated = True
            all_done = False
        elif not _is_daily_complete(status, sweep, account):
            all_done = False
        else:
            logger.info("[%s] All daily tasks and search caps completed!", account.name)

        if idx < len(accounts) - 1:
            _stagger_between_accounts(config, accounts[idx + 1].name)

    if all_done and not any_unauthenticated:
        logger.info(READ_TO_EARN_REMINDER)
    return 1 if any_unauthenticated else 0


def sync_accounts_status(
    config: dict[str, Any],
    accounts: list[AccountProfile],
    *,
    headless_override: bool | None = None,
) -> int:
    """Fast status-only sync: read latest points, tier, and caps without running tasks or searches."""
    headless = bool(config.get("headless", True)) if headless_override is None else headless_override
    any_unauthenticated = False
    logger.info("Syncing live points for %d account(s)...", len(accounts))

    for idx, account in enumerate(accounts, start=1):
        logger.info("[%d/%d] Syncing account '%s'...", idx, len(accounts), account.name)
        try:
            with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=False) as ctx:
                page = get_or_create_page(ctx)
                status = fetch_rewards_status(page)
                if not status.is_authenticated:
                    logger.error(
                        "[%s] Session is not authenticated. Re-sign in with --account %s --login.",
                        account.name,
                        account.name,
                    )
                    write_account_status(account, {"authenticated": False})
                    any_unauthenticated = True
                    continue
                summary = log_goal_progress(
                    status,
                    goal_name=account.goal_name,
                    goal_points=account.goal_points,
                    history_path=account.goal_history_path,
                    account_name=account.name,
                )
                summary["authenticated"] = True
                summary["referral_searches_done"] = get_daily_searches_done(account)
                summary["referral_searches_target"] = account.referral_daily_searches if account.referred_by else 0
                write_account_status(account, summary)
        except Exception as exc:
            logger.warning("[%s] Sync failed: %s", account.name, exc)

    logger.info("Points sync complete for %d account(s).", len(accounts))
    return 1 if any_unauthenticated else 0


def run_welcome_quest_accounts(
    config: dict[str, Any],
    accounts: list[AccountProfile],
    *,
    headless_override: bool | None = None,
    referred_only: bool = False,
) -> int:
    """Complete all web steps of the +1,320 Welcome Quest on selected (or referred) accounts."""
    headless = bool(config.get("headless", True)) if headless_override is None else headless_override
    targets = [a for a in accounts if a.referred_by] if referred_only else list(accounts)
    if not targets:
        logger.warning("No referred accounts found to run Welcome Quest on.")
        return 0

    logger.info(
        "Running Welcome Quest (+1,320) automation for %d account(s): %s",
        len(targets),
        ", ".join(a.name for a in targets),
    )
    any_unauth = False
    for idx, account in enumerate(targets, start=1):
        logger.info("=== Welcome Quest [%d/%d]: %s ===", idx, len(targets), account.name)
        try:
            with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=False) as ctx:
                page = get_or_create_page(ctx)
                before_status = fetch_rewards_status(page)
                if not before_status.is_authenticated:
                    logger.error("[%s] Not signed in. Run --account %s --login first.", account.name, account.name)
                    write_account_status(account, {"authenticated": False})
                    any_unauth = True
                    continue

                wq = run_welcome_quest(page, llm_api_key=account.llm_api_key)
                if wq.get("has_quest") and before_status.remaining_search_points > 0:
                    # Ensure at least 1 Bing search is done today for 'Search 1 time' / 'Search for 7 days'
                    done_s = run_search_batch(
                        page,
                        batch_size=1,
                        organic_click_chance=0.0,
                        min_delay_sec=2,
                        max_delay_sec=4,
                        mode_label=f"{account.name}/WelcomeSearch",
                        used_queries_path=account.used_queries_path,
                    )
                    record_daily_searches(account, done_s)

                after_status = fetch_rewards_status(page)
                summary = log_goal_progress(
                    after_status,
                    goal_name=account.goal_name,
                    goal_points=account.goal_points,
                    history_path=account.goal_history_path,
                    account_name=account.name,
                )
                summary["authenticated"] = True
                summary["referral_searches_done"] = get_daily_searches_done(account)
                summary["referral_searches_target"] = account.referral_daily_searches if account.referred_by else 0
                write_account_status(account, summary)
        except Exception as exc:
            logger.warning("[%s] Welcome Quest run error: %s", account.name, exc)

    logger.info("Welcome Quest pass finished for %d account(s).", len(targets))
    return 1 if any_unauth else 0


def run_daemon(
    config: dict[str, Any],
    accounts: list[AccountProfile],
    *,
    headless_override: bool | None = None,
    max_cycles: int = 24,
) -> None:
    """Continuously run jittered cooldown cycles until all selected accounts hit 100% daily completion."""
    cooldown_min = float(config.get("cooldown_minutes", 20))
    jitter_min = float(config.get("cooldown_jitter_minutes", 5))
    account_names = ", ".join(a.name for a in accounts)
    logger.info(
        "Starting background daemon mode for account(s): [%s] (cooldown=%.1f +/- %.1f min).",
        account_names,
        cooldown_min,
        jitter_min,
    )

    completed_accounts: set[str] = set()
    unauthenticated_accounts: set[str] = set()

    for cycle in range(1, max_cycles + 1):
        pending_accounts = [
            a for a in accounts if a.name not in completed_accounts and a.name not in unauthenticated_accounts
        ]
        if not pending_accounts:
            break

        logger.info(
            "=== Daemon Cycle %d/%d | Pending accounts: %s ===",
            cycle,
            max_cycles,
            ", ".join(a.name for a in pending_accounts),
        )

        for idx, account in enumerate(pending_accounts):
            try:
                status, sweep = execute_single_cycle(config, account, headless_override=headless_override)
            except KeyboardInterrupt:
                logger.info("Daemon stopped by user (KeyboardInterrupt).")
                return
            except Exception as exc:
                logger.exception("[%s] Cycle %d error: %s", account.name, cycle, exc)
                status = RewardsStatus(is_authenticated=True, remaining_search_points=1)
                sweep = DashboardSweepResult()

            if not status.is_authenticated:
                unauthenticated_accounts.add(account.name)
                logger.error("[%s] Skipping further cycles until signed in with --login.", account.name)
            elif _is_daily_complete(status, sweep, account):
                completed_accounts.add(account.name)
                logger.info(
                    "[%s] 100%% of daily web-accessible Microsoft Rewards points & tasks are complete!",
                    account.name,
                )

            if idx < len(pending_accounts) - 1:
                try:
                    _stagger_between_accounts(config, pending_accounts[idx + 1].name)
                except KeyboardInterrupt:
                    logger.info("Daemon interrupted between accounts. Exiting cleanly.")
                    return

        still_pending = [
            a for a in accounts if a.name not in completed_accounts and a.name not in unauthenticated_accounts
        ]
        if not still_pending:
            logger.info(
                "All active accounts finished! Completed: %d/%d (Unauthenticated: %d).",
                len(completed_accounts),
                len(accounts),
                len(unauthenticated_accounts),
            )
            if completed_accounts:
                logger.info(READ_TO_EARN_REMINDER)
            return

        sleep_minutes = max(1.0, cooldown_min + random.uniform(-jitter_min, jitter_min))
        logger.info(
            "Pending accounts (%s). Sleeping %.1f minutes before next cycle...",
            ", ".join(a.name for a in still_pending),
            sleep_minutes,
        )
        try:
            time.sleep(sleep_minutes * 60.0)
        except KeyboardInterrupt:
            logger.info("Daemon interrupted during cooldown sleep. Exiting cleanly.")
            return

    logger.warning("Reached max daemon cycles (%d). Exiting cleanly.", max_cycles)
    logger.info(READ_TO_EARN_REMINDER)


def run_referral_search_loop(
    config: dict[str, Any],
    accounts: list[AccountProfile],
    *,
    headless_override: bool | None = None,
) -> int:
    """Run cooldown-safe search batches (skipping dashboard sweep) until referral quotas are met."""
    headless = bool(config.get("headless", True)) if headless_override is None else headless_override
    use_mobile = bool(config.get("use_mobile_emulation", True))
    organic_chance = float(config.get("organic_click_chance", 0.35))
    min_delay = float(config.get("min_delay_sec", 6))
    max_delay = float(config.get("max_delay_sec", 14))
    desktop_batch_limit = int(config.get("batch_size_desktop", 4))
    mobile_batch_limit = int(config.get("batch_size_mobile", 4))
    cooldown_min = float(config.get("cooldown_minutes", 20))
    jitter_min = float(config.get("cooldown_jitter_minutes", 5))

    referred = [a for a in accounts if a.referred_by and a.referral_daily_searches > 0]
    if not referred:
        logger.warning("No referred accounts with a daily referral search quota selected.")
        return 0

    logger.info(
        "Starting dedicated referral search runner for: [%s] (cooldown=%.1f +/- %.1f min).",
        ", ".join(a.name for a in referred),
        cooldown_min,
        jitter_min,
    )

    cycle = 0
    while True:
        cycle += 1
        pending = [a for a in referred if get_daily_searches_done(a) < a.referral_daily_searches]
        if not pending:
            logger.info("All referral search quotas are 100%% complete for today!")
            return 0

        logger.info(
            "=== Referral Search Cycle %d | Pending: %s ===",
            cycle,
            ", ".join(f"{a.name} ({get_daily_searches_done(a)}/{a.referral_daily_searches})" for a in pending),
        )

        for idx, account in enumerate(pending):
            done_so_far = get_daily_searches_done(account)
            remaining = max(0, account.referral_daily_searches - done_so_far)
            if remaining <= 0:
                continue

            if use_mobile and mobile_batch_limit > 0 and remaining > 1:
                desktop_target = (remaining + 1) // 2
                desktop_count = min(desktop_batch_limit, desktop_target)
                mobile_count = min(mobile_batch_limit, max(0, remaining - desktop_count))
            else:
                desktop_count = min(desktop_batch_limit, remaining)
                mobile_count = 0

            try:
                if desktop_count > 0:
                    with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=False) as ctx:
                        page = get_or_create_page(ctx)
                        done_d = run_search_batch(
                            page,
                            batch_size=desktop_count,
                            organic_click_chance=organic_chance,
                            min_delay_sec=min_delay,
                            max_delay_sec=max_delay,
                            mode_label=f"{account.name}/Ref-Desktop",
                            used_queries_path=account.used_queries_path,
                        )
                        record_daily_searches(account, done_d)

                if mobile_count > 0:
                    with open_browser_context(profile_dir=account.profile_dir, headless=headless, mobile=True) as mob_ctx:
                        mob_page = get_or_create_page(mob_ctx)
                        done_m = run_search_batch(
                            mob_page,
                            batch_size=mobile_count,
                            organic_click_chance=organic_chance,
                            min_delay_sec=min_delay,
                            max_delay_sec=max_delay,
                            mode_label=f"{account.name}/Ref-Mobile",
                            used_queries_path=account.used_queries_path,
                        )
                        record_daily_searches(account, done_m)

                now_done = get_daily_searches_done(account)
                logger.info(
                    "[%s] Referral search progress: %d / %d (referred by '%s').",
                    account.name,
                    now_done,
                    account.referral_daily_searches,
                    account.referred_by,
                )
            except KeyboardInterrupt:
                logger.info("Referral search runner stopped by user.")
                return 0
            except Exception as exc:
                logger.exception("[%s] Referral search batch error: %s", account.name, exc)

            if idx < len(pending) - 1:
                try:
                    _stagger_between_accounts(config, pending[idx + 1].name)
                except KeyboardInterrupt:
                    logger.info("Referral search runner stopped between accounts.")
                    return 0

        still_pending = [a for a in referred if get_daily_searches_done(a) < a.referral_daily_searches]
        if not still_pending:
            logger.info("All referral search quotas are 100%% complete for today!")
            return 0

        sleep_minutes = max(1.0, cooldown_min + random.uniform(-jitter_min, jitter_min))
        logger.info(
            "Referral searches remaining (%s). Sleeping %.1f minutes before next batch...",
            ", ".join(f"{a.name}: {get_daily_searches_done(a)}/{a.referral_daily_searches}" for a in still_pending),
            sleep_minutes,
        )
        try:
            time.sleep(sleep_minutes * 60.0)
        except KeyboardInterrupt:
            logger.info("Referral search runner interrupted during cooldown. Exiting cleanly.")
            return 0


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="mc-rewards-agent",
        description=(
            "Full-Point Microsoft Rewards Automation Agent (PH Optimized) — "
            "tracks Member/Silver/Gold tiers, simulates organic Bing searches, "
            "solves quizzes/polls, supports multiple profiles, and tracks your "
            "PHP 500 Puregold Gift Card goal."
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
    mode_group.add_argument(
        "--mobile-app",
        action="store_true",
        help="Launch BlueStacks 5 via ADB to run Bing Mobile App Daily Check-in and Read to Earn.",
    )
    mode_group.add_argument(
        "--referral-search",
        action="store_true",
        help="Run cooldown-safe Bing search batches until referral daily search quotas are 100%% complete.",
    )
    mode_group.add_argument(
        "--sync",
        action="store_true",
        help="Refresh live points, tier, and daily caps for selected account(s) without running tasks or searches.",
    )
    mode_group.add_argument(
        "--welcome-quest",
        action="store_true",
        help="Complete all web steps of the +1,320 Welcome Quest on referred/selected account(s).",
    )
    mode_group.add_argument(
        "--list-accounts",
        action="store_true",
        help="List all accounts configured in config.json and their profile directories.",
    )
    parser.add_argument(
        "--account",
        type=str,
        default=None,
        help="Target a specific named account from config.json (required for --login when multiple accounts exist).",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        help="Run across all enabled accounts configured in config.json sequentially.",
    )
    parser.add_argument(
        "--only-incomplete",
        action="store_true",
        help="Filter target accounts to only those that have not yet met today's daily search cap.",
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
    parser.add_argument(
        "--login-signal-file",
        type=Path,
        default=None,
        help=argparse.SUPPRESS,  # used by the GUI to finish --login without pressing Enter
    )
    return parser


def register_account_in_config(
    config: dict[str, Any],
    config_path: Path,
    account_name: str,
) -> AccountProfile:
    """Auto-register a new named account in config.json when running `--account <name> --login`."""
    safe_name = _sanitize_name(account_name)
    default_goal_name = str(config.get("goal_name", DEFAULT_CONFIG["goal_name"]))
    default_goal_points = int(config.get("goal_points", DEFAULT_CONFIG["goal_points"]))
    raw_accounts = config.get("accounts")
    if not isinstance(raw_accounts, list):
        raw_accounts = []
        config["accounts"] = raw_accounts

    new_entry = {
        "name": account_name.strip(),
        "profile_dir": f"./ms_profile/{safe_name}",
        "goal_name": default_goal_name,
        "goal_points": default_goal_points,
    }
    raw_accounts.append(new_entry)
    try:
        config_path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
        logger.info("Added new account '%s' to %s.", account_name, config_path)
    except Exception as exc:
        logger.warning("Could not persist new account to %s: %s", config_path, exc)

    return load_accounts(config)[-1]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    setup_logging()
    config = load_config(args.config)
    all_accounts = load_accounts(config)
    headless_override = False if args.headed else None

    if args.list_accounts:
        print(f"Configured accounts ({len(all_accounts)}):")
        for acc in all_accounts:
            state = "enabled" if acc.enabled else "disabled"
            print(f"  - {acc.name} [{state}] | Goal: {acc.goal_name} ({acc.goal_points:,} pts) | Profile: {acc.profile_dir}")
        return 0

    try:
        target_accounts = select_accounts(
            all_accounts,
            account_name=args.account,
            run_all=args.all,
            for_login=args.login,
        )
    except ValueError as exc:
        if args.login and args.account:
            new_profile = register_account_in_config(config, args.config, args.account)
            target_accounts = [new_profile]
        else:
            logger.error("%s", exc)
            return 2

    if args.only_incomplete and not args.login:
        before_count = len(target_accounts)
        target_accounts = filter_incomplete_cap_accounts(target_accounts)
        if not target_accounts:
            logger.info("All %d enabled account(s) have already met today's daily cap!", before_count)
            return 0
        logger.info(
            "Filtered to %d/%d incomplete-cap account(s): %s",
            len(target_accounts),
            before_count,
            ", ".join(a.name for a in target_accounts),
        )

    if args.login:
        account = target_accounts[0]
        logger.info("Starting login flow for account '%s'...", account.name)
        run_login_flow(profile_dir=account.profile_dir, signal_file=args.login_signal_file)
        return 0

    if args.run:
        return run_single_pass(config, target_accounts, headless_override=headless_override)

    if args.mobile_app:
        adb_mode = str(config.get("mobile_adb_mode", "phone")).strip().lower()
        if adb_mode == "phone" and (args.all or not args.account):
            # Single phone with Bing Switch Account: loop through all saved accounts on the phone
            res = run_mobile_app_tasks(
                mode="phone",
                adb_target=str(config.get("mobile_adb_target", "")),
                bluestacks_dir=str(config.get("bluestacks_dir", DEFAULT_CONFIG["bluestacks_dir"])),
                read_articles=int(config.get("mobile_read_articles", 10)),
                switch_all_saved_accounts=True,
            )
            return 0 if res.success else 1

        exit_code = 0
        for acc in target_accounts:
            res = run_mobile_app_tasks(
                mode=adb_mode,
                adb_target=str(config.get("mobile_adb_target", "")),
                bluestacks_dir=str(config.get("bluestacks_dir", DEFAULT_CONFIG["bluestacks_dir"])),
                instance=acc.bluestacks_instance,
                adb_port=acc.bluestacks_adb_port,
                read_articles=int(config.get("mobile_read_articles", 10)),
                close_after_run=bool(config.get("bluestacks_close_after_run", False)),
                account_name=acc.name,
            )
            if not res.success:
                exit_code = 1
        return exit_code

    if args.referral_search:
        return run_referral_search_loop(config, target_accounts, headless_override=headless_override)

    if args.sync:
        return sync_accounts_status(config, target_accounts, headless_override=headless_override)

    if args.welcome_quest:
        return run_welcome_quest_accounts(
            config,
            target_accounts,
            headless_override=headless_override,
            referred_only=(args.all and not args.account),
        )

    if args.daemon:
        run_daemon(config, target_accounts, headless_override=headless_override)
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
