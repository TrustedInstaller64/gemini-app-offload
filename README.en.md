# Gemini App Offload (`gemini-app-offload`)

[简体中文文档](README.md)

**A ToS-compliant, focus-free macOS plugin that intelligently offloads eligible auxiliary tasks from Antigravity to your local `Gemini.app`.**

Using macOS native `AXUIElement` APIs in the background against your legitimate local `/Applications/Gemini.app`, `gemini-app-offload` routes **30 curated task categories (`#01–#30`)** — including public-web deep research, pre-code design critique, small self-contained diff review (`<= 300` lines), heterogeneous dual-track mathematical cross-checking, screenshot OCR/anti-slop audits, large local document analysis, Canvas `.tex`/`.html` code extraction, and `Hydrogen` writing polish — to your separate `Gemini.app` consumer subscription quota while keeping core coding and merge-gate reviews strictly inside Antigravity.

## Highlights

- **Strict Google ToS Compliance**: Zero proxy servers, zero traffic interception, zero cookie/OAuth extraction, zero app binary patching. Pure macOS Accessibility automation + local read-only file boundaries.
- **Zero-Invasion `/deep-research` Hook (`#01–#03`)**: A `PreToolUse` hook inspects four hard local-coupling boundaries (private auth MCPs, local source/binary analysis, offline authority DBs, or explicit local override). Public-web research is offloaded to `Gemini.app` native Deep Research (two-phase plan confirmation + Canvas extraction) or a 6-way confirm/contradict blind pool. Disabling the plugin immediately restores the original local workflow.
- **Exact Model Family + Thinking Tier Selection**: Fixes substring matching pitfalls in Swift so `Carbon High`, `Carbon`, `Neon High`, and `Hydrogen` switch accurately, with silent background launch (`open -gj -b com.google.GeminiMacOS`).
- **Four-Tier Code Review Gate (`#04–#05`)**: Allows pre-code design critiques, `<= 300`-line 3-way `Carbon High` blind reviews, and advisory cross-file pre-screens while hard-blocking merge-gate / final reviews so they always stay on Antigravity's local `code-reviewer`.
- **Anti-Hallucination & Quota-Protection Guards**: Blind track isolation & 2-round breaker for math cross-checks (`#16`), no DOI fabrication (`#28`), mandatory verified statutory text injection for legal drafting (`#29`), and tiered fallback (`< 2,000 tokens` micro fallback vs `>= 2,000 tokens` pause-and-ask).
- **Drop-In Interop with `gemini-app-subagents`**: Automatically shares `ax_ui.lock`, `task_pool.json`, `slot_leases.json`, and `safety_gate` if `gemini-app-subagents` is installed, while remaining 100% standalone in CI or solo installations.

## Quick Install (macOS)

Requirements: macOS 14+, Xcode Command Line Tools (`swiftc`), `/Applications/Gemini.app`, system `/usr/bin/python3` (3.9+, zero third-party Python dependencies).

```bash
git clone https://github.com/TrustedInstaller64/gemini-app-offload.git
cd gemini-app-offload
bash install.sh
bash ~/.gemini/config/plugins/gemini-app-offload/scripts/doctor.sh
```

## MCP Tools (`gemini-app-offload_offload`)

- `offload_route_decide`
- `offload_execute`
- `offload_deep_research`
- `offload_review`
- `offload_math_crosscheck`
- `offload_status`

See [SECURITY.md](SECURITY.md) and [CONTRIBUTING.md](CONTRIBUTING.md) for compliance boundaries and local CI verification commands.
