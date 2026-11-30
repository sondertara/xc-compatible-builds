# OmpWeb（MyGO Sidecar）— 麒麟 V10 兼容适配说明

OmpWeb 采用 **纯 Go 桌面外壳（[`shared/mygo-sidecar`](../../shared/mygo-sidecar/README.md)）+ 上游官方低 GLIBC（`GLIBC_2.17`）预编译服务端 `ompweb` + 随包内置 `ompweb-omp` Agent 核心** 方案，无需编译耗时的 `webkit2gtk-4.1` 定制镜像即可在银河麒麟桌面版 V10（`glibc 2.31`、`WebKitGTK 4.0 / 2.38.x`）原生运行：

- **零 C 工具链 / 零 GLIBC 版本锁**：`ompweb-desktop` 以 `CGO_ENABLED=0` 纯静态编译，运行时通过 `purego` 动态加载宿主系统的 GTK3 与 `libwebkit2gtk-4.0.so.37`（或 `4.1`），天然支持系统中文输入法、原生文件保存对话框、单实例窗口唤醒与系统托盘。
- **离线开箱即用**：构建阶段直接通过上游 `ompweb fetch-omp` 拉取并完成 SHA-256 校验与 `GLIBC <= 2.31` 审计后随包内置 `libexec/ompweb/ompweb-omp`，内网/离线机器无需再联网下载 ~240–290 MB 的运行器。
- **共享本机 `~/.omp` 数据**：默认直接读写本机 `~/.omp` 配置、鉴权与历史会话，与终端 `omp` CLI 无缝互通；WebKit 自身浏览器存储与窗口状态隔离在 `com.ompweb.desktop` 与固定无端口虚拟源 `http://com-ompweb-desktop.localhost/` 下。
- **随机端口 + 干净退出**：每次启动分配空闲回环端口并生成高熵随机密码与 `scrypt$15$8$1$...` 哈希（`OMP_WEB_PASSWORD_HASH`），握手换取 `omp_web_session` Cookie 预注入 WebKitGTK；点击关闭按钮默认最小化到托盘，选择托盘“退出”或收到终止信号时同步停止服务端与本机 `ompweb host` 守护进程并清理临时回环链接。

## 目录结构与职责

- `adapter.go` + `preload.go` + `cmd/ompweb-desktop/main.go`：
  - 优先查找随包 `libexec/ompweb/ompweb` 与 `libexec/ompweb/ompweb-omp`，并注入 `OMP_WEB_PACKAGE_DIR` 与 `OMP_WEB_OMP_BIN`。
  - 通过 `ExtraPreloadJS` 为 WebKitGTK 2.38.6 补齐缺失的 `Element.prototype.checkVisibility`、`URL.canParse` 与 `Array.prototype.findLast/findLastIndex`（ES2020 语法）。
  - 实现 `ValidateUISmoke`，强制断言页面加载于 `http://com-ompweb-desktop.localhost/`、未落入 `/login` 且 React 已替换静态骨架（`ElementCount >= 15` 且 `TextLength >= 20`）。
  - 实现 `sidecar.CleanupHook`，在退出时核对 `ompweb host status` 返回的 PID 与可执行文件路径匹配当前安装目录后安全停止 `ompweb host` 并执行 `host logout` 清理临时回环条目。
- `scripts/patch-web-assets.py`：
  - Fail-Closed 降级 `dist/` 资产以兼容 WebKitGTK 2.38.6（JSC 2.38）：
    1. 将全部 `class static { ... }` 块改写为静态字段初始化；
    2. 将主入口中 4 处正则后行断言（`agent://`、`owner/repo#issue`、邮箱自动链接、行内 LaTeX `\(...\)`）按结构模式等价改写为兼容匹配回调；
    3. 为各主题注入 `--omp-compat-<token>-rgb` 变量，将全部裸 `color-mix()`（及可能出现的 `oklch()` / `@media` 范围语法）降级为传统 sRGB / `rgba()`，并保留 `@supports (color: color-mix(in srgb, red, blue))` 渐进增强块。
- `scripts/verify-web-compat.py`：
  - 静态扫描全部 JS/CSS 产物，拦截解析期阻断语法（正则字面量后行断言、`class static {}` 块）、未受 `try/catch` 保护的 `new RegExp(...)` 运行时后行断言，以及 `--strict-css` 下任何裸 `color-mix()` / `oklch()` / `@media` 范围运算符。
- `installer.sh`：
  - XDG 标准自解压安装器，部署至 `~/.local/share/com.ompweb.desktop/app`、写入 `~/.local/share/applications/OmpWeb.desktop` 与卸载脚本 `~/.local/share/com.ompweb.desktop/uninstall`（卸载时保留 `~/.omp` 用户数据）。
