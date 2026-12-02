# the-data-clinic-open

Open platform tooling of **The Data Clinic** — connectors and deterministic
SQL/Jinja hygiene for Databricks Asset Bundle (DAB) projects and other
warehouses. MIT licensed.

This is the *open tier*: platform plumbing and rule-based validation only. It
carries no clinical intelligence, no certified measures, and no agent logic —
those stay in the private premium tier. Everything here is generic SQL/Jinja
hygiene.

## Install

```bash
pip install the-data-clinic-open
```

The core (linting + validation) has no database driver dependencies. Warehouse
connectors are optional extras:

```bash
pip install "the-data-clinic-open[databricks]"   # or [snowflake], [sqlserver], [postgres]
```

The import namespace is `the_data_clinic` (this distribution ships the
`the_data_clinic.platforms` subtree only).

## The pre-deploy validation sequence

The tools are designed to run as a gated pipeline, cheapest checks first, so a
bad template is caught before it can burn compute:

```
jinja_lint  →  jinja_validate  →  bundle validate  →  deploy  →  run  →  mart_validator
(no conn)      (no conn)          (external DAB CLI)                     (warehouse, metadata-priced)
```

- **`jinja_lint`** and **`jinja_validate`** need no warehouse connection — pure
  static analysis. Run them on every commit.
- `bundle validate` / `deploy` / `run` are the external Databricks Asset Bundle
  CLI steps — not part of this package.
- **`mart_validator`** proves the rendered SQL against the live warehouse
  *cheaply* (metadata-priced `EXPLAIN` / `LIMIT 0`-class probes) pre-deploy, and
  re-runs post-run for row-count validation, writing the counts back into the
  Jinja headers as the validation record.

### Which symbol does what

| Step | Import | Connection | What it checks |
|---|---|---|---|
| `jinja_lint` | `the_data_clinic.platforms.databricks.jinja_lint` → `lint_sql`, `lint_file`, `lint_directory` | none | Implicit-alias (missing comma silently renaming/dropping a column) and UNION branch column-count mismatch. |
| `jinja_validate` | `the_data_clinic.platforms.databricks.jinja_validate` → `validate_jinja` | none | Jinja2 syntax, block open/close balance, bare-NULL and unquoted-variable heuristics. |
| `dab_lint` | `the_data_clinic.platforms.databricks.dab_lint` → `lint_bundle`, `lint_dab_conventions` | none | DAB bundle YAML checks: job-name/datamart alignment, config↔Jinja column alignment, declared `depends_on`. |
| **warehouse validation** (pre-deploy probe + post-run row-count) | `the_data_clinic.platforms.databricks.mart_validator` → `validate_mart` | Databricks | Executes each Jinja file in dependency order against the warehouse, writes PASS/FAIL + row counts into the Jinja headers. |

> Note on naming: the warehouse-probing "validate" step is `mart_validator.validate_mart`.
> The module literally named `jinja_validate.py` is the lighter *connection-free*
> static validator above. Pin the symbol you mean.

## Quick start

```python
from the_data_clinic.platforms.databricks.jinja_lint import lint_directory
from the_data_clinic.platforms.databricks.jinja_validate import validate_jinja

# 1. Static structural lint over a mart's src/ directory (no connection)
for finding in lint_directory("marts/adt/src"):
    print(finding.severity.value, finding.rule, finding.message)

# 2. Jinja template validation (no connection)
template = open("marts/adt/src/adt_master.jinja").read()
for finding in validate_jinja(template):
    print(finding.severity.value, finding.rule, finding.message)
```

Every check returns a list of `LintResult`
(`the_data_clinic.platforms.base.LintResult`) with `message`, `severity`
(`error` / `warning` / `info`), `rule`, and optional `line`. A result is
blocking when `finding.is_blocking()` is true (severity `error`).

## Development

```bash
pip install -e ".[dev]"
pytest
```

## License

MIT — see [LICENSE](LICENSE). Produced by DataRemodeler.
