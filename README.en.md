# Gemini App Offload (`gemini-app-offload`)

[简体中文文档](README.md)

`gemini-app-offload` (version `1.2.1`) is a macOS plugin for Antigravity that routes eligible auxiliary tasks to a locally installed and signed-in `/Applications/Gemini.app`.

Using native macOS `AXUIElement` Accessibility APIs in the background against `/Applications/Gemini.app` (`com.google.GeminiMacOS`), the plugin evaluates 30 routing rules (`R01`–`R30`) to offload public-web deep research, pre-code architecture critiques, small self-contained diff reviews (`<= 300` lines), heterogeneous dual-track mathematical cross-checks, screenshot visual audits and OCR, large local document reads, Canvas source extraction, and prose polishing to the separate consumer quota of `Gemini.app`, while keeping core engineering edits and merge-gate reviews in Antigravity.

## Core Mechanism and Compliance Boundaries

`gemini-app-offload` is structured around Google Terms of Service compliance and least-privilege execution:

- **Native Desktop Accessibility Automation**: The Swift helper interacts exclusively with the official local `/Applications/Gemini.app` (`com.google.GeminiMacOS`) through macOS `AXUIElement` APIs under system Accessibility permission control.
- **No Proxy and No Credential Extraction**: The plugin does not open any HTTP or OpenAI-compatible proxy port, does not intercept network traffic, does not read browser or application Cookies, Keychain entries, or OAuth tokens, and does not patch application binaries or inject dynamic libraries.
- **Zero Third-Party Python Dependencies**: The Python orchestrator, router, hook, and MCP server rely solely on the macOS system `/usr/bin/python3` (3.9+) standard library.

## Key Architecture Behaviors (`v1.2.1`)

### 1. Single Primary Window Reuse, Dual-Layer Locking, and Reversible Standard Chat

- **Standard Window Filtering**: `getStandardWindows` filters `kAXWindowsAttribute` to elements with `AXRole == "AXWindow"` and `AXSubrole == "AXStandardWindow"`, excluding `AXDialog` mini floating windows.
- **Main Window Reuse and Background Launch**: `ensurePrimaryMainWindow` reuses the `Gemini.app` main window that provides sidebar capability and does not invoke New Window menus to create popup windows. When `Gemini.app` is not running and `auto_launch_gemini_app` is `true` (default), `ensureGeminiRunning` starts it in the background via `/usr/bin/open -g -j -b com.google.GeminiMacOS`. If window lookup shifts focus, the helper restores the previous frontmost application.
- **Reversible Standard Chat with Auto-Delete**: To work around an upstream issue where Gemini Temporary Chat ignores explicit model selections and falls back to `Auto` routing, `config/settings.json` defaults to `"chat_session_mode": "standard"` and `"auto_delete_standard_chat": true`. The helper starts a fresh standard chat so the chosen model and thinking tier apply, then deletes only the newly created conversation ID detected by diffing sidebar conversation IDs before and after sending, leaving existing history untouched. Once the upstream issue is fixed, set `chat_session_mode` back to `"temporary"` (or override via `local.json`, `GEMINI_OFFLOAD_CHAT_MODE=temporary`, or CLI `--chat-mode temporary`) to restore temporary chat without modifying code.
- **Dual-Layer Queueing Locks**: In Python, `OffloadEngine` serializes concurrent worker threads with an in-process `_inproc_window_lock` (`threading.Lock`) before spawning helper subprocesses. In Swift, the helper holds a cross-process `flock` on `~/.cache/gemini-app-subagents/ax_ui.lock` (overridable via `GEMINI_SUBAGENT_STATE_DIR`) across chat activation, model switching, prompt submission, response polling, original model restoration, optional newly created chat deletion, and resetting the window back to a clean new chat without closing the primary window.

### 2. Exact Model Matching and Sibling Plugin Interoperability

- **Multilingual Family and Thinking Tier Resolution**: The native Swift helper parses English and Chinese model families (`carbon`/`碳`, `neon`/`氖`, `hydrogen`/`氢`, `helium`/`氦`, `auto`, `pro`, `flash`, `ultra`) and thinking tiers (`xhigh`, `high`, `medium`, `low`, `default`, mapped from Chinese tier labels). In chat mode, requesting `high`, `medium`, or `xhigh` requires an exact tier match so `"Carbon 高"` does not match a standard `"Carbon"` tier. In task mode, where thinking depth is fixed server-side, matching checks family equality.
- **Shared or Standalone Execution with `gemini-app-subagents`**: When the sibling plugin `gemini-app-subagents` (overridable via `GEMINI_SUBAGENTS_DIR`) is present and its `bin/gemini-ax-subagent` supports all six required subcommands (`run-temp-chat`, `run-deep-research`, `run-canvas`, `dispatch-task-slot`, `poll-task-slot`, `test-model-match`) at version `>= 1.2.1`, `OffloadEngine` shares that controller by default (unless overridden via `GEMINI_OFFLOAD_AX_BIN`) and shares `ax_ui.lock`, `pool.lock`, `task_pool.json`, `slot_leases.json`, and `safety_gate` (invoked with `writable=False`) under `~/.cache/gemini-app-subagents`. When `gemini-app-subagents` is absent or below `1.2.1`, the plugin operates independently with its bundled `bin/gemini-ax-offload` and built-in read-only audit fallback.

### 3. `/deep-research` Dynamic Routing Hook (`R01`–`R03`)

`hooks.json` registers a `PreToolUse` hook (`hooks/pre_tool_guard.py`) matching `run_workflow` invocations of `deep_research.py`. The hook checks four local-coupling boundaries:

1. Private authenticated MCP tools (private repositories, Sentry alerts, personal Gmail, Calendar, Drive, Docs, Sheets, Slides, or internal tickets);
2. Local workspace source code, binary reverse engineering, or local and SSH command execution;
3. Local offline authority databases or verification scripts (such as offline statutory lookup, local DuckDB, or DOI verification scripts);
4. An explicit `force_local: true` argument or verbal local execution override.

If any boundary matches, the hook returns `allow` so the local workflow runs unchanged. For public-web topics, it returns `deny` and directs the caller to `offload_deep_research` (`native` for two-phase plan verification plus Canvas extraction, or `dual_blind` for 6-way confirm/contradict verification). Disabling the plugin removes the hook and restores the default workflow; unexpected parse errors fail open with `{}`.

### 4. Four-Tier Code Review Gate, Hallucination Guards, and Quota Fallback

- **Four-Tier Code Review Gate (`R04`–`R05`)**: Pre-code design critiques and self-contained diffs up to `300` lines route to a 3-way `Carbon High` blind review cluster with an anti-over-review preamble (`R04`). Cross-file mid-development prescreens route to read-only task slots (`R05`, `advisory_only: true`). Diffs over `300` lines, final reviews, `main` merge gates, and heavy multi-module refactors are blocked from offloading and retained in Antigravity.
- **Hallucination Guards (`R16`, `R28`, `R29`)**: Rule `R16` enforces blind Track A source isolation, small-scale bounds (`dim <= 16`, `steps <= 50`, `rtol <= 1e-6`), and a 2-round repair limit. Rule `R28` prohibits fabricating or guessing unverified DOIs. Rule `R29` requires verified statutory text injection when drafting Chinese legal documents.
- **Tiered Quota Fallback**: Rate limits trigger exponential backoff (`5s -> 15s -> 45s`). Upon quota exhaustion, the engine tries peer fallback models; if all peer models are exhausted, only non-heavy tasks estimated below `2000` total tokens return `allow_agy_local_micro_fallback`, while heavy channels or larger tasks return `pause_and_ask_user`.

## Requirements and Installation

### System Requirements

- macOS 14 or newer with Xcode Command Line Tools (`swiftc`).
- A legitimate local installation of `/Applications/Gemini.app` (`com.google.GeminiMacOS`) signed in to a user account, with macOS Accessibility permission granted to the host runtime.
- System `/usr/bin/python3` (3.9+).

### Install, Setup, and Uninstall

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-offload.git
cd gemini-app-offload
bash install.sh
```

`install.sh` supports `--target <dir>` (default `~/.gemini/config/plugins/gemini-app-offload`), `--dry-run`, and `--skip-build`. It rejects shallow or system paths and verifies `plugin.json` ownership before synchronizing an existing non-empty directory.

Use `scripts/setup.sh` to compile the Swift helper standalone or initialize read-only task slots, and `scripts/doctor.sh` to run diagnostics:

```bash
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --compile-only
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --prepare-pool --mount-dir /path/to/workspace --count 6
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/doctor.sh [--ci-smoke] [--json]
```

To remove the plugin (and optionally delete `~/.cache/gemini-app-offload`):

```bash
bash uninstall.sh [--target <dir>] [--purge-state] [--dry-run]
```

## Entrypoints

### 1. MCP Tools (Server `offload`)

`mcp_config.json` launches `bin/gemini-offload-mcp` (JSON-RPC 2.0 over stdio), exposing six tools under `gemini-app-offload_offload`:

| Tool | Purpose |
| :--- | :--- |
| `offload_route_decide` | Zero-cost classification against `R01`–`R30` and local retention boundaries. |
| `offload_execute` | General execution across temporary chats, 2-stage pipelines (`Neon High -> Hydrogen`), 6-way reverse-engineering batches, Canvas code extraction, and read-only task slots. |
| `offload_deep_research` | Public-web research execution (`auto`, `native` with `plan`/`confirm`/`auto`, or `dual_blind` 6-way verification). |
| `offload_review` | Four-tier code review gate for design critiques, `<= 300`-line small diffs, and advisory cross-file prescreens. |
| `offload_math_crosscheck` | Rule `R16` heterogeneous dual-track mathematical verification engine. |
| `offload_status` | Reports Accessibility readiness, sibling bridge status, and accumulated Antigravity token-savings ledger. |

### 2. Isomorphic CLI (`bin/gemini-offload`)

`bin/gemini-offload` provides eight subcommands matching the MCP capabilities:

- `decide`: Classify a task description against rules `R01`–`R30`.
- `exec`: Run general offload rules (`#06`–`#30`).
- `deep-research`: Run public-web research (`--strategy`, `--phase`, `--conv-id`, `--edit-plan`, `--force-local`).
- `review`: Run gated architecture critique, small diff blind review, or prescreen.
- `math-crosscheck`: Execute rule `R16` dual-track verification.
- `status`: Display health diagnostics, bridge state, and savings ledger (`--no-ax` skips live AX checks).
- `rules`: Print a summary of all 30 rules.
- `setup-guide`: Print the `Gemini.app` mounted folder and permission configuration guide.

## Configuration and State Files

- **Default Settings**: `config/settings.json` stores session mode flags (`chat_session_mode: "standard"`, `auto_delete_standard_chat: true`), concurrency limits (`6`), timeouts (`300`s default, `900`s deep research), rate-limit backoff (`[5, 15, 45]`s), micro fallback ceiling (`2000` tokens), diff ceiling (`300` lines), and math/hallucination guard parameters.
- **Local Overrides**: Place machine-specific overrides in `~/.config/gemini-app-offload/local.json` (or `GEMINI_OFFLOAD_LOCAL_CONFIG`); override session mode via `GEMINI_OFFLOAD_CHAT_MODE` / `GEMINI_OFFLOAD_AUTO_DELETE_CHAT`, and set `GEMINI_OFFLOAD_MATH_SSH_HOST` for remote math execution aliases.
- **State Directory**: Run logs, temporary prompt files, and `stats.json` are stored under `~/.cache/gemini-app-offload` (or `GEMINI_OFFLOAD_STATE_DIR`).

## Further Reading

- [30-Rule Matrix](skills/gemini-offload/references/rules-30-matrix.md)
- [One-Time Permission Setup](skills/gemini-offload/references/setup-always-allow.md)
- [CONTRIBUTING.md](CONTRIBUTING.md)
- [SECURITY.md](SECURITY.md)
