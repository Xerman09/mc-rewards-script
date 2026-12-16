"""BlueStacks 5 + ADB automation for Bing Mobile App Check-in and Read to Earn."""

from __future__ import annotations

import logging
import random
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_BLUESTACKS_DIR = Path(r"C:\Program Files\BlueStacks_nxt")
BLUESTACKS_CONF_PATH = Path(r"C:\ProgramData\BlueStacks_nxt\bluestacks.conf")

BING_PACKAGES = (
    "com.microsoft.bing",
    "com.microsoft.amp.apps.bingnews",
)

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


@dataclass
class MobileAppResult:
    """Result of a BlueStacks Bing Mobile App automation run."""

    success: bool = False
    checkin_attempted: bool = False
    articles_read: int = 0
    error: str = ""


def _run_adb(
    adb_exe: Path,
    args: list[str],
    *,
    serial: str | None = None,
    timeout: int = 20,
) -> subprocess.CompletedProcess[str]:
    cmd = [str(adb_exe)]
    if serial:
        cmd.extend(["-s", serial])
    cmd.extend(args)
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=flags,
    )


def detect_adb_port(instance: str, fallback_port: int = 5555) -> int:
    """Read the configured ADB port for a BlueStacks instance from bluestacks.conf."""
    if not BLUESTACKS_CONF_PATH.exists():
        return fallback_port
    try:
        key = f'bst.instance.{instance}.status.adb_port="'
        for line in BLUESTACKS_CONF_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.startswith(key):
                val = line.split("=", 1)[1].strip().strip('"')
                if val.isdigit():
                    return int(val)
    except Exception as exc:
        logger.debug("Could not read bluestacks.conf: %s", exc)
    return fallback_port


def _is_device_online(adb_exe: Path, serial: str) -> bool:
    try:
        res = _run_adb(adb_exe, ["devices"], timeout=8)
        for line in res.stdout.splitlines():
            if line.startswith(serial) and "\tdevice" in line:
                return True
    except Exception:
        pass
    return False


def ensure_bluestacks_running(
    bluestacks_dir: Path,
    instance: str,
    adb_port: int,
    boot_timeout_sec: int = 120,
) -> tuple[bool, str, str]:
    """Ensure BlueStacks 5 instance is launched, ADB connected, and Android fully booted.

    Returns (ok, serial, error_message).
    """
    player_exe = bluestacks_dir / "HD-Player.exe"
    adb_exe = bluestacks_dir / "HD-Adb.exe"

    if not player_exe.exists() or not adb_exe.exists():
        return (
            False,
            "",
            f"BlueStacks 5 not found in {bluestacks_dir}. "
            "Install BlueStacks 5 first (installer is in your Downloads folder), "
            "enable ADB in BlueStacks Settings -> Advanced, and install Microsoft Bing.",
        )

    resolved_port = detect_adb_port(instance, fallback_port=adb_port)
    serial = f"127.0.0.1:{resolved_port}"

    # Try connecting first in case BlueStacks is already running
    _run_adb(adb_exe, ["connect", serial], timeout=8)
    if not _is_device_online(adb_exe, serial):
        logger.info("Launching BlueStacks 5 instance '%s'...", instance)
        subprocess.Popen(
            [str(player_exe), "--instance", instance],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    deadline = time.time() + boot_timeout_sec
    while time.time() < deadline:
        # Re-check port in case BlueStacks updated bluestacks.conf during startup
        current_port = detect_adb_port(instance, fallback_port=resolved_port)
        serial = f"127.0.0.1:{current_port}"
        _run_adb(adb_exe, ["connect", serial], timeout=8)
        if _is_device_online(adb_exe, serial):
            boot = _run_adb(adb_exe, ["shell", "getprop", "sys.boot_completed"], serial=serial, timeout=8)
            if boot.stdout.strip() == "1":
                logger.info("BlueStacks instance '%s' is booted and connected on %s.", instance, serial)
                time.sleep(2.5)
                return True, serial, ""
        time.sleep(3.0)

    return (
        False,
        serial,
        f"Timed out waiting for BlueStacks ADB on {serial}. "
        "Make sure 'Enable Android Debug Bridge (ADB)' is turned ON in BlueStacks Settings -> Advanced.",
    )


def _find_bing_package(adb_exe: Path, serial: str) -> str | None:
    res = _run_adb(adb_exe, ["shell", "pm", "list", "packages", "microsoft"], serial=serial, timeout=12)
    installed = res.stdout.lower()
    for pkg in BING_PACKAGES:
        if f"package:{pkg}" in installed:
            return pkg
    return None


def _dump_ui_nodes(adb_exe: Path, serial: str) -> list[dict[str, object]]:
    """Dump the Android UI hierarchy and return clickable/labeled nodes with center coordinates."""
    _run_adb(adb_exe, ["shell", "uiautomator", "dump", "/sdcard/mc_ui.xml"], serial=serial, timeout=15)
    res = _run_adb(adb_exe, ["shell", "cat", "/sdcard/mc_ui.xml"], serial=serial, timeout=12)
    xml_text = res.stdout.strip()
    if not xml_text.startswith("<?xml") and "<hierarchy" not in xml_text:
        return []

    start_idx = xml_text.find("<hierarchy")
    if start_idx > 0:
        xml_text = xml_text[start_idx:]

    nodes: list[dict[str, object]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []

    for el in root.iter("node"):
        bounds_str = el.attrib.get("bounds", "")
        match = BOUNDS_RE.match(bounds_str)
        if not match:
            continue
        x1, y1, x2, y2 = (int(g) for g in match.groups())
        if x2 <= x1 or y2 <= y1:
            continue
        nodes.append(
            {
                "text": (el.attrib.get("text") or "").strip(),
                "desc": (el.attrib.get("content-desc") or "").strip(),
                "res_id": (el.attrib.get("resource-id") or "").strip(),
                "clickable": el.attrib.get("clickable") == "true",
                "cx": (x1 + x2) // 2,
                "cy": (y1 + y2) // 2,
                "x1": x1,
                "y1": y1,
                "x2": x2,
                "y2": y2,
            }
        )
    return nodes


def _tap(adb_exe: Path, serial: str, x: int, y: int) -> None:
    _run_adb(adb_exe, ["shell", "input", "tap", str(x), str(y)], serial=serial, timeout=8)


def _swipe(adb_exe: Path, serial: str, x1: int, y1: int, x2: int, y2: int, duration_ms: int = 350) -> None:
    _run_adb(
        adb_exe,
        ["shell", "input", "swipe", str(x1), str(y1), str(x2), str(y2), str(duration_ms)],
        serial=serial,
        timeout=10,
    )


def _back(adb_exe: Path, serial: str) -> None:
    _run_adb(adb_exe, ["shell", "input", "keyevent", "4"], serial=serial, timeout=8)


def _tap_matching_node(
    adb_exe: Path,
    serial: str,
    patterns: tuple[str, ...],
    *,
    exclude: tuple[str, ...] = (),
) -> str | None:
    """Find the first UI node whose text or content-desc matches any pattern and tap it."""
    nodes = _dump_ui_nodes(adb_exe, serial)
    for pat in patterns:
        regex = re.compile(pat, re.IGNORECASE)
        for node in nodes:
            combined = f"{node['text']} {node['desc']}".strip()
            if not combined:
                continue
            if any(re.search(ex, combined, re.IGNORECASE) for ex in exclude):
                continue
            if regex.search(combined):
                _tap(adb_exe, serial, int(node["cx"]), int(node["cy"]))
                return combined
    return None


def _get_screen_size(adb_exe: Path, serial: str) -> tuple[int, int]:
    res = _run_adb(adb_exe, ["shell", "wm", "size"], serial=serial, timeout=8)
    m = re.search(r"(\d+)x(\d+)", res.stdout)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 900, 1600


def _perform_daily_checkin(adb_exe: Path, serial: str) -> bool:
    """Open Rewards inside Bing Mobile App and tap the Daily Check-in button."""
    # Dismiss any optional popups
    _tap_matching_node(adb_exe, serial, (r"^Not now$", r"^Skip$", r"^Maybe later$", r"^Close$"))
    time.sleep(1.0)

    # Open Rewards section (either direct Rewards button or Apps -> Rewards)
    opened = _tap_matching_node(adb_exe, serial, (r"\bRewards\b", r"Rewards balance", r"Microsoft Rewards"))
    if not opened:
        if _tap_matching_node(adb_exe, serial, (r"^Apps$", r"All apps")):
            time.sleep(2.0)
            opened = _tap_matching_node(adb_exe, serial, (r"\bRewards\b", r"Microsoft Rewards"))

    if not opened:
        logger.warning("Could not locate Rewards tab in Bing app automatically.")
        return False

    logger.info("Opened Rewards in Bing app (%s). Looking for Daily Check-in...", opened[:50])
    time.sleep(3.5)

    w, h = _get_screen_size(adb_exe, serial)
    for attempt in range(4):
        hit = _tap_matching_node(
            adb_exe,
            serial,
            (
                r"Check[\s-]?in\s+to\s+earn",
                r"Daily\s+check[\s-]?in",
                r"^Check[\s-]?in$",
                r"Tap\s+to\s+check[\s-]?in",
                r"^Claim$",
            ),
            exclude=(r"Checked\s+in", r"Completed"),
        )
        if hit:
            logger.info("Tapped Bing Mobile App Check-in (%s)!", hit[:60])
            time.sleep(random.uniform(4.0, 6.0))
            return True
        if attempt < 3:
            _swipe(adb_exe, serial, w // 2, int(h * 0.72), w // 2, int(h * 0.32), 400)
            time.sleep(1.5)

    logger.info("No pending Check-in button found (may already be checked in for today).")
    return False


def _perform_read_to_earn(adb_exe: Path, serial: str, articles_target: int = 10) -> int:
    """Scroll the Bing app news feed and open articles to collect Read to Earn (+30 pts/day)."""
    if articles_target <= 0:
        return 0

    # Return to Bing Home / News feed
    for _ in range(2):
        if _tap_matching_node(adb_exe, serial, (r"^Home$", r"^News$", r"^Discover$")):
            break
        _back(adb_exe, serial)
        time.sleep(1.2)
    time.sleep(2.5)

    w, h = _get_screen_size(adb_exe, serial)
    read_count = 0

    # Scroll past the top search bar into the news feed
    _swipe(adb_exe, serial, w // 2, int(h * 0.75), w // 2, int(h * 0.25), 400)
    time.sleep(1.5)

    for idx in range(articles_target):
        logger.info("[Mobile App Read-to-Earn %d/%d] Opening news article...", idx + 1, articles_target)
        # Tap near the center of the news card area
        tap_x = int(w * random.uniform(0.35, 0.65))
        tap_y = int(h * random.uniform(0.38, 0.56))
        _tap(adb_exe, serial, tap_x, tap_y)
        time.sleep(random.uniform(2.5, 4.0))

        # Scroll inside the article to simulate organic reading
        for _ in range(2):
            _swipe(adb_exe, serial, w // 2, int(h * 0.72), w // 2, int(h * 0.30), 380)
            time.sleep(random.uniform(1.8, 3.2))

        read_count += 1
        _back(adb_exe, serial)
        time.sleep(random.uniform(1.5, 2.5))

        # Scroll down to the next article in the feed
        _swipe(adb_exe, serial, w // 2, int(h * 0.78), w // 2, int(h * 0.22), 420)
        time.sleep(random.uniform(1.2, 2.2))

    logger.info("Completed %d/%d Read-to-Earn news article reads in Bing Mobile App.", read_count, articles_target)
    return read_count


def run_mobile_app_tasks(
    *,
    bluestacks_dir: str | Path = DEFAULT_BLUESTACKS_DIR,
    instance: str = "Pie64",
    adb_port: int = 5555,
    read_articles: int = 10,
    close_after_run: bool = False,
    account_name: str = "",
) -> MobileAppResult:
    """Launch BlueStacks 5, open Microsoft Bing app, tap Check-in, and complete Read to Earn."""
    prefix = f"[{account_name}] " if account_name else ""
    bs_dir = Path(bluestacks_dir)
    adb_exe = bs_dir / "HD-Adb.exe"

    ok, serial, err = ensure_bluestacks_running(bs_dir, instance=instance, adb_port=adb_port)
    if not ok:
        logger.warning("%s%s", prefix, err)
        return MobileAppResult(success=False, error=err)

    pkg = _find_bing_package(adb_exe, serial)
    if not pkg:
        msg = (
            "Microsoft Bing app is not installed inside BlueStacks. "
            "Open Google Play inside BlueStacks, install 'Microsoft Bing', and sign in once."
        )
        logger.warning("%s%s", prefix, msg)
        return MobileAppResult(success=False, error=msg)

    logger.info("%sLaunching %s inside BlueStacks (%s)...", prefix, pkg, serial)
    _run_adb(adb_exe, ["shell", "am", "force-stop", pkg], serial=serial, timeout=10)
    time.sleep(1.0)
    _run_adb(
        adb_exe,
        ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"],
        serial=serial,
        timeout=15,
    )
    time.sleep(6.0)

    checkin_ok = _perform_daily_checkin(adb_exe, serial)
    articles_read = _perform_read_to_earn(adb_exe, serial, articles_target=read_articles)

    if close_after_run:
        logger.info("%sClosing BlueStacks instance '%s'...", prefix, instance)
        flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        subprocess.run(
            ["taskkill", "/IM", "HD-Player.exe", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )

    return MobileAppResult(
        success=True,
        checkin_attempted=checkin_ok,
        articles_read=articles_read,
    )
