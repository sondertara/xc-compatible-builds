# GoNavi 兼容适配说明

应用配置：[`configs/gonavi.yml`](../../configs/gonavi.yml) · 入口工作流：[`.github/workflows/gonavi-build.yml`](../../.github/workflows/gonavi-build.yml)

## 适配路线

- 上游是 Go + Wails v2 桌面应用（`go.mod` 同时包含 Wails v3，但 Linux WebKitGTK 4.0 发版行仍走 v2 构建）。
- 在 `ubuntu:20.04`（`glibc 2.31`）中安装系统 `libgtk-3-dev` / `libwebkit2gtk-4.0-dev`，按 `go.mod` 锁定 Wails CLI 版本重编桌面二进制。
- 上游 `wails.json` 默认 `build:tags=webkit2_41`（面向 Ubuntu 22.04+）；构建前调用上游自带的 `scripts/ci-apply-wails-webkit-tags.py 4.0` 将其清空，Wails 才会链接 WebKitGTK 4.0。

## 为什么不能直接用上游 Linux 产物

上游官方 Linux `tar.gz` 在 `ubuntu-22.04` runner 上构建，实测 v1.2.8 产物：

| 产物 | 构建环境 | 最高 GLIBC 需求 | 麒麟 V10（glibc 2.31） |
| --- | --- | --- | --- |
| `gonavi-build-linux-amd64`（WebKitGTK 4.0） | Ubuntu 22.04 | `GLIBC_2.34` | 不可运行 |
| `gonavi-build-linux-arm64`（WebKitGTK 4.0） | Ubuntu 22.04 ARM | `GLIBC_2.34`（另含 `2.32`） | 不可运行 |

因此桌面 GUI 仍需本仓库重编；本仓库只打包兼容 GUI 二进制，不包含上游 Linux 包里的无头 Web Server / docker 模板。

## 前端 WebKitGTK 2.38（JSC）降级

上游 Vite 构建目标为 `chrome109`（Windows 7 WebView2 兼容），会保留 WebKitGTK 2.38 不支持的语法：

- ES2022 class static initialization blocks（`static { ... }`，v1.2.8 产物中 26 个 chunk、913 处）
- RegExp lookbehind assertions（`(?<=...)` / `(?<!...)`，Monaco 颜色/编辑器、markdown 自动链接、IP 校验等）

单个不支持的语法即为解析期 `SyntaxError`，对应 chunk 无法执行（白屏或编辑器/图表面板失效）。

[`scripts/patch-web-assets.py`](scripts/patch-web-assets.py) 在 `npm run build` 之后、`pack-dist.mjs` 重新打包之前执行：

1. 对所有包含 class static block 的 JS chunk 运行 `esbuild --target=safari15.4 --format=esm --minify` 降级；
2. 定点重写已知的 lookbehind 正则模式为无 lookbehind 等价形式；
3. Fail-Closed 校验：除 mermaid 的 `try/catch` 特性探测字符串外，不允许残留 `(?<=` / `(?<!` 或 `static {`。

已知余项：3 个 JS chunk 内仍有 17 处内联 style 字符串使用 `color-mix()`（上游 PostCSS 降级只覆盖 CSS 资源，未覆盖 JS 对象字面量）；WebKitGTK 2.38 会忽略这些声明，仅影响局部边框/底色，不阻断启动，脚本会打印 WARN。

## 产物布局

GUI 单包（`GoNavi-<version>-Linux-<Amd64|Arm64>.tar.gz`）：

- `GoNavi`：兼容 GUI 二进制（仍用 `GoNavi` 名称，可在麒麟 glibc 2.31 启动）
- `LICENSE` / `NOTICE`

## 已知边界

- **应用内在线更新**：GoNavi 内置更新器仍指向 `Syngnat/GoNavi` 上游 Release。上游 Linux 包要求 `GLIBC_2.32/2.34`，且包内二进制名为 `gonavi-build-linux-amd64`/`arm64`，与本包 `GoNavi` 不匹配；在麒麟 V10 上应用内更新无法完成并可能退出当前进程，请直接从本仓库 Release 覆盖升级。
- **上游 Wails v3 迁移**：上游 `WAILS3_MIGRATION.md` 明确 v3.1.0 无 WebKitGTK 4.0 构建路径，WebKitGTK 4.0 发版行保留 v2 构建；若上游未来移除 v2/4.0 行，需要重新评估适配路线。
- 首次在麒麟 V10 实机验证时仍建议核对输入法、文件对话框与查询编辑器的实际渲染。
