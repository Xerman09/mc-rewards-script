"""Android ADB automation for Bing Mobile App Check-in & Read to Earn (Real Phone USB/Wi-Fi or BlueStacks 5)."""

from __future__ import annotations

import logging
import os
import random
import re
import shutil
import struct
import subprocess
import time
import xml.etree.ElementTree as ET
import zlib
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
    time.sleep(2.5)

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
        time.sleep(random.uniform(2.5, 3.5))
        return True

    # 2. WebView fallback: Bing's Rewards tab renders the 7-day "Check in" coin row
    # inside a WebView at ~52.8% screen height across x = 12.5%..87.5%.
    logger.info("Tapping Bing WebView 'Check in' 7-day coin row (Day 1..7)...")
    coin_y = int(h * 0.528)
    for x_pct in (0.125, 0.250, 0.375, 0.500, 0.625, 0.750, 0.870):
        _tap(adb_exe, serial, int(w * x_pct), coin_y)
        time.sleep(0.35)

    time.sleep(random.uniform(2.0, 2.8))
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
        if re.match(r"^(watch|video|reel|live:|get at least|shop |save |photos?:|gallery)", key):
            continue
        if re.search(r"\b(caught on camera|in photos|photo gallery|slideshow)\b", key):
            continue
        if any(abs(cy - by) < 260 for by in blocked_y):
            continue
        return n
    return None


def _capture_png_bytes(adb_exe: Path, serial: str) -> bytes:
    """Capture raw PNG screenshot bytes from Android device via ADB."""
    flags = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
    res = subprocess.run(
        [str(adb_exe), "-s", serial, "exec-out", "screencap", "-p"],
        capture_output=True,
        timeout=15,
        creationflags=flags,
    )
    return res.stdout


def _count_blue_pill_pixels(png_bytes: bytes) -> int:
    """Count bright Microsoft-blue pixels in the 'Read to earn' pill area (zero external deps)."""
    if len(png_bytes) < 33 or png_bytes[:8] != b"\x89PNG\r\n\x1a\n":
        return -1
    pos = 8
    width = height = 0
    bit_depth = color_type = 0
    idat_chunks: list[bytes] = []
    while pos + 8 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        chunk = png_bytes[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR" and len(chunk) >= 13:
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk[:10])
        elif ctype == b"IDAT":
            idat_chunks.append(chunk)
        elif ctype == b"IEND":
            break

    if not width or not height or bit_depth != 8 or color_type not in (2, 6):
        return -1

    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    try:
        raw = zlib.decompress(b"".join(idat_chunks))
    except Exception:
        return -1

    # Reconstruct scanlines only up to y_end (narrowed strictly to the 'Read to earn' pill band:
    # 25%..36% of screen height, excluding 'Search to earn' above and 'More activities' below).
    x_start = int(width * 0.70)
    x_end = int(width * 0.94)
    y_start = int(height * 0.25)
    y_end = min(height, int(height * 0.36))

    prev = bytearray(stride)
    blue_count = 0
    offset = 0
    for y in range(y_end):
        if offset + 1 + stride > len(raw):
            break
        ftype = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + stride])
        offset += stride

        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF

        if y >= y_start and (y % 2 == 0):
            for x in range(x_start, x_end, 2):
                idx = x * bpp
                r, g, b_val = row[idx], row[idx + 1], row[idx + 2]
                # Microsoft Rewards incomplete pill blue (#0066CC / #0F6CBD / #1A73E8)
                if b_val >= 175 and r <= 75 and g <= 155 and (b_val - r) >= 120:
                    blue_count += 1
        prev = row

    return blue_count


def _check_read_to_earn_incomplete(
    adb_exe: Path,
    serial: str,
    *,
    already_on_rewards: bool = False,
) -> bool | None:
    """Scroll to Daily activities on Rewards tab and check if 'Read to earn' still shows the blue pill.

    Avoids force-stopping Bing when we can navigate via the Rewards tab directly.
    Returns True if still incomplete (e.g. 18/30), False if completed (30 checkmark), or None if unknown.
    """
    if not already_on_rewards:
        # Try returning to Home -> Rewards without restarting Bing
        for _ in range(3):
            if _tap_matching_node(adb_exe, serial, (r"^Home$",)):
                break
            _back(adb_exe, serial)
            time.sleep(0.6)
        time.sleep(1.0)
        if not _tap_matching_node(adb_exe, serial, (r"\bRewards\b", r"Rewards balance", r"Microsoft Rewards")):
            # Fallback: relaunch Bing cleanly if Rewards button was scrolled off-screen
            _run_adb(adb_exe, ["shell", "am", "force-stop", "com.microsoft.bing"], serial=serial, timeout=10)
            time.sleep(0.6)
            _run_adb(
                adb_exe,
                ["shell", "monkey", "-p", "com.microsoft.bing", "-c", "android.intent.category.LAUNCHER", "1"],
                serial=serial,
                timeout=15,
            )
            time.sleep(3.5)
            if not _tap_matching_node(adb_exe, serial, (r"\bRewards\b", r"Rewards balance", r"Microsoft Rewards")):
                return None
        time.sleep(2.8)

    w, h = _get_screen_size(adb_exe, serial)
    _swipe(adb_exe, serial, w // 2, int(h * 0.78), w // 2, int(h * 0.22), 300)
    time.sleep(1.1)
    png = _capture_png_bytes(adb_exe, serial)
    blue = _count_blue_pill_pixels(png)
    if blue < 0:
        return None
    incomplete = blue >= 1000
    logger.info(
        "Read-to-Earn verification check: %s (blue_pill_pixels=%d).",
        "INCOMPLETE (more articles needed)" if incomplete else "COMPLETE (30/30)",
        blue,
    )
    return incomplete


def _read_news_batch(
    adb_exe: Path,
    serial: str,
    count: int,
    seen_titles: set[str],
    total_so_far: int,
) -> int:
    """Read `count` real news articles on the Bing Home feed, skipping Ads, Reels & Slideshows."""
    w, h = _get_screen_size(adb_exe, serial)
    for _ in range(3):
        if _tap_matching_node(adb_exe, serial, (r"^Home$",)):
            break
        _back(adb_exe, serial)
        time.sleep(0.6)
    time.sleep(1.5)

    # Scroll past the top search bar into the news feed
    _swipe(adb_exe, serial, w // 2, int(h * 0.75), w // 2, int(h * 0.28), 280)
    time.sleep(0.8)

    read_this_batch = 0
    scroll_attempts = 0
    max_scrolls = max(count * 3, 8)

    while read_this_batch < count and scroll_attempts < max_scrolls:
        scroll_attempts += 1
        node = _find_news_headline_node(adb_exe, serial, h, seen_titles)
        if node is None:
            _swipe(adb_exe, serial, w // 2, int(h * 0.78), w // 2, int(h * 0.26), 280)
            time.sleep(0.7)
            continue

        title = str(node["text"]).strip()
        seen_titles.add(title.lower())
        logger.info(
            "[Mobile App Read-to-Earn #%d] Opening news: '%s'",
            total_so_far + read_this_batch + 1,
            title[:65],
        )
        _tap(adb_exe, serial, int(node["cx"]), int(node["cy"]))
        time.sleep(random.uniform(2.2, 2.9))

        _swipe(adb_exe, serial, w // 2, int(h * 0.72), w // 2, int(h * 0.28), 280)
        time.sleep(random.uniform(0.9, 1.3))

        read_this_batch += 1
        _back(adb_exe, serial)
        time.sleep(random.uniform(0.7, 1.0))

        # Moderate scroll so we don't skip eligible headlines right below
        _swipe(adb_exe, serial, w // 2, int(h * 0.70), w // 2, int(h * 0.34), 280)
        time.sleep(random.uniform(0.6, 0.9))

    return read_this_batch


def _parse_daily_fraction(daily_pts: str) -> tuple[int, int] | None:
    """Parse '45/75' into (45, 75), or None if unavailable."""
    if "/" not in (daily_pts or ""):
        return None
    parts = daily_pts.split("/", 1)
    if parts[0].strip().isdigit() and parts[1].strip().isdigit():
        return int(parts[0].strip()), int(parts[1].strip())
    return None


def _check_profile_daily_incomplete(adb_exe: Path, serial: str) -> tuple[bool | None, int | None, int | None]:
    """Read exact Daily points (e.g. '45/75' vs '75/75') from Bing's Profile screen."""
    nodes = _open_profile_screen(adb_exe, serial)
    _, tot, day = _read_profile_summary(nodes)
    parsed = _parse_daily_fraction(day)
    if parsed is None:
        return None, None, None
    earned, cap = parsed
    incomplete = cap > 0 and earned < cap
    logger.info(
        "Profile Daily points check: %d/%d (Total: %s pts) -> %s",
        earned,
        cap,
        tot or "?",
        "INCOMPLETE" if incomplete else "COMPLETE",
    )
    return incomplete, earned, cap


def _perform_read_to_earn(adb_exe: Path, serial: str, articles_target: int = 10) -> int:
    """Read Bing app news articles using a fast 2-article probe + exact Profile Daily X/Y verification.

    - If Profile already shows 100% Daily points (e.g. 75/75), skips immediately.
    - Otherwise reads a quick 2-article probe (~12s):
        * If Daily points don't increase (+0), Read-to-Earn is already capped (missing pts are web tasks) -> stops immediately.
        * If Daily points increase (+3..+6), finishes the remaining articles in one batch and verifies 100% completion.
    """
    if articles_target <= 0:
        return 0

    seen_titles: set[str] = set()
    total_read = 0
    max_total_articles = max(articles_target + 8, 18)

    # Step 1: Read exact Daily points baseline from Profile (e.g. 45/75 vs 75/75)
    pre_inc, start_earned, cap = _check_profile_daily_incomplete(adb_exe, serial)
    if pre_inc is False:
        logger.info("Profile already shows %s/%s daily points — skipping Read to Earn.", start_earned, cap)
        return 0

    # Step 2: Fast 2-article probe when Profile Daily points are readable (immune to WebView layout shifts)
    if start_earned is not None and cap is not None:
        batch_size = min(2, articles_target)
    else:
        batch_size = articles_target

    last_earned = start_earned

    while total_read < max_total_articles:
        done = _read_news_batch(
            adb_exe,
            serial,
            batch_size,
            seen_titles,
            total_read,
        )
        total_read += done
        if done == 0:
            break

        still_inc, now_earned, now_cap = _check_profile_daily_incomplete(adb_exe, serial)
        if still_inc is False:
            logger.info(
                "Verified Daily points 100%% complete (%s/%s) after %d article(s)!",
                now_earned,
                now_cap,
                total_read,
            )
            break

        if start_earned is not None and now_earned is not None and (now_earned - start_earned) >= 30:
            logger.info(
                "Verified full +30 Read-to-Earn points gained (%d -> %d) after %d article(s)!",
                start_earned,
                now_earned,
                total_read,
            )
            break

        # Fail fast: if a batch credited 0 points, Read-to-Earn is already capped (missing pts are web tasks)
        if last_earned is not None and now_earned is not None and now_earned <= last_earned:
            logger.info(
                "0 points credited during Read-to-Earn batch (%d -> %d); Read-to-Earn is already capped — moving on.",
                last_earned,
                now_earned,
            )
            break
        last_earned = now_earned

        if still_inc is None and total_read >= articles_target:
            break

        # Size the next batch cleanly to the remaining Read-to-Earn points (max +30 total)
        if start_earned is not None and now_earned is not None and now_cap is not None and now_cap > now_earned:
            rem_rte = max(0, 30 - (now_earned - start_earned))
            rem_daily = max(0, now_cap - now_earned)
            rem_pts = min(rem_rte, rem_daily) if rem_rte > 0 else rem_daily
            batch_size = max(1, min((rem_pts + 2) // 3, max_total_articles - total_read))
        else:
            batch_size = min(3, max_total_articles - total_read)

    logger.info("Finished Read-to-Earn session (%d article(s) read).", total_read)
    return total_read


def _open_profile_screen(adb_exe: Path, serial: str) -> list[dict[str, object]]:
    """Navigate to Bing's Profile screen and return its UI nodes."""
    for _ in range(3):
        nodes = _dump_ui_nodes(adb_exe, serial)
        # Already on Profile screen if 'Daily points' or 'Microsoft Rewards' menu item is visible
        if any(str(n["text"]).strip() in ("Daily points", "Total points") for n in nodes):
            return nodes
        # If on Accounts screen, go back once to Profile
        if any(str(n["text"]).strip() == "Switch to another account" for n in nodes):
            _back(adb_exe, serial)
            time.sleep(1.2)
            continue
        # Tap Profile icon if visible
        prof = [n for n in nodes if str(n["desc"]).strip() == "Profile"]
        if prof:
            _tap(adb_exe, serial, int(prof[0]["cx"]), int(prof[0]["cy"]))
            time.sleep(2.0)
            continue
        # Otherwise return to Home first
        if not _tap_matching_node(adb_exe, serial, (r"^Home$",)):
            _back(adb_exe, serial)
        time.sleep(1.2)
    return _dump_ui_nodes(adb_exe, serial)


def _read_profile_summary(nodes: list[dict[str, object]]) -> tuple[str, str, str]:
    """Extract (email, total_points, daily_points) from Bing Profile screen nodes."""
    email = ""
    total_pts = ""
    daily_pts = ""
    for n in nodes:
        t = str(n["text"] or "").strip()
        if "@" in t and "." in t and not email:
            email = t
    # Find numbers sitting directly above 'Total points' and 'Daily points'
    for n in nodes:
        t = str(n["text"] or "").strip()
        if t == "Total points":
            cx, cy = int(n["cx"]), int(n["cy"])
            for m in nodes:
                mt = str(m["text"] or "").strip()
                if mt and re.fullmatch(r"[\d,]+", mt) and abs(int(m["cx"]) - cx) < 120 and 0 < cy - int(m["cy"]) < 140:
                    total_pts = mt
                    break
        elif t == "Daily points":
            cx, cy = int(n["cx"]), int(n["cy"])
            for m in nodes:
                mt = str(m["text"] or "").strip()
                if mt and "/" in mt and abs(int(m["cx"]) - cx) < 120 and 0 < cy - int(m["cy"]) < 140:
                    daily_pts = mt
                    break
    return email, total_pts, daily_pts


def _open_accounts_screen(
    adb_exe: Path,
    serial: str,
    *,
    discover_all: bool = True,
) -> tuple[str, list[str], list[dict[str, object]]]:
    """Open Bing's Accounts screen and return (active_email, other_emails, current_nodes).

    When `discover_all=True`, scrolls down the Accounts list until 'Add account' is visible
    (or no new emails appear) so 9+ saved accounts are all discovered.
    """
    nodes = _open_profile_screen(adb_exe, serial)
    # Tap the signed-in email row to open Accounts
    email_nodes = [n for n in nodes if "@" in str(n["text"] or "") and "." in str(n["text"] or "")]
    if email_nodes:
        _tap(adb_exe, serial, int(email_nodes[0]["cx"]), int(email_nodes[0]["cy"]))
        time.sleep(2.0)

    acc_nodes = _dump_ui_nodes(adb_exe, serial)
    switch_y = 99999
    for n in acc_nodes:
        if "switch to another account" in str(n["text"] or "").lower():
            switch_y = int(n["cy"])
            break

    active_email = ""
    other_emails: list[str] = []
    seen_lower: set[str] = set()

    def _collect(node_list: list[dict[str, object]], first_page: bool) -> int:
        nonlocal active_email
        added = 0
        for n in node_list:
            t = str(n["text"] or "").strip()
            if "@" not in t or "." not in t:
                continue
            low = t.lower()
            if first_page and int(n["cy"]) < switch_y and not active_email:
                active_email = t
                seen_lower.add(low)
                continue
            if low not in seen_lower:
                seen_lower.add(low)
                other_emails.append(t)
                added += 1
        return added

    _collect(acc_nodes, first_page=True)

    if discover_all:
        w, h = _get_screen_size(adb_exe, serial)
        for _ in range(6):
            if any(str(n["text"] or "").strip().lower() == "add account" for n in acc_nodes):
                break
            _swipe(adb_exe, serial, w // 2, int(h * 0.72), w // 2, int(h * 0.30), 320)
            time.sleep(1.0)
            acc_nodes = _dump_ui_nodes(adb_exe, serial)
            if _collect(acc_nodes, first_page=False) == 0:
                break

    return active_email, other_emails, acc_nodes


def _switch_to_phone_account(adb_exe: Path, serial: str, target_email: str) -> bool:
    """Switch the active Microsoft account inside the Bing Android app (scrolls list if needed)."""
    active_email, _, acc_nodes = _open_accounts_screen(adb_exe, serial, discover_all=False)
    if active_email.lower() == target_email.lower():
        logger.info("Bing app is already signed into %s.", target_email)
        _back(adb_exe, serial)
        time.sleep(1.0)
        return True

    w, h = _get_screen_size(adb_exe, serial)
    for attempt in range(7):
        for n in acc_nodes:
            if str(n["text"] or "").strip().lower() == target_email.lower():
                cy = int(n["cy"])
                # Avoid tapping underneath the bottom action bar ('Remove account' / 'Switch now')
                if cy > int(h * 0.84):
                    break
                logger.info("Switching Bing Mobile App account: %s -> %s", active_email or "current", target_email)
                _tap(adb_exe, serial, int(n["cx"]), cy)
                time.sleep(1.2)
                switched = _tap_matching_node(adb_exe, serial, (r"^Switch now$", r"^Switch$", r"^Continue$"))
                if not switched:
                    logger.warning("Could not find 'Switch now' button after selecting %s.", target_email)
                    return False
                time.sleep(5.0)
                _tap_matching_node(adb_exe, serial, (r"^Not now$", r"^Skip$", r"^Maybe later$", r"^Got it$"))
                time.sleep(1.0)
                return True

        if attempt < 6:
            _swipe(adb_exe, serial, w // 2, int(h * 0.72), w // 2, int(h * 0.32), 320)
            time.sleep(1.0)
            acc_nodes = _dump_ui_nodes(adb_exe, serial)

    logger.warning("Account '%s' not found on Bing Accounts screen after scrolling.", target_email)
    return False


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
    switch_all_saved_accounts: bool = False,
) -> MobileAppResult:
    """Connect to an Android phone (USB/Wi-Fi ADB) or BlueStacks 5 and complete Bing Mobile App tasks.

    When `switch_all_saved_accounts=True`, automatically discovers every Microsoft account saved in
    Bing's Switch Account menu on the phone and runs Check-in + verified 30/30 Read-to-Earn for each.
    """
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
    time.sleep(0.8)
    _run_adb(
        adb_exe,
        ["shell", "monkey", "-p", pkg, "-c", "android.intent.category.LAUNCHER", "1"],
        serial=serial,
        timeout=15,
    )
    time.sleep(4.0)

    total_articles = 0
    any_checkin = False

    if switch_all_saved_accounts and mode_norm == "phone":
        active_email, other_emails, _ = _open_accounts_screen(adb_exe, serial)
        all_emails = ([active_email] if active_email else []) + other_emails
        _back(adb_exe, serial)
        time.sleep(1.0)

        if not all_emails:
            logger.warning("Could not read saved accounts from Bing Profile; running current account only.")
            any_checkin = _perform_daily_checkin(adb_exe, serial)
            total_articles = _perform_read_to_earn(adb_exe, serial, articles_target=read_articles)
        else:
            logger.info(
                "Discovered %d saved account(s) on phone %s: %s",
                len(all_emails),
                serial,
                ", ".join(all_emails),
            )
            for idx, email in enumerate(all_emails, start=1):
                logger.info("=== Phone Account %d/%d: %s ===", idx, len(all_emails), email)
                if idx > 1:
                    if not _switch_to_phone_account(adb_exe, serial, email):
                        continue

                prof_nodes = _open_profile_screen(adb_exe, serial)
                _, tot_pts, day_pts = _read_profile_summary(prof_nodes)
                logger.info("[%s] Before mobile run | Total: %s pts | Daily: %s", email, tot_pts or "?", day_pts or "?")

                # If Profile already shows full daily points (e.g. 75/75), skip straight to next account
                if "/" in day_pts:
                    parts = day_pts.split("/", 1)
                    if parts[0].strip().isdigit() and parts[1].strip().isdigit():
                        if int(parts[1].strip()) > 0 and int(parts[0].strip()) >= int(parts[1].strip()):
                            logger.info("[%s] Daily mobile points already %s — skipping to next account.", email, day_pts)
                            continue

                # Return to Home so _perform_daily_checkin taps Rewards cleanly
                _tap_matching_node(adb_exe, serial, (r"^Home$",))
                time.sleep(1.2)

                if _perform_daily_checkin(adb_exe, serial):
                    any_checkin = True
                total_articles += _perform_read_to_earn(adb_exe, serial, articles_target=read_articles)

                after_nodes = _open_profile_screen(adb_exe, serial)
                _, aft_tot, aft_day = _read_profile_summary(after_nodes)
                logger.info("[%s] After mobile run  | Total: %s pts | Daily: %s", email, aft_tot or "?", aft_day or "?")
    else:
        any_checkin = _perform_daily_checkin(adb_exe, serial)
        total_articles = _perform_read_to_earn(adb_exe, serial, articles_target=read_articles)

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
        checkin_attempted=any_checkin,
        articles_read=total_articles,
        serial=serial,
    )
