"""Shared resolution for vendored browser-use dependencies and local Chromium executables."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_REV_RE = re.compile(r"(\d+)$")


def _current_uid() -> int | None:
    getter = getattr(os, "getuid", None)
    return int(getter()) if callable(getter) else None


def _uid_tag() -> str:
    uid = _current_uid()
    return f"u{uid}" if uid is not None else "local"


def _probe_writable_dir(path: Path, *, private: bool = False) -> bool:
    """Create directory if needed, enforce owner-only perms when private, and verify write access."""
    try:
        target = path.expanduser()
        target.mkdir(parents=True, exist_ok=True)
        resolved = target.resolve()
        if private and os.name != "nt":
            uid = _current_uid()
            st = resolved.stat()
            if uid is not None and st.st_uid != uid:
                return False
            if (st.st_mode & 0o022) != 0:
                resolved.chmod(0o700)
                if (resolved.stat().st_mode & 0o022) != 0:
                    return False
        fd, probe_name = tempfile.mkstemp(prefix=".oas_probe_", dir=str(resolved))
        os.close(fd)
        Path(probe_name).unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _socket_path_fits(runtime_dir: Path) -> bool:
    """Return True when AF_UNIX socket paths under runtime_dir fit OS sun_path limits."""
    if os.name == "nt":
        return True
    try:
        resolved = runtime_dir.expanduser().resolve()
    except OSError:
        resolved = runtime_dir.expanduser()
    limit = 103 if sys.platform == "darwin" else 107
    sample_sock = resolved / "bu-bu12345678.sock"
    return len(str(sample_sock).encode("utf-8")) <= (limit - 10)


def _first_usable_dir(
    candidates: list[Path],
    *,
    private: bool = False,
    check_socket_len: bool = False,
    mkdtemp_prefix: str | None = None,
) -> Path:
    for cand in candidates:
        if check_socket_len and not _socket_path_fits(cand):
            continue
        if _probe_writable_dir(cand, private=private):
            return cand.expanduser().resolve()
    if mkdtemp_prefix:
        temp_roots: list[Path] = [Path(tempfile.gettempdir())]
        if os.name != "nt":
            temp_roots.append(Path("/tmp"))
        for troot in temp_roots:
            try:
                created = Path(tempfile.mkdtemp(prefix=mkdtemp_prefix, dir=str(troot))).resolve()
            except OSError:
                continue
            if (not check_socket_len or _socket_path_fits(created)) and _probe_writable_dir(
                created, private=private
            ):
                return created
    return candidates[-1].expanduser()


def _existing_usable_dir(
    env: Mapping[str, str],
    keys: tuple[str, ...],
    *,
    private: bool = False,
    check_socket_len: bool = False,
) -> Path | None:
    for key in keys:
        raw = (env.get(key) or "").strip()
        if not raw:
            continue
        cand = Path(raw).expanduser()
        if check_socket_len and not _socket_path_fits(cand):
            continue
        if _probe_writable_dir(cand, private=private):
            return cand.resolve()
    return None


def resolve_browser_harness_env(
    *,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Resolve writable browser-harness, browser-use, and XDG directories (safe under read-only HOME)."""
    src_env = env if env is not None else os.environ
    base = root or repo_root()
    uid_tag = _uid_tag()
    temp_base = Path(tempfile.gettempdir()) / f"oas-bh-{uid_tag}"

    base_candidates: list[Path] = []
    if root is not None or not os.environ.get("PYTEST_CURRENT_TEST"):
        base_candidates.append(base / "data" / "browser-harness" / uid_tag)
    base_candidates.append(temp_base)
    if os.name != "nt":
        base_candidates.append(Path("/tmp") / f"oas-bh-{uid_tag}")
    bh_base = _first_usable_dir(
        base_candidates,
        private=True,
        mkdtemp_prefix=f"oas-bh-{uid_tag}-",
    )

    explicit_bh_home = _existing_usable_dir(
        src_env, ("BH_HOME", "BROWSER_HARNESS_HOME"), private=True
    )
    bh_home = explicit_bh_home or bh_base

    bh_config = _existing_usable_dir(src_env, ("BH_CONFIG_DIR",), private=True) or (
        bh_home if explicit_bh_home is not None else _first_usable_dir([bh_base / "config", bh_home], private=True)
    )
    bh_tmp = _existing_usable_dir(src_env, ("BH_TMP_DIR",), private=True) or _first_usable_dir(
        [bh_home / "tmp", temp_base / "tmp"],
        private=True,
        mkdtemp_prefix=f"oas-bhtmp-{uid_tag}-",
    )
    bh_workspace = _existing_usable_dir(src_env, ("BH_AGENT_WORKSPACE",), private=True) or _first_usable_dir(
        [bh_home / "agent-workspace", temp_base / "agent-workspace"],
        private=True,
        mkdtemp_prefix=f"oas-bhws-{uid_tag}-",
    )

    rt_candidates = [temp_base / "rt"]
    if os.name != "nt":
        rt_candidates.append(Path("/tmp") / f"oas-bh-{uid_tag}" / "rt")
    rt_candidates.append(bh_home / "rt")
    bh_runtime = _existing_usable_dir(
        src_env, ("BH_RUNTIME_DIR",), private=True, check_socket_len=True
    ) or _first_usable_dir(
        rt_candidates,
        private=True,
        check_socket_len=True,
        mkdtemp_prefix=f"oas-bhrt-{uid_tag}-",
    )

    xdg_config = _existing_usable_dir(src_env, ("XDG_CONFIG_HOME",)) or _first_usable_dir(
        [bh_base / "xdg-config", temp_base / "xdg-config"]
    )
    xdg_cache = _existing_usable_dir(src_env, ("XDG_CACHE_HOME",)) or _first_usable_dir(
        [bh_base / "xdg-cache", temp_base / "xdg-cache"]
    )
    xdg_data = _existing_usable_dir(src_env, ("XDG_DATA_HOME",)) or _first_usable_dir(
        [bh_base / "xdg-data", temp_base / "xdg-data"]
    )
    bu_config = _existing_usable_dir(src_env, ("BROWSER_USE_CONFIG_DIR",)) or _first_usable_dir(
        [xdg_config / "browseruse", bh_base / "browseruse", temp_base / "browseruse"]
    )

    return {
        "BH_HOME": str(bh_home),
        "BH_CONFIG_DIR": str(bh_config),
        "BH_RUNTIME_DIR": str(bh_runtime),
        "BH_TMP_DIR": str(bh_tmp),
        "BH_AGENT_WORKSPACE": str(bh_workspace),
        "BROWSER_USE_CONFIG_DIR": str(bu_config),
        "XDG_CONFIG_HOME": str(xdg_config),
        "XDG_CACHE_HOME": str(xdg_cache),
        "XDG_DATA_HOME": str(xdg_data),
    }


def ensure_browser_harness_env(*, root: Path | None = None) -> dict[str, str]:
    """Ensure os.environ points browser-harness, browser-use, and XDG dirs at writable locations."""
    resolved = resolve_browser_harness_env(root=root, env=os.environ)
    for key, val in resolved.items():
        os.environ[key] = val
    return resolved


def repo_root() -> Path:
    """Locate the OAS repository root cleanly in editable or installed layouts."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "pyproject.toml").is_file() and (parent / "src" / "oas").is_dir():
            return parent
        if (parent / "vendor" / "browser-use").is_dir():
            return parent
    cwd = Path.cwd().resolve()
    if (cwd / "vendor").is_dir():
        return cwd
    return here.parents[3]


def vendor_python_paths(root: Path | None = None) -> list[Path]:
    """Return existing vendored Python source directories in priority order."""
    base = root or repo_root()
    candidates = [
        base / "vendor" / "browser-use",
        base / "vendor" / "browser-harness" / "src",
        base / "vendor" / "cdp-use",
    ]
    return [p for p in candidates if p.is_dir()]


def ensure_vendor_sys_path(root: Path | None = None) -> list[str]:
    """Prepend vendored packages to sys.path and ensure writable harness/config dirs."""
    ensure_browser_harness_env(root=root)
    added: list[str] = []
    for path in reversed(vendor_python_paths(root)):
        s_path = str(path)
        if s_path not in sys.path:
            sys.path.insert(0, s_path)
            added.append(s_path)
    return added


def vendor_bin_paths(root: Path | None = None) -> list[Path]:
    """Return optional vendored CLI binary directories under vendor/bin."""
    base = root or repo_root()
    bin_dir = base / "vendor" / "bin"
    return [bin_dir] if bin_dir.is_dir() else []


def candidate_playwright_roots(
    *,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> list[Path]:
    """Return Playwright browser cache directories ordered by preference."""
    src_env = env if env is not None else os.environ
    base = root or repo_root()
    out: list[Path] = []
    seen: set[str] = set()

    def _add(p: Path | None) -> None:
        if p is None:
            return
        key = str(p).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)

    explicit = (src_env.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if explicit and explicit != "0":
        _add(Path(explicit))

    _add(base / "vendor" / "ms-playwright")

    if os.name == "nt":
        local_app = src_env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        _add(Path(local_app) / "ms-playwright")
    else:
        xdg_cache = src_env.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        _add(Path(xdg_cache) / "ms-playwright")
        _add(Path.home() / ".cache" / "ms-playwright")
        _add(Path.home() / "Library" / "Caches" / "ms-playwright")

    return out


def resolve_playwright_browsers_path(
    *,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """Return the first populated Playwright browser directory, if any exists."""
    for p in candidate_playwright_roots(root=root, env=env):
        if p.is_dir():
            try:
                if any(
                    child.is_dir() and child.name.startswith(("chromium", "chromium_headless_shell"))
                    for child in p.iterdir()
                ):
                    return p
            except OSError:
                continue
    return None


def _rev_sort_key(path: Path) -> int:
    m = _REV_RE.search(path.name)
    return int(m.group(1)) if m else 0


def _scan_playwright_cache_dir(cache_dir: Path, *, prefer_full_chrome: bool) -> list[Path]:
    if not cache_dir.is_dir():
        return []
    try:
        subdirs = sorted((d for d in cache_dir.iterdir() if d.is_dir()), key=_rev_sort_key, reverse=True)
    except OSError:
        return []

    full_candidates: list[Path] = []
    shell_candidates: list[Path] = []
    for d in subdirs:
        if d.name.startswith("chromium_headless_shell-"):
            for rel in (
                "chrome-headless-shell-win64/chrome-headless-shell.exe",
                "chrome-headless-shell-win32/chrome-headless-shell.exe",
                "chrome-headless-shell-linux64/chrome-headless-shell",
                "chrome-headless-shell-linux-arm64/chrome-headless-shell",
                "chrome-headless-shell-mac-arm64/chrome-headless-shell",
                "chrome-headless-shell-mac-x64/chrome-headless-shell",
            ):
                shell_candidates.append(d / rel)
        elif d.name.startswith("chromium-"):
            for rel in (
                "chrome-win64/chrome.exe",
                "chrome-win/chrome.exe",
                "chrome-linux64/chrome",
                "chrome-linux/chrome",
                "chrome-mac/Chromium.app/Contents/MacOS/Chromium",
                "chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            ):
                full_candidates.append(d / rel)

    ordered = (
        [*full_candidates, *shell_candidates]
        if prefer_full_chrome
        else [*shell_candidates, *full_candidates]
    )
    return [cand for cand in ordered if cand.is_file()]


def _system_browser_candidates(env: Mapping[str, str]) -> list[Path]:
    out: list[Path] = []
    if os.name == "nt":
        prog = env.get("PROGRAMFILES", r"C:\Program Files")
        prog86 = env.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
        local_app = env.get("LOCALAPPDATA", "")
        out.extend(
            [
                Path(prog) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(prog86) / "Google" / "Chrome" / "Application" / "chrome.exe",
                Path(prog) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
                Path(prog86) / "Microsoft" / "Edge" / "Application" / "msedge.exe",
            ]
        )
        if local_app:
            out.append(Path(local_app) / "Google" / "Chrome" / "Application" / "chrome.exe")
            out.append(Path(local_app) / "Chromium" / "Application" / "chrome.exe")
    else:
        for cmd in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(cmd)
            if found:
                out.append(Path(found))
        out.extend(
            [
                Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
                Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
            ]
        )
    return out


def resolve_chromium_executable(
    default_path: str | None = None,
    *,
    prefer_full_chrome: bool = False,
    root: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve an existing Chromium/Chrome/Edge executable across env, vendor cache, OS Playwright cache, or system browsers."""
    src_env = env if env is not None else os.environ

    for key in ("OAS_PLAYWRIGHT_EXECUTABLE_PATH", "PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"):
        raw = (src_env.get(key) or "").strip()
        if raw:
            p = Path(raw)
            if p.is_file():
                return str(p)

    if default_path:
        dp = Path(default_path)
        if dp.is_file():
            return str(dp)

    for cache_dir in candidate_playwright_roots(root=root, env=src_env):
        hits = _scan_playwright_cache_dir(cache_dir, prefer_full_chrome=prefer_full_chrome)
        if hits:
            return str(hits[0])

    for sys_exe in _system_browser_candidates(src_env):
        if sys_exe.is_file():
            return str(sys_exe)

    return None


_CDP_COOKIE_FIELDS = (
    "name",
    "value",
    "url",
    "domain",
    "path",
    "secure",
    "httpOnly",
    "sameSite",
    "expires",
)


def sanitize_cdp_cookies(raw_cookies: list[Any]) -> list[dict[str, Any]]:
    """Strip non-standard CDP cookie fields so Storage.setCookies accepts exported cookies."""
    cleaned: list[dict[str, Any]] = []
    for item in raw_cookies:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        value = item.get("value")
        if not isinstance(name, str) or not name or value is None:
            continue
        entry: dict[str, Any] = {}
        for key in _CDP_COOKIE_FIELDS:
            if key not in item or item[key] is None:
                continue
            val = item[key]
            if key == "expires":
                try:
                    num = float(val)
                    if num <= 0:
                        continue
                    val = num
                except (TypeError, ValueError):
                    continue
            if key == "sameSite" and val not in {"Strict", "Lax", "None"}:
                continue
            entry[key] = val
        if "domain" not in entry and "url" not in entry:
            continue
        cleaned.append(entry)
    return cleaned


async def current_url_cdp(browser: Any) -> str | None:
    """Return active tab http(s) URL via browser._cdp()."""
    try:
        cdp = browser._cdp()
        res = await asyncio.to_thread(
            cdp,
            "Runtime.evaluate",
            expression="window.location.href",
            returnByValue=True,
        )
        val = ((res or {}).get("result") or {}).get("value")
        if isinstance(val, str) and val.startswith(("http://", "https://")):
            return val
    except Exception:
        pass
    return None


async def restore_cdp_session_state(browser: Any, raw_state_json: str | None) -> None:
    """Restore sanitized cookies (and optional localStorage) into a started browser-use Browser."""
    if not raw_state_json or not raw_state_json.strip():
        return
    try:
        parsed = json.loads(raw_state_json)
    except ValueError:
        return
    if not isinstance(parsed, dict):
        return
    cdp = browser._cdp()
    raw_cookies = parsed.get("cookies")
    if isinstance(raw_cookies, list) and raw_cookies:
        sanitized = sanitize_cdp_cookies(raw_cookies)
        if sanitized:
            try:
                await asyncio.to_thread(cdp, "Storage.setCookies", cookies=sanitized)
            except Exception:
                for ck in sanitized:
                    try:
                        await asyncio.to_thread(cdp, "Storage.setCookies", cookies=[ck])
                    except Exception:
                        continue


async def restore_cdp_local_storage(browser: Any, raw_state_json: str | None) -> None:
    """Restore matching origin localStorage keys after navigating to the target page."""
    if not raw_state_json or not raw_state_json.strip():
        return
    try:
        parsed = json.loads(raw_state_json)
    except ValueError:
        return
    if not isinstance(parsed, dict):
        return
    ls_map = parsed.get("local_storage")
    if not isinstance(ls_map, dict) or not ls_map:
        return
    try:
        cdp = browser._cdp()
        origin_res = await asyncio.to_thread(
            cdp,
            "Runtime.evaluate",
            expression="window.location.origin",
            returnByValue=True,
        )
        origin = ((origin_res or {}).get("result") or {}).get("value")
        if not isinstance(origin, str) or origin not in ls_map:
            return
        kv = ls_map.get(origin)
        if not isinstance(kv, dict) or not kv:
            return
        script = (
            "(entries => { for (const [k, v] of Object.entries(entries)) "
            "{ try { localStorage.setItem(k, v); } catch {} } })("
            f"{json.dumps(kv)})"
        )
        await asyncio.to_thread(cdp, "Runtime.evaluate", expression=script)
    except Exception:
        pass


async def export_cdp_session_state(browser: Any) -> str | None:
    """Export cookies + current-origin localStorage JSON via browser._cdp()."""
    try:
        cdp = browser._cdp()
        res = await asyncio.to_thread(cdp, "Storage.getCookies")
        raw_cookies = (res or {}).get("cookies")
        cookies = sanitize_cdp_cookies(raw_cookies) if isinstance(raw_cookies, list) else []
        local_storage: dict[str, dict[str, str]] = {}
        try:
            ls_res = await asyncio.to_thread(
                cdp,
                "Runtime.evaluate",
                expression=(
                    "(() => { try { return { origin: window.location.origin, "
                    "items: Object.fromEntries(Object.entries(localStorage)) }; } "
                    "catch { return null; } })()"
                ),
                returnByValue=True,
            )
            val = ((ls_res or {}).get("result") or {}).get("value")
            if isinstance(val, dict):
                origin = val.get("origin")
                items = val.get("items")
                if isinstance(origin, str) and origin.startswith("http") and isinstance(items, dict):
                    local_storage[origin] = {str(k): str(v) for k, v in items.items()}
        except Exception:
            pass
        return json.dumps({"cookies": cookies, "origins": [], "local_storage": local_storage})
    except Exception:
        return None
