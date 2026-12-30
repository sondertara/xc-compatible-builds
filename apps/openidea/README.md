# OpenIDEA（MyGO Sidecar）— 麒麟 V10 兼容适配说明

OpenIDEA 上游桌面 AppImage 依赖 `libwebkit2gtk-4.1` 且要求 `GLIBC_2.35`，无法直接在麒麟桌面版 V10（`glibc 2.31`、`WebKitGTK 4.0 / 2.38.x`）运行。但上游同时提供：

- **`openidea-server --web`**：纯静态 `musl` 后端（`static-pie`，0 个 `GLIBC` 符号、无 `NEEDED`），自带完整 Web IDE 后端与认证；
- **Safari 15.4 前端目标**：Vite `target: "safari15.4"` + `scripts/check-webkit.ts` 启动期 API 门禁，与 Kylin V10 的 WebKitGTK 2.38 同代。

因此本适配复用 `shared/mygo-sidecar` 桌面壳（与 DBX / OmpWeb 同路线）：纯 Go 外壳 `dlopen` 系统 GTK3 + WebKitGTK 4.0，启动静态 `openidea-server`，前端以 Safari 15.4 构建并把 WebKit 2.38 不支持的 `color-mix()` 降级为兼容表达式。

## 目录结构

| 路径 | 职责 |
|---|---|
| `adapter.go` | MyGO `sidecar.Adapter`：定位 `openidea-server` / `dist` / `tools`，分配随机回环端口与 `--token`，将 `tools/bin`、`tools/js/node_modules/.bin`、`tools/py/bin` 前置到 `PATH`、`tools/py` 前置到 `PYTHONPATH`（不注入 Node；JS 服务器从系统 PATH 解析 `node`）；`Authenticate` 用 `/?token=` 换取 `openidea_token` Cookie 并验证进入 Web shell；`ValidateUISmoke` 校验虚拟源、无登录页、DOM 已挂载 |
| `cmd/openidea-desktop/main.go` | 桌面入口（`--smoke-test` / `--ui-smoke` / `--project` / `--version` 等） |
| `scripts/build-web-dist.sh` | 浅克隆上游 tag → `pnpm install --frozen-lockfile` → `pnpm build`（`tsc --noEmit` + `vite build` + `check-webkit.ts`）→ 复制 `dist/` → CSS 降级 → 严格门禁 |
| `scripts/patch-web-assets.py` | 为 `color-mix()` 引用的 token 注入 `--oi-<name>-r/g/b/a` 伴随变量并把 `color-mix(in srgb, …)` 改写为 `rgb()/rgba()` 加权表达式（`@supports` 预查询不动） |
| `scripts/verify-web-compat.py` | 通用 WebKitGTK 2.38 门禁：JS 解析期阻断语法（后行断言、`class static {}`）与未受控 `color-mix()/oklch()/@media range` |
| `scripts/build-lsp-native.sh` | 在 `debian:bullseye`（glibc 2.31）容器构建 `java-analyzer v0.3.36`（Rust）、`sqls v0.2.48`（Go + cgo）与 `lemminx 0.40.1`（GraalVM native-image） |
| `scripts/build-lsp-tools.sh` | 在 `ubuntu:20.04` 容器汇总静态 `gopls/delve/taplo/marksman/shellcheck`、js-debug DAP 适配器、上述原生二进制、npm 语言服务器（不绑定/不内置 Node 版本：运行期用目标机 PATH 上的 Node；也可在 OpenIDEA 设置中为单个服务器指定自定义可执行文件）、`pip --target` 的 `debugpy/ruff`，并做 ABI 审计 |
| `installer.sh` | 自解压 XDG 安装器（含 `--uninstall`、便携 `-kylin.tar.gz`） |

## 认证与虚拟源流程

1. 适配器生成 32 字节随机 `--token`，启动 `openidea-server --web --host 127.0.0.1 --port <随机> --web-dir <dist> --home <data> --token <token>`；
2. `Prepare` 就绪探针 `GET /api/health`；
3. `Authenticate` 请求 `GET /?token=<token>`（不跟随跳转）读取 `Set-Cookie: openidea_token=<token>; Path=/; HttpOnly; SameSite=Lax`，再带 Cookie 请求 `/` 确认响应含 `name="openidea-web"` 与 `id="root"`；
4. 外壳把 Cookie 注入 WebKit CookieJar，虚拟源 `http://com-openidea-desktop.localhost/` 经进程内网关反代到随机端口；网关会把 `Origin`/`Host` 改写为回环后端地址，满足 `openidea-server` 的 WebSocket 同源校验。

## 前端 WebKitGTK 2.38 兼容要点

- 上游 `vite.config.ts` 已以 `safari15.4` 为目标，`pnpm build` 自带 `scripts/check-webkit.ts` 门禁（0 处启动期禁止 API）。
- 实测产物含 **257 处声明内 `color-mix(in srgb, …)`**（另有 13 处 `@supports` 特性查询），WebKitGTK 2.38 不支持 `color-mix()`（2.40 才支持）。`patch-web-assets.py` 的处理：
  - 统计 `color-mix()` 直接引用及沿 `var()` 别名链传递的 token；
  - 在每个定义了这些 token 的规则里追加 `--oi-<token>-r/g/b/a`（静态 hex/rgb/transparent 解析或别名转发，保留 `!important`）；
  - `color-mix(..., <token> P%, transparent)` → `rgba(var(--oi-…-r, fallback), …, calc(<P/100> * var(--oi-…-a, fallback)))`；
  - `color-mix(..., <tokenA> P%, <tokenB>)` → `rgb(calc(...), calc(...), calc(...))` 加权 sRGB 混合；
  - `@supports (color: color-mix(...))` 预查询原样保留（在 WebKit 2.38 正确求值为 false）。
- 已知近似项（构建日志 `approximated` 计数）：动态百分比（`var(--project-gradient-strength, 22%)`、`--background-image-opacity`）取字面默认百分比；`currentColor` 混色（2 处）退化为 `currentColor`；由 JS 内联设置且无 CSS 定义的动态色 token 使用伴随变量默认值。

## 随包 LSP 工具集（纯内网离线）

`build-lsp-tools.sh` 产出 `share/openidea/tools/`：

| 工具 | 版本 | 来源 / 处理 | Kylin glibc 2.31 |
|---|---|---|---|
| `java-analyzer` | v0.3.36 | `build-lsp-native.sh`：bullseye 容器 `cargo build --release --locked` | 重编，≤2.31 |
| `sqls` | v0.2.48 | `build-lsp-native.sh`：bullseye 容器 `CGO_ENABLED=1 go install`（godror Oracle 驱动必须 cgo，`CGO_ENABLED=0` 编不过） | 重编，≤2.31 |
| `lemminx` | 0.40.1 | `build-lsp-native.sh`：bullseye + GraalVM 25.0.2 `-Dnative -Dgraalvm.static=-H:+StaticExecutableWithDynamicLibC` | 重编，≤2.31 |
| `gopls` / `delve` | 0.25.0 / 1.28.0 | `CGO_ENABLED=0 go install` | 静态，0 GLIBC |
| `shellcheck` | 0.12.0 | 官方 Linux 静态 release（`bash-language-server` 的 Shell 诊断依赖） | 静态，0 GLIBC |
| `js-debug` | 1.151.0 | Microsoft `vscode-js-debug` DAP release，`bin/js-debug-adapter` shim 用 PATH `node` 启动 `dapDebugServer.js` | 纯 Node 脚本（系统 Node 24） |
| `taplo` / `marksman` | 0.10.0 / 2026-12-18 | 上游静态 release | 0 GLIBC / ≤2.27 |
| npm LS | biome 2.6.12, vtsls 0.3.0, typescript 6.0.3, typescript-language-server 6.1.0, vscode-langservers-extracted 4.10.0, @vue/language-server 3.4.4, tailwindcss-ls 0.16.0, svelte-ls 0.19.3, yaml-ls 2.0.0, bash-ls 5.8.1, dockerfile-ls 0.15.0, basedpyright 1.40.3, oxlint 1.99.0 | `npm install --prefix tools/js`（构建期需要 node/npm；运行期不绑定 Node 版本，用目标机 PATH 上的 Node，如内网已有 Node 24） | Biome 2.30 / oxlint 2.16；其余纯 JS 走目标机 PATH 上的 Node（版本不限，10+ 即可运行现代包，内网已装 Node 24） |
| Python | `debugpy` 1.8.14, `ruff` 0.17.8 | `pip install --target tools/py` | manylinux_2_17 / 纯 Python |

说明：`java-analyzer` 是 OpenIDEA 的**主 Java 服务器**（Rust 实现、无需 JVM），`jdtls` 仅作为 fallback；`lemminx` 替换上游需 2.34 的 GraalVM 原生版；`java-debug` / `lombok` 由 OpenIDEA 内置 jar 自带，无需网络。

## 离线 OpenIDEA 插件（wasm，非 LSP）

`plugins.tsv` 是「精选插件白名单 + 版本/SHA-256 锁文件」，固定 28 个与主力栈相关、纯离线可用的插件；构建时执行 `bundle-plugins.sh` 从锁文件下载、校验 SHA-256 并打包进 `share/openidea/plugins/`（约 26.5 MiB 包体）：

| 领域 | 插件 |
|---|---|
| Java / Spring / MyBatis | `aritti.spring-boot`、`aritti.spring-web`、`aritti.spring-beans`、`acoradd.jpql`、`allon2.mybatis-helper`、`alivop.p3c`、`aliang.google-java-format`、`ruyimg.maven-helper`、`edc.spring-config-converter`、`yuhanggit.generate-all-setter`、`io.github.barrywang.arthas` |
| Go | `allen.goto-interface`、`woshijxh.go-chinese-document`、`norosaroyan.go-assistant`、`norosaroyan.go-endpoints` |
| 配置 / JSON / Markdown / API | `aritti.ignore`、`aritti.dotenv`、`aritti.properties`、`aritti.openapi`、`io.github.barrywang.ittools`、`jiusi.json-smith`、`igallart.markdown-formatter`、`haiyoucuv.mermaid-studio`、`sengitwang.color-lens`、`litexplorer.restful-toolkit`、`awmirs.markdawn` |
| 前端 | `pojokcodeid.react-snippets`、`fjb-za.prettier` |

运行方式：

- **默认**：`Prepare` 设置 `OPENIDEA_PLUGINS_DIR=<dataDir>/plugins`（默认 `~/.local/share/com.openidea.desktop/data/plugins`），启动时把随包插件按 id 播种到这里；目标已存在同 id 的插件目录时**跳过不覆盖**（保留用户已装版本/配置/授权）。
- **覆盖**：用户显式设置 `OPENIDEA_PLUGINS_DIR` 时按用户目录使用，且不播种随包插件。
- 首个版本启动时 OpenIDEA 会对每个插件弹出一次权限确认（required/optional capabilities）；同意后插件启用，并由 IDE 计算 BLAKE3 `.package-hash` 写入插件目录与 `~/.local/share/.../plugins/grants.json`。
- 纯内网不需要插件市场：已播种的插件直接出现在 `设置 › 插件`；升级换成更新版本时不会再改已有同 id 插件。
- 没有打入通用 Python 专属插件（basedpyright/ruff/debugpy 已覆盖）；如项目使用 Django 再单独加 `comunidad.django-tools`/`zenon.django-orm-lsp`。

插件版本自动维护：

- `.github/workflows/openidea-plugins.yml` 每日 `01:17 UTC`（早于 `upstream-watch` 的 `01:37 UTC`）读取上游最新 OpenIDEA release tag 的 `crates/ide-plugin/src/runtime.rs` 中 `API_VERSION`，执行 `resolve-plugins.py` 从官方 `openidea-plugins` 索引中为白名单内每个插件选择**最新稳定、未撤销且 `engines.openidea` 兼容当前 API** 的版本，下载新包计算 archive SHA-256 后写回 `plugins.tsv` 并提交 `main`。
- 构建阶段只读锁文件，不在打包时动态解析版本，保证同一 commit 可复现且所有包经过 SHA-256 校验；`upstream-watch` 仍只在出现新 OpenIDEA 版本时派发构建，不覆盖已发布的 `openidea-v<tag>` 资产。
- 手动预览/刷新（不传 `--write` 只预览）：

```bash
python3 apps/openidea/scripts/resolve-plugins.py --self-test
python3 apps/openidea/scripts/resolve-plugins.py --openidea-tag v0.1.64
python3 apps/openidea/scripts/resolve-plugins.py --openidea-tag v0.1.64 --write
```

## 本地验证

```bash
# Go 单测
(cd shared/mygo-sidecar && go test -count=1 ./...)
(cd apps/openidea && go test -count=1 ./...)

# 构建桌面壳 + 冒烟（需本机 libgtk-3 / libwebkit2gtk-4.0 或 4.1）
CGO_ENABLED=0 go build -trimpath -o /tmp/oid/bin/openidea-desktop ./apps/openidea/cmd/openidea-desktop
/tmp/oid/bin/openidea-desktop -smoke-test

 # 前端兼容脚本自测与插件锁文件解析
 python3 apps/openidea/scripts/patch-web-assets.py --self-test
 python3 apps/openidea/scripts/verify-web-compat.py --self-test
 python3 apps/openidea/scripts/resolve-plugins.py --self-test
```

 ## 构建流水线（`openidea-compat.yml`）

插件锁文件刷新由独立工作流 `openidea-plugins.yml` 完成（见上节）；以下为应用本体构建流程。

1. `resolve`：解析上游最新 Release（`l0ng-ai/openidea`），建立/复用 `openidea-<tag>` draft release；
2. `build-web`：Node 22 + pnpm 11 构建并降级前端 → cache 交接 `openidea-web-dist.tar.gz`；
3. `build-lsp-native`：`debian:bullseye` 双架构构建 `java-analyzer` + `lemminx` → artifact 交接；
4. `build`：`ubuntu:20.04` 双架构装配外壳、下载静态 `openidea-server`、解包前端、组装 LSP 工具集、ABI 审计（`openidea-desktop` ≤2.31、server 无 GLIBC）、`-smoke-test`、Xvfb + WebKitGTK 4.0 `-ui-smoke`、打包安装器并实测安装/卸载/再冒烟、上传 Release；
5. `release`：渲染并发布 Release Notes；`cleanup-handoff` 清理临时 cache。

## 已知边界

- **前端 CSS 近似**：见上；重点验证过 `color-mix` 降级后门禁 0 未受控项，极端动态主题色（JS 内联重设 `--accent` 等）伴随变量可能滞后于主色。
- **Web 模式功能差异**：上游原生 Web 模式已把文件/搜索/终端/Git/运行/调试放在服务端，目录选择走服务端页面选择器；仍需在麒麟 V10 实机确认输入法、文件下载对话框与托盘交互。
- **项目工具链**：IDE 侧无需联网；**不绑定也不内置 Node 版本**——JS 语言服务器从目标机 PATH 解析 `node`（例如内网已有的 Node 24），必要时可在 OpenIDEA `设置 › 语言和框架 › 语言服务器` 中为单个服务器选择自定义可执行文件。编译/运行/调试你的 Java/Go/Python/前端项目仍依赖机器上已安装的 JDK / Go / Python / Node 工具链。
- **上游更新**：OpenIDEA 自更新检查在纯内网失败但不致命；升级请使用本仓库新安装包。
