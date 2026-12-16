#!/usr/bin/env python3
"""
gpt-bridge MCP Server: lets Antigravity drive the local ChatGPT (Codex) desktop app.

- Sends prompts into the real desktop app window (codex:// deep links + clipboard + Ctrl+Enter)
  with cross-process UI locking, occlusion checks, and minimized/tray window restore.
- Reads GPT's replies and status from ~/.codex/sessions/ rollout logs (no fragile UI scraping).
- Pairs with wait_turn.py as a background watcher so Antigravity can end its turn and burn
  zero tokens while GPT works.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

BRIDGE_DIR = Path(__file__).resolve().parent
if str(BRIDGE_DIR) not in sys.path:
    sys.path.insert(0, str(BRIDGE_DIR))

from mcp.server.mcpserver import Image as MCPImage, MCPServer  # noqa: E402

import bridge_core as bc  # noqa: E402

mcp = MCPServer(
    name="gpt-bridge",
    instructions=(
        "Bridge to the local ChatGPT (Codex) desktop app on Windows. "
        "Workflow after calling gpt_new_thread or gpt_send: "
        "1) Launch the returned `wait_command` in the background via `run_command` "
        "(WaitMsBeforeAsync=1000, NotificationTimeoutSeconds=1800), "
        "2) briefly inform the user and END YOUR TURN with no further tool calls so you spend "
        "0 tokens while GPT thinks. If wait_command fails to start or exits non-zero (3=stalled/UI prompt, "
        "4=timeout, 6=app crashed, 7=watcher error), follow recovery with gpt_status / gpt_read / gpt_screenshot. "
        "When working on multiple concurrent projects, pass `project_path` to `gpt_send` to prevent thread mix-ups."
    ),
)


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


@mcp.tool()
def gpt_list_threads(limit: int = 15, cwd_filter: str | None = None) -> str:
    """
    List recent threads in the ChatGPT desktop app (most recently updated first).
    Args:
      limit: max threads to return (1..50, default 15).
      cwd_filter: optional project directory path to filter by.
    """
    limit = max(1, min(50, limit))
    return _dump({"ok": True, "threads": bc.list_threads(limit=limit, cwd_filter=cwd_filter)})


@mcp.tool()
def gpt_new_thread(prompt: str, project_path: str, timeout_min: int = 120) -> str:
    """
    Create and submit a new thread in the ChatGPT desktop app bound to `project_path`.
    Returns `thread_id`, `turn_id`, and `wait_command` to run in background via `run_command`.
    Args:
      prompt: full prompt to send to GPT.
      project_path: existing local workspace/project directory path.
      timeout_min: wait_command timeout in minutes (default 120).
    """
    res = bc.new_thread(prompt=prompt, project_path=project_path)
    if res.get("ok"):
        res["wait_command"] = bc.wait_command(res["thread_id"], res.get("turn_id"), timeout_min=timeout_min)
        res["next_step"] = (
            "Run `wait_command` in background (WaitMsBeforeAsync=1000, NotificationTimeoutSeconds=1800) "
            "and end your turn to wait with 0 token cost."
        )
    return _dump(res)


@mcp.tool()
def gpt_send(
    thread_id: str,
    prompt: str,
    force: bool = False,
    project_path: str | None = None,
    timeout_min: int = 120,
) -> str:
    """
    Send a follow-up prompt to an existing ChatGPT desktop app thread.
    Refuses if GPT is currently running unless `force=True` (steers/queues per desktop config).
    Pass `project_path` to verify the thread belongs to the intended project (recommended when
    multiple projects may run concurrently).
    Returns `thread_id`, `turn_id`, and `wait_command` to run in background via `run_command`.
    """
    res = bc.send_to_thread(thread_id=thread_id, prompt=prompt, force=force, project_path=project_path)
    if res.get("ok"):
        res["wait_command"] = bc.wait_command(res["thread_id"], res.get("turn_id"), timeout_min=timeout_min)
        res["next_step"] = (
            "Run `wait_command` in background (WaitMsBeforeAsync=1000, NotificationTimeoutSeconds=1800) "
            "and end your turn to wait with 0 token cost."
        )
    return _dump(res)


@mcp.tool()
def gpt_status(thread_id: str) -> str:
    """
    Non-blocking status check for a ChatGPT desktop thread
    (running / complete / aborted:* / aborted:app_not_running / empty).
    Includes `app_running`, `pending_calls`, `seconds_since_last_activity`, and `wait_command` if running.
    """
    st = bc.thread_status(thread_id)
    if st.get("state") == "running" and st.get("thread_id"):
        st["wait_command"] = bc.wait_command(st["thread_id"], st.get("last_turn_id"))
    return _dump(st)


@mcp.tool()
def gpt_read(
    thread_id: str,
    last_n: int = 1,
    include_commentary: bool = False,
    max_chars: int = 24000,
) -> str:
    """
    Read the latest N turns (user prompt, GPT final_answer, tool activity, optional commentary)
    from the ChatGPT desktop thread log. Pass last_n=0 to read all turns.
    """
    return _dump(
        bc.read_turns(
            thread_id=thread_id,
            last_n=last_n,
            include_commentary=include_commentary,
            max_chars=max_chars,
        )
    )


@mcp.tool()
def gpt_open_thread(thread_id: str) -> str:
    """
    Launch/restore the ChatGPT desktop app and navigate to `thread_id`.
    """
    return _dump(bc.open_thread(thread_id))


@mcp.tool(structured_output=False)
def gpt_screenshot(thread_id: str | None = None) -> list[Any]:
    """
    Capture a screenshot of the ChatGPT desktop app window (optionally navigating to `thread_id` first)
    and return the image directly so you can inspect UI approvals, questions, occlusion, or errors.
    """
    if thread_id:
        bc.open_thread(thread_id)
    screens_dir = BRIDGE_DIR / "screens"
    if screens_dir.exists():
        old = sorted(screens_dir.glob("chatgpt_*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in old[25:]:
            try:
                p.unlink()
            except OSError:
                pass
    shot = bc.screenshot()
    meta = _dump({"ok": True, "screenshot_path": shot["path"], "occluded_by": shot["occluded_by"]})
    return [meta, MCPImage(path=shot["path"], format="png")]


if __name__ == "__main__":
    mcp.run(transport="stdio")
