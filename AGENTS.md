# Repository Guide for Coding Agents

When onboarding a new application or inspecting architecture routes, read [`README.md`](README.md) and [`apps/README.md`](apps/README.md).

## GitHub Actions Conventions

- **Node 24-native action versions**: Pin Node 24-compatible major versions matching existing workflows (`actions/checkout@v5`, `actions/setup-node@v6`, `actions/setup-go@v6`, `actions/cache@v5`, `actions/upload-artifact@v6`, `actions/download-artifact@v7`, `oven-sh/setup-bun@v2`).
- **Explicit `bash` in `container:` jobs**: Add `defaults.run.shell: bash` at workflow or job scope whenever a job runs inside a minimal `container:` (such as `ubuntu:20.04`), where default `/bin/sh` (`dash`) rejects `set -o pipefail`.
- **Release & index updates**: Pass `--latest=false` on `gh release create` and `gh release edit`. Do not add an `index` job calling `release-index.yml` inside app workflows; instead register the workflow's exact top-level `name:` under `on.workflow_run.workflows` in [`.github/workflows/release-index.yml`](.github/workflows/release-index.yml).

## App Registration & Packaging

- **Hyphen-free `app_id`**: Keep `app_id` lowercase alphanumeric without hyphens (`-`), because [`scripts/build-release-index.py`](scripts/build-release-index.py) parses release tags (`<app_id>-v<semver>`) by splitting on the first `-`.
- **`README.md` release table**: Leave the auto-generated `<!-- releases:start -->` .. `<!-- releases:end -->` section untouched; `release-index.yml` maintains it.
- **Self-extracting installers**: Keep a trailing newline after `__PAYLOAD_BELOW__` (`__PAYLOAD_BELOW__\n`) at the end of `apps/<id>/installer.sh` so appended `.tar.gz` archives extract cleanly via `awk '/^__PAYLOAD_BELOW__$/'`.

## Verification Before Push

Run the repository guardrail checks and confirm exit code `0`:

```bash
python3 scripts/lint-repo.py --self-test
python3 scripts/lint-repo.py
```
