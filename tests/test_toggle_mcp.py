"""CI-safe tests for scripts/toggle_mcp.ps1 using isolated temporary config files."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="PowerShell script requires Windows"
)


def _run_toggle(script_path: Path, *extra_args: str) -> subprocess.CompletedProcess[str]:
    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(script_path),
        *extra_args,
    ]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def test_toggle_mcp_full_cycle_preserves_siblings_and_backups(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    script = repo_root / "scripts" / "toggle_mcp.ps1"
    assert script.is_file()

    cfg_path = tmp_path / "mcp_config.json"
    initial_data = {
        "mcpServers": {
            "existing-custom-mcp": {
                "command": "python",
                "args": ["custom_server.py"],
                "env": {"CUSTOM_FLAG": "1"},
            }
        }
    }
    cfg_path.write_text(json.dumps(initial_data, indent=2), encoding="utf-8")

    # 1. Initial -Status -> DISABLED
    res_status_0 = _run_toggle(script, "-Status", "-ConfigPath", str(cfg_path))
    assert res_status_0.returncode == 0, res_status_0.stderr
    assert "DISABLED" in res_status_0.stdout

    # 2. -Enable with custom -UvCacheDir
    cache_dir = tmp_path / "uv-cache"
    res_enable = _run_toggle(
        script,
        "-Enable",
        "-ConfigPath",
        str(cfg_path),
        "-UvCacheDir",
        str(cache_dir),
    )
    assert res_enable.returncode == 0, res_enable.stderr
    assert "STATUS: ENABLED" in res_enable.stdout

    # Verify UTF-8 without BOM
    raw_bytes = cfg_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "mcp_config.json must be UTF-8 without BOM"

    enabled_json = json.loads(raw_bytes.decode("utf-8"))
    servers = enabled_json["mcpServers"]
    assert "existing-custom-mcp" in servers
    assert servers["existing-custom-mcp"]["args"] == ["custom_server.py"]
    assert servers["existing-custom-mcp"]["env"]["CUSTOM_FLAG"] == "1"
    assert "windows-mcp" in servers
    assert servers["windows-mcp"]["command"] == "uvx"
    assert "windows-mcp" in servers["windows-mcp"]["args"]
    assert servers["windows-mcp"]["env"]["UV_CACHE_DIR"] == str(cache_dir)

    # Verify backup created
    backups_after_enable = list(tmp_path.glob("mcp_config.json.bak.*"))
    assert len(backups_after_enable) >= 1

    # 3. -Status -> ENABLED
    res_status_1 = _run_toggle(script, "-Status", "-ConfigPath", str(cfg_path))
    assert res_status_1.returncode == 0, res_status_1.stderr
    assert "ENABLED" in res_status_1.stdout

    # 4. -Disable -> removes windows-mcp, keeps existing-custom-mcp, creates backup
    res_disable = _run_toggle(script, "-Disable", "-ConfigPath", str(cfg_path))
    assert res_disable.returncode == 0, res_disable.stderr
    assert "STATUS: DISABLED" in res_disable.stdout

    disabled_json = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "windows-mcp" not in disabled_json["mcpServers"]
    assert disabled_json["mcpServers"]["existing-custom-mcp"]["command"] == "python"
    assert len(list(tmp_path.glob("mcp_config.json.bak.*"))) >= 2

    # 5. Re-enable -> ENABLED again
    res_reenable = _run_toggle(script, "-Enable", "-ConfigPath", str(cfg_path))
    assert res_reenable.returncode == 0, res_reenable.stderr
    res_status_2 = _run_toggle(script, "-Status", "-ConfigPath", str(cfg_path))
    assert res_status_2.returncode == 0
    assert "ENABLED" in res_status_2.stdout
