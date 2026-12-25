**推荐：安装到当前用户标准目录**

```bash
tar -xzf OpenIDEA-{{VERSION}}-linux-<arch>-installer.tar.gz
./installer
```

安装后会写入：

- `~/.local/share/com.openidea.desktop/app`（含 `bin/openidea-desktop`、上游静态 `libexec/openidea-server`、经 WebKitGTK 2.38 兼容处理的 `share/openidea/dist` 以及随包预置的 `share/openidea/tools` 语言服务器与 Python 工具）
- `~/.local/share/applications/OpenIDEA.desktop`
- `~/.local/share/com.openidea.desktop/uninstall`

配置、索引与最近项目默认保存在 `~/.local/share/com.openidea.desktop/data`；WebKit 窗口与浏览器存储隔离保存于 `com.openidea.desktop`。

**运行前提**：系统 PATH 上有可用 Node.js（不限定版本，内网机器已有 Node 24 即可；也可在设置中为语言服务器指定自定义可执行文件）以及项目所需的 JDK / Go / Python 工具链。

**已内置的 SQL / Shell / 调试能力**：`sqls 0.2.48`（SQL 补全/诊断）、`shellcheck 0.12.0`（`bash-language-server` 的 Shell 诊断）、`js-debug 1.151.0`（浏览器/Node JavaScript 调试适配器，通过系统 PATH 的 `node` 启动）；如只使用 Oracle，sqls 的 Oracle 驱动已随 cgo 编译进包。

**内置离线插件（wasm）**：随包附带 28 个离线 OpenIDEA 插件（Spring Boot/Web/Beans、JPQL、MyBatis、P3C、google-java-format、Maven Helper、`.env`/`.properties`/OpenAPI/`.ignore`、JSON/YAML/TOML 工具、Markdown Formatter/Markdawn、Mermaid、Color Lens、Go 接口跳转/中文文档/Endpoints、React Snippets、Prettier 等）。首次启动会自动播种到 `OPENIDEA_PLUGINS_DIR`（默认 `~/.local/share/com.openidea.desktop/data/plugins`；可设该环境变量覆盖，覆盖时不播种、不覆盖已有插件），并在 IDE 内逐个确认权限后启用；无需访问插件市场。

**便携运行（不写桌面项）**

```bash
tar -xzf OpenIDEA-{{VERSION}}-linux-<arch>-kylin.tar.gz
./OpenIDEA/bin/openidea-desktop
```

**可选参数**

```bash
./OpenIDEA/bin/openidea-desktop --project /path/to/project   # 启动即打开工作区
```

**项目运行时**

随包提供的语言服务器自带原生二进制与 npm/pip 离线依赖；JS 语言服务器使用系统 PATH 上的 Node.js（不绑定版本）。编译、运行和调试你的项目仍需系统里已有的对应工具链（JDK、Go、Python、Node 等）。内网环境无需访问 GitHub/open-vsx 下载语言服务器。
