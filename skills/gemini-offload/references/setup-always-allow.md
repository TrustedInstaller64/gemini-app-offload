# `Gemini.app` 一次性权限与关联文件夹配置指南

完成以下一次性基础配置后，用户即可在不抢占前台焦点、减少手动干预的前提下运行只读任务模式分流（覆盖规则 `#05`、`#06`、`#18`、`#19`、`#20` 与 `#30`）。

## 1. 开启 macOS 辅助功能权限（必选）

1. 打开 macOS“系统设置”，进入“隐私与安全性”中的“辅助功能”页面。
2. 在应用列表中允许当前终端或宿主应用（例如 Antigravity、Terminal 或 iTerm2）控制电脑。
3. 运行如下诊断命令以核验授权状态：
   ```bash
   ~/.gemini/config/plugins/gemini-app-offload/bin/gemini-ax-offload check
   ```
   确认输出 JSON 结果中包含 `"ok": true` 与 `"ax_trusted": true`。

## 2. 配置 `Gemini.app` 关联文件夹与预建槽位池（只读任务模式必选）

1. 打开 `Gemini.app`，依次进入“设置（Settings）”、“任务（Tasks）”与“关联的文件夹（Connected folders）”。
2. 点击添加常用只读工作区的根目录路径（例如 `/Users/YOUR_USERNAME/Documents/Projects`）。
3. 根据需要执行初始化脚本，预先创建用于后台复用的只读任务槽位池。该命令默认创建 `6` 个槽位并写入共享状态文件 `~/.cache/gemini-app-subagents/task_pool.json`；如果本机已通过 `gemini-app-subagents` 针对同一挂载目录创建过槽位池，本插件会自动合并去重并复用现有槽位。
   ```bash
   bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --prepare-pool --mount-dir "$HOME/Documents" --count 6
   ```
   说明：`--count` 参数的可选范围为 `1` 至 `6`（省略时默认值为 `6`）；如果仅需重新编译原生 Swift 控制器而不创建任务槽位，可改为运行 `bash ~/.gemini/config/plugins/gemini-app-offload/scripts/setup.sh --compile-only`。

## 3. 区分 `Gemini.app` 客户端权限与插件安全审计边界

在任务槽位执行期间，`SubagentsBridge` 中的 `audit_readonly_card` 函数会对客户端弹出的确认卡片执行双层只读门禁审计，并按工具类别返回三种裁决结果：

- **插件自动放行（`allow`）**：仅限于只读白名单工具，包含 `list_dir`、`view_file`、`find_by_name`、`grep_search`、`find_folders`、`command_status`、`search`、`browse` 与 `read_file`。当工具属于路径敏感类（`list_dir`、`view_file`、`find_by_name`、`grep_search`、`find_folders`、`read_file`）时，确认卡正文不可为空，且目标路径经过 `realpath` 解析后必须位于已授权工作区根目录以内。
- **插件自动阻断（`block`）**：所有写文件工具（`write_to_file`、`replace_file_content` 与 `multi_replace_file_content`），以及命中高危规则的操作（包含 `sudo`、`rm -rf`、系统破坏性命令、破坏性 Git 操作、远程脚本管道执行、支付或账号验证、敏感凭证路径与受保护系统目录）均会被门禁直接阻断。
- **插件挂起交人工确认（`needs_human`）**：所有命令与代码执行类工具（包含 `run_python`、`run_shell_command`、`run_command`、`bash`、`shell` 与 `send_command_input`），以及确认卡为空、正文超长截断、路径越出授权工作区或未命中白名单的工具，均会挂起并交由人工确认，插件不会自动点击放行。

基于上述审计边界，建议按如下方式配置 `Gemini.app` 客户端权限：

- 在 `Gemini.app` 的任务设置或首次确认弹窗中，可将低风险只读目录与文件检索工具（`list_dir`、`view_file`、`find_by_name`、`grep_search`、`find_folders` 与 `read_file`）设为“始终允许（Always allow）”。
- 对于需要使用 `run_python` 进行离线数据分析的场景（例如规则 `#20` 对大体积 CSV 或 JSONL 日志执行只读聚合统计），由于插件的 `audit_readonly_card` 不会自动放行 `run_python` 确认卡，如果用户希望该场景连续运行而不触发人工点击确认，需在 `Gemini.app` 客户端内自行评估并配置相应权限，使客户端不再弹出确认卡。
- 安全提示：请勿在 `Gemini.app` 客户端内将 `write_to_file`、`replace_file_content`、`multi_replace_file_content`、`run_shell_command` 或外发邮件、支付类操作设为“始终允许”。

## 4. 可选：配置规则 #16 异构数学对拍的本地私有文件

如果用户需要将规则 `#16` 中轨道 A 的基准运算（例如 MATLAB `matlab -batch`）指向自有远端 SSH 计算节点，请勿修改开源仓库内的 `config/settings.json`，而是在仓库外部的本机私有路径 `~/.config/gemini-app-offload/local.json`（建议将文件权限设为 `0600`）写入如下配置：

```json
{
  "math_crosscheck": {
    "default_ssh_host": "compute-node",
    "remote_shell": "cmd",
    "matlab_cmd": "matlab -batch"
  }
}
```

除上述默认配置文件路径外，用户也可通过环境变量 `GEMINI_OFFLOAD_LOCAL_CONFIG` 指定自定义私有配置文件路径，或通过环境变量 `GEMINI_OFFLOAD_MATH_SSH_HOST=compute-node` 临时指定本次计算所使用的远端 SSH 主机别名。
