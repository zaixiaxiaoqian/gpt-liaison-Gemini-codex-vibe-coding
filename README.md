# gpt-bridge

> **让 Google Antigravity (AG) 直接驱动 Windows 本机 ChatGPT（Codex）桌面应用，实现「用户 ⇄ Antigravity ⇄ ChatGPT」三方共创与零 Token 挂起等待的 MCP 桥接工具。**

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D6)](#前置要求)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB)](#前置要求)
[![MCP](https://img.shields.io/badge/MCP-2.x%20(stdio)-000000)](#mcp-工具一览)
[![License](https://img.shields.io/badge/License-MIT-green)](./LICENSE)

---

## 目录

- [核心特性](#核心特性)
- [工作原理](#工作原理)
- [前置要求](#前置要求)
- [快速安装](#快速安装)
- [手动安装（可选）](#手动安装可选)
- [使用指南](#使用指南)
- [三方协作与项目决策账本](#三方协作与项目决策账本)
- [MCP 工具一览](#mcp-工具一览)
- [目录结构](#目录结构)
- [常见问题与注意事项](#常见问题与注意事项)
- [卸载](#卸载)
- [开源协议](#开源协议)

---

## 核心特性

1. **真实操纵桌面端 ChatGPT（Codex）应用**
   - 直接在你电脑上的 **ChatGPT 桌面应用（原 Codex Desktop）** 中建线程、切换项目、发消息，共享你的桌面端账号、权限与全部插件/电脑控制能力，**无需额外 OpenAI API Key**，也无需改动桌面端应用本体。
2. **等待 GPT 思考期间零 Token 消耗**
   - 发完提示词后，AG 在后台运行轻量守望脚本 `wait_turn.py` 并立刻结束本轮对话。GPT 思考或写代码期间，AG 不做无意义轮询（**0 token 消耗**）；GPT 一轮完成、异常退出或弹窗卡住时自动唤醒 AG 并附带完整回复。
3. **双向三方协作协议（`gpt-liaison` + `$ag-liaison`）**
   - 为 **Antigravity** 配备 `gpt-liaison` 技能，同时为 **ChatGPT 桌面端**配备原生 `$ag-liaison` 技能。
   - **三方都有决定权**：用户掌握最高决定权，AG 依据项目动态承担整理把关 / 联合主创 / 全局导演角色，GPT 作为对等工程与审美共创伙伴积极提出建议；GPT 提出大方向、架构或审美改动时，AG **绝不绕过用户拍板**；低风险局部微调则按比例分流直接推进。
4. **防误触与异常恢复机制**
   - **读日志而非脆弱 OCR**：通过桌面端自身的会话日志 `~/.codex/sessions/**/rollout-*.jsonl` 精确读取输入、工具活动与最终回复。
   - **跨进程互斥锁 + 防串线校验**：内置 Win32 命名互斥锁 `Local\AgyGptBridgeUiLock` 防止多窗口同时抢焦点/剪贴板；支持校验 `project_path` 防止多线程混淆。
   - **遮挡与最小化保护**：发送前自动恢复最小化/托盘窗口；通过 `WindowFromPoint` 校验输入框未被其他置顶/全屏窗口遮挡，绝不误把提示词发进别的程序。
   - **崩溃与卡顿识别**：实时检测 `ChatGPT.exe` 进程存活、交互式问答/选项弹窗及日志静默超时，配合截图工具 `gpt_screenshot` 定位卡点。

---

## 工作原理

```text
+-------------------+         MCP (stdio)          +-------------------------+
|                   |  gpt_new_thread / gpt_send   |                         |
|  Google           | ---------------------------> |  gpt_bridge_server.py   |
|  Antigravity (AG) | <--------------------------- |  & bridge_core.py       |
|  (gpt-liaison)    |   gpt_read / gpt_screenshot  +------------+------------+
|                   |                                           |
+---------+---------+                                           | codex:// deep link
          |                                                     | + clipboard + Ctrl+Enter
          | 后台运行 wait_turn.py                               v
          | (AG 结束本轮，0 token 等待)              +-------------------------+
          |                                          |  ChatGPT (Codex) 桌面版 |
          v                                          |  ($ag-liaison)          |
   wait_turn.py 监听日志 & 进程 -------------------> +------------+------------+
          |                                                     |
          | 完成(0) / UI等待(3) / 崩溃(6) 自动唤醒 AG            | 写入会话日志
          v                                                     v
   AG 独立验收项目文件 / 测试，决定继续迭代或汇报用户     ~/.codex/sessions/**/rollout-*.jsonl
```

---

## 前置要求

- **系统**：Windows 10 / Windows 11
- **Python**：`3.10` 或更高版本（安装脚本支持自动识别 `python` 或 `py -3`）
- **Google Antigravity**：支持 `~/.gemini/config/mcp_config.json` 与 `~/.gemini/config/skills/`
- **ChatGPT（Codex）Windows 桌面应用**（Store / MSIX 包 `OpenAI.Codex`，已登录账号）
  - **推荐桌面端配置**：
    1. 将工程信任 / 权限设为完全访问（避免每条命令弹窗等待审批）；
    2. 在三方共创复杂项目时，桌面端建议选用推理能力较强的模型（如 `gpt-5.6-terra` 等主力模型，轻量模型往往倾向于只做简短回复）。

---

## 快速安装

1. **克隆或下载本仓库到本地**（建议放在不含特殊符号的固定目录，例如 `D:\Tools\gpt-bridge`）：

   ```powershell
   git clone https://github.com/<your-username>/gpt-bridge.git
   cd gpt-bridge
   ```

2. **双击运行 [`install.bat`](./install.bat)**，或在终端执行：

   ```cmd
   install.bat
   ```

   安装脚本会自动完成以下步骤（无 PowerShell 执行策略限制）：
   - 检查 Windows 环境、Python 3.10+ 与本机 ChatGPT（Codex）桌面端；
   - 在当前仓库目录下创建 `.venv` 并安装 `requirements.txt`（`mcp>=2.0.0,<3.0.0`）；
   - 将 `gpt-bridge` 安全合并写入 `%USERPROFILE%\.gemini\config\mcp_config.json`（保留你原有的其他 MCP 配置并自动生成 `.bak` 备份）；
   - 安装 Antigravity 技能到 `%USERPROFILE%\.gemini\config\skills\gpt-liaison\`；
   - 安装 Codex 技能到 `%CODEX_HOME%\skills\ag-liaison\`（默认 `%USERPROFILE%\.codex\skills\ag-liaison\`）；
   - 自动启动 `gpt_bridge_server.py` 做一次完整的 MCP stdio 握手自检。

3. **生效**：
   - 在 Antigravity 中**新开一个对话窗口**（或在 MCP 面板刷新）；
   - 若 ChatGPT 桌面端此前已打开，建议重启一次使其识别新安装的 `$ag-liaison` 技能。

> 常用安装器参数：
> - `install.bat --check`：仅检查环境、配置、技能与 MCP 连通性，不修改文件
> - `install.bat --upgrade`：强制更新 `.venv` 中的依赖
> - `install.bat --uninstall`：卸载 MCP 注册与双端技能

---

## 手动安装（可选）

如果你不想运行批处理脚本，也可以按以下 4 步手动配置：

1. 创建虚拟环境并安装依赖：
   ```cmd
   python -m venv .venv
   .venv\Scripts\python.exe -m pip install -r requirements.txt
   ```
2. 在 `%USERPROFILE%\.gemini\config\mcp_config.json` 的 `mcpServers` 中加入（注意替换为你的实际路径）：
   ```json
   {
     "mcpServers": {
       "gpt-bridge": {
         "command": "D:\\path\\to\\gpt-bridge\\.venv\\Scripts\\python.exe",
         "args": [
           "D:\\path\\to\\gpt-bridge\\gpt_bridge_server.py"
         ]
       }
     }
   }
   ```
3. 将 `skills/antigravity/gpt-liaison` 复制到 `%USERPROFILE%\.gemini\config\skills\gpt-liaison`。
4. 将 `skills/codex/ag-liaison` 复制到 `%USERPROFILE%\.codex\skills\ag-liaison`（若设置了 `CODEX_HOME`，则放到 `%CODEX_HOME%\skills\ag-liaison`）。

---

## 使用指南

在新打开的 Antigravity 对话中，第一句话带出 **`gpt-liaison`**（以及可选的当前模型名、项目路径），AG 就会自动进入三方共创流程：

### 场景 1：开启一个新项目（推荐写法）

> 使用 `gpt-liaison` 和本地 ChatGPT 桌面端一起完成这个项目（你当前是 Gemini 4 Neon，项目路径：`D:\Projects\my-app`）。  
> 请先读取 `gpt-liaison` 技能说明，先跟我评估并确认你的决定权范围与核心需求，对齐后再给 GPT 开新对话。  
> 需求如下：<这里写你的想法>

- 如果希望 AG 在大方向和创意上担纲主力，可以补一句：*“核心创意、审美与架构大方向尽量由你（AG）先主导构思，跟我对齐后再交给 GPT 实现。”*

### 场景 2：小改动 / 局部优化（不废话直接干）

> 用 `gpt-liaison` 让 GPT 处理一下 `D:\Projects\my-app` 里的这个小调整：<具体需求>（低风险局部修改，你直接评估定稿并验收即可）。

### 场景 3：新窗口接续老项目

> 使用 `gpt-liaison` 接续 `D:\Projects\my-app` 的开发（你当前是 Gemini 4 ...）。  
> 请先阅读项目目录下的 `.gpt-bridge/decisions.md`，并用 `gpt_list_threads` 找回原线程后与我确认下一步。

---

## 三方协作与项目决策账本

- **三方角色分工**：
  - **User（用户）**：最高决定权；决定自己拍板哪些、下放哪些给 AG，以及最终验收结项。
  - **Antigravity（AG）**：按项目复杂程度在「整理把关（Mode A）⇄ 联合主创（Mode B）⇄ 全局导演（Mode C）」之间动态定权；负责独立审查真实文件与测试结果，以及在 GPT 提出大方向/审美改动时呈交用户定夺。
  - **GPT（桌面端）**：通过 `$ag-liaison` 明确知晓自己在与 Google Antigravity + 用户三方共创，鼓励主动挑盲区、提更好的架构或审美建议。
- **共享决策账本（`.gpt-bridge/decisions.md`）**：
  - 对于多轮非一次性项目，AG 会在项目目录下维护一份 `.gpt-bridge/decisions.md`（模板见 [`decisions_template.md`](./skills/antigravity/gpt-liaison/references/decisions_template.md)），记录：已确认需求、已确认设计方向、**用户否决过的方案（红线）**、双方/三方共识、未决问题、当前进度与下一步任务。
  - 无论对话持续几十轮、发生上下文压缩、还是新开 AG/GPT 线程，双方都围绕这份账本保持一致，防止方向漂移。

---

## MCP 工具一览

### `gpt-bridge` MCP 提供的工具

| 工具名 | 说明 |
|---|---|
| `gpt_list_threads(limit, cwd_filter)` | 列出 ChatGPT 桌面端最近对话，可按项目目录过滤 |
| `gpt_new_thread(prompt, project_path, timeout_min)` | 在桌面端新建绑定 `project_path` 的线程并发送首条提示词 |
| `gpt_send(thread_id, prompt, force, project_path, timeout_min)` | 向指定线程续发消息；建议传入 `project_path` 防止多项目串线 |
| `gpt_status(thread_id)` | 非阻塞查询当前状态（`running` / `complete` / `aborted:*` / `aborted:app_not_running` / `app_running` / `pending_calls`） |
| `gpt_read(thread_id, last_n, include_commentary, max_chars)` | 从桌面端日志读取最近 N 轮的输入、完整输出、工具活动与中间过程 |
| `gpt_open_thread(thread_id)` | 唤醒/恢复 ChatGPT 桌面窗口并跳转到指定线程 |
| `gpt_screenshot(thread_id)` | 截取桌面端窗口并返回 PNG 图片，同时返回遮挡窗口检测 `occluded_by` |

### `wait_turn.py` 退出码约定

| 退出码 | 含义 | AG 默认处理方式 |
|---|---|---|
| `0` | 本轮正常完成 | 输出 GPT 最终回复，AG 唤醒并独立验收项目 |
| `2` | 本轮被中止（`turn_aborted`） | 唤醒 AG 检查状态并决定恢复或询问用户 |
| `3` | `WAITING_FOR_UI` / `STALLED`（弹窗提问、审批、登录、限流或久无写入） | 调用 `gpt_screenshot` + `gpt_read` 查看界面卡点 |
| `4` | 达到等待上限（`TIMEOUT`） | 调用 `gpt_status` 判断是否在活跃执行，必要时续挂等待 |
| `5` | 找不到线程日志（`THREAD_NOT_FOUND`） | 核对 `thread_id` 与 `~/.codex/sessions` |
| `6` | `ChatGPT.exe` 在运行中途崩溃或关闭（`APP_CRASHED`） | 先读日志与工作区已落地改动，再用 `gpt_open_thread` 恢复 |
| `7` | 守望脚本异常（`WATCHER_ERROR`） | 先查 `gpt_status`，禁止盲目重发 |

---

## 目录结构

```text
gpt-bridge/
├── .gitignore
├── LICENSE
├── README.md
├── requirements.txt
├── install.bat                           # Windows 一键安装/检查/卸载入口
├── bridge_core.py                        # Win32 窗口控制、互斥锁、遮挡检测与 rollout 日志解析
├── gpt_bridge_server.py                  # MCP (stdio) 服务端
├── wait_turn.py                          # 零 Token 后台等待守望脚本
├── scripts/
│   └── install.py                        # 安装、配置合并与 MCP 自检逻辑
└── skills/
    ├── antigravity/
    │   └── gpt-liaison/                  # Antigravity 侧三方协作技能
    │       ├── SKILL.md
    │       └── references/
    │           └── decisions_template.md
    └── codex/
        └── ag-liaison/                   # ChatGPT (Codex) 桌面端原生协作技能
            ├── SKILL.md
            └── agents/
                └── openai.yaml
```

---

## 常见问题与注意事项

1. **发送瞬间会短暂抢占窗口焦点（约 2–3 秒）**
   - 因为依赖 `codex://` 深链接预填、必要时剪贴板粘贴（`Ctrl+V`）与 `Ctrl+Enter` 发送，发送期间请勿同时操作鼠标键盘；发送后会自动尝试恢复发送前的剪贴板纯文本内容。
2. **报错提示窗口被遮挡（`occluded by another window`）**
   - 说明目标发送坐标被置顶窗口、全屏应用或系统弹窗挡住。桥接层已主动拒绝盲目点击，请移开遮挡窗口或通过 `gpt_screenshot` 确认后再试。
3. **长时间卡在 `WAITING_FOR_UI` / `STALLED`**
   - 常见原因包括：桌面端弹出命令/操作审批框、模型反问选项、登录失效或达到配额/网络中断。调用 `gpt_screenshot` 即可直接看到桌面端界面情况。
4. **隐私与提交注意**
   - 本仓库 `.gitignore` 已排除 `.venv/`、`screens/`、`__pycache__/` 与 `*.bak`。请勿手动将 `screens/` 中的个人窗口截图或 `%USERPROFILE%\.codex\sessions\` 会话日志提交到公开仓库。

---

## 卸载

运行以下任一命令即可清理 `mcp_config.json` 中的 `gpt-bridge` 注册项和双端安装的技能目录（不会影响你的其他 MCP 配置、桌面端聊天记录或仓库源码）：

```cmd
install.bat --uninstall
```

---

## 开源协议

基于 [MIT License](./LICENSE) 开源。
