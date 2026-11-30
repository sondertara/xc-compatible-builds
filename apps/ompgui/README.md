# OmpGUI (`ompgui`)

`ompgui` 为上游桌面客户端 [nornzach/oh-my-pi-gui](https://github.com/nornzach/oh-my-pi-gui) 提供面向国产桌面环境（如银河麒麟 Kylin V10 / glibc `2.31` / `GLIBCXX_3.4.28`）的双架构（`linux-amd64` / `linux-arm64`）兼容构建。

## 兼容痛点与技术方案

上游官方 Linux 安装包虽然基于 Electron 36（主二进制 `GLIBC <= 2.25`），但其发布流水线使用 `ubuntu-24.04` 宿主机工具链（`bazel-natives.ts host`）构建 `pi_natives` 原生扩展，导致内置 sidecar `resources/omp` 解包出的 `pi_natives.*.node` 硬依赖 `GLIBC_2.32` ~ `GLIBC_2.39`。

本目录通过以下方式完成全链路静态 / Hermetic 下沉与用户态封装：

1. **Hermetic Bazel 重编 `pi_natives`**：从上游 `sidecar-source.json` 锁定 `nornzach/oh-my-pi` commit，调用仓库自带的 Bazel 9 + `hermetic_cc_toolchain`（Zig CC，目标 `glibc 2.17`）在单次流程中构建 `linux-x64-modern`、`linux-x64-baseline`、`linux-arm64` 三个 `.node` 模块。
2. **重编 `resources/omp` 与 Electron 目录包**：使用更新后的 `packages/natives/native` 重新执行 `build-bundled-omp.ts`（`x64-baseline` / `arm64`）与 `electron-builder --linux dir`。
3. **用户态沙箱启动器**：[`launcher.sh`](launcher.sh) 在 `chrome-sandbox` 非 root SUID 权限（用户态安装 / 免安装解压默认状态）时自动附加 `--no-sandbox`，可通过 `--no-sandbox` 显式透传或设置 `OMP_GUI_FORCE_SANDBOX=1` 关闭。
4. **全量 ELF + Sidecar 真机提取门禁**：[`scripts/verify-elf-abi.py`](scripts/verify-elf-abi.py) 扫描目录内所有 ELF 符号版本上限，并在隔离 `HOME` 中执行 `resources/omp --mode rpc --no-session`（发送 `{"type":"get_state"}`）触发真实 zstd 解包与 dlopen，对落盘的 `pi_natives.*.node` 进行 `readelf -V` 硬校验。

## 目录结构

| 文件 | 作用 |
|------|------|
| [`launcher.sh`](launcher.sh) | 兼容启动器，位于产物 `OmpGUI/bin/launcher`，处理软链解析与非特权 `chrome-sandbox` 兼容 |
| [`installer.sh`](installer.sh) | XDG 用户态自解压安装器（安装至 `~/.local/share/sh.omp.gui/`，注册 `OmpGUI.desktop`） |
| [`scripts/verify-elf-abi.py`](scripts/verify-elf-abi.py) | 全量 ELF ABI 阈值校验 + `omp` RPC 实测解包审计脚本 |

## 本地校验

```bash
bash -n apps/ompgui/launcher.sh apps/ompgui/installer.sh
python3 apps/ompgui/scripts/verify-elf-abi.py --self-test
python3 apps/ompgui/scripts/verify-elf-abi.py --dir /path/to/OmpGUI --check-sidecar
```
