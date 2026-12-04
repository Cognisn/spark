"""Server-side rendering of charts and diagrams: the parts that need no browser.

* The browser is found the same way everywhere: a configured path first (refused with a
  clear reason when it is not there), then an installed Chrome, Chromium or Edge; with
  none, :class:`BrowserUnavailable` says what to install or set.
* The command line confines it: headless, a fresh profile, no extensions, no
  background networking, no new windows, no name resolution, every request that is
  not intercepted sent to a proxy that does not exist, and the sandbox off only when
  the setting says so (the container).
* The browser's environment carries none of SPARK's: no secret, credential or setting
  is inherited.
* Only the bundled assets are answered (no path outside them), and the page's policy
  allows nothing else.
* Options and settings are checked, and a PNG's pixel size is read from its header.
"""

from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path
from typing import Any

import pytest

from spark.rendering import browser as browser_mod
from spark.rendering import page
from spark.rendering.render import (
    BrowserUnavailable,
    RenderError,
    RenderOptions,
    RenderSettings,
    png_size,
    settings_from,
)


def test_a_configured_browser_is_used(tmp_path: Path) -> None:
    exe = tmp_path / "my-chrome"
    exe.write_bytes(b"")
    assert browser_mod.find_browser(str(exe)) == str(exe)


def test_a_configured_browser_that_is_missing_is_refused_with_its_reason(
    tmp_path: Path,
) -> None:
    with pytest.raises(BrowserUnavailable) as info:
        browser_mod.find_browser(str(tmp_path / "nowhere" / "chrome"))
    message = str(info.value)
    assert "rendering.browser" in message
    assert "not found" in message


def test_an_installed_browser_is_found(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    exe = tmp_path / "chromium"
    exe.write_bytes(b"")
    monkeypatch.setattr(browser_mod, "_candidates", lambda: [str(tmp_path / "missing"), str(exe)])
    assert browser_mod.find_browser(None) == str(exe)


def test_with_no_browser_the_reason_says_what_to_do(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(browser_mod, "_candidates", list)
    with pytest.raises(BrowserUnavailable) as info:
        browser_mod.find_browser(None)
    message = str(info.value)
    assert "Chrome, Chromium or Edge" in message
    assert "rendering.browser" in message


def test_the_candidates_cover_each_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_mod.shutil, "which", lambda name: None)
    for platform, expected in (
        ("linux", "/usr/bin/chromium"),
        ("darwin", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        ("win32", "msedge.exe"),
    ):
        monkeypatch.setattr(browser_mod.sys, "platform", platform)
        assert any(c.endswith(expected) for c in browser_mod._candidates()), platform


def test_the_command_line_confines_the_browser(tmp_path: Path) -> None:
    args = browser_mod.launch_args("/usr/bin/chromium", tmp_path / "profile", sandbox=True)
    assert args[0] == "/usr/bin/chromium"
    assert args[-1] == "about:blank"
    for flag in (
        "--headless",
        "--disable-gpu",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-component-update",
        "--disable-sync",
        "--no-first-run",
        "--no-default-browser-check",
        "--block-new-web-contents",
        "--remote-debugging-port=0",
        f"--user-data-dir={tmp_path / 'profile'}",
        "--host-resolver-rules=MAP * ~NOTFOUND",
        f"--proxy-server={browser_mod.NO_PROXY}",
        "--proxy-bypass-list=<-loopback>",
    ):
        assert flag in args, flag
    assert "--no-sandbox" not in args
    assert not any(a.startswith("--remote-allow-origins") for a in args)
    assert not any(a.startswith("--load-extension") for a in args)


def test_the_sandbox_is_off_only_when_the_setting_says_so(tmp_path: Path) -> None:
    args = browser_mod.launch_args("chrome", tmp_path, sandbox=False)
    assert "--no-sandbox" in args


def test_the_browser_inherits_no_secret_or_setting(tmp_path: Path) -> None:
    parent = {
        "PATH": "/usr/bin",
        "LANG": "en_AU.UTF-8",
        "AWS_SECRET_ACCESS_KEY": "x-dev-only",
        "AWS_SESSION_TOKEN": "x-dev-only",
        "SPARK__DATABASE__URL": "postgresql://example.invalid/db",
        "ANTHROPIC_API_KEY": "x-dev-only",
        "HOME": "/var/lib/spark",
        "XDG_CONFIG_HOME": "/var/lib/spark/config",
    }
    env = browser_mod.child_env(tmp_path, parent)
    assert env["PATH"] == "/usr/bin"
    assert env["LANG"] == "en_AU.UTF-8"
    for name in ("AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "ANTHROPIC_API_KEY"):
        assert name not in env
    assert not any(k.startswith("SPARK") for k in env)
    # Anything the browser writes goes to its throwaway folder, never SPARK's home.
    assert env["HOME"] == str(tmp_path)
    assert env["XDG_CONFIG_HOME"].startswith(str(tmp_path))
    assert env["XDG_CACHE_HOME"].startswith(str(tmp_path))


def test_only_the_bundled_assets_are_answered() -> None:
    for path in (
        "/",
        "/render.js",
        "/js/diagrams.js",
        "/vendor/echarts.min.js",
        "/vendor/mermaid.min.js",
        "/fonts/inter-latin-400.woff2",
    ):
        found = page.asset(page.ORIGIN + path)
        assert found is not None, path
        assert found.body, path
    for url in (
        page.ORIGIN + "/../../etc/passwd",
        page.ORIGIN + "/static/js/chat.js",
        page.ORIGIN + "/vendor/../render.js/x",
        "https://example.com/render.js",
        "http://render.spark.invalid/render.js",
        "http://127.0.0.1/",
        "data:text/html,hi",
    ):
        assert page.asset(url) is None, url


def test_a_query_string_does_not_change_what_is_answered() -> None:
    assert page.asset(page.ORIGIN + "/render.js?x=1") is not None
    assert page.asset(page.ORIGIN + "/nothing?/render.js") is None


def test_the_page_policy_allows_only_the_bundled_assets() -> None:
    root = page.asset(page.ORIGIN + "/")
    assert root is not None
    policy = dict(root.headers)["Content-Security-Policy"]
    directives = {d.strip().split(" ", 1)[0]: d.strip() for d in policy.split(";") if d.strip()}
    assert directives["default-src"] == "default-src 'none'"
    assert directives["script-src"] == f"script-src {page.ORIGIN}"
    assert directives["connect-src"] == "connect-src 'none'"
    assert directives["font-src"] == f"font-src {page.ORIGIN}"
    assert "unsafe-eval" not in policy
    for name in ("frame-src", "worker-src", "object-src", "form-action", "base-uri"):
        assert directives[name].endswith("'none'"), name
    html = root.body.decode()
    assert "<script>" not in html  # no inline script: the policy would refuse it anyway


def test_options_are_checked() -> None:
    assert RenderOptions().width == 1200
    assert RenderOptions().chart_height == 720
    assert RenderOptions(width=800, height=400).chart_height == 400
    for bad in (
        {"width": 100},
        {"width": 10_000},
        {"scale": 0.5},
        {"scale": 5},
        {"height": 50},
        {"theme": "neon"},
    ):
        with pytest.raises(ValueError):
            RenderOptions(**bad)


class _Settings:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)


def test_settings_are_read_from_configuration() -> None:
    assert settings_from(_Settings({})) == RenderSettings()
    read = settings_from(
        _Settings(
            {
                "rendering.browser": "/opt/chrome",
                "rendering.sandbox": "false",
                "rendering.time_limit": "12",
            }
        )
    )
    assert read == RenderSettings(browser="/opt/chrome", sandbox=False, time_limit=12.0)
    for bad in ({"rendering.time_limit": "0"}, {"rendering.time_limit": "soon"}):
        with pytest.raises(ValueError):
            settings_from(_Settings(bad))


def _png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def test_the_pixel_size_is_read_from_the_png() -> None:
    assert png_size(_png(2400, 1440)) == (2400, 1440)
    with pytest.raises(RenderError):
        png_size(b"GIF89a....")


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX user ids only")
def test_no_browser_is_started_as_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from spark.charts.artefact import Diagram
    from spark.rendering.render import render_png

    exe = tmp_path / "chrome"
    exe.write_bytes(b"")
    started: list[Any] = []
    monkeypatch.setattr(browser_mod.os, "geteuid", lambda: 0)
    monkeypatch.setattr(browser_mod.subprocess, "Popen", lambda *a, **k: started.append(a))
    with pytest.raises(RenderError) as info:
        render_png(
            Diagram("T", "", "flowchart TD\n A --> B"),
            settings=RenderSettings(str(exe)),
        )
    assert "root" in str(info.value)
    assert started == []
