**推荐：安装到当前用户标准目录**

```bash
tar -xzf OmpWeb-{{VERSION}}-linux-<arch>-installer.tar.gz
./installer
```

安装后会写入：

- `~/.local/share/com.ompweb.desktop/app`（含 `bin/ompweb-desktop`、`libexec/ompweb/ompweb`、随包内置的 `libexec/ompweb/ompweb-omp` 与经 WebKitGTK 4.0 兼容补丁的 `libexec/ompweb/dist`）
- `~/.local/share/applications/OmpWeb.desktop`
- `~/.local/share/com.ompweb.desktop/uninstall`

配置、鉴权与会话记录默认直接共享本机 `~/.omp`（与终端 `omp` CLI 互通），WebKit 窗口与浏览器存储隔离保存于 `com.ompweb.desktop`。

**便携运行（不写桌面项）**

```bash
tar -xzf OmpWeb-{{VERSION}}-linux-<arch>-kylin.tar.gz
./OmpWeb/bin/ompweb-desktop
```
