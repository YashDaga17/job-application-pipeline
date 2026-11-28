"""Chrome profile auto-detection for macOS.

Scans Chrome user data directories to find the profile matching
a target display name (e.g., "Yash Daga"). Returns the profile
directory path for Playwright --user-data-dir launch.
"""

from __future__ import annotations

import json
import logging
import platform
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


def _default_chrome_data_dirs() -> list[Path]:
    """Return platform-specific Chrome user data directories."""
    system = platform.system()
    if system == "Darwin":
        return [
            Path.home() / "Library" / "Application Support" / "Google" / "Chrome",
            Path.home() / "Library" / "Application Support" / "Google" / "Chrome Canary",
            Path.home() / "Library" / "Application Support" / "Chromium",
        ]
    if system == "Linux":
        return [
            Path.home() / ".config" / "google-chrome",
            Path.home() / ".config" / "chromium",
        ]
    if system == "Windows":
        local = Path.home() / "AppData" / "Local"
        return [
            local / "Google" / "Chrome" / "User Data",
            local / "Chromium" / "User Data",
        ]
    return []


def _default_chrome_executables() -> list[str]:
    """Return platform-specific Chrome executable paths."""
    system = platform.system()
    if system == "Darwin":
        return [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    if system == "Linux":
        return [
            "/usr/bin/google-chrome",
            "/usr/bin/google-chrome-stable",
            "/usr/bin/chromium-browser",
            "/usr/bin/chromium",
        ]
    if system == "Windows":
        return [
            str(Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "Application" / "chrome.exe"),
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    return []


_CHROME_DATA_DIRS = _default_chrome_data_dirs()
_CHROME_EXECUTABLES = _default_chrome_executables()

# Profile directory patterns to scan
_PROFILE_PATTERNS = ["Default", "Profile *", "Guest Profile"]


@dataclass
class ChromeProfile:
    """Detected Chrome profile information."""

    name: str
    email: str
    user_data_dir: str
    profile_dir: str
    full_path: str
    has_avatar: bool = False

    def __str__(self) -> str:
        avatar = " 🖼" if self.has_avatar else ""
        return f"{self.name} ({self.email}){avatar} → {self.profile_dir}"


def find_chrome_executable() -> str | None:
    """Find the Chrome executable on macOS.

    Returns:
        Path to Chrome executable, or None if not found.
    """
    for exe in _CHROME_EXECUTABLES:
        if Path(exe).is_file():
            logger.debug("Found Chrome executable: %s", exe)
            return exe
    return None


def _read_profile_preferences(profile_path: Path) -> dict | None:
    """Read and parse the Preferences JSON file from a Chrome profile directory."""
    prefs_file = profile_path / "Preferences"
    if not prefs_file.is_file():
        return None
    try:
        return json.loads(prefs_file.read_text(errors="ignore"))
    except (json.JSONDecodeError, OSError) as e:
        logger.debug("Failed to read %s: %s", prefs_file, e)
        return None


def _extract_profile_info(prefs: dict, user_data_dir: Path, profile_dir_name: str) -> ChromeProfile | None:
    """Extract profile name and email from Chrome Preferences JSON."""
    account_info = prefs.get("account_info", [])
    profile_section = prefs.get("profile", {})

    name = profile_section.get("name", "")
    email = ""
    has_avatar = bool(profile_section.get("last_downloaded_gaia_picture_url_with_size", ""))

    # Try to get email from account_info (signed-in profile)
    if account_info and isinstance(account_info, list):
        first_account = account_info[0] if account_info else {}
        email = first_account.get("email", "")
        if not name:
            name = first_account.get("full_name", "") or first_account.get("given_name", "")

    # Fallback: check info_cache for profile name
    if not name:
        info_cache = prefs.get("profile", {}).get("info_cache", {})
        for _key, info in info_cache.items():
            if info.get("name"):
                name = info["name"]
                break

    if not name:
        name = profile_dir_name

    return ChromeProfile(
        name=name,
        email=email,
        user_data_dir=str(user_data_dir),
        profile_dir=profile_dir_name,
        full_path=str(user_data_dir / profile_dir_name),
        has_avatar=has_avatar,
    )


def scan_profiles(user_data_dir: Path | None = None) -> list[ChromeProfile]:
    """Scan Chrome user data directory for all profiles.

    Args:
        user_data_dir: Explicit Chrome user data directory. Auto-detected if None.

    Returns:
        List of detected ChromeProfile instances.
    """
    profiles: list[ChromeProfile] = []

    dirs_to_scan = [user_data_dir] if user_data_dir else _CHROME_DATA_DIRS
    for data_dir in dirs_to_scan:
        if not data_dir or not data_dir.is_dir():
            continue

        logger.debug("Scanning Chrome data dir: %s", data_dir)

        # Scan standard profile directories
        for pattern in _PROFILE_PATTERNS:
            for profile_path in sorted(data_dir.glob(pattern)):
                if not profile_path.is_dir():
                    continue

                prefs = _read_profile_preferences(profile_path)
                if prefs is None:
                    continue

                profile = _extract_profile_info(prefs, data_dir, profile_path.name)
                if profile:
                    profiles.append(profile)
                    logger.debug("Found profile: %s", profile)

    return profiles


def find_profile(
    target_name: str = "Yash Daga",
    user_data_dir: Path | None = None,
) -> ChromeProfile | None:
    """Find a Chrome profile by display name.

    Uses fuzzy matching — checks if the target name is contained
    in the profile name (case-insensitive).

    Args:
        target_name: Profile display name to search for.
        user_data_dir: Optional explicit Chrome data directory.

    Returns:
        Matching ChromeProfile, or None if not found.
    """
    profiles = scan_profiles(user_data_dir)
    target_lower = target_name.lower()

    # Exact match first
    for p in profiles:
        if p.name.lower() == target_lower:
            logger.info("Found exact profile match: %s", p)
            return p

    # Partial match
    for p in profiles:
        if target_lower in p.name.lower():
            logger.info("Found partial profile match: %s", p)
            return p

    # Email match
    for p in profiles:
        if target_lower in p.email.lower():
            logger.info("Found email-based profile match: %s", p)
            return p

    logger.warning("No Chrome profile found matching '%s'", target_name)
    if profiles:
        logger.info("Available profiles: %s", [str(p) for p in profiles])
    return None


def _clear_crash_state(data_dir: Path, profile_dir: str = "Default") -> None:
    """Reset the Chrome profile exit_type to 'Normal' to prevent 'something went wrong' dialog.

    Playwright terminates Chrome without a clean shutdown, causing Chrome to mark the
    last session as 'Crashed'. On the next launch Chrome shows an error popup. This
    function patches Preferences before launch to suppress that popup.
    """
    prefs_path = data_dir / profile_dir / "Preferences"
    if not prefs_path.is_file():
        return
    try:
        prefs = json.loads(prefs_path.read_text(errors="ignore"))
        profile_section = prefs.setdefault("profile", {})
        if profile_section.get("exit_type") != "Normal":
            profile_section["exit_type"] = "Normal"
            profile_section["exited_cleanly"] = True
            prefs_path.write_text(json.dumps(prefs, separators=(",", ":")), encoding="utf-8")
            logger.debug("Cleared crash state in %s", prefs_path)
    except Exception as exc:
        logger.debug("Could not clear crash state: %s", exc)


def get_launch_args(
    target_name: str = "Yash Daga",
    user_data_dir: str = "",
    profile_dir: str = "",
    chrome_executable: str = "",
) -> dict:
    """Get Playwright launch arguments for the target Chrome profile.

    Auto-detects profile and executable if not explicitly provided.

    Args:
        target_name: Chrome profile display name to use.
        user_data_dir: Explicit Chrome user data directory.
        profile_dir: Explicit profile directory name.
        chrome_executable: Explicit Chrome executable path.

    Returns:
        Dict with 'executable_path', 'user_data_dir', 'profile_dir', and 'args'
        ready for Playwright launch.
    """
    # Resolve executable
    exe = chrome_executable or find_chrome_executable()
    if not exe:
        raise RuntimeError(
            "Chrome executable not found. Install Google Chrome or set CHROME_EXECUTABLE_PATH in .env."
        )

    # Force use of a dedicated automation directory to avoid conflict with active Chrome sessions
    # due to macOS Chrome security restrictions on remote debugging the default profile.
    resolved_data_dir = str(Path.home() / ".job_pipeline_chrome_data")
    resolved_profile = "Default"

    Path(resolved_data_dir).mkdir(parents=True, exist_ok=True)

    # Clear crash state BEFORE launch so Chrome doesn't show "something went wrong" popup
    _clear_crash_state(Path(resolved_data_dir), resolved_profile)

    logger.info("Using dedicated automation Chrome profile: %s", resolved_data_dir)

    return {
        "executable_path": exe,
        "user_data_dir": resolved_data_dir,
        "profile_dir": resolved_profile,
        "args": [
            f"--profile-directory={resolved_profile}",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
            "--hide-crash-restore-bubble",
            "--disable-session-crashed-bubble",
            "--disable-restore-session-state",
            "--suppress-message-center-popups",
            "--disable-features=InfiniteSessionRestore",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--no-focus-on-load",
        ],
    }


if __name__ == "__main__":
    # Quick test: python -m pipeline.chrome_profiles
    logging.basicConfig(level=logging.DEBUG)

    print("🔍 Scanning Chrome profiles...\n")
    profiles = scan_profiles()

    if not profiles:
        print("No Chrome profiles found.")
    else:
        for i, p in enumerate(profiles, 1):
            print(f"  {i}. {p}")

    print()

    exe = find_chrome_executable()
    print(f"Chrome executable: {exe or 'NOT FOUND'}")

    print()

    target = "Yash Daga"
    match = find_profile(target)
    if match:
        print(f"✓ Profile match for '{target}': {match}")
        args = get_launch_args(target)
        print(f"  Launch args: {json.dumps(args, indent=2)}")
    else:
        print(f"✗ No profile found for '{target}'")
