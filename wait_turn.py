"""
Block (cheaply, no LLM tokens) until GPT finishes a turn in the ChatGPT desktop app.

Run it as a BACKGROUND command from Antigravity; when it exits, the agent is woken up
with this script's stdout.

Exit codes:
  0 = turn complete
  2 = turn aborted / interrupted
  3 = stalled / waiting for UI input (approval, question, login, rate-limit)
  4 = timeout (turn still running; check gpt_status and re-launch wait_turn.py if active)
  5 = thread not found
  6 = ChatGPT.exe crashed or closed while turn was running
  7 = unexpected watcher error
"""
import argparse
import sys
import time
import traceback

sys.stdout.reconfigure(encoding="utf-8")
import bridge_core as bc  # noqa: E402


def _run(a) -> int:
    start = time.time()
    last_size, last_change = -1, time.time()
    app_missing_since: float | None = None

    while True:
        path = bc.find_rollout(a.thread)
        if not path:
            print(f"[gpt-bridge] THREAD_NOT_FOUND: thread {a.thread}")
            return 5

        info = bc.parse_thread(path)
        turns = info["turns"]
        turn = None
        if a.turn:
            turn = next((t for t in turns if t["turn_id"] == a.turn), None)
        elif turns:
            turn = turns[-1]

        if turn and turn["status"] != "running":
            latest = turns[-1]
            code = 0 if turn["status"] == "complete" else 2
            print(f"[gpt-bridge] GPT turn finished: status={turn['status']} thread={a.thread} turn={turn['turn_id']}")
            if turn["tool_items"]:
                print(f"tool activity: {turn['tool_items']}")
            fa = turn["final_answer"]
            if not fa and turn["commentary"]:
                fa = "[commentary only]\n" + "\n".join(turn["commentary"][-3:])
            fa = fa or "(no final answer text)"
            if len(fa) > a.max_chars:
                fa = fa[: a.max_chars] + f"\n...[truncated, {len(fa)} chars total; call gpt_read for full text]"
            print("----- GPT final answer -----")
            print(fa)
            if latest is not turn:
                print(f"NOTE: a newer turn {latest['turn_id']} exists (status={latest['status']}).")
            return code

        # Detect ChatGPT.exe crash / unexpected exit instead of waiting stall_min
        if not bc.is_app_running():
            if app_missing_since is None:
                app_missing_since = time.time()
            elif time.time() - app_missing_since >= 15:
                print(
                    f"[gpt-bridge] APP_CRASHED: ChatGPT.exe process is no longer running while thread={a.thread} "
                    f"turn={turn['turn_id'] if turn else a.turn} was still running. "
                    "Recovery: call gpt_status + gpt_read, inspect workspace files, then gpt_open_thread / gpt_send to resume."
                )
                return 6
        else:
            app_missing_since = None

        # Fast-detect interactive UI prompts (e.g. request_user_input / option picker)
        if turn and turn.get("pending_calls"):
            ui_calls = [
                c for c in turn["pending_calls"].values()
                if any(k in (c.get("name") or "").lower() for k in ("user_input", "userinput", "option_picker", "ask_user"))
            ]
            if ui_calls:
                ev_ts = bc._parse_ts(turn["last_activity"]) or time.time()
                if time.time() - ev_ts > 5:
                    print(
                        f"[gpt-bridge] WAITING_FOR_UI: GPT invoked {[c.get('name') for c in ui_calls]} "
                        f"in thread={a.thread} turn={turn['turn_id']}. Call gpt_screenshot and gpt_read to inspect."
                    )
                    return 3

        # NTFS mtime updates lazily while open -> track file size + last event timestamp
        size = path.stat().st_size
        if size != last_size:
            last_size, last_change = size, time.time()
        ev_ts = bc._parse_ts(turn["last_activity"]) if turn else None
        silent = time.time() - max(last_change, ev_ts or 0)
        if silent > a.stall_min * 60:
            print(
                f"[gpt-bridge] STALLED: thread log silent for {silent / 60:.1f} min while turn is running. "
                "GPT may be waiting for an approval / option pick / question / network or rate-limit in the app UI. "
                "Call gpt_screenshot and gpt_read to inspect."
            )
            return 3

        if time.time() - start > a.timeout_min * 60:
            print(
                f"[gpt-bridge] TIMEOUT after {a.timeout_min} min; turn still running "
                f"(last activity {silent:.0f}s ago). Call gpt_status and re-launch wait_turn.py if active."
            )
            return 4

        time.sleep(a.poll)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--thread", required=True)
    ap.add_argument("--turn", default=None, help="turn id returned by gpt_send / gpt_new_thread")
    ap.add_argument("--timeout-min", type=float, default=120)
    ap.add_argument("--stall-min", type=float, default=10)
    ap.add_argument("--poll", type=float, default=4)
    ap.add_argument("--max-chars", type=int, default=8000)
    a = ap.parse_args()
    try:
        sys.exit(_run(a))
    except Exception:
        print("[gpt-bridge] WATCHER_ERROR: unexpected exception in wait_turn.py:")
        traceback.print_exc()
        sys.exit(7)


if __name__ == "__main__":
    main()
