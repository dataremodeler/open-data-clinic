# SPDX-License-Identifier: MIT
"""the-data-clinic-open — the open platform tooling of The Data Clinic.

Open tier only. This distribution ships the platform layer: connectors and
deterministic SQL/Jinja hygiene tooling for Databricks DAB projects and other
warehouses. It contains no clinical intelligence, no certified measures, and
no agent logic — those are premium and never leave the private repo.

Modules:
- platforms/            — platform connectors + linting/validation
- platforms/databricks/ — jinja_lint, jinja_validate, dab_lint, mart_validator/deploy

The canonical Databricks pre-deploy sequence:
    jinja_lint -> jinja_validate -> bundle validate -> deploy -> run -> mart_validator

Produced by DataRemodeler. MIT licensed.
"""

__version__ = "0.1.0"
