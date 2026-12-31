# Contributing to super-cortex

Thank you for helping improve super-cortex. This repository values small,
reviewable changes backed by reproducible evidence. It is MIT-licensed
(see `LICENSE`).

## Before you start

1. Read the repository `README.md`, `SPECIFICATION.md`, and `AGENTS.md`.
2. Search open issues and discussions before proposing duplicate work.
3. For a substantial change, open an issue or discussion first so scope and
   design are visible.
4. Do not include credentials, private keys, real connection strings, personal
   data, or copied proprietary material.
5. Security, identity, tenant-isolation, redaction, and storage changes
   require maintainer review before implementation.

## Good first issues

Issues labeled `good first issue` are intentionally bounded. Ask questions in
the issue before coding if the acceptance criteria are unclear. Do not broaden
the task without agreement.

## Development workflow

All repos in this ecosystem share one command contract:

| Command | Purpose |
|---|---|
| `make setup` | Install dependencies (`uv sync`) |
| `make test` | Run the test suite (`uv run pytest -q`) |
| `make check` | CI-equivalent gate (today: `make test`; no linter configured yet) |
| `make help` | List targets |

Repo extras: `make doctor` (backend connectivity/chain check),
`make viewer` (3D Studio UI on `:4174`).

```text
1. Fork or create a branch from the default branch.
2. Use a descriptive branch: feat/<short-name>, fix/<short-name>, docs/<short-name>,
   test/<short-name>, chore/<short-name>, or refactor/<short-name>.
3. Make the smallest complete change.
4. Add or update real tests and documentation.
5. Run `make check` (and the affected package tests) before opening the PR.
6. Open a focused pull request using the template.
```

## Prerequisites

- Python 3.12+ with [uv](https://docs.astral.sh/uv/)
- MongoDB Atlas (`MONGODB_URI`) for running the server — MongoDB is the only
  storage backend (see `docs/MONGODB_DEPLOYMENT.md`). The test suite runs
  without a live Atlas instance (mirrors CI).

## Documentation

`SPECIFICATION.md` is the single spec and `IMPLEMENTATION_PLAN.md` the single
plan for this repo. Cross-product boundaries live in
[integrity-core's ecosystem authority](https://github.com/XibalbaTechSol/integrity-core/blob/main/docs/ecosystem/ECOSYSTEM.md);
local docs must not redefine them.
