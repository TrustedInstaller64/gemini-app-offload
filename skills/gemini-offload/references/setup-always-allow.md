# `Gemini.app` 一次性权限与关联文件夹配置指南

仅需配置一次，即可在完全不抢占前台焦点、不弹窗打断的前提下畅享只读任务模式分流（规则 `#05, #06, #16, #18, #19, #20, #22, #30`）。

## 1. 开启 macOS 辅助功能权限（必选）

1. 打开 **系统设置 → 隐私与安全性 → 辅助功能**。
2. 允许当前终端或宿主应用（如 Antigravity / Terminal / iTerm2）控制电脑。
3. 运行诊断验证：
   ```bash
   ~/.gemini/config/plugins/gemini-app-offload/bin/gemini-ax-offload check
   ```
   确认输出 `"ok": true, "ax_trusted": true`。

## 2. 配置 `Gemini.app` 关联文件夹（只读任务模式必选）

1. 打开 `Gemini.app` → **设置（Settings） → 任务（Tasks） → 关联的文件夹（Connected folders）**。
2. 点击添加常用只读工作区根目录（例如 `/Users/YOUR_USERNAME/Documents/Projects`）。
3. 可选预建后台复用槽位池（若已安装 `gemini-app-subagents` 并建过槽位池，本插件会自动复用，无需重复创建）：
   ```bash
   bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --prepare-pool --mount-dir "$HOME/Documents"
   ```

## 3. 将低风险只读工具设为「始终允许（Always allow）」

在 `Gemini.app` 的任务设置或首次触发只读工具确认卡片时，可将以下只读操作设为 **始终允许（Always allow）**：
- 目录与文件只读工具：`list_dir`、`view_file`、`find_by_name`、`grep_search`、`read_file`；
- 禁网沙盒数据分析：`run_python`（仅限只读分析与数学对拍）。

> **安全提醒**：请**切勿**将 `write_to_file`、`replace_file_content`、`run_shell_command` 或外发邮件/支付类操作设为“始终允许”。本插件内置只读安全门禁，即便出现写操作或高风险确认卡也会自动拦截并交由人工审核。

## 4. 可选：配置规则 #16 异构数学对拍的远端计算节点

若需将轨道 A 基准运算（如 MATLAB `matlab -batch`）指向自有远端 SSH 计算节点，请勿修改仓库内的 `config/settings.json`，而是在本机私有路径 `~/.config/gemini-app-offload/local.json`（权限 `0600`）写入：

```json
{
  "math_crosscheck": {
    "default_ssh_host": "compute-node",
    "remote_shell": "cmd",
    "matlab_cmd": "matlab -batch"
  }
}
```
或通过环境变量 `GEMINI_OFFLOAD_MATH_SSH_HOST=compute-node` 临时指定。
