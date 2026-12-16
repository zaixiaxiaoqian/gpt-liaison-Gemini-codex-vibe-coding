"""
gpt-bridge core: drive the ChatGPT (Codex) desktop app on Windows.

Sending  : codex:// deep links (opens thread / new thread with prefilled prompt)
           + Win32 focus/occlusion guard + Ctrl+Enter on the ChatGPT window.
Reading  : the app's own rollout logs in %USERPROFILE%\\.codex\\sessions\\**\\rollout-*.jsonl
           (the desktop app writes every turn there; no UI scraping needed).

No third-party dependencies (ctypes only).
"""
from __future__ import annotations

import contextlib
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
SESSIONS_DIR = CODEX_HOME / "sessions"
SESSION_INDEX = CODEX_HOME / "session_index.jsonl"
BRIDGE_DIR = Path(__file__).resolve().parent
APP_PROCESS_NAMES = {"chatgpt.exe", "codex.exe"}
GUI_PROCESS_NAMES = {"chatgpt.exe"}
DEFAULT_APP_AUMID = "OpenAI.Codex_2p2nqsd0c76g0!App"
_CACHED_APP_AUMID: str | None = None
# ShellExecute / protocol activation is unreliable beyond ~2k chars; longer prompts use the clipboard.
MAX_DEEPLINK_URL = 1800
UI_MUTEX_NAME = "Local\\AgyGptBridgeUiLock"

THREAD_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_THREAD_LOCK = threading.Lock()

# --------------------------------------------------------------------------------------
# Rollout (session log) parsing
# --------------------------------------------------------------------------------------


def _same_path(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def _iter_rollout_files():
    if not SESSIONS_DIR.exists():
        return []
    return [p for p in SESSIONS_DIR.rglob("rollout-*.jsonl")]


def find_rollout(thread_id: str) -> Path | None:
    thread_id = thread_id.strip()
    cands = [p for p in _iter_rollout_files() if p.stem.endswith(thread_id)]
    if not cands:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime)


def read_events(path: Path) -> list[dict]:
    out = []
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass  # partially written last line
    return out


def _msg_text(payload: dict) -> str:
    parts = []
    for c in payload.get("content") or []:
        t = c.get("text")
        if t:
            parts.append(t)
    return "".join(parts)


def _is_real_user_text(text: str) -> bool:
    s = text.lstrip()
    return bool(s) and not (
        s.startswith("<environment_context>")
        or s.startswith("<user_instructions>")
        or s.startswith("<app-context>")
        or s.startswith("<turn_aborted>")
    )


def parse_thread(path: Path) -> dict:
    """Return structured info: meta + list of turns."""
    events = read_events(path)
    meta: dict = {"rollout": str(path)}
    turns: list[dict] = []
    cur: dict | None = None

    def new_turn(turn_id, ts):
        return {
            "turn_id": turn_id,
            "started_at": ts,
            "status": "running",
            "user": [],
            "commentary": [],
            "final_answer": None,
            "ended_at": None,
            "tool_items": {},
            "pending_calls": {},
            "last_activity": ts,
        }

    for ev in events:
        typ = ev.get("type")
        p = ev.get("payload") or {}
        ts = ev.get("timestamp")
        ptype = p.get("type")
        if typ == "session_meta":
            meta["thread_id"] = p.get("id") or p.get("session_id")
            meta["created_at"] = p.get("timestamp")
            if p.get("cwd"):
                meta["cwd"] = p.get("cwd")
        elif typ == "turn_context":
            meta["cwd"] = p.get("cwd", meta.get("cwd"))
            meta["approval_policy"] = p.get("approval_policy")
            meta["sandbox"] = (p.get("permission_profile") or {}).get("type") or p.get("sandbox_policy")
            meta["model"] = p.get("model")
            meta["effort"] = p.get("effort") or p.get("reasoning_effort")
        elif typ == "event_msg" and ptype == "task_started":
            cur = new_turn(p.get("turn_id"), ts)
            turns.append(cur)
        elif typ == "event_msg" and ptype == "task_complete":
            t = cur if cur and cur["turn_id"] == p.get("turn_id") else next(
                (x for x in reversed(turns) if x["turn_id"] == p.get("turn_id")), cur
            )
            if t:
                t["status"] = "complete"
                t["ended_at"] = ts
                t["pending_calls"].clear()
                if p.get("last_agent_message") and not t["final_answer"]:
                    t["final_answer"] = p.get("last_agent_message")
        elif typ == "event_msg" and ptype == "turn_aborted":
            t = next((x for x in reversed(turns) if x["turn_id"] == p.get("turn_id")), cur)
            if t:
                t["status"] = "aborted:" + str(p.get("reason"))
                t["ended_at"] = ts
                t["pending_calls"].clear()
        elif typ == "response_item" and ptype == "message" and cur is not None:
            role = p.get("role")
            text = _msg_text(p)
            if role == "user" and _is_real_user_text(text):
                cur["user"].append(text.strip())
            elif role == "assistant":
                if p.get("phase") == "final_answer":
                    cur["final_answer"] = text
                elif text:
                    cur["commentary"].append(text)
        elif typ == "response_item" and ptype in ("custom_tool_call", "function_call") and cur is not None:
            cid = p.get("call_id") or p.get("id")
            if cid:
                cur["pending_calls"][cid] = {"name": p.get("name"), "started_at": ts}
        elif typ == "response_item" and ptype in ("custom_tool_call_output", "function_call_output") and cur is not None:
            cid = p.get("call_id") or p.get("id")
            if cid:
                cur["pending_calls"].pop(cid, None)
        elif typ == "event_msg" and ptype == "item_completed" and cur is not None:
            item = p.get("item") or {}
            it = item.get("type")
            if it and it not in ("UserMessage", "AgentMessage", "Reasoning"):
                key = it + (":" + item["kind"] if item.get("kind") else "")
                cur["tool_items"][key] = cur["tool_items"].get(key, 0) + 1
        if cur is not None and ts:
            cur["last_activity"] = ts
    meta.setdefault("thread_id", _thread_id_from_name(path))
    meta["name"] = thread_names().get(meta.get("thread_id"), None)
    return {"meta": meta, "turns": turns}


def _thread_id_from_name(path: Path) -> str:
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$", path.stem)
    return m.group(1) if m else path.stem


def thread_names() -> dict:
    names = {}
    if SESSION_INDEX.exists():
        with open(SESSION_INDEX, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    o = json.loads(line)
                    names[o["id"]] = o.get("thread_name")
                except Exception:
                    pass
    return names


def _parse_ts(ts: str | None) -> float | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def thread_status(thread_id: str) -> dict:
    path = find_rollout(thread_id)
    if not path:
        return {"error": f"thread {thread_id} not found under {SESSIONS_DIR}"}
    info = parse_thread(path)
    turns = info["turns"]
    last = turns[-1] if turns else None
    # NTFS updates mtime lazily while the app holds the file open -> use the last event timestamp
    last_ts = _parse_ts(last["last_activity"]) if last else None
    idle_for = time.time() - (last_ts or path.stat().st_mtime)
    app_running = is_app_running()
    raw_state = last["status"] if last else "empty"
    effective_state = raw_state
    if raw_state == "running" and not app_running:
        effective_state = "aborted:app_not_running"

    st = {
        "thread_id": info["meta"].get("thread_id"),
        "name": info["meta"].get("name"),
        "cwd": info["meta"].get("cwd"),
        "model": info["meta"].get("model"),
        "approval_policy": info["meta"].get("approval_policy"),
        "sandbox": info["meta"].get("sandbox"),
        "turn_count": len(turns),
        "state": effective_state,
        "app_running": app_running,
        "window_present": bool(find_app_window(include_hidden=True)),
        "last_turn_id": last["turn_id"] if last else None,
        "last_turn_started_at": last["started_at"] if last else None,
        "pending_calls": list(last["pending_calls"].values()) if last and last["pending_calls"] else [],
        "seconds_since_last_activity": round(idle_for, 1),
    }
    if effective_state == "aborted:app_not_running":
        st["hint"] = (
            "The last turn never closed cleanly and ChatGPT.exe is not running (likely crashed or closed). "
            "Use gpt_open_thread / gpt_send to relaunch and recover."
        )
    elif raw_state == "running" and idle_for > 300:
        st["hint"] = (
            "Turn is 'running' but the log has been silent for >5 min: GPT may be waiting for an "
            "approval / option picker / user input / login / rate-limit in the app UI. Use gpt_screenshot to look."
        )
    return st


def read_turns(
    thread_id: str,
    last_n: int = 1,
    include_commentary: bool = False,
    max_chars: int = 20000,
) -> dict:
    path = find_rollout(thread_id)
    if not path:
        return {"error": f"thread {thread_id} not found"}
    info = parse_thread(path)
    sel = info["turns"][-last_n:] if last_n > 0 else info["turns"]
    out = []
    for t in sel:
        d = {
            "turn_id": t["turn_id"],
            "status": t["status"],
            "started_at": t["started_at"],
            "ended_at": t["ended_at"],
            "user_prompt": "\n\n".join(t["user"]),
            "final_answer": t["final_answer"],
            "tool_activity": t["tool_items"],
        }
        if include_commentary:
            d["commentary"] = t["commentary"]
        out.append(d)
    text = json.dumps(out, ensure_ascii=False)
    if len(text) > max_chars:
        for d in out:
            for k in ("commentary", "user_prompt", "final_answer"):
                v = d.get(k)
                if isinstance(v, str) and len(v) > 3000 and d is not out[-1]:
                    d[k] = v[:1500] + "\n...[truncated]...\n" + v[-1000:]
    return {"meta": info["meta"], "turns": out}


def list_threads(limit: int = 15, cwd_filter: str | None = None) -> list[dict]:
    files = [p for p in _iter_rollout_files() if not re.search(r"_[0-9a-f-]{36}$", p.stem)]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    names = thread_names()
    res = []
    for p in files:
        try:
            info = parse_thread(p)
        except OSError:
            continue
        meta = info["meta"]
        cwd = meta.get("cwd")
        if cwd_filter and not _same_path(cwd, cwd_filter):
            continue
        turns = info["turns"]
        last = turns[-1] if turns else None
        tid = meta.get("thread_id") or _thread_id_from_name(p)
        res.append(
            {
                "thread_id": tid,
                "name": names.get(tid),
                "cwd": cwd,
                "model": meta.get("model"),
                "state": (last["status"] if last else "empty"),
                "turn_count": len(turns),
                "updated": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
            }
        )
        if len(res) >= limit:
            break
    return res


# --------------------------------------------------------------------------------------
# Win32 helpers & cross-process lock
# --------------------------------------------------------------------------------------
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


WNDENUMPROC = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetForegroundWindow.restype = wt.HWND
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.IsIconic.argtypes = [wt.HWND]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.GetDpiForWindow.argtypes = [wt.HWND]
user32.GetDpiForWindow.restype = wt.UINT
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.WindowFromPoint.argtypes = [wt.POINT]
user32.WindowFromPoint.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND

kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GetCurrentThreadId.restype = wt.DWORD
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
kernel32.CreateMutexW.restype = wt.HANDLE
kernel32.CreateMutexW.argtypes = [wt.LPVOID, wt.BOOL, wt.LPCWSTR]
kernel32.WaitForSingleObject.restype = wt.DWORD
kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
kernel32.ReleaseMutex.argtypes = [wt.HANDLE]

user32.OpenClipboard.argtypes = [wt.HWND]
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = wt.LPVOID
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]

VK_RETURN, VK_CONTROL, VK_MENU, VK_SHIFT = 0x0D, 0x11, 0x12, 0x10
KEYEVENTF_KEYUP = 0x0002
CF_UNICODETEXT = 13
GA_ROOT = 2
WAIT_OBJECT_0 = 0x00000000
WAIT_ABANDONED = 0x00000080


@contextlib.contextmanager
def _ui_lock(timeout_sec: float = 60.0):
    """Serialize UI + clipboard operations across both threads and separate MCP processes."""
    if not _THREAD_LOCK.acquire(timeout=timeout_sec):
        raise TimeoutError("timed out waiting for in-process UI lock")
    h_mutex = kernel32.CreateMutexW(None, False, UI_MUTEX_NAME)
    acquired_mutex = False
    try:
        if h_mutex:
            res = kernel32.WaitForSingleObject(h_mutex, int(timeout_sec * 1000))
            if res not in (WAIT_OBJECT_0, WAIT_ABANDONED):
                raise TimeoutError("timed out waiting for cross-process gpt-bridge UI lock (another project is currently sending)")
            acquired_mutex = True
        yield
    finally:
        if h_mutex:
            if acquired_mutex:
                kernel32.ReleaseMutex(h_mutex)
            kernel32.CloseHandle(h_mutex)
        _THREAD_LOCK.release()


def is_app_running() -> bool:
    """Return True if the ChatGPT/Codex desktop GUI process is currently alive."""
    snap = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == wt.HANDLE(-1).value:
        return bool(find_app_window(include_hidden=True))
    try:
        pe = PROCESSENTRY32W()
        pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(pe))
        while ok:
            if pe.szExeFile.lower() in GUI_PROCESS_NAMES:
                return True
            ok = kernel32.Process32NextW(snap, ctypes.byref(pe))
    finally:
        kernel32.CloseHandle(snap)
    # Fallback in case future app versions name the GUI process Codex.exe
    return bool(find_app_window(include_hidden=True))


def _proc_name(pid: int) -> str:
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = wt.DWORD(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        kernel32.CloseHandle(h)


def _window_title(hwnd) -> str:
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def find_app_window(include_hidden: bool = True):
    """Locate the ChatGPT Electron window (handles normal, minimized/iconic, and tray-hidden states)."""
    found = []

    def cb(hwnd, _):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if _proc_name(pid.value) not in APP_PROCESS_NAMES:
            return True
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        if not cls.value.startswith("Chrome_WidgetWin"):
            return True
        visible = bool(user32.IsWindowVisible(hwnd))
        iconic = bool(user32.IsIconic(hwnd))
        title = _window_title(hwnd)
        r = wt.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(r))
        w, h = r.right - r.left, r.bottom - r.top
        area = w * h
        if visible and not iconic and w >= 250 and h >= 250:
            found.append((3, 1 if title else 0, area, hwnd))
        elif visible and iconic:
            # Minimized windows report (-32000, -32000) 160x28 on Windows; must still be matched!
            found.append((2, 1 if title else 0, 0, hwnd))
        elif include_hidden and title:
            found.append((1, 1, area, hwnd))
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    if not found:
        return None
    found.sort(reverse=True)
    return found[0][3]


def _key(vk, up=False):
    user32.keybd_event(vk, 0, KEYEVENTF_KEYUP if up else 0, 0)


def _press(vk):
    _key(vk)
    time.sleep(0.03)
    _key(vk, True)


def _chord(mod, vk):
    _key(mod)
    time.sleep(0.03)
    _press(vk)
    time.sleep(0.03)
    _key(mod, True)


def focus_app(timeout: float = 7.0):
    """Restore (if minimized/tray-hidden) and bring ChatGPT window to foreground. Returns hwnd or None."""
    deadline = time.time() + timeout
    hwnd = None
    while time.time() < deadline:
        hwnd = find_app_window(include_hidden=True)
        if hwnd:
            break
        time.sleep(0.3)
    if not hwnd:
        return None
    if not user32.IsWindowVisible(hwnd):
        user32.ShowWindow(hwnd, 5)  # SW_SHOW
        time.sleep(0.25)
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        time.sleep(0.4)

    cur_tid = kernel32.GetCurrentThreadId()
    for _ in range(6):
        if user32.GetForegroundWindow() == hwnd and not user32.IsIconic(hwnd):
            return hwnd
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            _key(VK_MENU)
            _key(VK_MENU, True)
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        time.sleep(0.25)
    return hwnd if user32.GetForegroundWindow() == hwnd else None


def window_rect(hwnd):
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _composer_point(hwnd) -> tuple[int, int]:
    l, t, r, b = window_rect(hwnd)
    scale = (user32.GetDpiForWindow(hwnd) or 96) / 96.0
    x = l + int((r - l) * 0.48)
    y = b - int(80 * scale)
    return x, y


def _occlusion_info(hwnd, x: int, y: int) -> str | None:
    """Return blocking window description if another window covers (x, y); else None."""
    wfp = user32.WindowFromPoint(wt.POINT(x, y))
    if not wfp:
        return "unknown window (WindowFromPoint returned null)"
    root = user32.GetAncestor(wfp, GA_ROOT) or wfp
    if root == hwnd:
        return None
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(root, ctypes.byref(pid))
    return f"'{_window_title(root)}' ({_proc_name(pid.value) or 'pid=' + str(pid.value)})"


def click_composer(hwnd):
    """Verify composer is unoccluded, then click inside the composer text box."""
    x, y = _composer_point(hwnd)
    occ = _occlusion_info(hwnd, x, y)
    if occ:
        focus_app(2.5)
        x, y = _composer_point(hwnd)
        occ = _occlusion_info(hwnd, x, y)
        if occ:
            raise RuntimeError(
                f"ChatGPT composer at ({x},{y}) is occluded by another window: {occ}. "
                "Cannot safely click/send; minimize/move the covering window or call gpt_screenshot."
            )
    old = wt.POINT()
    user32.GetCursorPos(ctypes.byref(old))
    user32.SetCursorPos(x, y)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    user32.mouse_event(0x0004, 0, 0, 0, 0)
    time.sleep(0.15)
    user32.SetCursorPos(old.x, old.y)


def _get_clipboard_text():
    if not user32.OpenClipboard(None):
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p)
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def _set_clipboard_text(text: str):
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    for _ in range(10):
        if user32.OpenClipboard(None):
            break
        time.sleep(0.1)
    else:
        raise RuntimeError("cannot open clipboard")
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0002, size)  # GMEM_MOVEABLE
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, size)
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        user32.CloseClipboard()


def screenshot(out_path: str | None = None) -> dict:
    with _ui_lock():
        if not ensure_app_running():
            raise RuntimeError("ChatGPT window not found and could not be started")
        hwnd = focus_app(5) or find_app_window(include_hidden=True)
        if not hwnd:
            raise RuntimeError("ChatGPT window not found")
        if not user32.IsWindowVisible(hwnd):
            user32.ShowWindow(hwnd, 5)
            time.sleep(0.3)
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)
            time.sleep(0.5)
        time.sleep(0.3)
        l, t, r, b = window_rect(hwnd)
        cx, cy = _composer_point(hwnd)
        occ = _occlusion_info(hwnd, cx, cy)
        out = out_path or str(BRIDGE_DIR / "screens" / f"chatgpt_{datetime.now():%Y%m%d_%H%M%S}.png")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        ps = (
            "Add-Type -AssemblyName System.Drawing;"
            "Add-Type 'using System.Runtime.InteropServices; public class D{[DllImport(\"user32.dll\")] public static extern bool SetProcessDPIAware();}';"
            "[D]::SetProcessDPIAware() | Out-Null;"
            f"$b=New-Object System.Drawing.Bitmap {max(1, r - l)},{max(1, b - t)};$g=[System.Drawing.Graphics]::FromImage($b);"
            f"$g.CopyFromScreen({l},{t},0,0,$b.Size);$b.Save('{out}')"
        )
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True, capture_output=True, timeout=30)
        return {"path": out, "occluded_by": occ}


# --------------------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------------------

def _open_url(url: str):
    os.startfile(url)


def _resolve_app_aumid() -> str:
    global _CACHED_APP_AUMID
    if _CACHED_APP_AUMID:
        return _CACHED_APP_AUMID
    try:
        out = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "$p=Get-AppxPackage -Name 'OpenAI.Codex' -ErrorAction SilentlyContinue | Select-Object -First 1; "
                "if($p){$p.PackageFamilyName + '!App'}",
            ],
            capture_output=True,
            text=True,
            timeout=8,
        ).stdout.strip()
        if out and "!App" in out:
            _CACHED_APP_AUMID = out
            return out
    except Exception:
        pass
    _CACHED_APP_AUMID = DEFAULT_APP_AUMID
    return _CACHED_APP_AUMID


def ensure_app_running(timeout: float = 25.0) -> bool:
    if find_app_window(include_hidden=True):
        return True
    aumid = _resolve_app_aumid()
    subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{aumid}"])
    deadline = time.time() + timeout
    while time.time() < deadline:
        if find_app_window(include_hidden=True):
            time.sleep(3.0)
            return True
        time.sleep(0.5)
    # Final fallback: try URI activation if AUMID launch did not surface a window
    try:
        os.startfile("codex://launch")
        deadline2 = time.time() + 10.0
        while time.time() < deadline2:
            if find_app_window(include_hidden=True):
                time.sleep(2.5)
                return True
            time.sleep(0.5)
    except Exception:
        pass
    return False


def _canon(s: str) -> str:
    # ProseMirror serializes pasted newlines as `\\\n` and may escape markdown punctuation.
    stripped = re.sub(r"[\W_]+", "", s or "", flags=re.UNICODE)
    if stripped:
        return stripped.lower()
    return re.sub(r"[\s\\]+", "", s or "")


def _snapshot_turn_counts(paths) -> dict[str, int]:
    """Map turn_id -> number of user messages already recorded before sending."""
    snap: dict[str, int] = {}
    for p in paths:
        if not p:
            continue
        try:
            for t in parse_thread(p)["turns"]:
                if t["turn_id"]:
                    snap[t["turn_id"]] = len(t["user"])
        except Exception:
            pass
    return snap


def _wait_user_message_in(
    path_getter,
    prompt: str,
    baseline: dict[str, int],
    timeout: float,
    expected_cwd: str | None = None,
):
    """Poll rollout(s) until a new turn or newly appended user message matches our prompt (and cwd)."""
    want = _canon(prompt)[:50]
    deadline = time.time() + timeout
    while time.time() < deadline:
        for path in path_getter():
            if not path:
                continue
            try:
                info = parse_thread(path)
            except Exception:
                continue
            cwd = info["meta"].get("cwd")
            if expected_cwd and cwd and not _same_path(cwd, expected_cwd):
                continue
            for t in reversed(info["turns"]):
                tid_turn = t["turn_id"]
                prev_cnt = baseline.get(tid_turn, 0)
                new_msgs = t["user"][prev_cnt:]
                if not new_msgs:
                    continue
                if any(want and want in _canon(u) for u in new_msgs):
                    return info["meta"].get("thread_id"), tid_turn
        time.sleep(0.6)
    return None, None


def _prepare_prompt(prompt: str, base_url: str, extra: dict):
    """Return (url, use_clipboard)."""
    q = dict(extra)
    q["prompt"] = prompt
    url = base_url + "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
    if len(url) <= MAX_DEEPLINK_URL and "\n" not in prompt and "\r" not in prompt:
        return url, False
    url = base_url + ("?" + urllib.parse.urlencode(extra, quote_via=urllib.parse.quote) if extra else "")
    return url, True


def _submit(prompt: str, url: str, use_clipboard: bool, verify, retries: int = 1):
    """Open deep link, (paste), press Ctrl+Enter, verify via rollout. Returns (thread_id, turn_id, method)."""
    with _ui_lock():
        if not ensure_app_running():
            raise RuntimeError("ChatGPT desktop app is not running and could not be started")
        _open_url(url)
        time.sleep(1.8)
        hwnd = focus_app()
        if not hwnd:
            raise RuntimeError("could not bring ChatGPT window to the foreground (is a UAC/fullscreen window on top?)")
        time.sleep(0.4)
        saved_clip = None
        try:
            click_composer(hwnd)
            time.sleep(0.25)
            if use_clipboard:
                saved_clip = _get_clipboard_text()
                _set_clipboard_text(prompt)
                _chord(VK_CONTROL, ord("A"))
                time.sleep(0.1)
                _chord(VK_CONTROL, ord("V"))
                time.sleep(0.6)
            if user32.GetForegroundWindow() != hwnd:
                if not focus_app(3):
                    raise RuntimeError("lost foreground focus on ChatGPT window before submit")
                click_composer(hwnd)
                time.sleep(0.2)
            _chord(VK_CONTROL, VK_RETURN)
            method = "clipboard" if use_clipboard else "deeplink-prefill"
            tid, turn = verify(15)
            attempt = 0
            while not tid and attempt < retries:
                attempt += 1
                hwnd = focus_app(3)
                if hwnd:
                    click_composer(hwnd)
                    time.sleep(0.2)
                    _chord(VK_CONTROL, VK_RETURN)
                    method += "+click-retry"
                tid, turn = verify(12)
            return tid, turn, method
        finally:
            if saved_clip is not None:
                try:
                    _set_clipboard_text(saved_clip)
                except Exception:
                    pass


def send_to_thread(
    thread_id: str,
    prompt: str,
    force: bool = False,
    project_path: str | None = None,
) -> dict:
    thread_id = thread_id.strip()
    if not THREAD_ID_RE.match(thread_id):
        return {"ok": False, "error": "invalid thread id"}
    path = find_rollout(thread_id)
    if not path:
        return {"ok": False, "error": "thread not found in rollout logs"}
    st = thread_status(thread_id)
    if project_path and st.get("cwd") and not _same_path(project_path, st["cwd"]):
        return {
            "ok": False,
            "error": (
                f"project_path mismatch: thread {thread_id} belongs to '{st['cwd']}', "
                f"not '{os.path.abspath(project_path)}'. Refusing to mix project threads."
            ),
            "status": st,
        }
    if st.get("state") == "running" and not force:
        return {
            "ok": False,
            "error": "GPT is still working on this thread (state=running). Wait for it, or pass force=true to steer/queue.",
            "status": st,
        }
    baseline = _snapshot_turn_counts([path])
    url, clip = _prepare_prompt(prompt, f"codex://threads/{thread_id}", {})
    try:
        tid, turn, method = _submit(
            prompt,
            url,
            clip,
            lambda to: _wait_user_message_in(lambda: [find_rollout(thread_id)], prompt, baseline, to),
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not tid:
        return {
            "ok": False,
            "method": method,
            "error": "prompt was not observed in the thread log after sending. The text may still be sitting in the composer; call gpt_screenshot to inspect.",
        }
    return {
        "ok": True,
        "thread_id": tid,
        "turn_id": turn,
        "method": method,
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def new_thread(prompt: str, project_path: str) -> dict:
    project_path = os.path.abspath(project_path)
    if not os.path.isdir(project_path):
        return {"ok": False, "error": f"project path does not exist: {project_path}"}
    url, clip = _prepare_prompt(prompt, "codex://new", {"path": project_path})
    t_start = time.time()

    def recent_files():
        fs = [
            p
            for p in _iter_rollout_files()
            if not re.search(r"_[0-9a-f-]{36}$", p.stem) and p.stat().st_mtime >= t_start - 10
        ]
        return sorted(fs, key=lambda p: p.stat().st_mtime, reverse=True)[:12]

    baseline = _snapshot_turn_counts(recent_files())
    try:
        tid, turn, method = _submit(
            prompt,
            url,
            clip,
            lambda to: _wait_user_message_in(recent_files, prompt, baseline, to, expected_cwd=project_path),
        )
    except Exception as e:
        return {"ok": False, "error": str(e)}
    if not tid:
        return {
            "ok": False,
            "method": method,
            "error": "new thread not detected in logs. Call gpt_screenshot to inspect the app.",
        }
    return {"ok": True, "thread_id": tid, "turn_id": turn, "method": method, "project_path": project_path}


def open_thread(thread_id: str) -> dict:
    with _ui_lock():
        if not ensure_app_running():
            return {"ok": False, "error": "ChatGPT desktop app is not running and could not be started"}
        _open_url(f"codex://threads/{thread_id.strip()}")
        hwnd = focus_app(5)
        return {"ok": True, "focused": bool(hwnd)}


def wait_command(thread_id: str, turn_id: str | None = None, timeout_min: int = 120) -> str:
    py = BRIDGE_DIR / ".venv" / "Scripts" / "python.exe"
    cmd = f'& "{py}" "{BRIDGE_DIR / "wait_turn.py"}" --thread {thread_id}'
    if turn_id:
        cmd += f" --turn {turn_id}"
    cmd += f" --timeout-min {timeout_min}"
    return cmd
