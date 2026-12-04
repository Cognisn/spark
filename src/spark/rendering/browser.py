"""The headless browser the renderer drives: finding it, its command line, starting and
stopping it.

* :func:`find_browser`: the configured path (``rendering.browser``) when one is set,
  refused with its reason when it is not there; otherwise the first installed Chrome,
  Chromium or Edge in the usual places for the platform (the container image installs
  Chromium's headless shell at ``/usr/bin/chromium-headless-shell``).
* :func:`launch_args`: headless, a fresh profile, no extensions, no background or
  component networking, no new windows, no name resolution, and every request the
  renderer does not intercept sent to a proxy that cannot be reached, so nothing leaves
  the browser even if the interception were missing. The DevTools endpoint listens on
  a free port of this machine's loopback only. The sandbox is turned off only when the
  setting says so (the container, where the browser cannot create its namespaces; the
  container's own confinement stands in for it).
* :func:`child_env`: the browser inherits nothing of SPARK's environment (no secret,
  credential or ``SPARK__`` setting); its home and caches are its throwaway folder.
* :func:`start` and :func:`stop`: the browser runs in a process group of its own, so it
  and every helper it starts are stopped together, and only those.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Final

from spark.rendering.errors import BrowserUnavailable

__all__ = [
    "NO_PROXY",
    "BrowserUnavailable",
    "child_env",
    "find_browser",
    "launch_args",
    "start",
    "stop",
]

# A proxy whose name never resolves (the browser resolves no name at all): a request
# that is not answered by the renderer fails at once instead of reaching the network.
NO_PROXY: Final = "http://proxy.spark.invalid:9"

# What the browser may see of the environment it is started from; nothing else passes.
_PASSED: Final = (
    "PATH",
    "LANG",
    "LANGUAGE",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
    "FONTCONFIG_FILE",
    "FONTCONFIG_PATH",
    "SYSTEMROOT",
    "SystemRoot",
    "WINDIR",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "PROGRAMDATA",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
)

_NAMES: Final = (
    "chromium-headless-shell",
    "chromium",
    "chromium-browser",
    "google-chrome",
    "google-chrome-stable",
    "chrome",
    "microsoft-edge",
    "microsoft-edge-stable",
)


def _candidates() -> list[str]:
    """Where an installed Chrome, Chromium or Edge is looked for, in order."""
    found: list[str] = []
    for name in _NAMES:
        path = shutil.which(name)
        if path:
            found.append(path)
    if sys.platform == "darwin":
        for app, exe in (
            ("Google Chrome", "Google Chrome"),
            ("Chromium", "Chromium"),
            ("Microsoft Edge", "Microsoft Edge"),
        ):
            found.append(f"/Applications/{app}.app/Contents/MacOS/{exe}")
            found.append(str(Path.home() / "Applications" / f"{app}.app/Contents/MacOS/{exe}"))
    elif sys.platform == "win32":
        roots = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        for base in [r for r in roots if r]:
            found.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))
            found.append(os.path.join(base, "Chromium", "Application", "chrome.exe"))
            found.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    else:
        found.extend(
            (
                "/usr/bin/chromium-headless-shell",
                "/usr/bin/chromium",
                "/usr/bin/chromium-browser",
                "/opt/google/chrome/chrome",
                "/usr/bin/google-chrome",
                "/opt/microsoft/msedge/msedge",
            )
        )
    return found


def find_browser(configured: str | None) -> str:
    """The browser to render with: ``configured`` when given, else an installed one.

    Raises :class:`BrowserUnavailable` naming the reason (a configured path that is not
    there, or no browser installed) and what to do about it.
    """
    if configured:
        if Path(configured).is_file():
            return configured
        raise BrowserUnavailable(
            "The browser set in rendering.browser was not found; set it to the path of "
            "Chrome, Chromium or Edge on this machine."
        )
    for path in _candidates():
        if Path(path).is_file():
            return path
    raise BrowserUnavailable(
        "Charts and diagrams are rendered with a browser, and none was found: install "
        "Chrome, Chromium or Edge, or set rendering.browser to the path of one."
    )


def launch_args(browser: str, profile: Path, *, sandbox: bool) -> list[str]:
    """The confined command line for ``browser`` with a fresh profile at ``profile``."""
    args = [
        browser,
        "--headless",
        "--disable-gpu",
        "--hide-scrollbars",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--disable-component-extensions-with-background-pages",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-default-apps",
        "--disable-domain-reliability",
        "--disable-client-side-phishing-detection",
        "--disable-sync",
        "--disable-breakpad",
        "--disable-crash-reporter",
        "--disable-dev-shm-usage",
        "--no-pings",
        "--deny-permission-prompts",
        "--block-new-web-contents",
        "--disable-features=Translate,MediaRouter,OptimizationHints,AutofillServerCommunication",
        "--host-resolver-rules=MAP * ~NOTFOUND",
        f"--proxy-server={NO_PROXY}",
        "--proxy-bypass-list=<-loopback>",
        f"--user-data-dir={profile}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0",
    ]
    if not sandbox:
        args.append("--no-sandbox")
    args.append("about:blank")
    return args


def child_env(home: Path, parent: Mapping[str, str] | None = None) -> dict[str, str]:
    """The browser's environment: the few variables it needs, its home in ``home``."""
    source = os.environ if parent is None else parent
    env = {k: v for k, v in source.items() if k in _PASSED}
    folder = str(home)
    env.update(
        {
            "HOME": folder,
            "XDG_CONFIG_HOME": os.path.join(folder, "config"),
            "XDG_CACHE_HOME": os.path.join(folder, "cache"),
            "XDG_DATA_HOME": os.path.join(folder, "data"),
            "TMPDIR": folder,
            "TEMP": folder,
            "TMP": folder,
        }
    )
    if sys.platform == "win32":
        env["USERPROFILE"] = folder
        env["LOCALAPPDATA"] = os.path.join(folder, "local")
        env["APPDATA"] = os.path.join(folder, "roaming")
    return env


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    return geteuid is not None and geteuid() == 0


def start(args: list[str], home: Path, log: Path) -> subprocess.Popen[bytes]:
    """Start the browser in a process group of its own, its output to ``log``.

    Refuses to start one as root: the browser always runs as SPARK's own unprivileged
    user (the image's ``spark`` user in the container).
    """
    if _is_root():
        raise BrowserUnavailable("SPARK does not start a browser as root; run SPARK as a user.")
    new_group = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    with open(log, "wb") as out:
        return subprocess.Popen(  # noqa: S603 - a fixed command line, no shell
            args,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            env=child_env(home),
            cwd=str(home),
            creationflags=new_group,
            start_new_session=os.name != "nt",
        )


def _exited(process: subprocess.Popen[bytes], seconds: float) -> bool:
    try:
        process.wait(seconds)
    except subprocess.TimeoutExpired:
        return False
    return True


def stop(process: subprocess.Popen[bytes], grace: float = 5.0) -> None:
    """Stop the browser and every helper it started (its own process group only)."""
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
        _exited(process, grace)
        return
    killpg = os.killpg

    def send(number: int) -> None:
        try:
            killpg(process.pid, number)
        except (ProcessLookupError, PermissionError):
            pass

    send(signal.SIGTERM)
    if not _exited(process, grace):
        send(signal.SIGKILL)
        _exited(process, grace)
    else:
        send(signal.SIGKILL)  # a helper that outlived the browser itself
