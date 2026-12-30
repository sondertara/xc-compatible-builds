#!/usr/bin/env python3
"""Validate GitHub Actions workflows, app configs, and installer scripts."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

LEGACY_ACTION_RE = re.compile(r"uses:\s+actions/[^@\s]+@v[1-4]\b")
ROOT = Path(__file__).resolve().parent.parent


def lint_workflow_data(label: str, text: str) -> list[str]:
    """Validate workflow text for YAML syntax, Node 24 action versions, and bash in containers."""
    errors: list[str] = []

    for lineno, line in enumerate(text.splitlines(), start=1):
        match = LEGACY_ACTION_RE.search(line)
        if match:
            errors.append(f"{label}:{lineno}: legacy Node 20 action '{match.group(0)}' (use Node 24-native version)")

    try:
        data: Any = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        return errors + [f"{label}: YAML parse error: {exc}"]

    if not isinstance(data, dict):
        return errors + [f"{label}: top-level workflow document must be a mapping"]

    wf_shell = ((data.get("defaults") or {}).get("run") or {}).get("shell")
    jobs = data.get("jobs") or {}
    if not isinstance(jobs, dict):
        return errors + [f"{label}: 'jobs' must be a mapping"]

    for job_name, job_def in jobs.items():
        if not isinstance(job_def, dict) or "container" not in job_def:
            continue
        job_shell = ((job_def.get("defaults") or {}).get("run") or {}).get("shell") or wf_shell
        steps = job_def.get("steps") or []
        for idx, step in enumerate(steps, start=1):
            if not isinstance(step, dict) or "run" not in step:
                continue
            run_script = str(step.get("run") or "")
            if "pipefail" in run_script:
                step_shell = step.get("shell") or job_shell
                if step_shell != "bash":
                    step_label = step.get("name") or f"step #{idx}"
                    errors.append(
                        f"{label}: job '{job_name}' ({step_label}) uses 'pipefail' inside container without shell: bash"
                    )

    for job_name, job_def in jobs.items():
        if isinstance(job_def, dict) and job_def.get("uses") == "./.github/workflows/release-index.yml":
            errors.append(
                f"{label}: job '{job_name}' must not call release-index.yml via workflow_call; "
                "register the workflow's name in release-index.yml on.workflow_run.workflows instead"
            )

    return errors


def lint_installer_bytes(label: str, raw: bytes) -> list[str]:
    """Check that self-extracting installers preserve a trailing newline after __PAYLOAD_BELOW__."""
    errors: list[str] = []
    if b"__PAYLOAD_BELOW__" in raw and not raw.endswith(b"\n__PAYLOAD_BELOW__\n"):
        errors.append(f"{label}: payload marker must end with '\\n__PAYLOAD_BELOW__\\n'")
    return errors


def lint_workflows(root: Path) -> list[str]:
    errors: list[str] = []
    wf_dir = root / ".github" / "workflows"
    files = sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml")))
    if not files:
        return [f"{wf_dir}: no workflow files found"]
    for path in files:
        rel = path.relative_to(root)
        errors.extend(lint_workflow_data(str(rel), path.read_text(encoding="utf-8")))
    return errors


def lint_app_configs(root: Path) -> list[str]:
    errors: list[str] = []
    registry_path = root / "configs" / "apps.yml"
    try:
        registry = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"configs/apps.yml: failed to read YAML: {exc}"]

    apps = (registry or {}).get("apps")
    if not isinstance(apps, list) or not apps:
        return ["configs/apps.yml: missing or empty 'apps' list"]

    for entry in apps:
        if not isinstance(entry, dict):
            errors.append(f"configs/apps.yml: invalid entry {entry!r}")
            continue
        app_id = entry.get("id")
        cfg_rel = entry.get("config")
        if not isinstance(app_id, str) or not app_id or "-" in app_id:
            errors.append(f"configs/apps.yml: invalid app id {app_id!r} (must be non-empty and contain no '-')")
            continue
        if not isinstance(cfg_rel, str):
            errors.append(f"configs/apps.yml: app '{app_id}' missing 'config' path")
            continue
        cfg_path = root / cfg_rel
        if not cfg_path.is_file():
            errors.append(f"configs/apps.yml: missing config file {cfg_rel}")
            continue
        try:
            cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError as exc:
            errors.append(f"{cfg_rel}: YAML parse error: {exc}")
            continue
        if cfg.get("app_id") != app_id:
            errors.append(f"{cfg_rel}: app_id={cfg.get('app_id')!r} does not match registry id {app_id!r}")
        wf_name = cfg.get("workflow")
        if wf_name:
            wf_path = root / ".github" / "workflows" / str(wf_name)
            if not wf_path.is_file():
                errors.append(f"{cfg_rel}: workflow .github/workflows/{wf_name} does not exist")

    return errors


def lint_release_index_wiring(root: Path) -> list[str]:
    """Ensure every registered app's build workflow is listed in release-index.yml on.workflow_run.workflows."""
    errors: list[str] = []
    ri_path = root / ".github" / "workflows" / "release-index.yml"
    try:
        ri_data = yaml.safe_load(ri_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001
        return [f".github/workflows/release-index.yml: failed to parse YAML: {exc}"]

    # PyYAML (YAML 1.1) parses unquoted `on:` as boolean True.
    on_block = ri_data.get("on")
    if on_block is None:
        on_block = ri_data.get(True)
    wf_run = (on_block or {}).get("workflow_run") or {}
    watched_names = set(wf_run.get("workflows") or [])
    if not watched_names:
        return [".github/workflows/release-index.yml: on.workflow_run.workflows is missing or empty"]

    registry = yaml.safe_load((root / "configs" / "apps.yml").read_text(encoding="utf-8")) or {}
    for entry in registry.get("apps") or []:
        if not isinstance(entry, dict) or not entry.get("config"):
            continue
        cfg = yaml.safe_load((root / entry["config"]).read_text(encoding="utf-8")) or {}
        wf_name = str(cfg.get("workflow") or "app-build.yml")
        wf_path = root / ".github" / "workflows" / wf_name
        if not wf_path.is_file():
            continue
        wf_data = yaml.safe_load(wf_path.read_text(encoding="utf-8")) or {}
        display_wf_name = wf_data.get("name")
        if display_wf_name not in watched_names:
            errors.append(
                f".github/workflows/release-index.yml: missing '{display_wf_name}' (from {wf_name}) in on.workflow_run.workflows"
            )

    return errors


def _effective_permissions(data: dict, job_def: dict) -> dict:
    perms = job_def.get("permissions") if "permissions" in job_def else data.get("permissions")
    return perms if isinstance(perms, dict) else {}


def lint_release_index_dispatch_entry(label: str, text: str) -> list[str]:
    """Release publishers must dispatch release-index.yml (GITHUB_TOKEN suppresses release/workflow_run cascades)."""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return []
    if not isinstance(data, dict):
        return []
    jobs = data.get("jobs") or {}
    if not isinstance(jobs, dict):
        return []

    errors: list[str] = []
    if "make_latest" in text:
        dispatchers = [
            job_def
            for job_def in jobs.values()
            if isinstance(job_def, dict)
            and any(
                isinstance(step, dict)
                and "gh workflow run release-index.yml" in str(step.get("run") or "")
                for step in job_def.get("steps") or []
            )
        ]
        if not dispatchers:
            errors.append(
                f"{label}: publishes releases but never runs 'gh workflow run release-index.yml' after publishing"
            )
        elif not any(_effective_permissions(data, job_def).get("actions") == "write" for job_def in dispatchers):
            errors.append(f"{label}: release-index dispatch job needs 'actions: write' permission")

    if "uses: ./.github/workflows/reusable-appimage.yml" in text:
        callers = [
            job_def
            for job_def in jobs.values()
            if isinstance(job_def, dict) and job_def.get("uses") == "./.github/workflows/reusable-appimage.yml"
        ]
        if callers and not any(_effective_permissions(data, job_def).get("actions") == "write" for job_def in callers):
            errors.append(
                f"{label}: caller of reusable-appimage.yml must grant 'actions: write' so its release job can dispatch release-index.yml"
            )

    return errors


def lint_release_index_dispatch(root: Path) -> list[str]:
    """Scan every workflow (except release-index.yml itself) for the release-index dispatch contract."""
    wf_dir = root / ".github" / "workflows"
    errors: list[str] = []
    for path in sorted(list(wf_dir.glob("*.yml")) + list(wf_dir.glob("*.yaml"))):
        if path.name == "release-index.yml":
            continue
        errors.extend(lint_release_index_dispatch_entry(str(path.relative_to(root)), path.read_text(encoding="utf-8")))
    return errors


def lint_installers(root: Path) -> list[str]:
    errors: list[str] = []
    for path in sorted((root / "apps").glob("*/installer.sh")):
        rel = path.relative_to(root)
        errors.extend(lint_installer_bytes(str(rel), path.read_bytes()))
        proc = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            errors.append(f"{rel}: bash -n failed: {proc.stderr.strip()}")
    return errors


def run_self_test() -> int:
    """Verify that each guardrail fails closed on known bad inputs."""
    legacy_wf = "jobs:\n  a:\n    runs-on: ubuntu-24.04\n    steps:\n      - uses: actions/checkout@v4\n"
    assert lint_workflow_data("legacy.yml", legacy_wf), "Expected @v4 action to fail"

    dash_wf = (
        "jobs:\n  pkg:\n    runs-on: ubuntu-22.04\n    container:\n      image: ubuntu:20.04\n"
        "    steps:\n      - run: |\n          set -euo pipefail\n"
    )
    assert lint_workflow_data("dash.yml", dash_wf), "Expected container + pipefail without bash to fail"

    ok_wf = "defaults:\n  run:\n    shell: bash\n" + dash_wf.replace("@v4", "@v5")
    assert not lint_workflow_data("ok.yml", ok_wf), f"Expected valid workflow to pass, got {lint_workflow_data('ok.yml', ok_wf)}"

    assert lint_installer_bytes("bad-installer.sh", b"exit 0\n__PAYLOAD_BELOW__"), "Expected missing newline to fail"
    assert not lint_installer_bytes("good-installer.sh", b"exit 0\n__PAYLOAD_BELOW__\n")

    coupled_wf = "jobs:\n  index:\n    uses: ./.github/workflows/release-index.yml\n"
    assert lint_workflow_data("coupled.yml", coupled_wf), "Expected workflow_call to release-index.yml to fail"

    bad_publisher = (
        "jobs:\n  release:\n    permissions:\n      contents: write\n    steps:\n"
        "      - run: |\n          echo \"{make_latest: false}\"\n"
    )
    assert lint_release_index_dispatch_entry("bad-publisher.yml", bad_publisher), (
        "Expected release publisher without release-index dispatch to fail"
    )
    no_perm_publisher = (
        "jobs:\n  release:\n    permissions:\n      contents: write\n    steps:\n"
        "      - run: |\n          echo \"{make_latest: false}\"\n"
        "          gh workflow run release-index.yml --ref main\n"
    )
    assert lint_release_index_dispatch_entry("no-perm.yml", no_perm_publisher), (
        "Expected dispatch without actions: write to fail"
    )
    good_publisher = (
        "jobs:\n  release:\n    permissions:\n      contents: write\n      actions: write\n    steps:\n"
        "      - run: |\n          echo \"{make_latest: false}\"\n"
        "          gh workflow run release-index.yml --ref main\n"
    )
    assert not lint_release_index_dispatch_entry("good-publisher.yml", good_publisher)

    bad_caller = "jobs:\n  build:\n    permissions:\n      contents: write\n    uses: ./.github/workflows/reusable-appimage.yml\n"
    assert lint_release_index_dispatch_entry("bad-caller.yml", bad_caller), (
        "Expected reusable-appimage caller without actions: write to fail"
    )
    good_caller = (
        "permissions:\n  contents: write\n  actions: write\njobs:\n  build:\n"
        "    uses: ./.github/workflows/reusable-appimage.yml\n"
    )
    assert not lint_release_index_dispatch_entry("good-caller.yml", good_caller)

    print("lint-repo.py self-test passed")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true", help="Run built-in unit checks and exit")
    args = parser.parse_args()

    if args.self_test:
        return run_self_test()

    errors = []
    errors.extend(lint_workflows(ROOT))
    errors.extend(lint_app_configs(ROOT))
    errors.extend(lint_release_index_wiring(ROOT))
    errors.extend(lint_release_index_dispatch(ROOT))
    errors.extend(lint_installers(ROOT))

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print("Repository lint passed (workflows, app configs, installers).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
