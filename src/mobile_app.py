"""Android ADB automation for Bing Mobile App Check-in & Read to Earn (Real Phone USB/Wi-Fi or BlueStacks 5)."""

from __future__ import annotations

import logging
import os
import random
import re
import shutil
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
    """Result of a Bing Mobile App automation run."""

    success: bool = False
    checkin_attempted: bool = False
    articles_read: int = 0
    serial: str = ""
    error: str = ""


def find_adb_executable(bluestacks_dir: str | Path = DEFAULT_BLUESTACKS_DIR) -> Path | None:
    """Locate adb.exe from PATH, WinGet Platform-Tools, Android SDK, or BlueStacks."""
    on_path = shutil.which("adb")
    if on_path:
        return Path(on_path)

    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates: list[Path] = []
    if local_app.exists():
        # WinGet Google.PlatformTools install locations
        winget_links = local_app / "Microsoft" / "WinGet" / "Links" / "adb.exe"
        candidates.append(winget_links)
        winget_pkgs = local_app / "Microsoft" / "WinGet" / "Packages"
        if winget_pkgs.exists():
            candidates.extend(winget_pkgs.glob("Google.PlatformTools*/platform-tools/adb.exe"))
        candidates.append(local_app / "Android" / "Sdk" / "platform-tools" / "adb.exe")

    candidates.append(Path(bluestacks_dir) / "HD-Adb.exe")

    for path in candidates:
        if path.is_file():
            return path
    return None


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


def list_adb_devices(bluestacks_dir: str | Path = DEFAULT_BLUESTACKS_DIR) -> list[dict[str, str]]:
    """Return connected ADB devices with their serial and status ('device', 'unauthorized', 'offline')."""
    adb_exe = find_adb_executable(bluestacks_dir)
    if not adb_exe:
        return []
    try:
        res = _run_adb(adb_exe, ["devices"], timeout=10)
    except Exception:
        return []

    devices: list[dict[str, str]] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.strip().split("\t")
        if len(parts) >= 2 and parts[0]:
            devices.append({"serial": parts[0].strip(), "state": parts[1].strip()})
    return devices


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


def connect_phone(
    adb_exe: Path,
    adb_target: str = "",
) -> tuple[bool, str, str]:
    """Connect to a real Android phone over USB (auto-detected) or Wi-Fi ADB (`ip:port`)."""
    target = adb_target.strip()
    if target:
        logger.info("Connecting to Android phone via Wi-Fi ADB (%s)...", target)
        _run_adb(adb_exe, ["connect", target], timeout=12)
        time.sleep(1.0)
        if _is_device_online(adb_exe, target):
            return True, target, ""
        return (
            False,
            target,
            f"Could not connect to Android phone at {target}. "
            "Check that Wireless Debugging is ON and the phone is on the same Wi-Fi.",
        )

    # Auto-detect first online USB or already-connected Wi-Fi device
    res = _run_adb(adb_exe, ["devices"], timeout=10)
    unauthorized: list[str] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.strip().split("\t")
        if len(parts) < 2:
            continue
        serial, state = parts[0].strip(), parts[1].strip()
        if state == "device":
            logger.info("Detected connected Android phone: %s", serial)
            return True, serial, ""
        if state == "unauthorized":
            unauthorized.append(serial)

    if unauthorized:
        return (
            False,
            unauthorized[0],
            f"Phone ({unauthorized[0]}) is unauthorized — unlock your phone and tap 'Allow USB debugging'.",
        )

    return (
        False,
        "",
        "No Android phone detected via ADB. Plug in your phone via USB with 'USB debugging' ON "
        "(or set your phone's Wi-Fi ADB IP:PORT in CONFIG).",
    )


def ensure_bluestacks_running(
    bluestacks_dir: Path,
    instance: str,
    adb_port: int,
    boot_timeout_sec: int = 120,
) -> tuple[bool, Path | None, str, str]:
    """Ensure BlueStacks 5 instance is launched, ADB connected, and Android fully booted."""
    player_exe = bluestacks_dir / "HD-Player.exe"
    adb_exe = bluestacks_dir / "HD-Adb.exe"

    if not player_exe.exists() or not adb_exe.exists():
        return (
            False,
            None,
            "",
            f"BlueStacks 5 not found in {bluestacks_dir}. "
            "Switch Mobile ADB Mode to 'phone' in CONFIG to use your real Android phone, "
            "or install BlueStacks 5 first.",
        )

    resolved_port = detect_adb_port(instance, fallback_port=adb_port)
    serial = f"127.0.0.1:{resolved_port}"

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
        current_port = detect_adb_port(instance, fallback_port=resolved_port)
        serial = f"127.0.0.1:{current_port}"
        _run_adb(adb_exe, ["connect", serial], timeout=8)
        if _is_device_online(adb_exe, serial):
            boot = _run_adb(adb_exe, ["shell", "getprop", "sys.boot_completed"], serial=serial, timeout=8)
            if boot.stdout.strip() == "1":
                logger.info("BlueStacks instance '%s' is booted and connected on %s.", instance, serial)
                time.sleep(2.5)
                return True, adb_exe, serial, ""
        time.sleep(3.0)

    return (
        False,
        adb_exe,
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
    """Dump the Android UI hierarchy and return nodes with center coordinates."""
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


def _wake_screen(adb_exe: Path, serial: str) -> None:
    _run_adb(adb_exe, ["shell", "input", "keyevent", "224"], serial=serial, timeout=8)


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
    matches = re.findall(r"(\d+)x(\d+)", res.stdout)
    if matches:
        w, h = matches[-1]
        return int(w), int(h)
    return 1080, 2400


def _perform_daily_checkin(adb_exe: Path, serial: str) -> bool:
    """Open Rewards inside Bing Mobile App and tap the Daily Check-in button."""
    _tap_matching_node(adb_exe, serial, (r"^Not now$", r"^Skip$", r"^Maybe later$", r"^Close$"))
    time.sleep(1.0)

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
    # 1. Try native accessibility node match first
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

    # 2. WebView fallback: Bing's Rewards tab renders the 7-day "Check in" coin row
    # inside a WebView at ~52.8% screen height across x = 12.5%..87.5%.
    logger.info("Tapping Bing WebView 'Check in' 7-day coin row (Day 1..7)...")
    coin_y = int(h * 0.528)
    for x_pct in (0.125, 0.250, 0.375, 0.500, 0.625, 0.750, 0.870):
        _tap(adb_exe, serial, int(w * x_pct), coin_y)
        time.sleep(0.55)

    time.sleep(random.uniform(3.0, 4.5))
    return True


def _find_news_headline_node(
    adb_exe: Path,
    serial: str,
    screen_h: int,
    seen_titles: set[str],
) -> dict[str, object] | None:
    """Find a real news article headline node on Bing Home, skipping Ads and Video/Reels."""
    nodes = _dump_ui_nodes(adb_exe, serial)
    if not nodes:
        return None

    # Collect y-bands that belong to Ads or Video/Reels so we never tap them
    blocked_y: list[int] = []
    for n in nodes:
        txt = f"{n['text']} {n['desc']}".strip()
        if re.search(r"(^|\b)(Ad|Sponsored|Promoted|Reels|Shorts|Watch now|Install)(\b|$)", txt, re.IGNORECASE):
            blocked_y.append(int(n["cy"]))
        elif re.fullmatch(r"\d{1,2}:\d{2}", str(n["text"]).strip()):
            # Video duration badge (e.g. "0:45", "12:10")
            blocked_y.append(int(n["cy"]))

    min_y = int(screen_h * 0.20)
    max_y = int(screen_h * 0.83)

    for n in nodes:
        title = str(n["text"] or "").strip()
        cy = int(n["cy"])
        if len(title) < 28 or cy < min_y or cy > max_y:
            continue
        key = title.lower()
        if key in seen_titles:
            continue
        if re.match(r"^(watch|video|reel|live:|get at least|shop |save )", key):
            continue
        if any(abs(cy - by) < 260 for by in blocked_y):
            continue
        return n
    return None


def _perform_read_to_earn(adb_exe: Path, serial: str, articles_target: int = 10) -> int:
    """Scroll the Bing app news feed and open real news articles (skipping Ads & Reels)."""
    if articles_target <= 0:
        return 0

    for _ in range(3):
        if _tap_matching_node(adb_exe, serial, (r"^Home$", r"^News$", r"^Discover$")):
            break
        _back(adb_exe, serial)
        time.sleep(1.2)
    time.sleep(2.5)

    w, h = _get_screen_size(adb_exe, serial)
    read_count = 0
    seen_titles: set[str] = set()

    # Scroll past the top search bar into the news feed
    _swipe(adb_exe, serial, w // 2, int(h * 0.75), w // 2, int(h * 0.25), 400)
    time.sleep(1.5)

    scroll_attempts = 0
    max_scrolls = articles_target * 3

    while read_count < articles_target and scroll_attempts < max_scrolls:
        scroll_attempts += 1
        node = _find_news_headline_node(adb_exe, serial, h, seen_titles)
        if node is None:
            _swipe(adb_exe, serial, w // 2, int(h * 0.78), w // 2, int(h * 0.24), 400)
            time.sleep(1.3)
            continue

        title = str(node["text"]).strip()
        seen_titles.add(title.lower())
        logger.info(
            "[Mobile App Read-to-Earn %d/%d] Opening news: '%s'",
            read_count + 1,
            articles_target,
            title[:65],
        )
        _tap(adb_exe, serial, int(node["cx"]), int(node["cy"]))
        time.sleep(random.uniform(3.0, 4.5))

        for _ in range(2):
            _swipe(adb_exe, serial, w // 2, int(h * 0.72), w // 2, int(h * 0.30), 380)
            time.sleep(random.uniform(1.8, 3.0))

        read_count += 1
        _back(adb_exe, serial)
        time.sleep(random.uniform(1.5, 2.5))

        # Scroll down to load fresh headlines
        _swipe(adb_exe, serial, w // 2, int(h * 0.76), w // 2, int(h * 0.26), 400)
        time.sleep(random.uniform(1.2, 2.0))

    logger.info("Completed %d/%d Read-to-Earn news article reads in Bing Mobile App.", read_count, articles_target)
    return read_count


def run_mobile_app_tasks(
    *,
    mode: str = "phone",
    adb_target: str = "",
    bluestacks_dir: str | Path = DEFAULT_BLUESTACKS_DIR,
    instance: str = "Pie64",
    adb_port: int = 5555,
    read_articles: int = 10,
    close_after_run: bool = False,
    account_name: str = "",
) -> MobileAppResult:
    """Connect to a real Android phone (USB/Wi-Fi ADB) or BlueStacks 5 and complete Bing Mobile App tasks."""
    prefix = f"[{account_name}] " if account_name else ""
    mode_norm = (mode or "phone").strip().lower()

    if mode_norm == "bluestacks":
        ok, adb_exe, serial, err = ensure_bluestacks_running(
            Path(bluestacks_dir),
            instance=instance,
            adb_port=adb_port,
        )
        if not ok or adb_exe is None:
            logger.warning("%s%s", prefix, err)
            return MobileAppResult(success=False, error=err)
    else:
        adb_exe = find_adb_executable(bluestacks_dir)
        if not adb_exe:
            msg = "Android ADB (adb.exe) not found. Install Google.PlatformTools via winget."
            logger.warning("%s%s", prefix, msg)
            return MobileAppResult(success=False, error=msg)
        ok, serial, err = connect_phone(adb_exe, adb_target=adb_target)
        if not ok:
            logger.warning("%s%s", prefix, err)
            return MobileAppResult(success=False, error=err)

    pkg = _find_bing_package(adb_exe, serial)
    if not pkg:
        msg = (
            f"Microsoft Bing app is not installed on device {serial}. "
            "Install 'Microsoft Bing' from Google Play and sign in once."
        )
        logger.warning("%s%s", prefix, msg)
        return MobileAppResult(success=False, serial=serial, error=msg)

    _wake_screen(adb_exe, serial)
    logger.info("%sLaunching %s on Android device %s...", prefix, pkg, serial)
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

    if mode_norm == "bluestacks" and close_after_run:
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
        serial=serial,
    )
