#!/usr/bin/env python3
"""Release list and installer used by the settings panel's Update button and release dropdown.

It installs only published release tags of this plugin's own repository, by running that release's install.sh.
There is no command line here on purpose: in Terminal, use the bootstrap installer from the README.
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

PLUGIN_NAME = "swift-pr-reviewer"
REPO_URL = "https://github.com/sahinraj/antigravity-swift-pr-reviewer.git"
TERMINAL_INSTALL = "curl -fsSL https://sahinraj.github.io/antigravity-swift-pr-reviewer/install.sh | bash"
PLUGIN_ROOT = Path(__file__).resolve().parents[1]
PIN_NAME = "pinned-version"

# Apps opened from the Dock get a short PATH, so add the usual homes of gh and agy.
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", "/usr/sbin", "/sbin")

LIST_TIMEOUT_SECONDS = 10
FETCH_TIMEOUT_SECONDS = 120
INSTALL_TIMEOUT_SECONDS = 300

_VERSION_RE = re.compile(r"(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})", re.ASCII)


def version_key(version: str) -> tuple[int, ...]:
    if not _VERSION_RE.fullmatch(version):
        raise ValueError("Release must be a number such as 1.2.0.")
    return tuple(int(part) for part in version.split("."))


def read_version(plugin_dir: Path) -> str:
    try:
        data = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
        return str(data["version"]) if data.get("name") == PLUGIN_NAME else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def _plugin_dest() -> Path:
    return Path.home() / ".gemini" / "config" / "plugins" / PLUGIN_NAME


def _command_env() -> dict[str, str]:
    env = dict(os.environ)
    dirs = [d for d in env.get("PATH", "").split(os.pathsep) if d]
    dirs += [d for d in (*EXTRA_PATH, str(Path.home() / ".local" / "bin")) if d not in dirs]
    env["PATH"] = os.pathsep.join(dirs)
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def _git(args: list[str], *, timeout: int, failure: str) -> str:
    # stdin must be closed: the settings server's own stdin carries its requests.
    try:
        proc = subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            env=_command_env(),
            cwd=tempfile.gettempdir(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{failure} GitHub did not answer in time.") from None
    except FileNotFoundError:
        raise RuntimeError(f"{failure} git was not found.") from None
    if proc.returncode != 0:
        detail = (proc.stderr.strip().splitlines() or ["git failed."])[-1]
        raise RuntimeError(f"{failure} {detail}")
    return proc.stdout


def list_versions() -> list[str]:
    """Return released version numbers, newest first."""
    out = _git(
        ["ls-remote", "--refs", "--tags", REPO_URL, "refs/tags/v*"],
        timeout=LIST_TIMEOUT_SECONDS,
        failure="Could not load the release list.",
    )
    versions = set()
    for line in out.splitlines():
        ref = line.partition("\t")[2]
        version = ref[len("refs/tags/v"):]
        if ref.startswith("refs/tags/v") and _VERSION_RE.fullmatch(version):
            versions.add(version)
    return sorted(versions, key=version_key, reverse=True)


def read_pin(config_dir: Path) -> str:
    try:
        pin = (config_dir / PIN_NAME).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return pin if _VERSION_RE.fullmatch(pin) else ""


def _write_pin(config_dir: Path, version: str) -> None:
    pin_path = config_dir / PIN_NAME
    if version:
        config_dir.mkdir(parents=True, exist_ok=True)
        pin_path.write_text(version + "\n", encoding="utf-8")
    else:
        pin_path.unlink(missing_ok=True)


def blocked_reason() -> str:
    """Explain why this copy can't be replaced from the panel, or return an empty string."""
    dest = _plugin_dest()
    if dest.is_symlink() or dest.resolve() != PLUGIN_ROOT:
        return f"This copy isn't installed at {dest}, so the panel can't update it."
    if not os.access(dest, os.W_OK) or not os.access(dest.parent, os.W_OK):
        return "The plugin folder is read-only, so update the plugin from Antigravity's Plugins page."
    return ""


def get_release_info(config_dir: Path) -> dict[str, Any]:
    versions = list_versions()
    return {
        "versions": versions,
        "latest": versions[0] if versions else "",
        "installed": read_version(PLUGIN_ROOT),
        "pinned": read_pin(config_dir),
        "blocked": blocked_reason(),
    }


def _run_installer(source: Path, log_path: Path) -> int:
    args = ["bash", str(source / "install.sh")]
    if (Path.home() / "Library" / "LaunchAgents" / "com.sahinraj.swift-pr-reviewer.plist").is_file():
        args.append("--headless")  # Keep an existing launchd setup in step with the release.
    with open(log_path, "wb") as log:
        # A new session and a log file let the install finish even if Antigravity quits halfway.
        proc = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            env=_command_env(),
            cwd=str(source),
            start_new_session=True,
        )
        try:
            return proc.wait(timeout=INSTALL_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(proc.pid, sig)
                    proc.wait(timeout=10)
                    break
                except subprocess.TimeoutExpired:
                    continue
                except ProcessLookupError:
                    break
            proc.wait()
            return -1


def _restore_backup(dest: Path) -> None:
    """Put the old copy back if the installer was stopped between its two moves."""
    if dest.exists():
        return
    backups = sorted(dest.parent.glob(f".{PLUGIN_NAME}.backup.*"), key=lambda p: p.stat().st_mtime)
    if backups:
        backups[-1].rename(dest)


def _install_error(log_path: Path, returncode: int) -> str:
    if returncode == -1:
        return "The installer took too long and was stopped."
    lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    marked = [ln for ln in lines if ln.startswith(("Error", "[missing]"))]
    return (marked or lines or ["The installer failed."])[-1]


@contextmanager
def _no_review_running(watch_prs: Any, state_dir: Path) -> Iterator[None]:
    """Hold review.lock, so no review starts or runs while its scripts are being replaced."""
    lock_path = state_dir / "review.lock"
    owner = watch_prs.acquire_lock(lock_path)
    if not owner:
        raise ValueError("A review is running right now. Try again when it finishes.")
    try:
        yield
    finally:
        watch_prs.release_lock(lock_path, owner=owner)


def install(
    version: str = "",
    *,
    confirmed: bool = False,
    watch_prs: Any,
    state_dir: Path,
    config_dir: Path,
) -> dict[str, Any]:
    """Install the newest release, or `version` and stay on it.

    Returns {"status": "needs_confirmation"} without changing anything when the release has no release dropdown.
    """
    if version:
        version_key(version)
    reason = blocked_reason()
    if reason:
        raise ValueError(reason)
    versions = list_versions()
    if not versions:
        raise RuntimeError("No releases were found.")
    if version and version not in versions:
        raise ValueError(f"{version} is not a published release.")
    target = version or versions[0]
    dest = _plugin_dest()
    before = read_version(dest)
    if not version and before and _VERSION_RE.fullmatch(before) and version_key(before) >= version_key(target):
        _write_pin(config_dir, "")
        return {"status": "up_to_date", "version": before}

    with tempfile.TemporaryDirectory(prefix="swift-pr-reviewer-update-") as tmp:
        source = Path(tmp) / "repo"
        failure = f"Could not download {target}."
        _git(["init", "-q", str(source)], timeout=LIST_TIMEOUT_SECONDS, failure=failure)
        _git(
            ["-C", str(source), "fetch", "-q", "--depth", "1", REPO_URL, f"refs/tags/v{target}"],
            timeout=FETCH_TIMEOUT_SECONDS,
            failure=failure,
        )
        _git(["-C", str(source), "checkout", "-q", "FETCH_HEAD"], timeout=FETCH_TIMEOUT_SECONDS, failure=failure)
        if read_version(source) != target:
            raise RuntimeError(f"Release {target} doesn't match its plugin.json version, so it was not installed.")
        if not confirmed and not (source / "scripts" / Path(__file__).name).is_file():
            return {"status": "needs_confirmation", "version": target, "terminal_command": TERMINAL_INSTALL}

        log_path = Path(tmp) / "install.log"
        with _no_review_running(watch_prs, state_dir):
            returncode = _run_installer(source, log_path)
            _restore_backup(dest)
        warning = ""
        if returncode != 0:
            error = _install_error(log_path, returncode)
            if before == target or read_version(dest) != target:
                raise RuntimeError(f"{target} was not installed. {error}")
            warning = f"The installer reported a problem after installing {target}: {error}"
    _write_pin(config_dir, target if version else "")
    return {"status": "installed", "version": target, "warning": warning}
