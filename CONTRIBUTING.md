# 贡献指南（Contributing）

感谢关注并参与改进 `gemini-app-offload`！

## 本地开发与验证门禁

提交任何 Pull Request 前，请在 macOS 环境下依次通过全部本地门禁：

1. **Swift 无警告编译**：
   ```bash
   swiftc -O -warnings-as-errors -framework Cocoa -framework ApplicationServices \
     src/ax_offload_helper.swift -o /tmp/gemini-ax-offload-ci
   ```
2. **macOS 系统 Python 3.9+ 全量单测**（零第三方依赖）：
   ```bash
   /usr/bin/python3 -m unittest discover -s tests -v
   ```
3. **Shell 语法与安装脚本安全边界检查**：
   ```bash
   bash -n install.sh uninstall.sh scripts/setup.sh scripts/doctor.sh
   bash install.sh --dry-run
   bash uninstall.sh --dry-run
   bash scripts/doctor.sh --ci-smoke
   ```
4. **开源脱敏与发版门禁**：
   ```bash
   /usr/bin/python3 scripts/release_audit.py
   ```
   必须输出 `"ok": true, "error_count": 0`。

## 隐私与代码纪律

- 严禁在代码、测试、配置或文档中写入本机真实 `/Users/<username>` 路径、个人邮箱、私人 SSH 主机名、内网 IP 或 API Key。
- 禁止提交编译后的 `bin/gemini-ax-offload` 二进制文件与 `.skill` 打包产物。
- 所有 `git commit` 请配置 GitHub noreply 隐私邮箱。
