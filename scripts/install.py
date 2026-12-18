#!/usr/bin/env python3
"""
Installer / checker / uninstaller for gpt-bridge on Windows.
Invoked by install.bat (or directly via `python scripts/install.py`).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import winreg
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO_DIR = Path(__file__).resolve().parent.parent
VENV_DIR = REPO_DIR / ".venv"
VENV_PY = VENV_DIR / "Scripts" / "python.exe"
SERVER_PY = REPO_DIR / "gpt_bridge_server.py"
REQ_FILE = REPO_DIR / "requirements.txt"

GEMINI_CONFIG_DIR = Path.home() / ".gemini" / "config"
MCP_CONFIG_PATH = GEMINI_CONFIG_DIR / "mcp_config.json"
AG_SKILL_SRC = REPO_DIR / "skills" / "antigravity" / "gpt-liaison"
AG_SKILL_DST = GEMINI_CONFIG_DIR / "skills" / "gpt-liaison"

CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
CODEX_SKILL_SRC = REPO_DIR / "skills" / "codex" / "ag-liaison"
CODEX_SKILL_DST = CODEX_HOME / "skills" / "ag-liaison"


def _step(msg: str) -> None:
    print(f"\n==> {msg}")


def _ok(msg: str) -> None:
    print(f"  [OK] {msg}")


def _warn(msg: str) -> None:
    print(f"  [WARN] {msg}")


def _err(msg: str) -> None:
    print(f"  [ERROR] {msg}", file=sys.stderr)


def check_platform() -> None:
    if os.name != "nt":
        raise RuntimeError("gpt-bridge targets Windows 10/11 (Win32 API + codex:// protocol).")
    if sys.version_info < (3, 10):
        raise RuntimeError(f"Python 3.10+ required, found {sys.version.split()[0]}.")
    _ok(f"Python {sys.version.split()[0]} on Windows")


def check_codex_desktop() -> bool:
    has_protocol = False
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "codex"):
            has_protocol = True
    except OSError:
        pass

    has_appx = False
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", "(Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction SilentlyContinue).PackageFamilyName"],
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
        has_appx = bool(out)
    except Exception:
        pass

    if has_appx or has_protocol:
        _ok(f"ChatGPT (Codex) Desktop detected (appx={has_appx}, codex://={has_protocol})")
        return True
    _warn(
        "ChatGPT (Codex) Desktop app was not detected (no OpenAI.Codex package or codex:// protocol). "
        "Install & sign in to the Windows ChatGPT desktop app before using gpt-bridge."
    )
    return False


def _venv_has_mcp_v2() -> bool:
    if not VENV_PY.exists():
        return False
    probe = subprocess.run(
        [str(VENV_PY), "-c", "from mcp.server.mcpserver import MCPServer; print('ok')"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return probe.returncode == 0 and "ok" in probe.stdout


def setup_venv(upgrade: bool = False) -> None:
    _step("Setting up Python virtual environment (.venv)")
    if VENV_PY.exists():
        probe = subprocess.run([str(VENV_PY), "--version"], capture_output=True, text=True, timeout=10)
        if probe.returncode != 0:
            _warn("Existing .venv seems broken; recreating...")
            shutil.rmtree(VENV_DIR, ignore_errors=True)

    if not VENV_PY.exists():
        subprocess.run([sys.executable, "-m", "venv", str(VENV_DIR)], check=True)
        _ok(f"Created {VENV_DIR}")
    else:
        _ok(f"Using existing {VENV_DIR}")

    if upgrade or not _venv_has_mcp_v2():
        cmd = [str(VENV_PY), "-m", "pip", "install", "-r", str(REQ_FILE)]
        if upgrade:
            cmd.append("--upgrade")
        print("  Installing dependencies (mcp>=2.0.0)...")
        subprocess.run(cmd, check=True)
        if not _venv_has_mcp_v2():
            raise RuntimeError("Installed mcp package does not provide mcp.server.mcpserver.MCPServer (need mcp>=2.0.0).")
        _ok("Installed Python dependencies")
    else:
        _ok("Dependencies already satisfied (mcp>=2.0.0); pass --upgrade to force reinstall")


def _load_json(path: Path) -> dict:
    text = path.read_text(encoding="utf-8-sig").strip()
    if not text:
        return {}
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path} root must be a JSON object")
    return data


def register_mcp() -> None:
    _step(f"Registering MCP server in {MCP_CONFIG_PATH}")
    GEMINI_CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    data: dict = {}
    existed = MCP_CONFIG_PATH.exists()
    if existed:
        try:
            data = _load_json(MCP_CONFIG_PATH)
        except Exception as e:
            raise RuntimeError(f"Refusing to overwrite invalid JSON in {MCP_CONFIG_PATH}: {e}") from e

    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        raise RuntimeError(f"'mcpServers' in {MCP_CONFIG_PATH} is not a JSON object")

    new_entry = {
        "command": str(VENV_PY),
        "args": [str(SERVER_PY)],
    }
    if servers.get("gpt-bridge") == new_entry:
        _ok("mcp_config.json already up-to-date (existing servers preserved)")
        return

    if existed:
        bak = MCP_CONFIG_PATH.with_suffix(".json.bak")
        shutil.copy2(MCP_CONFIG_PATH, bak)
        _ok(f"Backed up existing config to {bak.name}")

    servers["gpt-bridge"] = new_entry
    MCP_CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _ok(f"Registered 'gpt-bridge' (command={VENV_PY})")


def _copy_skill_dir(src: Path, dst: Path, label: str) -> None:
    if not src.exists():
        raise FileNotFoundError(f"Missing skill source directory: {src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)
    _ok(f"Installed {label} -> {dst}")


def install_skills() -> None:
    _step("Installing Antigravity & Codex liaison skills")
    _copy_skill_dir(AG_SKILL_SRC, AG_SKILL_DST, "Antigravity skill (gpt-liaison)")
    _copy_skill_dir(CODEX_SKILL_SRC, CODEX_SKILL_DST, "Codex skill (ag-liaison)")


def verify_mcp_stdio() -> None:
    _step("Verifying gpt-bridge MCP server startup")
    code = (
        "import asyncio\n"
        "from mcp import ClientSession, StdioServerParameters\n"
        "from mcp.client.stdio import stdio_client\n"
        "async def main():\n"
        f"    p = StdioServerParameters(command={str(VENV_PY)!r}, args=[{str(SERVER_PY)!r}])\n"
        "    async with stdio_client(p) as (r, w):\n"
        "        async with ClientSession(r, w) as s:\n"
        "            await s.initialize()\n"
        "            t = await s.list_tools()\n"
        "            print(','.join(x.name for x in t.tools))\n"
        "asyncio.run(main())\n"
    )
    res = subprocess.run([str(VENV_PY), "-c", code], capture_output=True, text=True, timeout=30)
    if res.returncode != 0:
        raise RuntimeError(f"MCP server smoke check failed:\n{res.stderr or res.stdout}")
    tools = [x.strip() for x in res.stdout.strip().splitlines()[-1].split(",") if x.strip()]
    expected = {
        "gpt_list_threads",
        "gpt_new_thread",
        "gpt_send",
        "gpt_status",
        "gpt_read",
        "gpt_open_thread",
        "gpt_screenshot",
    }
    if not expected.issubset(set(tools)):
        raise RuntimeError(f"Missing expected MCP tools. Got: {tools}")
    _ok(f"MCP stdio handshake OK ({len(tools)} tools: {', '.join(tools)})")


def check_only() -> int:
    _step("Checking gpt-bridge installation")
    ok = True
    try:
        check_platform()
    except Exception as e:
        _err(str(e))
        return 1
    check_codex_desktop()

    if _venv_has_mcp_v2():
        _ok(f".venv ready ({VENV_PY})")
    else:
        _err(f".venv missing or mcp>=2.0.0 not installed ({VENV_PY})")
        ok = False

    if MCP_CONFIG_PATH.exists():
        try:
            cfg = _load_json(MCP_CONFIG_PATH)
            entry = (cfg.get("mcpServers") or {}).get("gpt-bridge")
            if entry and Path(entry.get("command", "")) == VENV_PY:
                _ok(f"mcp_config.json registered ({MCP_CONFIG_PATH})")
            else:
                _warn(f"mcp_config.json missing or points elsewhere: {entry}")
                ok = False
        except Exception as e:
            _err(f"Invalid mcp_config.json: {e}")
            ok = False
    else:
        _warn(f"mcp_config.json not found ({MCP_CONFIG_PATH})")
        ok = False

    for label, p in [("gpt-liaison", AG_SKILL_DST / "SKILL.md"), ("ag-liaison", CODEX_SKILL_DST / "SKILL.md")]:
        if p.exists():
            _ok(f"Skill present: {label} ({p})")
        else:
            _warn(f"Skill missing: {label} ({p})")
            ok = False

    if _venv_has_mcp_v2():
        try:
            verify_mcp_stdio()
        except Exception as e:
            _err(str(e))
            ok = False

    return 0 if ok else 1


def uninstall() -> int:
    _step("Uninstalling gpt-bridge registrations & skills")
    if MCP_CONFIG_PATH.exists():
        try:
            data = _load_json(MCP_CONFIG_PATH)
            servers = data.get("mcpServers")
            if isinstance(servers, dict) and "gpt-bridge" in servers:
                shutil.copy2(MCP_CONFIG_PATH, MCP_CONFIG_PATH.with_suffix(".json.bak"))
                del servers["gpt-bridge"]
                MCP_CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                _ok(f"Removed 'gpt-bridge' from {MCP_CONFIG_PATH}")
            else:
                _ok("'gpt-bridge' was not present in mcp_config.json")
        except Exception as e:
            _err(f"Could not update {MCP_CONFIG_PATH}: {e}")
            return 1

    for label, d in [("gpt-liaison", AG_SKILL_DST), ("ag-liaison", CODEX_SKILL_DST)]:
        if d.exists():
            shutil.rmtree(d)
            _ok(f"Removed {label} ({d})")
        else:
            _ok(f"{label} already absent")

    print("\nDone. (Repository files and ~/.codex/sessions/ were left untouched.)")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Install or manage gpt-bridge.")
    ap.add_argument("--check", action="store_true", help="Verify installation without modifying files")
    ap.add_argument("--uninstall", action="store_true", help="Remove MCP registration and installed skills")
    ap.add_argument("--upgrade", action="store_true", help="Force reinstall/upgrade Python packages in .venv")
    ap.add_argument("--no-pause", action="store_true", help="Accepted when launched via install.bat")
    args = ap.parse_args()

    if args.uninstall:
        return uninstall()
    if args.check:
        return check_only()

    _step("Checking prerequisites")
    try:
        check_platform()
    except Exception as e:
        _err(str(e))
        return 1
    check_codex_desktop()

    try:
        setup_venv(upgrade=args.upgrade)
        register_mcp()
        install_skills()
        verify_mcp_stdio()
    except Exception as e:
        _err(str(e))
        return 1

    print("\n============================================================")
    print(" gpt-bridge installation completed!")
    print(f" - MCP Config : {MCP_CONFIG_PATH}")
    print(f" - AG Skill   : {AG_SKILL_DST}")
    print(f" - GPT Skill  : {CODEX_SKILL_DST}")
    print(" Next: Open a NEW Antigravity conversation (and restart")
    print(" ChatGPT desktop once if it was already open so it picks up $ag-liaison).")
    print("============================================================")
    return 0


if __name__ == "__main__":
    sys.exit(main())
