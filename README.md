# fieldOS

**Tools for engineers who build and deploy customer-specific solutions.**

An early-stage project to make forward-deployed engineering work faster, from understanding unfamiliar customer environments to building and supporting integrations.

> **Status: M1, phase 0.** The project record, the append-only decision log, CSV/TSV/JSON/JSONL source readers, the profiler, and the reconciliation ledger exist. No matching, AI workflows, customer deployments, or production-grade security controls have been built yet.

## What are we building?

**Initial hypothesis:** An engineer connects or supplies *authorized* customer system information, explores APIs and data structures, finds integration blockers, reviews potential mappings, and gets usable context for a first working integration. We want to measure engineering time saved **and** correctness, not just generate reports.

**Long-term vision:** A workbench spanning customer discovery, technical implementation, validation, deployment, and post-launch support. CLI first; a web view when the decision queue is built.

The project is **not** another task tracker or a replacement for Claude Code / Codex. User discovery may change the initial scope.

## Stack

fieldOS runs inside the customer's environment: their data never leaves it.

- **Engine:** Python package (`engine/fieldos_engine`)
- **Decision record:** SQLite, one file per project
- **Reading and profiling source files:** DuckDB
- **CLI:** Typer
- **No web layer or server yet.** It comes with the decision queue screen.
- **Testing:** pytest, ruff

The reasons for each choice are in Notion under 06 Engineering, "Tech stack — the decision and why".

## Quick start

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
pytest
```

Try the decision log:

```bash
fieldos init acme-billing --goal "One row per facility"
fieldos add-source tests/fixtures/run1/file1_cms_richmond_area.csv --name cms
fieldos sources
fieldos profile        # measures every field, flags traps as hypotheses to confirm or reject
fieldos dispose cms 490104 --field "Facility ID" --as excluded --reason "No emergency department"
fieldos import-outcomes tests/fixtures/run1/outcomes.csv
fieldos ledger         # where every record went; export stays blocked until none are left over
fieldos log hypothesis grain "Source B rows are buildings, not billing entities" -e "addresses repeat"
fieldos log question source-a "Does status X mean closed?"
fieldos confirm 1 "Checked five campus cases"
fieldos status
```

Each project is one file, `fieldos.db` in the current folder (change it with `--record` or `FIELDOS_RECORD`). Entries are append-only: to change your mind, add a new entry that refers to the old one.

Adding a source records every one of its records by row number and a hash of its values. The values themselves stay in the customer's file, so the project file can be shared without them. Values are read exactly as published: `007` stays text, empty cells stay empty.

## Repo layout

```text
engine/fieldos_engine/ Engine: the project record and decision log, and what reads and writes it
cli/fieldos_cli/       Python CLI
tests/                 Python tests
docs/                  Research, roadmap and decisions
.github/workflows/     Python CI
```

## Starting work

1. Review [`docs/PROJECT_PLAN.md`](docs/PROJECT_PLAN.md) and the shared [Notion master plan](https://app.notion.com/p/417ee3737ed081158adbf79a5c7da5df).
2. Research real FDE roles, companies, customer workflows, and actual technical pain points.
3. Choose a representative scenario based on that evidence; recreate it with permitted sandbox/public data.
4. Implement the workflow manually and measure the time and failure modes.
5. Build the first time-saving engine capability and evaluate it on independently designed scenarios.

## Collaboration

- Work in short-lived branches (`feat/...`, `fix/...`, `docs/...`) and open PRs into `main`.
- Include what changed and how it was tested.
- No real customer data, secrets, or proprietary employer materials in issues, commits, or demos.
- Track product decisions and milestones in Notion; use GitHub issues/PRs for implementation work.

## Security boundary

No real customer integrations should run through this scaffold yet. Production access requires explicit permission, least-privilege and preferably read-only execution, a secret management plan, audit logging, and security review.

## License

MIT
