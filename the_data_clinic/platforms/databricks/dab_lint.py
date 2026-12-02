# SPDX-License-Identifier: MIT
"""Databricks Asset Bundle (DAB) structure linter.

Two layers:
  lint_bundle(yaml_str)  — generic DAB structure (required keys, target modes)
  lint_dab_conventions(mart_root) — mart-framework rules: job name must match datamart name,
                           every key and column_name in *.config.yml must appear
                           as an AS alias in the corresponding Jinja outermost SELECT
                           (rule: config-column-matches-jinja-output, ERROR),
                           and every intra-mart SQL table reference must be declared
                           in the task's depends_on in the job YAML
                           (rule: dab-missing-depends-on, ERROR)

Run lint_dab_conventions before jinja_validate — catches mart framework errors that only
surface at job runtime ("Invalid data mart", "UNRESOLVED_COLUMN",
"TABLE_OR_VIEW_NOT_FOUND" race conditions etc.).
Zero DBU cost — pure static analysis.

HC-specific checks ported from an internal DAB toolset.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..base import LintResult, Severity

_REQUIRED_BUNDLE_KEYS = {"bundle", "targets"}
_REQUIRED_TARGET_KEYS = {"mode"}
_VALID_MODES = {"development", "staging", "production"}


def lint_bundle(bundle_yaml: str) -> list[LintResult]:
    """Lint a DAB bundle.yaml string. Returns list of LintResults."""
    results: list[LintResult] = []

    try:
        import yaml  # type: ignore[import]
    except ImportError:
        results.append(
            LintResult(
                message="pyyaml not installed — cannot lint bundle structure",
                severity=Severity.WARNING,
                rule="dab-missing-dep",
            )
        )
        return results

    try:
        doc = yaml.safe_load(bundle_yaml)
    except yaml.YAMLError as exc:
        results.append(
            LintResult(
                message=f"YAML parse error: {exc}",
                severity=Severity.ERROR,
                rule="dab-yaml-invalid",
            )
        )
        return results

    if not isinstance(doc, dict):
        results.append(
            LintResult(
                message="Bundle must be a YAML mapping at the root level",
                severity=Severity.ERROR,
                rule="dab-root-not-mapping",
            )
        )
        return results

    for key in _REQUIRED_BUNDLE_KEYS:
        if key not in doc:
            results.append(
                LintResult(
                    message=f"Missing required key: '{key}'",
                    severity=Severity.ERROR,
                    rule="dab-missing-key",
                )
            )

    targets = doc.get("targets", {})
    if isinstance(targets, dict):
        for target_name, target_cfg in targets.items():
            if not isinstance(target_cfg, dict):
                continue
            for key in _REQUIRED_TARGET_KEYS:
                if key not in target_cfg:
                    results.append(
                        LintResult(
                            message=f"Target '{target_name}' missing required key: '{key}'",
                            severity=Severity.ERROR,
                            rule="dab-target-missing-key",
                        )
                    )
            mode = target_cfg.get("mode")
            if mode and mode not in _VALID_MODES:
                results.append(
                    LintResult(
                        message=f"Target '{target_name}' has unknown mode '{mode}'. "
                                f"Valid: {sorted(_VALID_MODES)}",
                        severity=Severity.WARNING,
                        rule="dab-unknown-mode",
                    )
                )

    return results


# ---------------------------------------------------------------------------
# Mart-framework DAB checks
# ---------------------------------------------------------------------------

def _check_job_name_matches_datamart(mart_root: Path) -> list[LintResult]:
    """The mart framework looks up the data mart by job name — they must match exactly."""
    import yaml
    results: list[LintResult] = []
    datamart_ymls = list(mart_root.glob("src/*.datamart.yml"))
    if not datamart_ymls:
        return [LintResult(
            message=f"No *.datamart.yml found under {mart_root}/src/",
            severity=Severity.ERROR,
            rule="dab-missing-datamart-yml",
        )]
    try:
        data = yaml.safe_load(datamart_ymls[0].read_text(encoding="utf-8"))
        datamart_name = data.get("name") if isinstance(data, dict) else None
    except Exception as exc:
        return [LintResult(message=f"Could not parse datamart.yml: {exc}",
                           severity=Severity.ERROR, rule="dab-datamart-yml-parse-error")]
    if not datamart_name:
        return [LintResult(message="datamart.yml has no `name` field",
                           severity=Severity.ERROR, rule="dab-datamart-yml-no-name")]
    job_ymls = list((mart_root / "resources").glob("*_job.yml"))
    if not job_ymls:
        return [LintResult(message=f"No *_job.yml found under {mart_root}/resources/",
                           severity=Severity.ERROR, rule="dab-missing-job-yml")]
    for job_yml in job_ymls:
        try:
            data = yaml.safe_load(job_yml.read_text(encoding="utf-8"))
            jobs = (data or {}).get("resources", {}).get("jobs", {})
            for _, job_def in jobs.items():
                job_name = (job_def or {}).get("name")
                if job_name and job_name != datamart_name:
                    results.append(LintResult(
                        message=(
                            f"Job `name` is '{job_name}' but datamart name is '{datamart_name}'. "
                            f"Must match exactly — the mart framework uses job name to look up the "
                            f"data mart at runtime. Mismatch causes 'Invalid data mart'."
                        ),
                        severity=Severity.ERROR,
                        rule="dab-job-name-mismatch",
                    ))
        except Exception as exc:
            results.append(LintResult(message=f"Could not parse {job_yml.name}: {exc}",
                                      severity=Severity.ERROR, rule="dab-job-yml-parse-error"))
    return results


def _split_top_level_commas(clause: str) -> list[str]:
    """Split a SELECT clause into items on commas that are not inside parens."""
    items: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(clause):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "," and depth == 0:
            items.append(clause[start:i])
            start = i + 1
    items.append(clause[start:])
    return items


def _select_item_output_name(item: str) -> str | None:
    """Resolve the output column name of one SELECT item, or None if undeterminable.

    Handles the three forms the mart framework accepts as a named output column:
      * explicit alias:      expr AS foo            -> foo
      * bare column:         foo                    -> foo
      * qualified reference:  t.foo  /  cat.t.foo   -> foo   (Spark names the
                              output after the trailing identifier, no AS needed)
    A complex expression with no AS (e.g. `COUNT(*)`, `a + b`) returns None so the
    check still flags genuinely-unnamed outputs.
    """
    item = " ".join(item.split()).strip()
    if not item or item == "*":
        return None
    # Explicit trailing AS alias (optionally backticked).
    m = re.search(r"\bAS\s+`?(\w+)`?\s*$", item, re.IGNORECASE)
    if m:
        return m.group(1)
    # Bare column or dotted qualified reference and nothing else.
    if re.fullmatch(r"`?\w+`?(?:\s*\.\s*`?\w+`?)*", item):
        last = item.split(".")[-1].strip().strip("`")
        if re.fullmatch(r"\w+", last):
            return last
    return None


def _extract_jinja_aliases(jinja_path: Path) -> set[str]:
    """Extract output column names from the outermost (final) SELECT of a Jinja file.

    Resolves each final SELECT item to its output name: explicit ``AS`` aliases,
    bare columns, and implicit qualified references (``t.col`` → ``col``, valid
    Spark SQL that needs no ``AS``). CTE-aware: strips WITH...AS blocks so aliases
    from intermediate CTE definitions are not mistaken for final output columns.
    Only names in the last top-level SELECT (depth=0 past all CTEs) are returned.
    """
    try:
        text = jinja_path.read_text(encoding="utf-8")
    except Exception:
        return set()
    text = re.sub(r"\{\{[^}]+\}\}", "PLACEHOLDER", text)
    text = re.sub(r"\{%.*?%\}", " ", text, flags=re.DOTALL)
    text = re.sub(r"--[^\n]*", "", text)
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)

    def _keyword_at(s: str, i: int, word: str) -> bool:
        """True if `word` (uppercase) sits at position i as a whole word.

        Guards against matching a keyword embedded in an identifier — e.g. the
        'FROM' inside a column named `minutes_from_time_zero_nbr`, or 'SELECT'
        inside `selected_flg`.
        """
        if s[i:i + len(word)] != word:
            return False
        before = s[i - 1] if i > 0 else " "
        after = s[i + len(word)] if i + len(word) < len(s) else " "
        return not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_")

    # Find the last top-level SELECT (not inside parens) — this is the outermost
    # SELECT after all CTE definitions have been consumed.
    upper = text.upper()
    last_select_pos = -1
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and _keyword_at(upper, i, "SELECT"):
            last_select_pos = i + 6
        i += 1

    if last_select_pos == -1:
        return set()

    # Extract from SELECT to the first top-level FROM
    rest = text[last_select_pos:]
    rest = re.sub(r"^\s*(DISTINCT|ALL)\s+", "", rest, flags=re.IGNORECASE)
    upper_rest = rest.upper()
    depth = 0
    select_clause = rest
    for j, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0 and _keyword_at(upper_rest, j, "FROM"):
            select_clause = rest[:j]
            break

    aliases: set[str] = set()
    for item in _split_top_level_commas(select_clause):
        name = _select_item_output_name(item)
        if name:
            aliases.add(name)
    return aliases


def _check_config_column_matches_jinja_output(mart_root: Path) -> list[LintResult]:
    """Every key and column_name in *.config.yml must exist as an AS alias in the Jinja output.

    Case-sensitive — the mart framework uses these names verbatim for meta_surrogate_key
    computation at MERGE time. A PascalCase name in config vs. snake_case alias in
    the Jinja SELECT causes a hard MERGE failure at Databricks serverless runtime.

    Rule: config-column-matches-jinja-output (ERROR)
    """
    import yaml
    results: list[LintResult] = []
    for config_file in sorted(mart_root.rglob("*.config.yml")):
        if "INACTIVE" in config_file.name:
            continue
        try:
            data = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        except Exception:
            continue
        target = (data or {}).get("target_object", {})
        if not target:
            continue

        keys: list[str] = target.get("keys") or []
        columns_raw: list = target.get("columns") or []
        col_names: list[str] = [
            c["column_name"] if isinstance(c, dict) else c
            for c in columns_raw
            if c and (isinstance(c, str) or (isinstance(c, dict) and c.get("column_name")))
        ]

        required = [(k, "key") for k in keys] + [(n, "column") for n in col_names]
        if not required:
            continue

        jinja_path = config_file.with_suffix("").with_suffix(".jinja")
        if not jinja_path.exists():
            jinja_path = config_file.parent / (config_file.stem.replace(".config", "") + ".jinja")
        if not jinja_path.exists():
            continue

        aliases = _extract_jinja_aliases(jinja_path)
        if not aliases:
            continue

        lower_aliases = {a.lower() for a in aliases}
        for name, kind in required:
            if name in aliases:
                continue
            if name.lower() in lower_aliases:
                msg = (
                    f"{kind.capitalize()} '{name}' in {config_file.name} matches a Jinja alias "
                    f"with different casing in {jinja_path.name} — "
                    f"The mart framework's MERGE is case-sensitive; rename to match exactly."
                )
            else:
                msg = (
                    f"{kind.capitalize()} '{name}' in {config_file.name} not found as an AS alias "
                    f"in {jinja_path.name} — the mart framework will fail at MERGE time."
                )
            results.append(LintResult(
                message=msg,
                severity=Severity.ERROR,
                rule="config-column-matches-jinja-output",
            ))
    return results


# ---------------------------------------------------------------------------
# Platform task keys — these appear in depends_on but have no Jinja files.
# Must be kept in sync with mart_validator.PLATFORM_TASKS.
# ---------------------------------------------------------------------------
_PLATFORM_TASKS: frozenset[str] = frozenset({"start", "finish"})

# Matches {{data_marts}}.{{target_schema}}.<identifier> — intra-mart references only.
# Anchored to the two specific Jinja variables so external schema refs
# (e.g. {{data_marts}}.ahrq_reference.code_sets) are not matched.
_INTRA_MART_REF_RE = re.compile(
    r"\{\{data_marts\}\}\s*\.\s*\{\{target_schema\}\}\s*\.\s*(\w+)",
    re.IGNORECASE,
)


def _check_intra_mart_deps_declared(mart_root: Path) -> list[LintResult]:
    """Every intra-mart SQL table reference must appear in the task's depends_on.

    'Intra-mart' means {{data_marts}}.{{target_schema}}.<table> — a reference to
    another task's output within the same mart. References to other schemas
    (e.g. {{data_marts}}.ahrq_reference.*) are external and not checked here.

    Why this matters
    ----------------
    Databricks executes tasks in parallel wherever the declared DAG allows. A
    missing depends_on causes a race condition: the referencing task can start
    before the referenced table is created, producing TABLE_OR_VIEW_NOT_FOUND at
    job runtime. jinja_validate runs serially and cannot catch this — it will
    find the table from a prior run already in the schema, or happen to execute
    tasks in a safe order by coincidence. This rule catches the mismatch
    statically, at zero DBU cost, before any Databricks connection is made.

    Transitive ordering counts. A task only needs the producing task somewhere in
    its transitive depends_on closure — Databricks will not start it until every
    transitive upstream has finished, so the table is guaranteed to exist. Marts
    legitimately rely on this (e.g. population__bundle_compliance reaches
    population__time_zero through the rule__bundle_* tasks it depends on directly),
    so requiring a *direct* edge for every SQL reference would flag safe DAGs and
    bloat them with redundant edges. The race only exists when the producing task
    is not reachable at all.

    Rule: dab-missing-depends-on (ERROR)

    Refs: the upstream issue tracker
    """
    import yaml

    results: list[LintResult] = []

    job_ymls = list((mart_root / "resources").glob("*_job.yml"))
    if not job_ymls:
        return []

    try:
        doc = yaml.safe_load(job_ymls[0].read_text(encoding="utf-8"))
    except Exception:
        return []

    jobs = (doc or {}).get("resources", {}).get("jobs", {})
    if not jobs:
        return []

    tasks_yaml = next(iter(jobs.values())).get("tasks", [])

    # Build task_key → set[depends_on task_keys], excluding platform tasks.
    task_deps: dict[str, set[str]] = {}
    for t in tasks_yaml:
        key = t.get("task_key", "")
        if not key or key in _PLATFORM_TASKS:
            continue
        deps = {
            d["task_key"]
            for d in t.get("depends_on", [])
            if d.get("task_key") not in _PLATFORM_TASKS
        }
        task_deps[key] = deps

    src_dir = mart_root / "src"
    if not src_dir.exists():
        return []

    # Build task_key → (jinja_path, target_name) from config files.
    task_jinja: dict[str, Path] = {}
    task_target: dict[str, str] = {}
    for config_file in sorted(src_dir.rglob("*.config.yml")):
        task_key = config_file.stem.replace(".config", "")
        jinja_path = config_file.with_suffix("").with_suffix(".jinja")
        if not jinja_path.exists():
            jinja_path = config_file.parent / (task_key + ".jinja")
        if not jinja_path.exists():
            continue
        task_jinja[task_key] = jinja_path
        try:
            cfg = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
            target_name = cfg.get("target_object", {}).get("target_name") or task_key
        except Exception:
            target_name = task_key
        task_target[task_key] = target_name

    # Reverse map: target_name → task_key (to look up which task produces a table).
    target_to_task: dict[str, str] = {v: k for k, v in task_target.items()}

    def _transitive_deps(start: str) -> set[str]:
        """All tasks reachable from `start` through depends_on (cycle-safe)."""
        seen: set[str] = set()
        stack = list(task_deps.get(start, set()))
        while stack:
            dep = stack.pop()
            if dep in seen:
                continue
            seen.add(dep)
            stack.extend(task_deps.get(dep, set()))
        return seen

    for task_key, jinja_path in task_jinja.items():
        if task_key not in task_deps:
            continue  # task not declared in job YAML — skip

        try:
            raw_sql = jinja_path.read_text(encoding="utf-8")
        except Exception:
            continue

        # Strip block comments and line comments before scanning for refs
        # so that doc comments in Jinja headers (deps:, notes:) are not matched.
        sql = re.sub(r"/\*.*?\*/", " ", raw_sql, flags=re.DOTALL)
        sql = re.sub(r"--[^\n]*", " ", sql)

        referenced_tables = set(_INTRA_MART_REF_RE.findall(sql))
        own_target = task_target.get(task_key, task_key)
        reachable_deps = _transitive_deps(task_key)

        for ref_table in sorted(referenced_tables):
            if ref_table == own_target:
                continue  # self-reference (e.g. DROP own table in cleanup) — OK

            producing_task = target_to_task.get(ref_table)
            if producing_task is None:
                continue  # table not produced by this mart — external ref, skip

            if producing_task not in reachable_deps:
                results.append(LintResult(
                    message=(
                        f"Task '{task_key}' references "
                        f"{{{{data_marts}}}}.{{{{target_schema}}}}.{ref_table} in SQL "
                        f"(produced by '{producing_task}') but '{producing_task}' is "
                        f"not in its depends_on closure in {job_ymls[0].name}. "
                        f"Databricks runs tasks in parallel — '{task_key}' will start "
                        f"before '{producing_task}' creates its table, causing "
                        f"TABLE_OR_VIEW_NOT_FOUND at job runtime. "
                        f"jinja_validate cannot catch this (runs serially, reuses "
                        f"stale schema objects). Add '{producing_task}' to depends_on."
                    ),
                    severity=Severity.ERROR,
                    rule="dab-missing-depends-on",
                ))

    return results


def lint_dab_conventions(mart_root: Path) -> list[LintResult]:
    """Run mart-framework DAB checks against a mart directory.

    Checks (all ERROR severity unless noted):
      dab-missing-datamart-yml          — no *.datamart.yml under src/
      dab-datamart-yml-no-name          — datamart.yml missing name field
      dab-job-name-mismatch             — job name != datamart name
      config-column-matches-jinja-output — key/column in config not in Jinja AS aliases
      dab-missing-depends-on            — intra-mart SQL ref not in task depends_on

    Run before jinja_validate in the deploy pipeline. Zero DBU cost.
    """
    return (
        _check_job_name_matches_datamart(mart_root)
        + _check_config_column_matches_jinja_output(mart_root)
        + _check_intra_mart_deps_declared(mart_root)
    )
