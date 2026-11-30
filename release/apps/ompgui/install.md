### XDG 用户态安装器（推荐）

无需 `root` 权限，自动安装应用至 `~/.local/share/sh.omp.gui/app` 并创建 `~/.local/share/applications/OmpGUI.desktop`：

```bash
tar -xzf OmpGUI-{{VERSION}}-linux-<arch>-installer.tar.gz
./installer
```

卸载方式（保留 `~/.omp` 配置与会话数据）：

```bash
~/.local/share/sh.omp.gui/uninstall
```

### 免安装便携包

```bash
tar -xzf OmpGUI-{{VERSION}}-linux-<arch>-kylin.tar.gz
./OmpGUI/bin/launcher
```
