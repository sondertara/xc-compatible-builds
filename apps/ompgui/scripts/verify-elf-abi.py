#!/usr/bin/env python3
"""Verify ELF GLIBC/GLIBCXX ABI compatibility and live omp sidecar pi_natives extraction."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

VERSION_NEED_RE = re.compile(r"\b(GLIBC|GLIBCXX)_([0-9]+(?:\.[0-9]+)+)\b")


def parse_version(ver: str) -> tuple[int, ...]:
    """Parse a dotted numeric symbol version string into an integer tuple."""
    return tuple(int(part) for part in ver.strip().split("."))


def parse_readelf_versions(output: str) -> dict[str, tuple[int, ...]]:
    """Extract maximum GLIBC and GLIBCXX version tuples from `readelf -V` output."""
    max_versions: dict[str, tuple[int, ...]] = {}
    for family, ver_str in VERSION_NEED_RE.findall(output):
        parsed = parse_version(ver_str)
        prev = max_versions.get(family)
        if prev is None or parsed > prev:
            max_versions[family] = parsed
    return max_versions


def is_elf_file(path: Path) -> bool:
    """Return True when path is a regular non-symlink ELF binary."""
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def audit_elf(
    path: Path, max_glibc: tuple[int, ...], max_glibcxx: tuple[int, ...]
) -> tuple[dict[str, tuple[int, ...]], list[str]]:
    """Run `readelf -V -W` on an ELF file and return observed max versions and violations."""
    proc = subprocess.run(
        ["readelf", "-V", "-W", str(path)],
        capture_output=True,
        text=True,
        env={**os.environ, "LC_ALL": "C"},
        check=False,
    )
    if proc.returncode != 0:
        return {}, [f"{path}: readelf failed (exit {proc.returncode}): {proc.stderr.strip()}"]

    versions = parse_readelf_versions(proc.stdout)
    violations: list[str] = []
    glibc_ver = versions.get("GLIBC")
    if glibc_ver is not None and glibc_ver > max_glibc:
        violations.append(
            f"{path}: GLIBC_{'.'.join(map(str, glibc_ver))} exceeds max GLIBC_{'.'.join(map(str, max_glibc))}"
        )
    glibcxx_ver = versions.get("GLIBCXX")
    if glibcxx_ver is not None and glibcxx_ver > max_glibcxx:
        violations.append(
            f"{path}: GLIBCXX_{'.'.join(map(str, glibcxx_ver))} exceeds max GLIBCXX_{'.'.join(map(str, max_glibcxx))}"
        )
    return versions, violations


def audit_directory(
    root: Path, max_glibc: tuple[int, ...], max_glibcxx: tuple[int, ...]
) -> tuple[int, dict[str, tuple[int, ...]], list[str]]:
    """Scan a directory recursively for ELF binaries and validate symbol versions."""
    if not root.is_dir():
        return 0, {}, [f"Target directory does not exist: {root}"]

    elf_count = 0
    overall_max: dict[str, tuple[int, ...]] = {}
    violations: list[str] = []

    for dirpath, _, filenames in os.walk(root):
        for name in sorted(filenames):
            candidate = Path(dirpath) / name
            if not is_elf_file(candidate):
                continue
            elf_count += 1
            versions, file_violations = audit_elf(candidate, max_glibc, max_glibcxx)
            violations.extend(file_violations)
            for family, ver in versions.items():
                prev = overall_max.get(family)
                if prev is None or ver > prev:
                    overall_max[family] = ver

    if elf_count == 0:
        violations.append(f"No ELF files found under {root}")

    return elf_count, overall_max, violations


def verify_sidecar_extraction(
    root: Path, max_glibc: tuple[int, ...], max_glibcxx: tuple[int, ...]
) -> tuple[list[Path], list[str]]:
    """Run bundled resources/omp in isolated HOME via RPC get_state and audit extracted .node addons."""
    omp_bin = root / "resources" / "omp"
    if not omp_bin.is_file():
        return [], [f"Sidecar binary not found: {omp_bin}"]

    violations: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ompgui-sidecar-verify-") as tmpdir:
        tmp_path = Path(tmpdir)
        home_dir = tmp_path / "home"
        cache_dir = tmp_path / "cache"
        data_dir = tmp_path / "data"
        runtime_tmp = tmp_path / "tmp"
        for d in (home_dir, cache_dir, data_dir, runtime_tmp):
            d.mkdir(parents=True, exist_ok=True)

        env = {
            **os.environ,
            "HOME": str(home_dir),
            "XDG_CACHE_HOME": str(cache_dir),
            "XDG_DATA_HOME": str(data_dir),
            "TMPDIR": str(runtime_tmp),
            "OMP_OFFLINE": "1",
        }

        ver_proc = subprocess.run(
            [str(omp_bin), "--version"],
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
            check=False,
        )
        if ver_proc.returncode != 0:
            violations.append(
                f"{omp_bin} --version failed (exit {ver_proc.returncode}): {ver_proc.stderr.strip()}"
            )
            return [], violations

        rpc_proc = subprocess.run(
            [str(omp_bin), "--mode", "rpc", "--no-session"],
            input='{"type":"get_state"}\n',
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
        if rpc_proc.returncode != 0:
            violations.append(
                f"{omp_bin} --mode rpc --no-session failed (exit {rpc_proc.returncode}): {rpc_proc.stderr.strip()}"
            )

        got_response = False
        for line in rpc_proc.stdout.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if payload.get("type") == "response" or payload.get("command") == "get_state":
                got_response = True
                if payload.get("success") is False:
                    violations.append(f"omp RPC get_state returned error: {line}")
                break

        if not got_response:
            violations.append(
                f"omp RPC get_state produced no JSON response (stdout={rpc_proc.stdout[:300]!r}, stderr={rpc_proc.stderr[:300]!r})"
            )

        extracted_nodes: list[Path] = []
        for search_root in (home_dir, cache_dir, data_dir, runtime_tmp):
            for node_path in sorted(search_root.rglob("*.node")):
                if is_elf_file(node_path):
                    extracted_nodes.append(node_path)
                    _, node_violations = audit_elf(node_path, max_glibc, max_glibcxx)
                    violations.extend(node_violations)

        if not extracted_nodes:
            violations.append(
                "No pi_natives*.node ELF extracted under isolated HOME during omp RPC get_state"
            )

        return extracted_nodes, violations


def run_self_test() -> int:
    """Run internal unit checks on version parsing and fail-closed verification."""
    assert parse_version("2.31") == (2, 31)
    assert parse_version("3.4.28") == (3, 4, 28)
    assert parse_version("2.32") > parse_version("2.31")
    assert parse_version("2.17") <= parse_version("2.31")

    sample_ok = """
    Version needs section '.gnu.version_r' contains 1 entries:
      0x0000: Version: 1  File: libc.so.6  Cnt: 3
      0x0010:   Name: GLIBC_2.17  Flags: none  Version: 4
      0x0020:   Name: GLIBC_2.31  Flags: none  Version: 3
    """
    parsed_ok = parse_readelf_versions(sample_ok)
    assert parsed_ok["GLIBC"] == (2, 31), parsed_ok

    sample_bad = """
      0x0010:   Name: GLIBC_2.39  Flags: none  Version: 5
      0x0020:   Name: GLIBCXX_3.4.29  Flags: none  Version: 6
    """
    parsed_bad = parse_readelf_versions(sample_bad)
    assert parsed_bad["GLIBC"] == (2, 39)
    assert parsed_bad["GLIBCXX"] == (3, 4, 29)

    _, _, empty_violations = audit_directory(Path("/nonexistent-ompgui-check"), (2, 31), (3, 4, 28))
    assert empty_violations, "Expected nonexistent dir to fail"

    print("verify-elf-abi.py self-test passed")
    return 0


def format_ver(ver: tuple[int, ...] | None) -> str:
    return ".".join(map(str, ver)) if ver is not None else "none"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, help="Unpacked app directory to scan")
    parser.add_argument(
        "--check-sidecar",
        action="store_true",
        help="Run resources/omp RPC get_state in isolated HOME and audit extracted .node addons",
    )
    parser.add_argument("--max-glibc", default="2.31", help="Maximum allowed GLIBC version (default: 2.31)")
    parser.add_argument(
        "--max-glibcxx", default="3.4.28", help="Maximum allowed GLIBCXX version (default: 3.4.28)"
    )
    parser.add_argument("--self-test", action="store_true", help="Run built-in unit checks and exit")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    if args.dir is None:
        parser.error("--dir is required unless --self-test is specified")

    max_glibc = parse_version(args.max_glibc)
    max_glibcxx = parse_version(args.max_glibcxx)

    elf_count, overall_max, violations = audit_directory(args.dir, max_glibc, max_glibcxx)
    print(
        f"ELF scan: count={elf_count}, max GLIBC={format_ver(overall_max.get('GLIBC'))}, "
        f"max GLIBCXX={format_ver(overall_max.get('GLIBCXX'))}"
    )

    if args.check_sidecar:
        extracted_nodes, sidecar_violations = verify_sidecar_extraction(args.dir, max_glibc, max_glibcxx)
        print(f"Sidecar extraction scan: extracted={len(extracted_nodes)} node file(s)")
        for node in extracted_nodes:
            print(f"  - {node.name}")
        violations.extend(sidecar_violations)

    if violations:
        for err in violations:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print("ABI verification passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
