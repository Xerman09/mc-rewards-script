"""Local web GUI for the Microsoft Rewards agent.

Run:  python gui.py      -> opens http://127.0.0.1:8765

The GUI never automates anything itself: it edits config.json and launches
`src/main.py` as subprocesses (run / daemon / login), streaming their output.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
import webbrowser
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_PATH = PROJECT_ROOT / "config.json"
GUI_DIR = PROJECT_ROOT / "gui"
LOGS_DIR = PROJECT_ROOT / "logs"
MAIN_SCRIPT = PROJECT_ROOT / "src" / "main.py"
HOST = "127.0.0.1"
PORT = int(os.environ.get("MC_REWARDS_GUI_PORT", "8765"))

SETTINGS_KEYS = {
    "headless": bool,
    "use_mobile_emulation": bool,
    "enable_bluestacks_mobile_app": bool,
    "mobile_adb_mode": str,
    "mobile_adb_target": str,
    "bluestacks_dir": str,
    "bluestacks_instance": str,
    "bluestacks_adb_port": int,
    "mobile_read_articles": int,
    "bluestacks_close_after_run": bool,
    "goal_name": str,
    "goal_points": int,
    "batch_size_desktop": int,
    "batch_size_mobile": int,
    "referral_daily_searches": int,
    "cooldown_minutes": float,
    "cooldown_jitter_minutes": float,
    "account_delay_min_sec": float,
    "account_delay_max_sec": float,
    "organic_click_chance": float,
    "min_delay_sec": float,
    "max_delay_sec": float,
    "llm_api_key": str,
}

CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
}


def sanitize_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", name.strip()).strip("_")
    return cleaned or "default"


# --------------------------------------------------------------------------- #
# Config helpers
# --------------------------------------------------------------------------- #
_config_lock = threading.Lock()


def read_config() -> dict[str, Any]:
    for attempt in range(3):
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            if attempt < 2:
                time.sleep(0.05)
    return {}


def write_config(config: dict[str, Any]) -> None:
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(CONFIG_PATH)


def get_accounts(config: dict[str, Any]) -> list[dict[str, Any]]:
    accounts = config.get("accounts")
    if not isinstance(accounts, list):
        accounts = []
        config["accounts"] = accounts
    return accounts


def read_account_status(name: str) -> dict[str, Any] | None:
    path = LOGS_DIR / sanitize_name(name) / "status.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def read_daily_searches_today(name: str) -> int:
    from datetime import date

    path = LOGS_DIR / sanitize_name(name) / "daily_searches.json"
    if not path.exists():
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("date") == date.today().isoformat():
            return max(0, int(data.get("completed_searches", 0)))
    except Exception:
        pass
    return 0


def read_account_history(name: str) -> list[dict[str, Any]]:
    path = LOGS_DIR / sanitize_name(name) / "goal_history.json"
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict) and row.get("date")]
    except Exception:
        pass
    return []


# --------------------------------------------------------------------------- #
# Process manager (one job + one login at a time; profiles are file-locked)
# --------------------------------------------------------------------------- #
class ProcessManager:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.logs: deque[tuple[int, str]] = deque(maxlen=3000)
        self.log_seq = 0
        self.job: subprocess.Popen | None = None
        self.job_info: dict[str, Any] = {}
        self.mobile_job: subprocess.Popen | None = None
        self.mobile_job_info: dict[str, Any] = {}
        self.login: subprocess.Popen | None = None
        self.login_account: str | None = None

    # ---- logging -------------------------------------------------------- #
    def add_log(self, line: str) -> None:
        with self.lock:
            self.log_seq += 1
            self.logs.append((self.log_seq, line.rstrip("\r\n")))

    def logs_after(self, seq: int) -> list[tuple[int, str]]:
        with self.lock:
            return [item for item in self.logs if item[0] > seq]

    def _pump(self, proc: subprocess.Popen, on_exit) -> None:
        assert proc.stdout is not None
        for raw in iter(proc.stdout.readline, ""):
            if raw:
                self.add_log(raw)
        proc.wait()
        on_exit(proc.returncode)

    def _spawn(self, args: list[str]) -> subprocess.Popen:
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        return subprocess.Popen(
            [sys.executable, str(MAIN_SCRIPT), *args],
            cwd=str(PROJECT_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=flags,
        )

    @staticmethod
    def _kill_tree(proc: subprocess.Popen) -> None:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        else:
            proc.terminate()

    # ---- jobs ----------------------------------------------------------- #
    def job_running(self) -> bool:
        return self.job is not None and self.job.poll() is None

    def mobile_job_running(self) -> bool:
        return self.mobile_job is not None and self.mobile_job.poll() is None

    def login_running(self) -> bool:
        return self.login is not None and self.login.poll() is None

    def start_job(self, mode: str, account: str | None, headed: bool = False) -> str | None:
        if mode not in ("run", "daemon", "mobile-app", "referral-search", "sync", "finish-caps", "welcome-quest"):
            return "Invalid mode."

        is_mobile = mode == "mobile-app"
        if is_mobile:
            if self.mobile_job_running():
                return "Mobile App job is already running. Stop it first."
        else:
            if self.job_running():
                return "A web job is already running. Stop it first."
            if self.login_running():
                return "Finish the current sign-in first."

        if mode == "finish-caps":
            args = ["--daemon", "--all", "--only-incomplete"]
            target = "incomplete-cap accounts"
        else:
            args = [f"--{mode}"]
            args += ["--account", account] if account else ["--all"]
            target = account or "all accounts"
        if headed and not is_mobile:
            args.append("--headed")
        self.add_log(f"[GUI] Starting {mode.upper()} for {target}...")
        proc = self._spawn(args)
        info = {"mode": mode, "account": account, "started_at": time.time(), "pid": proc.pid}
        if is_mobile:
            self.mobile_job = proc
            self.mobile_job_info = info
        else:
            self.job = proc
            self.job_info = info

        def on_exit(code: int) -> None:
            self.add_log(f"[GUI] {mode.upper()} finished (exit code {code}).")

        threading.Thread(target=self._pump, args=(proc, on_exit), daemon=True).start()
        return None

    def stop_job(self, target: str = "all") -> None:
        if target in ("all", "web") and self.job_running() and self.job is not None:
            self.add_log("[GUI] Stopping web job...")
            self._kill_tree(self.job)
        if target in ("all", "mobile") and self.mobile_job_running() and self.mobile_job is not None:
            self.add_log("[GUI] Stopping mobile app job...")
            self._kill_tree(self.mobile_job)

    # ---- login ---------------------------------------------------------- #
    def signal_path(self, account: str) -> Path:
        return LOGS_DIR / sanitize_name(account) / "login.done"

    def start_login(self, account: str) -> str | None:
        if self.login_running():
            return f"Already signing in to '{self.login_account}'."
        if self.job_running():
            return "Stop the running job before signing in."
        signal = self.signal_path(account)
        signal.parent.mkdir(parents=True, exist_ok=True)
        signal.unlink(missing_ok=True)
        self.add_log(f"[GUI] Opening sign-in browser for '{account}'...")
        proc = self._spawn(["--account", account, "--login", "--login-signal-file", str(signal)])
        self.login = proc
        self.login_account = account

        def on_exit(code: int) -> None:
            self.add_log(f"[GUI] Sign-in window for '{account}' closed (exit code {code}).")
            self.login_account = None

        threading.Thread(target=self._pump, args=(proc, on_exit), daemon=True).start()
        return None

    def finish_login(self) -> str | None:
        if not self.login_running() or not self.login_account:
            return "No sign-in in progress."
        self.signal_path(self.login_account).touch()
        return None

    def cancel_login(self) -> None:
        if self.login_running() and self.login is not None:
            self._kill_tree(self.login)

    def shutdown(self) -> None:
        for proc in (self.job, self.mobile_job, self.login):
            if proc is not None:
                self._kill_tree(proc)

    def state(self) -> dict[str, Any]:
        running = self.job_running()
        mob_running = self.mobile_job_running()
        return {
            "job": {"running": running, **(self.job_info if running else {})},
            "mobile_job": {"running": mob_running, **(self.mobile_job_info if mob_running else {})},
            "login": {"running": self.login_running(), "account": self.login_account},
        }


manager = ProcessManager()


# --------------------------------------------------------------------------- #
# HTTP handler
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "MCRewardsGUI/1.0"

    def log_message(self, *_args: Any) -> None:  # silence default access log
        pass

    # ---- helpers -------------------------------------------------------- #
    def _json(self, data: Any, status: int = 200) -> None:
        body = json.dumps(data, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"ok": False, "error": message}, status)

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _static(self, rel: str) -> None:
        path = (GUI_DIR / rel).resolve()
        if GUI_DIR.resolve() not in path.parents or not path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", CONTENT_TYPES.get(path.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    # ---- routes --------------------------------------------------------- #
    def do_GET(self) -> None:  # noqa: N802
        route = self.path.split("?", 1)[0]
        if route in ("/", "/index.html"):
            return self._static("index.html")
        if route.startswith("/static/"):
            return self._static(route[len("/static/"):])
        if route == "/api/state":
            return self._json(self._build_state())
        if route == "/api/history":
            return self._json(self._build_history())
        if route == "/api/logs":
            return self._stream_logs()
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        route = self.path.split("?", 1)[0]
        body = self._body()
        handlers = {
            "/api/accounts/add": self._add_account,
            "/api/accounts/rename": self._rename_account,
            "/api/accounts/remove": self._remove_account,
            "/api/accounts/toggle": self._toggle_account,
            "/api/accounts/mobile": self._toggle_mobile,
            "/api/accounts/goal": self._update_goal,
            "/api/accounts/referral": self._update_referral,
            "/api/settings": self._save_settings,
            "/api/run": self._start_job,
            "/api/stop": self._stop_job,
            "/api/login/start": self._login_start,
            "/api/login/done": self._login_done,
            "/api/login/cancel": self._login_cancel,
            "/api/logs/clear": self._clear_logs,
        }
        fn = handlers.get(route)
        if fn is None:
            return self._error("Unknown endpoint", 404)
        try:
            fn(body)
        except Exception as exc:  # pragma: no cover - defensive
            self._error(f"Server error: {exc}", 500)

    # ---- state ---------------------------------------------------------- #
    def _build_state(self) -> dict[str, Any]:
        config = read_config()
        accounts = []
        for acc in get_accounts(config):
            name = str(acc.get("name", ""))
            profile = acc.get("profile_dir") or f"./ms_profile/{sanitize_name(name)}"
            profile_path = (PROJECT_ROOT / profile).resolve() if not Path(profile).is_absolute() else Path(profile)
            accounts.append(
                {
                    "name": name,
                    "enabled": bool(acc.get("enabled", True)),
                    "on_mobile": bool(acc.get("on_mobile", False)),
                    "goal_name": acc.get("goal_name", config.get("goal_name", "")),
                    "goal_points": int(acc.get("goal_points", config.get("goal_points", 11965))),
                    "referred_by": str(acc.get("referred_by", "") or "").strip(),
                    "referral_daily_searches": int(
                        acc.get("referral_daily_searches", config.get("referral_daily_searches", 20))
                    ),
                    "referral_searches_today": read_daily_searches_today(name),
                    "has_profile": (profile_path / "Default").exists(),
                    "status": read_account_status(name),
                }
            )
        settings = {k: config.get(k) for k in SETTINGS_KEYS}
        return {"accounts": accounts, "settings": settings, **manager.state()}

    def _build_history(self) -> dict[str, Any]:
        config = read_config()
        by_account: dict[str, list[dict[str, Any]]] = {}
        days_map: dict[str, dict[str, Any]] = {}

        for acc in get_accounts(config):
            name = str(acc.get("name", ""))
            rows = read_account_history(name)
            cleaned: list[dict[str, Any]] = []
            for r in rows:
                d = str(r.get("date", "")).strip()
                if not d:
                    continue
                earned = int(r.get("points_earned_today", 0) or 0)
                total = int(r.get("total_points", 0) or 0)
                tier = str(r.get("tier", "Member") or "Member")
                updated_at = str(r.get("updated_at", "") or "")
                entry = {
                    "date": d,
                    "earned": earned,
                    "total": total,
                    "tier": tier,
                    "updated_at": updated_at,
                }
                cleaned.append(entry)

                day_bucket = days_map.setdefault(
                    d,
                    {"date": d, "earned": 0, "total": 0, "accounts": []},
                )
                day_bucket["earned"] += earned
                day_bucket["total"] += total
                day_bucket["accounts"].append(
                    {
                        "name": name,
                        "earned": earned,
                        "total": total,
                        "tier": tier,
                        "updated_at": updated_at,
                    }
                )

            cleaned.sort(key=lambda x: x["date"], reverse=True)
            by_account[name] = cleaned

        days = sorted(days_map.values(), key=lambda x: x["date"], reverse=True)
        for day in days:
            day["accounts"].sort(key=lambda x: x["earned"], reverse=True)
            day["accounts_count"] = len(day["accounts"])

        return {"days": days, "by_account": by_account}

    # ---- accounts ------------------------------------------------------- #
    def _add_account(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        if not name or not re.fullmatch(r"[A-Za-z0-9 _.\-@+]{1,80}", name):
            return self._error("Use 1-80 letters, numbers, spaces, or _ . - @ +")
        with _config_lock:
            config = read_config()
            accounts = get_accounts(config)
            if any(str(a.get("name", "")).lower() == name.lower() for a in accounts):
                return self._error(f"Account '{name}' already exists.")
            accounts.append(
                {
                    "name": name,
                    "profile_dir": f"./ms_profile/{sanitize_name(name)}",
                    "goal_name": config.get("goal_name", "PHP 500 Puregold Gift Card"),
                    "goal_points": int(config.get("goal_points", 11965)),
                }
            )
            write_config(config)
        manager.add_log(f"[GUI] Added account '{name}'.")
        self._json({"ok": True})

    def _rename_account(self, body: dict[str, Any]) -> None:
        if manager.job_running() or manager.login_running():
            return self._error("Stop the current job/sign-in before renaming a profile.", 409)
        old_name = str(body.get("old_name", "")).strip()
        new_name = str(body.get("new_name", "")).strip()
        if not old_name or not new_name:
            return self._error("Both old and new profile names are required.")
        if not re.fullmatch(r"[A-Za-z0-9 _.\-@+]{1,80}", new_name):
            return self._error("Use 1-80 letters, numbers, spaces, or _ . - @ +")

        with _config_lock:
            config = read_config()
            accounts = get_accounts(config)
            target = None
            for acc in accounts:
                if str(acc.get("name", "")).lower() == old_name.lower():
                    target = acc
                    break
            if target is None:
                return self._error("Account not found.", 404)

            if old_name.lower() != new_name.lower() and any(
                str(a.get("name", "")).lower() == new_name.lower() for a in accounts
            ):
                return self._error(f"Account '{new_name}' already exists.")

            # Preserve existing profile_dir so saved login cookies remain intact
            if not target.get("profile_dir"):
                target["profile_dir"] = f"./ms_profile/{sanitize_name(old_name)}"
            target["name"] = new_name
            write_config(config)

        # Migrate logs/<old> -> logs/<new> so status & goal history stay attached
        old_log_dir = LOGS_DIR / sanitize_name(old_name)
        new_log_dir = LOGS_DIR / sanitize_name(new_name)
        if old_log_dir != new_log_dir and old_log_dir.exists() and not new_log_dir.exists():
            try:
                old_log_dir.rename(new_log_dir)
            except Exception as exc:
                manager.add_log(f"[GUI] Note: could not move log folder ({exc}).")

        manager.add_log(f"[GUI] Renamed profile '{old_name}' -> '{new_name}'.")
        self._json({"ok": True})

    def _remove_account(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        with _config_lock:
            config = read_config()
            accounts = get_accounts(config)
            remaining = [a for a in accounts if str(a.get("name", "")).lower() != name.lower()]
            if len(remaining) == len(accounts):
                return self._error("Account not found.", 404)
            config["accounts"] = remaining
            write_config(config)
        manager.add_log(f"[GUI] Removed account '{name}' (browser profile folder kept on disk).")
        self._json({"ok": True})

    def _toggle_account(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        with _config_lock:
            config = read_config()
            for acc in get_accounts(config):
                if str(acc.get("name", "")).lower() == name.lower():
                    acc["enabled"] = not bool(acc.get("enabled", True))
                    write_config(config)
                    return self._json({"ok": True, "enabled": acc["enabled"]})
        self._error("Account not found.", 404)

    def _toggle_mobile(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        with _config_lock:
            config = read_config()
            for acc in get_accounts(config):
                if str(acc.get("name", "")).lower() == name.lower():
                    acc["on_mobile"] = not bool(acc.get("on_mobile", False))
                    write_config(config)
                    state_txt = "added on mobile phone" if acc["on_mobile"] else "removed from mobile phone"
                    manager.add_log(f"[GUI] Marked '{name}' as {state_txt}.")
                    return self._json({"ok": True, "on_mobile": acc["on_mobile"]})
        self._error("Account not found.", 404)

    def _update_goal(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        try:
            points = int(body.get("goal_points"))
        except (TypeError, ValueError):
            return self._error("Goal points must be a number.")
        with _config_lock:
            config = read_config()
            for acc in get_accounts(config):
                if str(acc.get("name", "")).lower() == name.lower():
                    acc["goal_points"] = max(1, points)
                    if body.get("goal_name"):
                        acc["goal_name"] = str(body["goal_name"])[:80]
                    write_config(config)
                    return self._json({"ok": True})
        self._error("Account not found.", 404)

    def _update_referral(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        referred_by = str(body.get("referred_by", "") or "").strip()
        if referred_by and referred_by.lower() == name.lower():
            return self._error("An account cannot be referred by itself.")
        raw_target = body.get("referral_daily_searches")
        with _config_lock:
            config = read_config()
            default_target = int(config.get("referral_daily_searches", 20))
            try:
                target = int(raw_target) if raw_target not in (None, "") else default_target
            except (TypeError, ValueError):
                return self._error("Daily referral searches must be a number.")
            for acc in get_accounts(config):
                if str(acc.get("name", "")).lower() == name.lower():
                    acc["referred_by"] = referred_by
                    acc["referral_daily_searches"] = max(0, min(target, 200))
                    write_config(config)
                    if referred_by:
                        manager.add_log(
                            f"[GUI] Tagged '{name}' as referred by '{referred_by}' "
                            f"({acc['referral_daily_searches']} searches/day)."
                        )
                    else:
                        manager.add_log(f"[GUI] Cleared referral tag on '{name}'.")
                    return self._json({"ok": True})
        self._error("Account not found.", 404)

    # ---- settings ------------------------------------------------------- #
    def _save_settings(self, body: dict[str, Any]) -> None:
        with _config_lock:
            config = read_config()
            for key, caster in SETTINGS_KEYS.items():
                if key not in body:
                    continue
                value = body[key]
                try:
                    if caster is bool:
                        config[key] = bool(value)
                    elif caster is int:
                        config[key] = int(float(value))
                    elif caster is float:
                        num = float(value)
                        config[key] = int(num) if num.is_integer() else num
                    else:
                        config[key] = str(value)
                except (TypeError, ValueError):
                    return self._error(f"Invalid value for {key}.")
            write_config(config)
        manager.add_log("[GUI] Settings saved.")
        self._json({"ok": True})

    # ---- jobs & login --------------------------------------------------- #
    def _start_job(self, body: dict[str, Any]) -> None:
        account = body.get("account") or None
        err = manager.start_job(str(body.get("mode", "run")), account, bool(body.get("headed")))
        return self._error(err, 409) if err else self._json({"ok": True})

    def _stop_job(self, body: dict[str, Any]) -> None:
        manager.stop_job(str(body.get("target", "all")))
        self._json({"ok": True})

    def _login_start(self, body: dict[str, Any]) -> None:
        name = str(body.get("name", "")).strip()
        if not name:
            return self._error("Account name required.")
        err = manager.start_login(name)
        return self._error(err, 409) if err else self._json({"ok": True})

    def _login_done(self, _body: dict[str, Any]) -> None:
        err = manager.finish_login()
        return self._error(err, 409) if err else self._json({"ok": True})

    def _login_cancel(self, _body: dict[str, Any]) -> None:
        manager.cancel_login()
        self._json({"ok": True})

    def _clear_logs(self, _body: dict[str, Any]) -> None:
        with manager.lock:
            manager.logs.clear()
        self._json({"ok": True})

    # ---- SSE log stream ------------------------------------------------- #
    def _stream_logs(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        last = 0
        try:
            last_id = self.headers.get("Last-Event-ID")
            last = int(last_id) if last_id else 0
        except ValueError:
            last = 0
        idle = 0.0
        try:
            while True:
                items = manager.logs_after(last)
                for seq, line in items:
                    payload = json.dumps({"line": line})
                    self.wfile.write(f"id: {seq}\ndata: {payload}\n\n".encode("utf-8"))
                    last = seq
                if items:
                    self.wfile.flush()
                    idle = 0.0
                else:
                    idle += 0.4
                    if idle >= 5:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        idle = 0.0
                time.sleep(0.4)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            return


def main() -> None:
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    server.daemon_threads = True
    url = f"http://{HOST}:{PORT}/"
    print(f"ATECH MC REWARDS GUI running at {url}  (press Ctrl+C to quit)")
    manager.add_log(f"[GUI] Control panel started at {url}")
    if "--no-browser" not in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        manager.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
