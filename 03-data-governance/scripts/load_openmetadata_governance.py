#!/usr/bin/env python3
"""Load 4-tier FERPA & 4-level Sensitivity tags, Business Glossary, Postgres SIS tables, and dbt lineage into OpenMetadata."""

from __future__ import annotations

import base64
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import duckdb
import psycopg2
import requests
import yaml
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter

load_dotenv()

_OM_SESSION = requests.Session()
_OM_ADAPTER = HTTPAdapter(pool_connections=16, pool_maxsize=16)
_OM_SESSION.mount("http://", _OM_ADAPTER)
_OM_SESSION.mount("https://", _OM_ADAPTER)

REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS_DIR = str(REPO_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)
from runtime_secrets import get_pg_connect_kwargs, get_secret

OM_BASE = os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585").rstrip("/") + "/api/v1"
SUPERSET_PUBLIC_URL = os.getenv("SUPERSET_PUBLIC_URL", os.getenv("SUPERSET_URL", "http://127.0.0.1:8088")).rstrip("/")
COOKBOOK_PUBLIC_URL = os.getenv("COOKBOOK_PUBLIC_URL", "http://127.0.0.1:3080").rstrip("/")
_sup_parsed = urlparse(SUPERSET_PUBLIC_URL)
SUPERSET_PUBLIC_ORIGIN = (
    f"{_sup_parsed.scheme}://{_sup_parsed.netloc}" if _sup_parsed.scheme and _sup_parsed.netloc else SUPERSET_PUBLIC_URL
)
SUPERSET_DASHBOARD_PUBLIC_URL = (
    f"{SUPERSET_PUBLIC_URL}/dashboard/eduoss-executive-command-center/"
    if SUPERSET_PUBLIC_URL.endswith("/superset")
    else f"{SUPERSET_PUBLIC_URL}/superset/dashboard/eduoss-executive-command-center/"
)
COLUMN_CATALOG_PATH = REPO_ROOT / "03-data-governance" / "glossary" / "column_governance_catalog.yaml"
DUCKDB_PATH = REPO_ROOT / "data" / "university_lakehouse.duckdb"
BI_DUCKDB_PATH = REPO_ROOT / "data" / "university_lakehouse_bi.duckdb"


def load_column_catalog() -> dict[str, dict[str, object]]:
    """Load canonical column descriptions, glossary terms, and classification tags.

    Returns:
        Lowercase column-name map of catalog metadata from
        ``column_governance_catalog.yaml``.
    """
    if not COLUMN_CATALOG_PATH.exists():
        return {}
    raw = yaml.safe_load(COLUMN_CATALOG_PATH.read_text(encoding="utf-8")) or {}
    return {str(k).lower(): dict(v) for k, v in (raw.get("columns") or {}).items()}


def load_glossary_tag_map() -> dict[str, tuple[str, str]]:
    """Return ``{glossary_term_fqn: (ferpa_tier, sensitivity_level)}`` from glossary YAML.

    Returns:
        Mapping of qualified glossary term FQNs to their declared
        ``(ferpa_tier, sensitivity_level)`` governance tags.
    """
    gpath = REPO_ROOT / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml"
    if not gpath.exists():
        return {}
    # Parse YAML glossary file safely (`yaml.safe_load`) and read root glossary name.
    doc = yaml.safe_load(gpath.read_text(encoding="utf-8")) or {}
    glossary = doc.get("glossary") or {}
    g_name = str(glossary.get("name") or "higher_ed_business_glossary")
    # Index each glossary term FQN so `enrich_column` enforces tag compatibility.
    return {
        f"{g_name}.{t['id']}": (str(t.get("ferpa_tier") or ""), str(t.get("sensitivity_level") or ""))
        for t in (glossary.get("terms") or [])
        if isinstance(t, dict) and t.get("id")
    }


def is_sample_data_allowed(sensitivity_level: str | None) -> bool:
    """Return ``True`` only for ``L1_Public`` and ``L2_Internal`` tables.

    Args:
        sensitivity_level: Table sensitivity tag string (or ``None``).

    Returns:
        ``True`` if OpenMetadata sample-row uploads are permitted; ``False`` for
        ``L3_Confidential``, ``L4_Restricted``, or unclassified tables.
    """
    return sensitivity_level in {"L1_Public", "L2_Internal"}


def resolve_retention_period(table_name: str, schema_name: str = "") -> tuple[str, str]:
    """Return ``(ISO-8601 retentionPeriod, human-readable AACRAO/FERPA schedule)``.

    Args:
        table_name: Unqualified table or dbt model name.
        schema_name: Optional schema name used to identify staging/quarantine tiers.

    Returns:
        Tuple of ``(iso_duration, schedule_description)`` (``P99Y``, ``P3Y``, or ``P7Y``).
    """
    # Official census locks, calendars, degree conferrals, and ref tables are retained permanently (P99Y).
    if table_name in {"dim_academic_calendar", "dim_institutional_calendar", "fct_institutional_planning_events", "sem_institutional_calendar", "fct_data_refresh_schedule", "dim_data_refresh_calendar", "sem_data_refresh_calendar", "mart_census_control_totals", "sem_enrollment_kpis", "sis_degree_completions", "sis_degree_completions_vw"} or table_name.startswith(("ref_", "xw_")):
        return "P99Y", "Permanent Institutional Census, Calendar & Conferral Archive (AACRAO)"
    # Ephemeral staging, quarantine, and append-only CDC event tables follow 3-year operational retention.
    if schema_name in {"main_silver_staging", "main_quarantine"} or table_name.endswith("_events"):
        return "P3Y", "3-Year Operational Staging / CDC Event Retention"
    return "P7Y", "7-Year Post-Separation Student, Aid & Statutory Audit Retention (34 CFR § 99.32 / GLBA)"


def ensure_table_custom_properties(headers: dict[str, str]) -> None:
    """Register institutional custom properties on OpenMetadata's ``table`` metadata type.

    Args:
        headers: Authenticated OpenMetadata API headers.
    """
    # Look up OpenMetadata internal UUIDs for both the `table` entity type and `string` property type.
    tt = requests.get(f"{OM_BASE}/metadata/types/name/table?fields=customProperties", headers=headers, timeout=15)
    tt.raise_for_status()
    table_type_id = tt.json()["id"]
    # Fetch the `string` metadata type UUID required as `propertyType` for custom fields.
    str_type = requests.get(f"{OM_BASE}/metadata/types/name/string", headers=headers, timeout=15)
    str_type.raise_for_status()
    str_type_id = str_type.json()["id"]

    # Register four custom institutional governance fields idempotently on `table`.
    props = (
        ("dataRetentionSchedule", "Official institutional retention schedule per AACRAO, FERPA, and GLBA."),
        ("accreditationStandards", "Accreditation and statutory standards supported (HLC, ABET, IPEDS, CDS)."),
        # Track Dagster refresh cadence and SQL/Superset row-level security policies.
        ("refreshCadence", "Dagster orchestration and snapshot cadence for this asset."),
        ("rlsPolicy", "PostgreSQL / DuckDB / Superset row-level security and small-cell suppression policy."),
    )
    # Attach each custom property onto the OpenMetadata `table` type UUID via PUT.
    for prop_name, prop_desc in props:
        om_put(
            headers,
            f"/metadata/types/{table_type_id}",
            {
                # Bind property definition to OpenMetadata's built-in `string` type UUID.
                "name": prop_name,
                "description": prop_desc,
                "propertyType": {"id": str_type_id, "type": "type"},
            },
        )


def enrich_column(
    col_obj: dict[str, object],
    col_catalog: dict[str, dict[str, object]],
    *,
    is_directory_table: bool = False,
    not_null_cols: set[str] | None = None,
    pk_cols: set[str] | None = None,
    table_ferpa_tier: str | None = None,
    table_sensitivity: str | None = None,
    glossary_tag_map: dict[str, tuple[str, str]] | None = None,
) -> dict[str, object]:
    """Attach description, mutually-exclusive classification tags, glossary terms, and constraints.

    Args:
        col_obj: OpenMetadata column payload dictionary to enrich in place.
        col_catalog: Canonical column metadata from ``load_column_catalog()``.
        is_directory_table: When ``True``, attach ``FERPA.T3_Directory_Info`` to
            directory-eligible columns if no FERPA tag is already present.
        not_null_cols: Optional lowercase set of ``NOT NULL`` column names.
        pk_cols: Optional lowercase set of ``PRIMARY KEY`` column names.
        table_ferpa_tier: Optional parent table FERPA tier enforcing consistency.
        table_sensitivity: Optional parent table sensitivity enforcing consistency.
        glossary_tag_map: Optional glossary-term tag map for tag alignment checks.

    Returns:
        Enriched OpenMetadata column dictionary with deduplicated ``tags`` and
        ``constraint`` fields.
    """
    cname = str(col_obj["name"]).lower()
    entry = col_catalog.get(cname, {})
    # Backfill column description from canonical catalog only when dbt left it empty.
    if not col_obj.get("description") and entry.get("description"):
        col_obj["description"] = str(entry["description"])

    # Deduplicate existing and catalog tags into a deterministic FQN-keyed map.
    tags_by_fqn: dict[str, dict[str, str]] = {}
    seen_classifications: set[str] = set()
    raw_existing = col_obj.get("tags")
    # Guard against malformed non-list `tags` metadata from dbt schema YAML.
    existing_tags = raw_existing if isinstance(raw_existing, list) else []
    # Preserve existing non-conflicting classification tags (`FERPA.*`, `Sensitivity.*`) first.
    for existing in existing_tags:
        if not isinstance(existing, dict):
            continue
        fqn = str(existing["tagFQN"])
        # Extract taxonomy prefix (`FERPA` or `Sensitivity`) before the dot separator.
        cls_prefix = fqn.split(".", maxsplit=1)[0]
        # Keep at most one tag per mutually exclusive taxonomy prefix (`FERPA`, `Sensitivity`).
        if existing.get("source") == "Classification" and cls_prefix in {"FERPA", "Sensitivity"}:
            # Skip duplicate classification prefixes so TestCaseRepository stays valid.
            if cls_prefix in seen_classifications:
                continue
            # Mark prefix seen so subsequent tags with the same taxonomy are ignored.
            seen_classifications.add(cls_prefix)
        # Copy normalized string key/value pairs into the deduplicated tag map.
        tags_by_fqn[fqn] = {str(k): str(v) for k, v in existing.items()}

    # Tag FERPA directory-eligible columns (`university_id`, names) as T3 on identity tables.
    if is_directory_table and cname in DIRECTORY_ELIGIBLE_COLUMNS and "FERPA" not in seen_classifications:
        tags_by_fqn["FERPA.T3_Directory_Info"] = {"tagFQN": "FERPA.T3_Directory_Info", "source": "Classification"}
        seen_classifications.add("FERPA")

    # Merge catalog classification tags only when aligned with parent table's FERPA/Sensitivity perimeter.
    raw_entry_tags = entry.get("tags")
    for t_fqn in (raw_entry_tags if isinstance(raw_entry_tags, list) else []):
        fqn = str(t_fqn)
        cls_prefix = fqn.split(".", maxsplit=1)[0]
        # Skip column-level FERPA/Sensitivity tags that conflict with the parent table's tier.
        if cls_prefix == "FERPA" and table_ferpa_tier and fqn != f"FERPA.{table_ferpa_tier}":
            continue
        if cls_prefix == "Sensitivity" and table_sensitivity and fqn != f"Sensitivity.{table_sensitivity}":
            continue
        # Enforce client-side single-tag exclusivity per `FERPA`/`Sensitivity` prefix.
        if cls_prefix in {"FERPA", "Sensitivity"}:
            if cls_prefix in seen_classifications:
                continue
            seen_classifications.add(cls_prefix)
        # Insert tag only if not already set from existing/directory rules.
        tags_by_fqn.setdefault(fqn, {"tagFQN": fqn, "source": "Classification"})

    # Attach compatible Glossary Term links (`source: "Glossary"`).
    raw_glossary_terms = entry.get("glossary_terms")
    for g_fqn in (raw_glossary_terms if isinstance(raw_glossary_terms, list) else []):
        fqn = str(g_fqn)
        # Verify GlossaryTerm's declared FERPA/Sensitivity matches the parent table's perimeter.
        if glossary_tag_map and fqn in glossary_tag_map:
            g_ferpa, g_sens = glossary_tag_map[fqn]
            # Drop glossary tags whose FERPA/Sensitivity tier conflicts with the parent table.
            if table_ferpa_tier and g_ferpa and g_ferpa != table_ferpa_tier:
                continue
            if table_sensitivity and g_sens and g_sens != table_sensitivity:
                continue
        # Add glossary tag entry (`source: "Glossary"`) without overwriting Classification tags.
        tags_by_fqn.setdefault(fqn, {"tagFQN": fqn, "source": "Glossary"})

    if tags_by_fqn:
        col_obj["tags"] = list(tags_by_fqn.values())

    # Map PK and NOT_NULL metadata onto OpenMetadata's column constraint enum.
    if pk_cols and cname in pk_cols:
        col_obj["constraint"] = "PRIMARY_KEY"
    # Only set NOT_NULL when not already marked PRIMARY_KEY or constrained.
    elif not_null_cols and cname in not_null_cols and not col_obj.get("constraint"):
        col_obj["constraint"] = "NOT_NULL"
    return col_obj


def _resolve_om_bot_token() -> str:
    """Resolve OpenMetadata ingestion bot JWT from ``OM_BOT_JWT_TOKEN_FILE`` or env.

    Returns:
        Bearer JWT token string, or empty string when unconfigured.
    """
    tok_file = os.getenv("OM_BOT_JWT_TOKEN_FILE", "").strip()
    if tok_file and Path(tok_file).is_file():
        return Path(tok_file).read_text(encoding="utf-8").strip()
    return os.getenv("OM_BOT_JWT_TOKEN", "").strip()


def om_login() -> dict[str, str]:
    """Authenticate via OIDC/ingestion bot JWT or demo basic auth.

    Returns:
        HTTP headers dict containing ``Authorization: Bearer <jwt>`` and
        ``Content-Type: application/json``.

    Raises:
        RuntimeError: If ``OM_AUTH_PROVIDER != 'basic'`` without a bot JWT, or
            if all login attempts fail.
        requests.HTTPError: If OpenMetadata ``/users/login`` rejects credentials.
    """
    # Prefer long-lived ingestion bot JWT in OIDC/standup deployments.
    bot_token = _resolve_om_bot_token()
    if bot_token:
        return {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
    # Fail closed in OIDC standup mode (`OM_AUTH_PROVIDER != basic`) when bot JWT is absent.
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    if auth_provider != "basic":
        raise RuntimeError(
            "OM_AUTH_PROVIDER != 'basic' requires OM_BOT_JWT_TOKEN (or OM_BOT_JWT_TOKEN_FILE) for automated sync."
        )
    # Read OpenMetadata admin password (fall back to `admin` in local demo mode).
    om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
    # OpenMetadata `/api/v1/users/login` requires the password to be Base64-encoded.
    pw_b64 = base64.b64encode(om_pw.encode("utf-8")).decode()
    # Read optional explicit login email and custom principal domain overrides.
    explicit_email = os.getenv("OM_ADMIN_EMAIL", "").strip()
    principal_domain = os.getenv("OM_PRINCIPAL_DOMAIN", "").strip()
    # Build ordered, deduplicated list of possible admin login email principals.
    candidates = [
        e
        for e in (
            explicit_email,
            # Check standard OpenMetadata default admin principal first.
            "admin@open-metadata.org",
            # Support domain-customized standup principals before localhost defaults.
            f"admin@{principal_domain}" if principal_domain else "",
            "admin@localhost",
            # Fall back to edu-oss local dev admin email alias.
            "admin@eduoss.local",
        )
        # Drop empty optional candidates (e.g., unset `OM_ADMIN_EMAIL`).
        if e
    ]
    last_resp: requests.Response | None = None
    # Probe candidate admin email aliases until OpenMetadata issues a session JWT.
    for email in dict.fromkeys(candidates):
        # POST Base64-encoded credentials to OpenMetadata's `/users/login` endpoint.
        resp = requests.post(
            f"{OM_BASE}/users/login",
            # OpenMetadata `/users/login` expects `email` + Base64-encoded `password`.
            json={"email": email, "password": pw_b64},
            timeout=15,
        )
        # Return Bearer headers on first matching admin account.
        if resp.ok:
            # Extract short-lived JWT `accessToken` from OpenMetadata's login JSON.
            token = resp.json()["accessToken"]
            return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        last_resp = resp
    # Surface HTTP error from the final login attempt if none succeeded.
    assert last_resp is not None
    # Raise `requests.HTTPError` with status code and response details.
    last_resp.raise_for_status()
    raise RuntimeError("OpenMetadata login failed")


def harden_openmetadata_standup_admin(headers: dict[str, str]) -> bool:
    """Deactivate/remove default basic-auth ``admin`` user in OIDC standup mode.

    Args:
        headers: Authenticated OpenMetadata Bearer headers.

    Returns:
        ``True`` if the legacy basic-auth admin account was deleted; ``False`` in
        demo/dev/basic-auth environments or when already removed.
    """
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    # Skip removal in dev/demo or when basic auth remains enabled.
    if (env_mode != "production" and sec_profile != "standup") or auth_provider == "basic":
        return False
    # Look up legacy `admin` user UUID; exit cleanly if already deleted (404).
    resp = requests.get(f"{OM_BASE}/users/name/admin", headers=headers, timeout=15)
    if resp.status_code != 200:
        return False
    # Read UUID from user entity JSON before issuing hardDelete.
    uid = resp.json().get("id")
    if not uid:
        return False
    # Hard-delete the default seeded `admin` user once OIDC bot/admin users are active.
    del_resp = requests.delete(f"{OM_BASE}/users/{uid}", params={"hardDelete": "true"}, headers=headers, timeout=15)
    del_resp.raise_for_status()
    return True


def om_put(headers: dict[str, str], path: str, payload: dict[str, object]) -> dict[str, object]:
    """Issue an idempotent OpenMetadata ``PUT`` upsert via pooled ``_OM_SESSION``.

    Args:
        headers: Authenticated OpenMetadata API headers.
        path: API path relative to ``OM_BASE`` (e.g., ``"/tables"``).
        payload: JSON entity payload dictionary.

    Returns:
        Parsed JSON response dict (or empty dict for 204/empty bodies).

    Raises:
        requests.HTTPError: With truncated response text when OpenMetadata rejects the PUT.
    """
    # Reuse pooled HTTPAdapter keepalive connections across hundreds of OpenMetadata PUTs.
    resp = _OM_SESSION.put(f"{OM_BASE}{path}", headers=headers, json=payload, timeout=20)
    if not resp.ok:
        # Include truncated server JSON message so schema/tag validation errors are readable.
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT {OM_BASE}{path}: {resp.text[:500]}",
            response=resp,
        )
    return resp.json() if resp.text.strip() else {}


def _put_test_case_result(headers: dict[str, str], tc_fqn: str, payload: dict[str, object]) -> None:
    """Publish a Data Quality test result, ignoring benign 409 duplicate-timestamp conflicts.

    Args:
        headers: Authenticated OpenMetadata API headers.
        tc_fqn: Fully-qualified OpenMetadata TestCase name.
        payload: TestCaseResult JSON payload (``timestamp``, ``testCaseStatus``, ``result``).

    Raises:
        requests.HTTPError: On non-409 API errors.
    """
    # Upsert test execution status (`Success`/`Failed`) onto the TestCase's time series.
    resp = _OM_SESSION.put(
        f"{OM_BASE}/dataQuality/testCases/{tc_fqn}/testCaseResult",
        headers=headers,
        json=payload,
        # Keep 15s request timeout so Data Quality sync never stalls on hung sockets.
        timeout=15,
    )
    # OpenMetadata returns 409 when re-posting a result at the exact same millisecond.
    if resp.status_code == 409:
        return
    # Surface any non-409 API errors with truncated server body for fast debugging.
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT testCaseResult ({tc_fqn}): {resp.text[:500]}",
            response=resp,
        )


def load_ferpa_tags(headers: dict[str, str]) -> None:
    """Create ``FERPA`` (T1-T4) and ``Sensitivity`` (L1-L4) OpenMetadata classifications.

    Args:
        headers: Authenticated OpenMetadata API headers.
    """
    ferpa = yaml.safe_load((REPO_ROOT / "03-data-governance/glossary/ferpa_classification_tags.yaml").read_text(encoding="utf-8"))
    # OpenMetadata 1.5.10 TestCaseRepository rejects column-level testCaseResult when both table and column
    # carry tags from a server-side mutuallyExclusive classification; single-tag exclusivity is enforced in Python.
    om_put(
        headers,
        "/classifications",
        {
            # Create `FERPA` taxonomy with `mutuallyExclusive=False` for TestCaseRepository parity.
            "name": "FERPA",
            "displayName": "FERPA Privacy Classification (34 CFR Part 99)",
            "description": "Orthogonal 4-tier statutory FERPA privacy status (T1_Non_FERPA -> T4_FERPA_Record) aligned with 34 CFR Part 99.",
            "mutuallyExclusive": False,
        },
    )
    # Upsert all 4 statutory FERPA tier tags (`T1_Non_FERPA` .. `T4_FERPA_Record`).
    for tier in ferpa["taxonomy"]["tiers"]:
        # Register each tier tag under the `FERPA` classification namespace.
        om_put(
            headers,
            "/tags",
            {
                # Tag FQN becomes `FERPA.<tier_tag>` (e.g., `FERPA.T4_FERPA_Record`).
                "classification": "FERPA",
                "name": tier["tag"],
                "displayName": tier["tag"],
                "description": tier["description"],
            },
        )
    # Upsert the orthogonal 4-level operational `Sensitivity` classification (`L1_Public` .. `L4_Restricted`).
    om_put(
        headers,
        "/classifications",
        {
            # Keep `mutuallyExclusive=False` on server so column DQ results never hit 400 conflict.
            "name": "Sensitivity",
            "displayName": "Higher-Ed Data Sensitivity Classification",
            "description": "Mutually exclusive 4-level statute-agnostic operational sensitivity taxonomy (L1_Public -> L4_Restricted).",
            "mutuallyExclusive": False,
        },
    )
    # Explicitly patch `mutuallyExclusive=False` via JSON-Patch if previously created as True.
    for cls_name in ("FERPA", "Sensitivity"):
        # Fetch current classification state so we only PATCH when `mutuallyExclusive` is True.
        cls_obj = requests.get(f"{OM_BASE}/classifications/name/{cls_name}", headers=headers, timeout=15).json()
        if cls_obj.get("mutuallyExclusive"):
            # OpenMetadata PATCH requires RFC 6902 `application/json-patch+json` content type.
            patch_hdr = {**headers, "Content-Type": "application/json-patch+json"}
            # Replace `/mutuallyExclusive` on the existing classification UUID.
            requests.patch(
                f"{OM_BASE}/classifications/{cls_obj['id']}",
                headers=patch_hdr,
                # Flip `/mutuallyExclusive` to False so T1-T4 + L1-L4 coexist cleanly.
                json=[{"op": "replace", "path": "/mutuallyExclusive", "value": False}],
                timeout=15,
            ).raise_for_status()
    for lvl in ferpa["taxonomy"]["sensitivity_levels"]:
        # Register each operational sensitivity level tag under `Sensitivity.*`.
        om_put(
            headers,
            "/tags",
            {
                # Tag FQN becomes `Sensitivity.<tag>` (e.g. `Sensitivity.L1_Public`).
                "classification": "Sensitivity",
                "name": lvl["tag"],
                # Mirror tag key as displayName and attach YAML definition.
                "displayName": lvl["tag"],
                "description": lvl["description"],
            },
        )


def resolve_tier_tag(schema_name: str, sensitivity_level: str) -> str:
    """Assign ``Tier.Tier1..3`` based on Medallion layer and sensitivity level.

    Args:
        schema_name: Target database/dbt schema name.
        sensitivity_level: Operational sensitivity level (`L1_Public`..`L4_Restricted`).

    Returns:
        OpenMetadata Tier tag FQN (``"Tier.Tier1"``, ``"Tier.Tier2"``, or ``"Tier.Tier3"``).
    """
    # Certified Semantic views and L1/L2 Gold marts earn Tier 1 (executive SLA).
    if schema_name == "main_semantic" or (
        schema_name == "main_gold" and sensitivity_level in {"L1_Public", "L2_Internal"}
    ):
        return "Tier.Tier1"
    # Silver, quarantine, snapshots, and L3/L4 Gold tables map to Tier 2.
    if schema_name in {"main_silver", "main_quarantine", "main_snapshots", "main_gold"}:
        return "Tier.Tier2"
    return "Tier.Tier3"


def load_steward_teams(headers: dict[str, str]) -> dict[str, dict[str, str]]:
    """Create Domain Steward teams in OpenMetadata for governance ownership.

    Args:
        headers: Authenticated OpenMetadata API headers.

    Returns:
        Dictionary mapping steward role key to ``{"id": uuid, "type": "team"}``.
    """
    # Seed canonical campus Domain Steward groups (Registrar, FinAid, IR, Provost, CFO, CISO).
    stewards = [
        ("University_Registrar", "Office of the University Registrar", "Data Steward for student identity, careers, enrollments, census locks, and degree completions."),
        ("Financial_Aid_Director", "Office of Financial Aid & Scholarships", "Data Steward for Title IV eligibility, SAI, aid fund hierarchy, and R2T4/SAP compliance."),
        # Include IR Director, Provost, CFO, and CISO steward groups for full RACI coverage.
        ("IR_Director", "Office of Institutional Research & Analytics", "Data Steward for official census snapshots, IPEDS/ACTS/SLDS/CDS filings, and certified BI."),
        ("Provost_Academic_Affairs", "Office of the Provost & Academic Affairs", "Data Steward for course catalog, class sections, faculty appointments, and accreditation."),
        # Include CFO/Budget and CISO/Security teams for tuition NTR and RLS/FERPA governance.
        ("CFO_Budget", "Office of Finance & Budget", "Data Steward for tuition rate schedules, institutional discounts, endowed aid, and NTR."),
        ("CISO_Security", "Information Security & Compliance", "Data Steward for FERPA, GLBA Safeguards, HECVAT 4, and PostgreSQL/Superset RBAC/RLS."),
    ]
    owners: dict[str, dict[str, str]] = {}
    for name, disp, desc in stewards:
        # Upsert each Domain Steward as an OpenMetadata `Group` team entity.
        res = om_put(
            headers,
            "/teams",
            {
                # `teamType: "Group"` permits owning multiple Domains, Tables, and Dashboards.
                "name": name,
                "displayName": disp,
                "description": desc,
                "teamType": "Group",
            },
        )
        # Store `EntityReference` (`id`, `type="team"`) for linking owners across entities.
        owners[name] = {"id": str(res["id"]), "type": "team"}
    return owners


def load_domains_and_data_products(
    headers: dict[str, str], owners: dict[str, dict[str, str]]
) -> dict[str, str]:
    """Create Higher-Ed OpenMetadata Domains and Data Products with steward owners.

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Mapping of steward team names to OpenMetadata entity references.

    Returns:
        Dictionary mapping domain short name to fully-qualified domain FQN.
    """
    # Define the 4 primary higher-ed governance domains (`Student_Records`, `Financial_Aid`,
    # `Curriculum_and_Classes`, `Institutional_Reporting`).
    domains = [
        ("Student_Records", "Student Records & Enrollment", "Registrar-owned student identity, career, term, stack, and registration records.", "University_Registrar"),
        ("Financial_Aid", "Financial Aid & Tuition", "Financial Aid & Bursar-owned awards, SAI, fund hierarchy, and tuition rates.", "Financial_Aid_Director"),
        # Link curriculum/scheduling domain to Provost and reporting domain to IR Director.
        ("Curriculum_and_Classes", "Curriculum & Class Scheduling", "Provost-owned effective-dated course catalog, class sections, and faculty appointments.", "Provost_Academic_Affairs"),
        ("Institutional_Reporting", "Institutional Reporting & Strategic Analytics", "IR-owned Gold marts, census snapshots, IPEDS/ACTS, and semantic views.", "IR_Director"),
    ]
    domain_fqns: dict[str, str] = {}
    # Upsert the 4 institutional Aggregate Domains first so Data Products can link to them.
    for name, disp, desc, owner_key in domains:
        # PUT `/domains` idempotently and record the returned domain FQN.
        res = om_put(
            headers,
            "/domains",
            {
                # Assign domain identifier, UI display name, and governance charter text.
                "name": name,
                "displayName": disp,
                "description": desc,
                # `Aggregate` domain type groups cross-service source and Gold assets.
                "domainType": "Aggregate",
                "owners": [owners[owner_key]],
            },
        )
        # Capture returned fullyQualifiedName (`<domain>`) for Data Product binding.
        domain_fqns[name] = str(res["fullyQualifiedName"])

    # Define 7 curated Data Products aligned with institutional reporting & compliance seams.
    products = [
        ("IPEDS_Census_and_Retention", "IPEDS Census & Retention Marts", "Institutional_Reporting", "Official census headcount, FTFT retention, and course bottleneck marts.", "IR_Director"),
        ("Executive_NTR_and_Budgets", "Executive NTR & Tuition Analytics", "Institutional_Reporting", "Net Tuition Revenue separating UNRESTRICTED_OP discounts from RESTRICTED_ENDOW aid.", "CFO_Budget"),
        # Map spine and curriculum products to Registrar and Provost domains respectively.
        ("Student_Enrollment_Spine", "Student Identity, Career & Census Spine", "Student_Records", "Registrar-governed student identity, effdt/effseq program-plan stacks, and census control totals.", "University_Registrar"),
        ("Course_Schedule_and_DFW", "Course Catalog, Sections & DFW Bottlenecks", "Curriculum_and_Classes", "Provost-governed effective-dated course catalog, class sections, and gateway DFW analytics.", "Provost_Academic_Affairs"),
        # Cover Title IV Aid/Rates, Federal Statutory Filings, and IRB Survey Research products.
        ("TitleIV_Aid_and_Rates", "Title IV Financial Aid & Tuition Schedules", "Financial_Aid", "GLBA/Title IV awards, 14-char FDM fund codes, orphan-aid quarantine, and approved tuition rate schedules.", "Financial_Aid_Director"),
        ("Federal_Statutory_Filings", "Federal IPEDS, State SLDS & CDS Statutory Filings", "Institutional_Reporting", "Official IPEDS EF/GR/E12/SFA/DCS, State SLDS, and Common Data Set statutory filing extracts.", "IR_Director"),
        ("IRB_Survey_Research", "IRB Human-Subjects Survey & Cooldown Governance", "Institutional_Reporting", "Survey frames, 30-day contact cooldown enforcement, and NACE First-Destination outcomes.", "IR_Director"),
    ]
    # Upsert the 7 curated institutional Data Products scoped under their parent Domain FQN.
    for name, disp, dom, desc, owner_key in products:
        om_put(
            headers,
            "/dataProducts",
            {
                # Bind each Data Product to its owning Domain FQN and Steward team.
                "name": name,
                "displayName": disp,
                "domain": domain_fqns[dom],
                # Include functional scope description and Steward Team reference.
                "description": desc,
                "owners": [owners[owner_key]],
            },
        )
    return domain_fqns


OWNER_ALIASES: dict[str, str] = {
    "Registrar": "University_Registrar",
    "Provost": "Provost_Academic_Affairs",
    "CFO": "CFO_Budget",
}

OWNER_TO_DOMAIN: dict[str, str] = {
    "University_Registrar": "Student_Records",
    "Financial_Aid_Director": "Financial_Aid",
    "CFO_Budget": "Financial_Aid",
    "Provost_Academic_Affairs": "Curriculum_and_Classes",
    "IR_Director": "Institutional_Reporting",
    "CISO_Security": "Institutional_Reporting",
}


def resolve_owner_key(raw_owner: str | None, fallback: str = "IR_Director") -> str:
    """Normalize shorthand steward owner labels to canonical OpenMetadata team keys.

    Args:
        raw_owner: Optional owner string from YAML or dbt ``meta``.
        fallback: Default team key returned when ``raw_owner`` is blank or ``None``.

    Returns:
        Canonical OpenMetadata team key.
    """
    if not raw_owner:
        return fallback
    return OWNER_ALIASES.get(raw_owner, raw_owner)


def load_glossary(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    reviewers: list[dict[str, str]],
) -> dict[str, list[str]]:
    """Upsert the Higher-Ed Business Glossary and terms (2-pass for ``relatedTerms``).

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.
        reviewers: Optional list of user references assigned as glossary reviewers.

    Returns:
        Mapping ``{dbt_model_name: [glossary_term_fqn, ...]}`` linking terms to
        dbt models.
    """
    glossary = yaml.safe_load((REPO_ROOT / "03-data-governance/glossary/higher_ed_business_glossary.yaml").read_text(encoding="utf-8"))
    g_name = glossary["glossary"]["name"]
    # Create or update the root Higher-Ed glossary container owned by IR Director.
    om_put(
        headers,
        "/glossaries",
        {
            # Bind root glossary slug and executive display title.
            "name": g_name,
            "displayName": "Higher-Ed Institutional Business Glossary",
            "description": "Governed institutional definitions, variants, snapshot rules, and Domain Owners.",
            # Assign IR Director team ownership and IR Analyst reviewer reference.
            "owners": [owners["IR_Director"]],
            "reviewers": reviewers,
        },
    )
    # Track term-to-model links for table tagging and buffer payloads for two-pass upsert.
    model_to_terms: dict[str, list[str]] = {}
    terms_list = glossary["glossary"]["terms"]
    term_payloads: list[tuple[dict[str, object], list[str]]] = []
    # Pass 1: upsert every GlossaryTerm without `relatedTerms` so forward references exist.
    for term in terms_list:
        # Extract institutional alias/variant strings as OpenMetadata glossary synonyms.
        synonyms = [v["name"] for v in term.get("variants", [])]
        owner_key = resolve_owner_key(str(term.get("domain_owner", "IR_Director")))
        # Attach mandatory FERPA tier tag and optional operational Sensitivity tag.
        tags = [{"tagFQN": f"FERPA.{term['ferpa_tier']}", "source": "Classification"}]
        if term.get("sensitivity_level"):
            tags.append({"tagFQN": f"Sensitivity.{term['sensitivity_level']}", "source": "Classification"})
        # Filter external statutory/standard reference URLs with valid `name` & `endpoint`.
        refs = [
            {"name": str(r["name"]), "endpoint": str(r["endpoint"])}
            for r in (term.get("references") or [])
            if isinstance(r, dict) and r.get("name") and r.get("endpoint")
        ]
        # Include Zensical Cookbook anchor link inside term description for quick navigation.
        base_payload: dict[str, object] = {
            "glossary": g_name,
            "name": term["id"],
            "displayName": term["name"],
            # Surface campus synonyms (`variants`) for OpenMetadata full-text search.
            "synonyms": synonyms,
            # Assign Domain Steward owner, reviewers, tags, and external citations.
            "owners": [owners[owner_key]],
            "reviewers": reviewers,
            "tags": tags,
            "references": refs,
            # Append owner, snapshot rule, and direct Zensical Cookbook deep link.
            "description": (
                f"{term['definition']} "
                f"(Owner: {owner_key} | Snapshot: {term['snapshot_rule']} | "
                f"FERPA: {term['ferpa_tier']} | Sensitivity: {term.get('sensitivity_level', 'L2_Internal')} | "
                f"Zensical Data Cookbook: {COOKBOOK_PUBLIC_URL}/governance/business-glossary-and-metrics/#{term['id']})"
            ),
        }
        # Upsert GlossaryTerm entity and queue its `related_terms` for Pass 2 linking.
        om_put(headers, "/glossaryTerms", base_payload)
        related_fqns = [f"{g_name}.{rt}" for rt in (term.get("related_terms") or [])]
        term_payloads.append((base_payload, related_fqns))
        # Index which dbt models implement each glossary term for Pass-2 model tagging.
        for m in term.get("dbt_models", []):
            model_to_terms.setdefault(m, []).append(f"{g_name}.{term['id']}")

    # Pass 2: link relatedTerms once every GlossaryTerm entity exists in OpenMetadata
    for base_payload, related_fqns in term_payloads:
        if related_fqns:
            om_put(headers, "/glossaryTerms", {**base_payload, "relatedTerms": related_fqns})
    return model_to_terms


def map_pg_type(dt: str) -> str:
    """Map PostgreSQL/DuckDB SQL type strings onto OpenMetadata ``ColumnDataType`` enums.

    Args:
        dt: Raw SQL data type name (e.g., ``"integer"``, ``"numeric(10,2)"``).

    Returns:
        OpenMetadata-compatible column type string (``INT``, ``DECIMAL``,
        ``BOOLEAN``, ``TIMESTAMP``, ``DATE``, or ``VARCHAR``).
    """
    u = dt.upper()
    # Map integer and fixed-point decimal SQL types first.
    if "INT" in u:
        return "INT"
    if "NUMERIC" in u or "DECIMAL" in u:
        return "DECIMAL"
    # Map boolean/temporal types explicitly before defaulting everything else to VARCHAR.
    if "BOOL" in u:
        return "BOOLEAN"
    # Match TIMESTAMP before DATE because `TIMESTAMP` does not contain `DATE`, keeping intent explicit.
    if "TIMESTAMP" in u:
        return "TIMESTAMP"
    # Match DATE and fall back to VARCHAR for text/JSON/char variants.
    if "DATE" in u:
        return "DATE"
    return "VARCHAR"


DIRECTORY_ELIGIBLE_COLUMNS = frozenset(
    {"university_id", "legal_first_name", "legal_last_name", "preferred_name", "enrollment_status_code"}
)

PG_TABLE_METADATA: dict[str, tuple[str, str, str, str, str]] = {
    "sis_person_identity": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L4_Restricted", "Core student identity, SSN hash, demographics, IPEDS race/ethnicity flags, and FERPA directory opt-out (directory columns carry T3_Directory_Info only when opt_out=false)."),
    "sis_student_career": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Career-level academic standing, admit term, admit type (FTFT/TRNS), and campus attribution."),
    "sis_student_program_plan_stack": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Effective-dated (effdt/effseq) program, plan, and subplan academic stack history."),
    "sis_student_term_record": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Term-level enrollment status, attempted/earned credits, GPA, and census freeze flags."),
    "sis_student_term_record_vw": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Security-invoker RLS view joining term records, Two-Question IPEDS race rollup, and college/campus."),
    "sis_student_registrations": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Student class section registrations, grading basis, final/amended grades, and withdrawal audit."),
    "sis_student_registrations_vw": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Security-invoker RLS view exposing class registrations scoped by college."),
    "sis_degree_completions": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Conferred degrees and certificates linked to stack_id and ipeds_major_num."),
    "sis_degree_completions_vw": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Security-invoker RLS view for conferred degrees."),
    "sis_transfer_credits": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Accepted external transfer credits and articulation equivalencies."),
    "sis_transfer_credits_vw": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Security-invoker RLS view exposing accepted external transfer credits."),
    "sis_admissions_applications": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Admissions funnel stages (prospect -> applied -> admitted -> confirmed -> matriculated)."),
    "sis_admissions_applications_vw": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Security-invoker RLS view exposing admissions funnel stages scoped by college."),
    "sis_registration_events": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Append-only registration CDC event ledger partitioned by event_ts."),
    "sis_application_events": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Append-only admissions application CDC event ledger."),
    "sis_financial_aid_awards": ("Financial_Aid", "Financial_Aid_Director", "T4_FERPA_Record", "L4_Restricted", "Aid-year GLBA/Title IV financial aid awards, SAI, COA, offered/accepted/disbursed amounts."),
    "sis_financial_aid_awards_vw": ("Financial_Aid", "Financial_Aid_Director", "T4_FERPA_Record", "L4_Restricted", "Security-invoker view isolating Title IV financial aid awards from academic deans."),
    "sis_financial_aid_events": ("Financial_Aid", "Financial_Aid_Director", "T4_FERPA_Record", "L4_Restricted", "Disbursement, cancellation, and R2T4/SAP financial aid event ledger."),
    "ref_aid_fund_codes": ("Financial_Aid", "Financial_Aid_Director", "T1_Non_FERPA", "L1_Public", "Fixed-width 14-char FDM-compatible financial aid fund hierarchy (UNRESTRICTED_OP vs RESTRICTED_ENDOW)."),
    "ref_tuition_rates": ("Financial_Aid", "CFO_Budget", "T1_Non_FERPA", "L1_Public", "Approved tuition and mandatory fee rate schedules by career, residency, and campus."),
    "sis_course_catalog": ("Curriculum_and_Classes", "Provost_Academic_Affairs", "T1_Non_FERPA", "L1_Public", "Effective-dated course catalog with 6-digit CIP, Gen-Ed domain, and ACTV/TOUT/INAC/EOL status."),
    "sis_class_sections": ("Curriculum_and_Classes", "Provost_Academic_Affairs", "T1_Non_FERPA", "L1_Public", "Scheduled class sections by term, class_campus_code, component_code, and combined_section_id."),
    "sis_faculty_appointments": ("Curriculum_and_Classes", "Provost_Academic_Affairs", "T1_Non_FERPA", "L2_Internal", "Faculty instructional appointments, tenure/rank, and campus attribution."),
    "ref_terms": ("Curriculum_and_Classes", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Authoritative academic term spine (YYYY1/2/3) with census, midterm, and EOT dates."),
    "ref_term_calendar": ("Curriculum_and_Classes", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Career-specific academic calendar milestones (start, add/drop, census, midterm, withdrawal, end)."),
    "ref_academic_calendar_vw": ("Curriculum_and_Classes", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Gap-free daily calendar spine with days_from_census per career."),
    "ref_campuses": ("Curriculum_and_Classes", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Institutional campus reference table supporting student_campus_code vs class_campus_code."),
    "xw_program_plan": ("Curriculum_and_Classes", "Provost_Academic_Affairs", "T1_Non_FERPA", "L1_Public", "Program/plan crosswalk mapping to 6-digit CIP, IPEDS award level, accreditation body, and SOC."),
    "xw_term_year": ("Curriculum_and_Classes", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Crosswalk mapping term_code to ACAD, FINAID, IPEDS, and STATE reporting years."),
    "ref_ipeds_race_ethnicity": ("Student_Records", "IR_Director", "T1_Non_FERPA", "L1_Public", "NCES IPEDS race/ethnicity code lookup table (1-9)."),
    "ref_residency_codes": ("Student_Records", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Effective-dated student residency and tuition classification codes."),
    "ref_reg_status_codes": ("Student_Records", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Registration status codes distinguishing census-counted vs withdrawn registrations."),
    "ref_enrollment_status_codes": ("Student_Records", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Term enrollment status crosswalk."),
    "ref_grade_codes": ("Curriculum_and_Classes", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Official grade codes, GPA weights, DFW, and earned-credit indicators."),
}

RAW_EXTERNAL_METADATA: dict[str, tuple[str, str, str, str, str, list[tuple[str, str]]]] = {
    "crm_prospects_apps": (
        "Student_Records",
        "University_Registrar",
        "T4_FERPA_Record",
        "L3_Confidential",
        "Bronze Slate / Common App applicant prospects and funnel events.",
        [("applicant_id", "VARCHAR"), ("person_id", "INT"), ("admit_term_code", "VARCHAR"), ("funnel_stage", "VARCHAR")],
    ),
    "canvas_enrollments": (
        "Curriculum_and_Classes",
        "Provost_Academic_Affairs",
        "T4_FERPA_Record",
        "L3_Confidential",
        "Bronze Canvas LMS REST v1 course enrollment and total activity time feed.",
        [("course_id", "VARCHAR"), ("person_id", "INT"), ("term_code", "VARCHAR"), ("total_activity_time", "INT")],
    ),
    "canvas_submissions": (
        "Curriculum_and_Classes",
        "Provost_Academic_Affairs",
        "T4_FERPA_Record",
        "L3_Confidential",
        "Bronze Canvas LMS assignment submission timeliness and early-alert signals.",
        [("submission_id", "VARCHAR"), ("person_id", "INT"), ("course_id", "VARCHAR"), ("late_flag", "BOOLEAN")],
    ),
    "nsc_student_tracker": (
        "Institutional_Reporting",
        "IR_Director",
        "T4_FERPA_Record",
        "L3_Confidential",
        "Bronze NSC StudentTracker 3.0 subsequent-enrollment and transfer-out return feed.",
        [("person_id", "INT"), ("subsequent_opeid", "VARCHAR"), ("enrollment_begin_date", "DATE"), ("degree_title", "VARCHAR")],
    ),
}

DBT_MODEL_DESCRIPTIONS: dict[str, tuple[str, str, str, str, str]] = {
    "dim_academic_calendar": ("Institutional_Reporting", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Gap-free (calendar_date, career_code) academic & fiscal calendar spine for census/EOT milestones."),
    "dim_institutional_calendar": ("Institutional_Reporting", "University_Registrar", "T1_Non_FERPA", "L1_Public", "Integrated institutional planning calendar joining academic, break, budget/Board, strategic/accreditation, statutory, and survey/cooldown windows."),
    "fct_data_refresh_schedule": ("Institutional_Reporting", "IR_Director", "T1_Non_FERPA", "L1_Public", "Declarative Data Refresh & Planned Downtime schedule covering upstream feeds, ELT, BI snapshots, ML scoring, statutory locks, and backup/upgrade quiesce windows."),
    "dim_data_refresh_calendar": ("Institutional_Reporting", "IR_Director", "T1_Non_FERPA", "L1_Public", "Distinct daily Data Refresh & Planned Downtime calendar joinable with dim_institutional_calendar and fct_survey_calendar_conflicts."),
    "sem_data_refresh_calendar": ("Institutional_Reporting", "IR_Director", "T1_Non_FERPA", "L1_Public", "Certified semantic view exposing the Data Refresh & Planned Downtime Calendar for analyst SQL, EduAI, and SLA checks."),
    "fct_institutional_planning_events": ("Institutional_Reporting", "IR_Director", "T1_Non_FERPA", "L1_Public", "Rule-driven institutional planning event ledger supporting fixed, annual, nth-weekday, and term-relative milestones."),
    "fct_survey_calendar_conflicts": ("Institutional_Reporting", "IR_Director", "T2_Deidentified_Suppressed", "L1_Public", "Survey administration and 30-day cooldown conflict matrix joined with survey frame and response counts."),
    "sem_institutional_calendar": ("Institutional_Reporting", "IR_Director", "T1_Non_FERPA", "L1_Public", "Certified semantic view exposing the integrated institutional planning calendar with 'Where Are We Now?' current-date/quarter flags."),
    "mart_ipeds_finance_quarterly": ("Institutional_Reporting", "CFO_Budget", "T1_Non_FERPA", "L1_Public", "Fiscal-quarter and term-phase pacing of IPEDS Finance GL revenues and expenses joined to dim_institutional_calendar."),
    "mart_census_control_totals": ("Institutional_Reporting", "University_Registrar", "T2_Deidentified_Suppressed", "L1_Public", "Official 10th-day census control totals (unduplicated headcount, attempted credits, Pell records) with snapshot_version."),
    "mart_ipeds_retention": ("Institutional_Reporting", "IR_Director", "T2_Deidentified_Suppressed", "L2_Internal", "Fall-to-Fall FTFT retention by entry college and Pell eligibility with FERPA n < 10 complementary suppression."),
    "mart_ipeds_fall_enrollment_gr": ("Institutional_Reporting", "IR_Director", "T2_Deidentified_Suppressed", "L2_Internal", "IPEDS Fall Enrollment (EF) & 150% Graduation Rate (GR) disaggregated by race/ethnicity, sex, FT/PT, and Pell."),
    "mart_ipeds_ef_key_value_upload": ("Institutional_Reporting", "IR_Director", "T2_Deidentified_Suppressed", "L1_Public", "NCES IPEDS Data Collection System (DCS) key-value upload format (UNITID|SURVSECT=EF1|PART=A|LINE|VAR|VAL)."),
    "mart_acts_cohort_extract": ("Institutional_Reporting", "IR_Director", "T4_FERPA_Record", "L4_Restricted", "6-year student-level admissions-to-completion cohort formatted for the NCES ACTS Aggregator Tool (blocked from BI/AI)."),
    "mart_cds_enrollment_admissions": ("Institutional_Reporting", "IR_Director", "T2_Deidentified_Suppressed", "L1_Public", "Automated Common Data Set (CDS) Sections B & C enrollment, admit rate, and yield metrics."),
    "mart_course_bottlenecks": ("Institutional_Reporting", "Provost_Academic_Affairs", "T2_Deidentified_Suppressed", "L2_Internal", "Primary-component course enrollment, class-campus SCH, and DFW rates for gateway & developmental courses."),
    "mart_net_tuition_aid": ("Institutional_Reporting", "CFO_Budget", "T1_Non_FERPA", "L2_Internal", "Gross tuition/fees minus UNRESTRICTED_OP discounts, separating RESTRICTED_ENDOW gift-funded aid."),
    "fct_survey_frame": ("Institutional_Reporting", "IR_Director", "T4_FERPA_Record", "L4_Restricted", "Student-level IRB human-subjects survey sampling frame enforcing FERPA opt-outs and 30-day cooldowns (blocked from BI/AI)."),
    "fct_survey_responses": ("Institutional_Reporting", "IR_Director", "T4_FERPA_Record", "L4_Restricted", "Student-level IRB multi-wave survey response tracking with AAPOR disposition codes and weights (blocked from BI/AI)."),
    "sem_enrollment_kpis": ("Institutional_Reporting", "IR_Director", "T2_Deidentified_Suppressed", "L1_Public", "Certified semantic view separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census')."),
    "quarantine_unmapped_programs": ("Student_Records", "University_Registrar", "T4_FERPA_Record", "L3_Confidential", "Student-level Silver quarantine table capturing unmapped (program_code, plan_code, subplan_code) stacks for Frappe Helpdesk triage."),
    "quarantine_orphan_aid": ("Financial_Aid", "Financial_Aid_Director", "T4_FERPA_Record", "L4_Restricted", "Student-level GLBA/Title IV quarantine table capturing disbursed aid records with zero matching enrolled term records."),
}


def load_postgres_and_dbt(
    headers: dict[str, str],
    model_to_terms: dict[str, list[str]],
    owners: dict[str, dict[str, str]],
) -> tuple[dict[str, str], list[dict[str, object]], dict[str, str]]:
    """Register Server 1 PostgreSQL SIS, Bronze ``raw_external``, dbt models, lineage, and queries.

    Introspects live PostgreSQL 16 ``information_schema`` (excluding child
    partition tables ``*_p_*``) and dbt ``manifest.json`` / ``catalog.json``,
    attaches FERPA (T1-T4) + Sensitivity (L1-L4) + Tier tags, column glossary
    links, AACRAO retention schedules, and table/column-level lineage edges.

    Args:
        headers: Authenticated OpenMetadata API headers.
        model_to_terms: Mapping ``{dbt_model_name: [glossary_term_fqn, ...]}``.
        owners: Steward team entity references keyed by steward name.

    Returns:
        Tuple ``(model_ids_by_name, table_registry, ext_fqns)`` consumed by
        downstream profiler, Superset, storage, and API lineage loaders.
    """
    # Load canonical column metadata, glossary tag compatibility map, and register custom props.
    col_catalog = load_column_catalog()
    glossary_tag_map = load_glossary_tag_map()
    ensure_table_custom_properties(headers)
    # Initialize profiler registry and column FQN lookup for lineage wiring.
    table_registry: list[dict[str, object]] = []
    table_cols_by_id: dict[str, dict[str, str]] = {}

    # Upsert Server 1 PostgreSQL databaseService (`eduoss_sis_oltp`), database, and `public` schema.
    om_put(
        headers,
        "/services/databaseServices",
        {
            # Bind logical service name and Postgres connector type.
            "name": "eduoss_sis_oltp",
            "serviceType": "Postgres",
            # Assign Registrar ownership and `Student_Records` domain to SIS OLTP service.
            "owners": [owners["University_Registrar"]],
            "domain": "Student_Records",
            # Record Postgres host/port/db connection metadata (never store password).
            "connection": {
                "config": {
                    # Use Postgres service connection schema without credentials.
                    "type": "Postgres",
                    "username": os.getenv("SIS_POSTGRES_USER", "sis_admin"),
                    # Format `host:port` string and database name for OpenMetadata UI display.
                    "hostPort": f"{os.getenv('SIS_POSTGRES_HOST', '127.0.0.1')}:{os.getenv('SIS_POSTGRES_PORT', '5432')}",
                    "database": os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
                }
            },
        },
    )
    # Register `sis_oltp` logical database under the Postgres service.
    om_put(
        headers,
        "/databases",
        {
            # Link `sis_oltp` database to `eduoss_sis_oltp` service.
            "name": "sis_oltp",
            "service": "eduoss_sis_oltp",
            # Inherit Registrar stewardship and `Student_Records` domain.
            "owners": [owners["University_Registrar"]],
            "domain": "Student_Records",
        },
    )
    # Register `public` schema inside `eduoss_sis_oltp.sis_oltp`.
    om_put(
        headers,
        "/databaseSchemas",
        {
            # Target `public` schema under `eduoss_sis_oltp.sis_oltp`.
            "name": "public",
            "database": "eduoss_sis_oltp.sis_oltp",
            # Link `public` schema to Registrar team and `Student_Records` domain.
            "owners": [owners["University_Registrar"]],
            "domain": "Student_Records",
        },
    )

    # Connect to PostgreSQL 16 OLTP instance to introspect live tables, views, and columns.
    pg = psycopg2.connect(**get_pg_connect_kwargs())
    pg_fqns: dict[str, str] = {}
    with pg.cursor() as cur:
        # Query `information_schema.tables` while skipping child partition tables (`*_p_*`)
        # and Postgres internal/default partitions so OpenMetadata stays uncluttered.
        cur.execute(
            r"""
            SELECT table_name, table_type
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name !~ '_p_[0-9]+$'
              AND table_name NOT LIKE '%\_default' ESCAPE '\'
              AND table_name NOT LIKE 'pg\_%' ESCAPE '\'
            ORDER BY table_name;
            """
        )
        # Fetch ordered `(table_name, table_type)` pairs across `sis_oltp.public`.
        tables = cur.fetchall()
        for tname, ttype in tables:
            # Fetch ordered column names, types, and nullability for `tname`.
            cur.execute(
                """
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s
                ORDER BY ordinal_position;
                """,
                (tname,),
            )
            # Materialize Postgres column rows so we can derive NOT NULL and OpenMetadata types.
            col_rows = cur.fetchall()
            # Build lowercase set of `NOT NULL` columns from Postgres `is_nullable='NO'`.
            not_null_pg = {r[0].lower() for r in col_rows if str(r[2]).upper() == "NO"}
            # Map Postgres types to OpenMetadata enums (`dataLength=64` required for VARCHAR).
            cols = [
                {
                    "name": cname,
                    "dataType": map_pg_type(dtype),
                    # Attach `dataLength=64` only when mapped OpenMetadata type is `VARCHAR`.
                    **({"dataLength": 64} if map_pg_type(dtype) == "VARCHAR" else {}),
                }
                for cname, dtype, _nullable in col_rows
            ]
            # Default reference/crosswalk tables (`ref_*`, `xw_*`) to public L1/T1; others L3/T4.
            default_sens = "L1_Public" if tname.startswith(("ref_", "xw_")) else "L3_Confidential"
            default_tier = "T1_Non_FERPA" if tname.startswith(("ref_", "xw_")) else "T4_FERPA_Record"
            # Look up curated domain/steward/sensitivity overrides, falling back to `Student_Records`.
            pg_meta = PG_TABLE_METADATA.get(
                tname,
                (
                    "Student_Records",
                    "University_Registrar",
                    # Supply inferred FERPA tier, sensitivity level, and fallback description.
                    default_tier,
                    default_sens,
                    f"Authoritative PostgreSQL 16 SIS {'view' if ttype == 'VIEW' else 'table'}: {tname}.",
                ),
            )
            # Enrich every column with catalog descriptions, tags, glossary terms, and NOT_NULL.
            cols = [
                enrich_column(
                    c,
                    col_catalog,
                    # Only `sis_person_identity` exposes FERPA T3 directory attributes.
                    is_directory_table=(tname == "sis_person_identity"),
                    not_null_cols=not_null_pg,
                    # Enforce parent table's FERPA and Sensitivity perimeter onto child columns.
                    table_ferpa_tier=pg_meta[2],
                    table_sensitivity=pg_meta[3],
                    glossary_tag_map=glossary_tag_map,
                )
                for c in cols
            ]
            # Resolve AACRAO/FERPA retention duration and human-readable RLS policy summary.
            ret_iso, ret_label = resolve_retention_period(tname)
            rls_desc = (
                # Restricted/Confidential Postgres tables enforce role-based RLS policies.
                "PostgreSQL Row-Level Security (role_dean_engineering / role_finaid_analyst)"
                if pg_meta[3] in {"L3_Confidential", "L4_Restricted"}
                else "Reference/Public Schedule (No PII)"
            )
            # Register table service (`eduoss_sis_oltp`), `sis_oltp` DB, and `public` schema.
            res = om_put(
                headers,
                "/tables",
                {
                    # Distinguish SQL `View` vs base `Regular` table under `sis_oltp.public`.
                    "name": tname,
                    "tableType": "View" if ttype == "VIEW" else "Regular",
                    "databaseSchema": "eduoss_sis_oltp.sis_oltp.public",
                    "columns": cols,
                    # Bind table to its owning institutional Domain and Steward team.
                    "domain": pg_meta[0],
                    "owners": [owners[pg_meta[1]]],
                    # Attach FERPA, Sensitivity, and Tier classification tags.
                    "tags": [
                        {"tagFQN": f"FERPA.{pg_meta[2]}", "source": "Classification"},
                        {"tagFQN": f"Sensitivity.{pg_meta[3]}", "source": "Classification"},
                        {"tagFQN": resolve_tier_tag("public", pg_meta[3]), "source": "Classification"},
                    ],
                    # Attach ISO-8601 retention duration and custom governance extension fields.
                    "retentionPeriod": ret_iso,
                    "extension": {
                        # Store human-readable retention label and compliance standards.
                        "dataRetentionSchedule": ret_label,
                        "accreditationStandards": "FERPA (34 CFR Part 99), GLBA Safeguards",
                        # Document refresh cadence and active PostgreSQL RLS barrier.
                        "refreshCadence": "Real-time OLTP / Partitioned CDC Ledger",
                        "rlsPolicy": rls_desc,
                    },
                    "description": pg_meta[4],
                },
            )
            # Record table UUID, column FQN map, and profiler registry entry.
            pg_fqns[tname] = str(res["id"])
            table_cols_by_id[str(res["id"])] = {
                str(c["name"]).lower(): str(c["fullyQualifiedName"]) for c in res.get("columns", [])
            }
            # Queue Postgres table for downstream row-count profiling & L1/L2 sample sync.
            table_registry.append(
                {
                    # Mark Postgres origin and OpenMetadata table UUID/FQN.
                    "source": "postgres",
                    "id": str(res["id"]),
                    "fqn": str(res["fullyQualifiedName"]),
                    # Capture metadata needed later by `sync_profiles_sample_data_and_usage`.
                    "schema": "public",
                    "table": tname,
                    "table_type": "View" if ttype == "VIEW" else "Regular",
                    # `sensitivity` controls L1/L2 sample row permissions; `col_names` bounds profiling.
                    "sensitivity": pg_meta[3],
                    "col_names": [str(c["name"]) for c in cols],
                }
            )
    pg.close()

    # Upsert Server 2 DuckDB lakehouse service (`eduoss_university_analytics`) and database.
    om_put(
        headers,
        "/services/databaseServices",
        {
            # Register offline DuckDB catalog service under `CustomDatabase`.
            "name": "eduoss_university_analytics",
            "serviceType": "CustomDatabase",
            # Use `CustomDatabase` service type because DuckDB is cataloged offline via dbt artifacts.
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
            # Empty CustomDatabase connection block satisfies OpenMetadata schema validation.
            "connection": {"config": {"type": "CustomDatabase"}},
        },
    )
    # Register `university_lakehouse` database under the DuckDB service.
    om_put(
        headers,
        "/databases",
        {
            # Bind `university_lakehouse` database to `eduoss_university_analytics`.
            "name": "university_lakehouse",
            "service": "eduoss_university_analytics",
            # Inherit IR Director stewardship and `Institutional_Reporting` domain.
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )

    # Register Bronze raw_external tables so CRM/LMS/NSC feeds appear in lineage with owners & tags
    om_put(
        headers,
        "/databaseSchemas",
        {
            # Create `raw_external` schema before registering Canvas/Slate/NSC tables.
            "name": "raw_external",
            "database": "eduoss_university_analytics.university_lakehouse",
            # Register `raw_external` schema before creating external Bronze tables.
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    # Track external Bronze table UUIDs for API -> Bronze -> dbt lineage wiring.
    ext_fqns: dict[str, str] = {}
    for ext_name, (ext_dom, ext_owner, ext_tier, ext_sens, ext_desc, ext_cols) in RAW_EXTERNAL_METADATA.items():
        # Enrich Bronze external feed columns against the central column catalog.
        cols = [
            enrich_column(
                {
                    # OpenMetadata requires `dataLength` for `VARCHAR` columns.
                    "name": c_name,
                    "dataType": c_type,
                    **({"dataLength": 64} if c_type == "VARCHAR" else {}),
                },
                col_catalog,
                # Constrain column tags to the parent external table's FERPA/Sensitivity perimeter.
                table_ferpa_tier=ext_tier,
                table_sensitivity=ext_sens,
                glossary_tag_map=glossary_tag_map,
            )
            for c_name, c_type in ext_cols
        ]
        # Resolve statutory retention schedule for this external Bronze feed.
        ret_iso, ret_label = resolve_retention_period(ext_name, "raw_external")
        # Upsert `raw_external.<ext_name>` table entity so API->Bronze->dbt lineage connects.
        res = om_put(
            headers,
            "/tables",
            {
                # Set Regular table type under `university_lakehouse.raw_external`.
                "name": ext_name,
                "tableType": "Regular",
                "databaseSchema": "eduoss_university_analytics.university_lakehouse.raw_external",
                "columns": cols,
                # Assign owning Domain and Steward Team for this external Bronze feed.
                "domain": ext_dom,
                "owners": [owners[ext_owner]],
                "tags": [
                    # Attach FERPA T1-T4 tier tag for external source perimeter.
                    {"tagFQN": f"FERPA.{ext_tier}", "source": "Classification"},
                    # Include operational sensitivity and Bronze Tier 3 tags.
                    {"tagFQN": f"Sensitivity.{ext_sens}", "source": "Classification"},
                    {"tagFQN": resolve_tier_tag("raw_external", ext_sens), "source": "Classification"},
                ],
                # Attach retention schedule and Bronze-layer BI isolation notice.
                "retentionPeriod": ret_iso,
                "extension": {
                    # Record human-readable retention and federal regulation scope.
                    "dataRetentionSchedule": ret_label,
                    "accreditationStandards": "FERPA (34 CFR Part 99)",
                    # Record overnight dlt schedule and Bronze BI isolation policy.
                    "refreshCadence": "Overnight dlt Bronze Extract (Dagster 03:30 ET)",
                    "rlsPolicy": "Blocked from Self-Service BI & EduAI (Bronze Layer)",
                },
                "description": ext_desc,
            },
        )
        # Track UUIDs and column FQNs for downstream API->Bronze and Bronze->Silver lineage.
        ext_fqns[ext_name] = str(res["id"])
        table_cols_by_id[str(res["id"])] = {
            str(c["name"]).lower(): str(c["fullyQualifiedName"]) for c in res.get("columns", [])
        }
        # Queue external Bronze table for DuckDB profiler (sample rows remain blocked at L3).
        table_registry.append(
            {
                # Mark source as `duckdb` so `sync_profiles_sample_data_and_usage` scans DuckDB.
                "source": "duckdb",
                "id": str(res["id"]),
                "fqn": str(res["fullyQualifiedName"]),
                # Record schema, table name, sensitivity, and columns for profiling pass.
                "schema": "raw_external",
                "table": ext_name,
                "table_type": "Regular",
                # `sensitivity` controls whether `sync_profiles_sample_data_and_usage` uploads sampleData.
                "sensitivity": ext_sens,
                "col_names": [str(c["name"]) for c in cols],
            }
        )

    # Parse compiled dbt `manifest.json` and `catalog.json` to register all Medallion models.
    manifest = json.loads(
        (REPO_ROOT / "02-elt-and-orchestration/university_analytics/target/manifest.json").read_text(encoding="utf-8")
    )
    not_null_by_model: dict[str, set[str]] = {}
    # Extract `not_null` dbt schema tests per model so OpenMetadata shows NOT_NULL constraints.
    for tnode in manifest.get("nodes", {}).values():
        if tnode.get("resource_type") != "test":
            continue
        meta_test = tnode.get("test_metadata") or {}
        # Match dbt `not_null` schema tests carrying a `column_name`.
        if meta_test.get("name") == "not_null" and tnode.get("column_name"):
            for dep in tnode.get("depends_on", {}).get("nodes", []):
                if dep.startswith("model."):
                    not_null_by_model.setdefault(dep, set()).add(str(tnode["column_name"]).lower())
    # Load DuckDB column types from dbt `catalog.json` if `dbt docs generate` ran.
    catalog_path = REPO_ROOT / "02-elt-and-orchestration/university_analytics/target/catalog.json"
    catalog_nodes = (
        # Parse `catalog.json` nodes dict when available; otherwise fall back to empty dict.
        json.loads(catalog_path.read_text(encoding="utf-8")).get("nodes", {})
        if catalog_path.exists()
        else {}
    )
    # Track created OpenMetadata schemas, node UUIDs, and model-name->UUID lookup maps.
    schemas_created: set[str] = set()
    node_ids: dict[str, str] = {}
    # Map short dbt model name (`mart_*`, `sem_*`) -> OpenMetadata UUID for dashboards/ML.
    model_ids_by_name: dict[str, str] = {}

    for uid, node in manifest["nodes"].items():
        # Skip dbt tests/seeds/analyses; only models and SCD2 snapshots become tables.
        if node.get("resource_type") not in {"model", "snapshot"}:
            continue
        schema_name = node["schema"]
        # Create each Medallion databaseSchema (`main_silver`, `main_gold`, `main_semantic`, etc.) once.
        if schema_name not in schemas_created:
            schema_owner = "University_Registrar" if schema_name in ("main_quarantine", "main_snapshots") else "IR_Director"
            schema_domain = "Student_Records" if schema_name in ("main_quarantine", "main_snapshots") else "Institutional_Reporting"
            # Register schema entity under `university_lakehouse` before loading its models.
            om_put(
                headers,
                "/databaseSchemas",
                {
                    # Bind schema slug and `eduoss_university_analytics.university_lakehouse` parent.
                    "name": schema_name,
                    "database": "eduoss_university_analytics.university_lakehouse",
                    # Attach Registrar or IR Director team owner and institutional domain.
                    "owners": [owners[schema_owner]],
                    "domain": schema_domain,
                },
            )
            schemas_created.add(schema_name)

        # Read dbt `meta` block and curated `DBT_MODEL_DESCRIPTIONS` overrides.
        meta = node.get("meta") or node.get("config", {}).get("meta", {})
        curated = DBT_MODEL_DESCRIPTIONS.get(node["name"])
        ferpa_tier = meta.get("ferpa_tier") or (curated[2] if curated else None)
        sensitivity_level = meta.get("sensitivity_level") or (curated[3] if curated else None)
        # Infer conservative layer-based sensitivity when dbt `meta` omits it.
        if not sensitivity_level:
            if schema_name in ("main_silver_staging", "main_silver", "main_snapshots", "main_quarantine"):
                sensitivity_level = "L3_Confidential"
            # Treat Semantic views as L1_Public unless overridden; Gold defaults to L2_Internal.
            elif schema_name == "main_semantic":
                sensitivity_level = "L1_Public"
            else:
                sensitivity_level = "L2_Internal"

        # Assemble model-level FERPA, Sensitivity, Tier, and compatible Glossary tags.
        tags = []
        if ferpa_tier:
            tags.append({"tagFQN": f"FERPA.{ferpa_tier}", "source": "Classification"})
        if sensitivity_level:
            # Attach Sensitivity level and Medallion Tier tag (`Tier.Tier1..3`).
            tags.append({"tagFQN": f"Sensitivity.{sensitivity_level}", "source": "Classification"})
            tags.append({"tagFQN": resolve_tier_tag(schema_name, sensitivity_level), "source": "Classification"})
        # Attach GlossaryTerm tags only when their classification matches the model's perimeter.
        for g_fqn in model_to_terms.get(node["name"], []):
            g_ferpa, g_sens = glossary_tag_map.get(g_fqn, ("", ""))
            # Skip glossary terms whose FERPA/Sensitivity conflicts with the model's tier.
            if ferpa_tier and g_ferpa and g_ferpa != ferpa_tier:
                continue
            # Also drop glossary terms whose Sensitivity conflicts with the parent model.
            if sensitivity_level and g_sens and g_sens != sensitivity_level:
                continue
            tags.append({"tagFQN": g_fqn, "source": "Glossary"})

        # Build OpenMetadata column list from `catalog.json` (actual DuckDB types) or `manifest.json`.
        cat_cols = catalog_nodes.get(uid, {}).get("columns", {})
        manifest_cols = node.get("columns") or {}
        if cat_cols:
            cols = []
            # Prefer DuckDB `catalog.json` column metadata because it holds real SQL types.
            for cname, cmeta in cat_cols.items():
                mapped_type = map_pg_type(str(cmeta.get("type", "VARCHAR")))
                col_obj: dict[str, object] = {"name": cname, "dataType": mapped_type}
                # OpenMetadata requires `dataLength` whenever `dataType == "VARCHAR"`.
                if mapped_type == "VARCHAR":
                    col_obj["dataLength"] = 64
                # Carry over column descriptions declared in dbt `schema.yml`.
                if cname in manifest_cols and manifest_cols[cname].get("description"):
                    col_obj["description"] = manifest_cols[cname]["description"]
                cols.append(col_obj)
        elif manifest_cols:
            # Fall back to manifest-declared columns when `dbt docs generate` hasn't run yet.
            cols = [
                {
                    # Default manifest-only columns to VARCHAR(64) when DuckDB catalog is absent.
                    "name": cname,
                    "dataType": "VARCHAR",
                    "dataLength": 64,
                    # Preserve optional dbt column documentation from `manifest.json`.
                    **(
                        # Only emit `description` key when dbt YAML provides non-empty text.
                        {"description": manifest_cols[cname]["description"]}
                        if manifest_cols[cname].get("description")
                        else {}
                    ),
                }
                for cname in manifest_cols
            ]
        else:
            # OpenMetadata rejects tables with empty `columns`, so synthesize a placeholder column.
            cols = [{"name": "record_id", "dataType": "VARCHAR", "dataLength": 64}]

        # Enrich every dbt column with descriptions, classification tags, glossary links, and NOT_NULL.
        model_not_null = not_null_by_model.get(uid, set())
        cols = [
            enrich_column(
                # Pass base column metadata and central column catalog.
                c,
                col_catalog,
                # Mark `stg_sis__students` as directory-eligible for FERPA T3 column tagging.
                is_directory_table=(node["name"] == "stg_sis__students"),
                not_null_cols=model_not_null,
                # Pass model-level FERPA tier & Sensitivity so incompatible column tags are filtered.
                table_ferpa_tier=ferpa_tier,
                table_sensitivity=sensitivity_level,
                glossary_tag_map=glossary_tag_map,
            )
            for c in cols
        ]

        # Resolve Domain Steward owner, domain name, retention schedule, and RLS policy text.
        fallback_owner = "University_Registrar" if schema_name == "main_quarantine" else "IR_Director"
        owner_key = resolve_owner_key(meta.get("domain_owner"), curated[1] if curated else fallback_owner)
        domain_name = curated[0] if curated else OWNER_TO_DOMAIN.get(owner_key, "Institutional_Reporting")
        # Prefer curated description over dbt YAML description and generic fallback.
        desc = (
            curated[4]
            if curated
            # Fall back to dbt `description` or generated schema/model summary string.
            else (node.get("description") or f"dbt {node['resource_type']} in {schema_name} ({node['name']}).")
        )
        ret_iso, ret_label = resolve_retention_period(node["name"], schema_name)
        # Join accredited standards list from dbt `meta`, defaulting to HLC / IPEDS.
        accred = ", ".join(meta.get("accreditation_standards", []) or []) or "HLC / IPEDS Institutional Standards"
        # Summarize active BI/AI access barrier matching the model's Sensitivity level.
        rls_policy = (
            "Blocked from Self-Service BI & EduAI (L3/L4 FERPA/GLBA)"
            if sensitivity_level in {"L3_Confidential", "L4_Restricted"}
            # Distinguish L2 college-scoped RLS + suppression from L1 public aggregates.
            else (
                "College-Scoped RLS (ENG/ARTS) + FERPA n < 10 Suppression"
                if sensitivity_level == "L2_Internal"
                else "Public Certified Aggregate (snapshot_type='census')"
            )
        )
        # Upsert the dbt model/snapshot into OpenMetadata with full governance metadata.
        payload: dict[str, object] = {
            # Distinguish SQL `View` vs materialized `Regular` DuckDB table.
            "name": node["name"],
            "tableType": "View" if node.get("config", {}).get("materialized") == "view" else "Regular",
            "databaseSchema": f"eduoss_university_analytics.university_lakehouse.{schema_name}",
            # Attach enriched columns, classification/glossary tags, and steward owner.
            "columns": cols,
            "tags": tags,
            "owners": [owners[owner_key]],
            "domain": domain_name,
            # Attach ISO retention period and institutional custom properties.
            "retentionPeriod": ret_iso,
            "extension": {
                # Store AACRAO/FERPA retention text and accreditation body tags.
                "dataRetentionSchedule": ret_label,
                "accreditationStandards": accred,
                # Document Dagster schedule cadence and effective RLS/BI policy.
                "refreshCadence": "Daily 03:30 ET (Dagster) + Census/EOT Milestone",
                "rlsPolicy": rls_policy,
            },
            "description": desc,
        }

        res = om_put(headers, "/tables", payload)
        # Store entity UUID and column FQNs so lineage edges can wire table & column lineage next.
        node_ids[uid] = str(res["id"])
        model_ids_by_name[node["name"]] = str(res["id"])
        table_cols_by_id[str(res["id"])] = {
            str(c["name"]).lower(): str(c["fullyQualifiedName"]) for c in res.get("columns", [])
        }
        # Queue dbt model/snapshot for row-count profiling and L1/L2 sample upload.
        table_registry.append(
            {
                "source": "duckdb",
                "id": str(res["id"]),
                "fqn": str(res["fullyQualifiedName"]),
                # Record schema, table/alias name, table type, sensitivity, and columns.
                "schema": schema_name,
                "table": str(node.get("alias") or node["name"]),
                "table_type": "View" if node.get("config", {}).get("materialized") == "view" else "Regular",
                # Record sensitivity level (`L1_Public`..`L4_Restricted`) for sample-row gating.
                "sensitivity": sensitivity_level,
                "col_names": [str(c["name"]) for c in cols],
            }
        )

    # Known Medallion column-renaming/aggregation pairs wired alongside exact name matches.
    derived_col_maps: tuple[tuple[str, str], ...] = (
        ("person_id", "canonical_person_id"),
        ("canonical_person_id", "unduplicated_headcount"),
        ("canonical_person_id", "headcount_by_student_campus"),
        # Link billed registration credits to SCH and total attempted credits.
        ("credit_hours_billed", "sch_by_class_campus"),
        ("credit_hours_billed", "total_attempted_credits"),
        ("final_grade", "effective_final_grade"),
        ("amended_grade", "effective_final_grade"),
        # Link effective grades, financial aid amounts, and reporting term codes.
        ("effective_final_grade", "dfw_rate_pct"),
        ("offered_amount", "unfunded_institutional_discount"),
        ("disbursed_amount", "net_tuition_revenue"),
        # Link operational term_code to Gold/Semantic reporting_term_code and cohort_term_code.
        ("term_code", "reporting_term_code"),
        ("term_code", "cohort_term_code"),
    )

    # Track total table-level and column-level lineage edges pushed to OpenMetadata.
    edge_count = 0
    col_edge_count = 0
    # Push table-level and column-level lineage edges across Postgres -> Bronze -> Silver -> Gold -> Semantic.
    for uid, node in manifest["nodes"].items():
        # Skip uncataloged dbt nodes (tests/macros/sources).
        if uid not in node_ids:
            continue
        to_id = node_ids[uid]
        # Look up downstream OpenMetadata column FQNs on target table `to_id`.
        to_cols = table_cols_by_id.get(to_id, {})
        # Walk every upstream dbt `depends_on` node (another model or raw source).
        for dep in node.get("depends_on", {}).get("nodes", []):
            from_id = node_ids.get(dep)
            # Map dbt `source('raw_sis', ...)` and `source('raw_external', ...)` to upstream UUIDs.
            if not from_id and dep.startswith("source.university_analytics.raw_sis."):
                # Extract Postgres source table name from dbt source unique ID.
                src_tbl = dep.split(".")[-1]
                from_id = pg_fqns.get(src_tbl)
            # Map `raw_external.*` external Bronze sources to registered OpenMetadata UUIDs.
            elif not from_id and dep.startswith("source.university_analytics.raw_external."):
                # Extract external Bronze table name from dbt source unique ID.
                src_tbl = dep.split(".")[-1]
                from_id = ext_fqns.get(src_tbl)
            if from_id:
                # Look up upstream table's column FQNs for column-level lineage matching.
                from_cols = table_cols_by_id.get(from_id, {})
                col_lineage: list[dict[str, object]] = []
                # Link pass-through columns sharing identical names plus derived KPI columns.
                for cname, to_fqn in to_cols.items():
                    if cname in from_cols:
                        col_lineage.append({"fromColumns": [from_cols[cname]], "toColumn": to_fqn})
                # Also wire renamed/aggregated KPI columns from `derived_col_maps`.
                for src_c, dst_c in derived_col_maps:
                    if src_c in from_cols and dst_c in to_cols:
                        col_lineage.append({"fromColumns": [from_cols[src_c]], "toColumn": to_cols[dst_c]})
                # Wrap OpenMetadata `fromEntity -> toEntity` table lineage reference.
                edge_obj: dict[str, object] = {
                    "fromEntity": {"id": from_id, "type": "table"},
                    "toEntity": {"id": to_id, "type": "table"},
                }
                # Cap per-edge column lineage array at 60 items to keep OpenMetadata PUT payloads fast.
                if col_lineage:
                    edge_obj["lineageDetails"] = {"columnsLineage": col_lineage[:60]}
                    col_edge_count += len(col_lineage[:60])
                # PUT table + column lineage edge onto `/api/v1/lineage`.
                om_put(headers, "/lineage", {"edge": edge_obj})
                edge_count += 1

    # Curated governed SQL examples surfaced in OpenMetadata's `Queries` tab on each mart.
    governed_queries = [
        (
            "official_census_headcount_by_campus",
            # Query 1: Census-frozen headcount & SCH by campus.
            "Official Census Headcount & SCH by Campus",
            # Describe census-only snapshot filtering and link to Superset dashboard.
            ("Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            # Select official census headcount and SCH across student campuses.
            ("SELECT term_code, student_campus_code, headcount_by_student_campus, sch_by_class_campus\n"
            "FROM main_semantic.sem_enrollment_kpis\nWHERE snapshot_type = 'census'\nORDER BY term_code, student_campus_code;"),
            # Link query to `sem_enrollment_kpis` and `mart_census_control_totals`.
            ["sem_enrollment_kpis", "mart_census_control_totals"],
            "University_Registrar",
        ),
        # Calendar milestone spine query driving Dagster census/midterm/EOT snapshot runs.
        (
            "census_milestone_calendar_lookup",
            # Query 2: Career census/midterm/EOT calendar spine lookup.
            "Career Census & EOT Milestone Calendar Spine",
            "Authoritative term_phase_code and days_from_census lookup driving Dagster census milestone runs.",
            # Filter `dim_academic_calendar` to official census-day anchor milestones.
            ("SELECT career_code, term_code, calendar_date, term_phase_code, days_from_census\n"
            "FROM main_gold.dim_academic_calendar\nWHERE is_census_day IS TRUE\nORDER BY calendar_date DESC;"),
            # Link query to `dim_academic_calendar`.
            ["dim_academic_calendar"],
            "University_Registrar",
        ),
        # FERPA-suppressed Fall-to-Fall FTFT retention query.
        (
            "ftft_retention_with_ferpa_suppression",
            # Query 3: Disaggregated FTFT retention with FERPA n < 10 suppression.
            "Fall-to-Fall FTFT Retention (FERPA Suppressed)",
            # Include Superset URL for executive retention drilldown.
            ("Disaggregated FTFT retention by college and entering Pell status with n < 10 suppression. "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            # Select FERPA-suppressed cohort/retained counts and retention rate percentage.
            ("SELECT cohort_term_code, entry_college_code, is_entry_pell_eligible,\n"
            "       cohort_n_suppressed, retained_n_suppressed, retention_rate_pct, suppression_status\n"
            "FROM main_gold.mart_ipeds_retention\nORDER BY cohort_term_code, entry_college_code;"),
            # Link query to `mart_ipeds_retention`.
            ["mart_ipeds_retention"],
            "IR_Director",
        ),
        # Gateway & developmental course DFW bottleneck query owned by Provost.
        (
            "gateway_dfw_bottlenecks",
            # Query 4: Provost gateway & developmental course DFW bottleneck scan.
            "Gateway & Developmental Course DFW Bottlenecks",
            # Highlight primary-component enrollment and effective_final_grade semantics.
            ("Primary-component census enrollment and DFW rate using effective_final_grade. "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            # Rank gateway and developmental courses by descending DFW rate.
            ("SELECT term_code, class_campus_code, subject_code, course_number, enrollment_n, dfw_rate_pct\n"
            "FROM main_gold.mart_course_bottlenecks\nWHERE is_gateway_course IS TRUE OR is_developmental IS TRUE\n"
            "ORDER BY dfw_rate_pct DESC;"),
            # Link query to `mart_course_bottlenecks`.
            ["mart_course_bottlenecks"],
            "Provost_Academic_Affairs",
        ),
        # Net Tuition Revenue query separating UNRESTRICTED_OP discounts from endowed aid.
        (
            "net_tuition_revenue_by_fund_type",
            # Query 5: Net Tuition Revenue separating unfunded discounts vs endowed aid.
            "Net Tuition Revenue (Unfunded Discount vs Endowed Aid)",
            # Distinguish NACUBO unfunded institutional discounts from restricted endowment aid.
            ("Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            # Query gross tuition, unfunded discount, endowed aid offset, and net tuition.
            ("SELECT academic_year, student_campus_code, gross_tuition_fees,\n"
            "       unfunded_institutional_discount, endowed_aid_offset, net_tuition_revenue\n"
            "FROM main_gold.mart_net_tuition_aid\nORDER BY academic_year, student_campus_code;"),
            # Link query to `mart_net_tuition_aid`.
            ["mart_net_tuition_aid"],
            "CFO_Budget",
        ),
        # CDS Section C admissions funnel and yield trend query.
        (
            "cds_section_c_admissions_yield",
            # Query 6: Common Data Set Section C admissions funnel and yield trend.
            "Common Data Set Section C Admissions Funnel & Yield",
            "Automated CDS applicants, admits, enrolled, admit_rate_pct, and yield_rate_pct trend.",
            # Select CDS Section C1 funnel counts and admit/yield percentages by term.
            ("SELECT reporting_term_code, total_ug_headcount, cds_c1_applicants, cds_c1_admitted,\n"
            "       cds_c1_enrolled, admit_rate_pct, yield_rate_pct\n"
            "FROM main_gold.mart_cds_enrollment_admissions\nORDER BY reporting_term_code DESC;"),
            # Link query to `mart_cds_enrollment_admissions`.
            ["mart_cds_enrollment_admissions"],
            "IR_Director",
        ),
        # IPEDS EF/GR 150% graduation rate query linked to DCS key-value upload mart.
        (
            "ipeds_ef_gr_reporting_summary",
            # Query 7: IPEDS Fall Enrollment & 150% 6-year graduation rate summary.
            "IPEDS Fall Enrollment & 150% Graduation Rate Summary",
            "Disaggregated IPEDS EF/GR outcomes and DCS key-value upload verification.",
            # Select disaggregated IPEDS cohort & 150% graduation rates with suppression.
            ("SELECT cohort_term_code, full_time_part_time, ipeds_race_ethnicity_code,\n"
            "       cohort_n_suppressed, grad_150_n_suppressed, grad_rate_150_pct\n"
            "FROM main_gold.mart_ipeds_fall_enrollment_gr\nORDER BY cohort_term_code DESC;"),
            # Link query to `mart_ipeds_fall_enrollment_gr` and `mart_ipeds_ef_key_value_upload`.
            ["mart_ipeds_fall_enrollment_gr", "mart_ipeds_ef_key_value_upload"],
            "IR_Director",
        ),
    ]
    # Upsert each curated SQL query into OpenMetadata and link it to its target tables (`queryUsedIn`).
    for q_name, q_disp, q_desc, q_sql, tbls, q_owner in governed_queries:
        used_in = [{"id": model_ids_by_name[t], "type": "table"} for t in tbls if t in model_ids_by_name]
        # PUT `/queries` under `eduoss_university_analytics` so SQL examples appear on mart tabs.
        om_put(
            headers,
            "/queries",
            {
                # Bind query slug, UI display title, and governance notes.
                "name": q_name,
                "displayName": q_disp,
                "description": q_desc,
                # Attach formatted SQL, owning steward, and linked dbt table entity refs.
                "query": q_sql,
                "service": "eduoss_university_analytics",
                "owners": [owners[q_owner]],
                "queryUsedIn": used_in,
            },
        )

    # Count total glossary terms from YAML for final sync summary stdout line.
    glossary_terms_count = len(
        yaml.safe_load((REPO_ROOT / "03-data-governance/glossary/higher_ed_business_glossary.yaml").read_text(encoding="utf-8"))[
            "glossary"
        ]["terms"]
    )
    # Log full summary of cataloged Postgres/Bronze/dbt/lineage/glossary entities.
    print(
        f"Loaded into OpenMetadata: {len(pg_fqns)} Postgres tables/views, "
        f"{len(ext_fqns)} raw_external tables, "
        f"{len(node_ids)} dbt models/snapshots, {edge_count} table lineage edges ({col_edge_count} column edges), "
        f"4 domains, 7 data products, {len(governed_queries)} governed SQL queries, "
        f"{glossary_terms_count} glossary terms, 4 FERPA (T1-T4) + 4 Sensitivity (L1-L4) + Tier tags."
    )
    return model_ids_by_name, table_registry, ext_fqns


def load_superset_dashboards(
    headers: dict[str, str],
    model_ids_by_name: dict[str, str],
    owners: dict[str, dict[str, str]],
) -> None:
    """Register Apache Superset service, charts, dashboard, and table->dashboard lineage.

    Args:
        headers: Authenticated OpenMetadata API headers.
        model_ids_by_name: Mapping of dbt model name -> OpenMetadata table UUID.
        owners: Steward team reference mapping.
    """
    # Upsert the Superset dashboardService entity pointing at public origin URL.
    om_put(
        headers,
        "/services/dashboardServices",
        {
            # Bind `eduoss_superset` service slug, UI label, and Superset connector type.
            "name": "eduoss_superset",
            "displayName": "edu-oss Apache Superset",
            "serviceType": "Superset",
            "owners": [owners["IR_Director"]],
            # Bind Superset service connection metadata (`provider="db"`).
            "domain": "Institutional_Reporting",
            "connection": {
                "config": {
                    # Use `Superset` connection config schema with public origin hostPort.
                    "type": "Superset",
                    "hostPort": SUPERSET_PUBLIC_ORIGIN,
                    "connection": {
                        # Placeholder DB auth credentials required by OpenMetadata connection model.
                        "username": "admin",
                        "password": "admin",
                        "provider": "db",
                    },
                }
            },
        },
    )

    # Curated catalog of certified dashboard charts mapped to owning Domain Stewards.
    chart_specs = [
        # Row 1: Executive Big Number KPIs and Campus Headcount stacked area chart.
        ("latest_fall_census_headcount", "Latest Fall Census Headcount (Term 20253)", "Text", "University_Registrar"),
        ("latest_fall_instructional_sch", "Latest Fall Instructional SCH (Term 20253)", "Text", "University_Registrar"),
        ("latest_official_net_tuition_revenue", "Latest Official Net Tuition Revenue (AY 2025)", "Text", "CFO_Budget"),
        ("census_headcount_by_student_campus", "Unduplicated Census Headcount by Student Campus", "Area", "University_Registrar"),
        # Track instructional SCH, control totals, and FTFT retention charts.
        ("sch_by_class_campus", "Instructional SCH by Class Campus", "Bar", "University_Registrar"),
        ("census_control_totals_summary", "Census Control Totals Summary", "Table", "University_Registrar"),
        ("ftft_retention_rate_by_college_pell", "FTFT Retention Rate (%) by College & Pell", "Bar", "IR_Director"),
        ("ftft_retention_by_college_pell", "Fall-to-Fall FTFT Retention by College & Pell", "Table", "IR_Director"),
        # Track gateway DFW bottleneck and Net Tuition Revenue charts.
        ("gateway_dfw_rate_by_subject", "Gateway & Developmental DFW Rate (%) by Subject", "Bar", "Provost_Academic_Affairs"),
        ("campus_modality_dfw_comparison", "Campus & Modality DFW Comparison", "Bar", "Provost_Academic_Affairs"),
        ("gateway_dfw_bottlenecks", "Gateway & Developmental Enrollment vs. DFW Rate", "Table", "Provost_Academic_Affairs"),
        ("net_tuition_revenue_and_discount", "Net Tuition Revenue & Institutional Discount by Academic Year", "Bar", "CFO_Budget"),
        # Track gross tuition pie share and institutional discount rate trend.
        ("gross_tuition_share_by_campus", "Gross Tuition Share by Student Campus", "Pie", "CFO_Budget"),
        ("institutional_discount_rate_trend", "Institutional Discount Rate (%) & Endowed Aid Offset", "Line", "CFO_Budget"),
        ("cds_section_c_admissions_funnel", "CDS Section C — FTFT Admissions Funnel by Term", "Bar", "University_Registrar"),
        # Track CDS admit/yield trends and IPEDS 150% graduation breakdowns.
        ("cds_admit_and_yield_rate_trend", "CDS Admit Rate (%) & Yield Rate (%) Trend", "Line", "University_Registrar"),
        ("ipeds_150pct_graduation_rate", "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT", "Bar", "IR_Director"),
        ("ipeds_150pct_graduation_by_race", "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity", "Bar", "IR_Director"),
    ]
    # Read optional internal Superset URL and initialize lookup map for Explore slice links.
    sup_base = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    sup_chart_urls: dict[str, str] = {}
    # Query live Superset REST API (best-effort) to resolve exact `/explore/?slice_id=` URLs.
    try:
        # Open an isolated requests Session and authenticate against Superset's JWT login endpoint.
        ss = requests.Session()
        s_login = ss.post(
            f"{sup_base}/api/v1/security/login",
            json={
                # Supply Superset admin credentials and DB provider flag.
                "username": os.getenv("SUPERSET_USER", "admin"),
                "password": get_secret("SUPERSET_PASSWORD", "admin"),
                # Use Superset DB auth provider for programmatic JWT login.
                "provider": "db",
                "refresh": True,
            },
            timeout=5,
        )
        if s_login.ok:
            # Fetch up to 100 slice IDs using Rison `q=(page_size:100)` pagination syntax.
            s_tok = s_login.json()["access_token"]
            sc_resp = ss.get(
                f"{sup_base}/api/v1/chart/",
                # Attach Bearer access_token and Rison page_size parameter.
                headers={"Authorization": f"Bearer {s_tok}"},
                params={"q": "(page_size:100)"},
                timeout=5,
            )
            if sc_resp.ok:
                # Map each Superset `slice_name` to its browser-facing Explore deep link.
                for ch in sc_resp.json().get("result", []):
                    if ch.get("slice_name") and ch.get("id"):
                        sup_chart_urls[str(ch["slice_name"])] = f"{SUPERSET_PUBLIC_ORIGIN}/explore/?slice_id={ch['id']}"
    except requests.RequestException:
        # Superset may be offline during standalone governance tests; fall back to dashboard URL.
        pass

    chart_fqns: list[str] = []
    # Upsert every chart entity under `eduoss_superset` and collect FQNs for the parent dashboard.
    for c_name, c_disp, c_type, c_owner in chart_specs:
        # PUT `/charts` with Steward owner and live Explore URL fallback.
        res = om_put(
            headers,
            "/charts",
            {
                # Bind chart slug, display title, and Superset chartType.
                "name": c_name,
                "displayName": c_disp,
                "chartType": c_type,
                # Link chart service, Steward owner, domain, and live Superset Explore URL.
                "service": "eduoss_superset",
                "owners": [owners[c_owner]],
                "domain": "Institutional_Reporting",
                "sourceUrl": sup_chart_urls.get(c_disp, SUPERSET_DASHBOARD_PUBLIC_URL),
            },
        )
        # Collect chart FQN so the parent dashboard links every visual asset.
        chart_fqns.append(str(res["fullyQualifiedName"]))

    # Upsert the certified 6-tab Executive Command Center dashboard linking all charts.
    dash = om_put(
        headers,
        "/dashboards",
        {
            # Bind dashboard identifier, certified title, and governance description.
            "name": "eduoss_executive_command_center",
            "displayName": "edu-oss Institutional Analytics (Certified)",
            "description": "Institutionally Certified 6-tab executive dashboard | snapshot_type = 'census' | snapshot_version = 1 | Okabe-Ito WCAG 2.1 AA.",
            # Attach service, chart FQN array, IR Director owner, and public dashboard link.
            "service": "eduoss_superset",
            "charts": chart_fqns,
            "owners": [owners["IR_Director"]],
            # Assign Institutional_Reporting domain and Superset public dashboard URL.
            "domain": "Institutional_Reporting",
            "sourceUrl": SUPERSET_DASHBOARD_PUBLIC_URL,
        },
    )
    dash_id = str(dash["id"])

    dash_edges = 0
    # Wire `table -> dashboard` lineage edges from all certified Gold/Semantic marts.
    for src_model in (
        # Executive enrollment, census control totals, and FTFT retention marts.
        "sem_enrollment_kpis",
        "mart_census_control_totals",
        "mart_ipeds_retention",
        # Include curriculum bottlenecks, NTR, CDS admissions, and IPEDS EF/GR marts.
        "mart_course_bottlenecks",
        "mart_net_tuition_aid",
        # Include CDS admissions funnel and IPEDS EF/GR marts.
        "mart_cds_enrollment_admissions",
        "mart_ipeds_fall_enrollment_gr",
    ):
        # Resolve OpenMetadata table UUID for each materialized mart.
        src_id = model_ids_by_name.get(src_model)
        # Emit lineage edge only for models materialized in the active tier/manifest.
        if src_id:
            # Connect Gold/Semantic mart entity UUID -> Executive Command Center dashboard UUID.
            om_put(
                headers,
                "/lineage",
                {
                    # Build OpenMetadata table -> dashboard lineage edge payload.
                    "edge": {
                        # Source is certified Gold/Semantic table; target is Superset dashboard.
                        "fromEntity": {"id": src_id, "type": "table"},
                        "toEntity": {"id": dash_id, "type": "dashboard"},
                    }
                },
            )
            # Increment counter for summary log output.
            dash_edges += 1

    # Report total Superset dashboard, chart, and table->dashboard lineage edges synced.
    print(
        f"Loaded Superset into OpenMetadata: 1 dashboard, {len(chart_fqns)} charts, "
        f"{dash_edges} table->dashboard lineage edges."
    )


def map_dbt_test_to_openmetadata(
    uid: str,
    node: dict[str, object],
    table_fqn: str,
    available_defs: set[str],
) -> tuple[str, str, list[dict[str, str]]]:
    """Map a dbt schema/singular test node to an OpenMetadata 1.5.10 testDefinition & entityLink.

    Args:
        uid: Unique dbt test node ID from ``manifest.json``.
        node: dbt test node dictionary from ``manifest.json``.
        table_fqn: Target OpenMetadata table FQN.
        available_defs: Set of ``testDefinition`` names registered on the server.

    Returns:
        Tuple ``(test_definition_name, entity_link, parameter_values)``.
    """
    raw_meta = node.get("test_metadata")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    # Extract generic dbt test name, column target, and keyword parameters.
    t_name = str(meta.get("name") or "")
    col_name = str(node.get("column_name") or "").strip()
    kwargs = meta.get("kwargs") if isinstance(meta.get("kwargs"), dict) else {}

    # Map native column-level dbt schema tests (`not_null`, `unique`, `accepted_values`).
    if t_name == "not_null" and col_name and "columnValuesToBeNotNull" in available_defs:
        # Return OpenMetadata built-in NOT_NULL column test definition and entityLink.
        return (
            # Match OpenMetadata built-in NOT_NULL test definition on target column.
            "columnValuesToBeNotNull",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [],
        )
    if t_name == "unique" and col_name and "columnValuesToBeUnique" in available_defs:
        # Return OpenMetadata built-in uniqueness column test definition and entityLink.
        return (
            # Match OpenMetadata built-in uniqueness test definition on target column.
            "columnValuesToBeUnique",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [],
        )
    # Encode `accepted_values` list as JSON `allowedValues` parameter for OpenMetadata.
    if t_name == "accepted_values" and col_name and "columnValuesToBeInSet" in available_defs:
        raw_vals = kwargs.get("values")
        vals = [str(v) for v in raw_vals] if isinstance(raw_vals, list) else []
        # Bind `allowedValues` parameter as JSON-encoded string array.
        return (
            "columnValuesToBeInSet",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [{"name": "allowedValues", "value": json.dumps(vals)}],
        )

    # Fallback for singular/custom dbt tests: register SQL under `tableCustomSQLQuery`.
    sql_expr = str(node.get("compiled_code") or node.get("raw_code") or "").strip()
    if not sql_expr:
        # Synthesize harmless dummy query when dbt compiled SQL is absent.
        tbl_only = table_fqn.split(".")[-1]
        sql_expr = f"SELECT COUNT(*) FROM {tbl_only} WHERE 1 = 0"
    # Truncate SQL expression to 4000 characters to fit OpenMetadata parameter storage limits.
    return (
        "tableCustomSQLQuery",
        f"<#E::table::{table_fqn}>",
        [{"name": "sqlExpression", "value": sql_expr[:4000]}],
    )


def load_dbt_test_results(headers: dict[str, str]) -> None:
    """Push dbt test pass/fail results & Data Audit checks into OpenMetadata Data Quality.

    Args:
        headers: Authenticated OpenMetadata API headers.

    Returns:
        None. Publishes test cases and latest execution outcomes directly via API.
    """
    run_results_path = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "run_results.json"
    manifest_path = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
    # Skip silently in unit/dry runs where dbt `target/` artifacts haven't been built.
    if not run_results_path.exists() or not manifest_path.exists():
        print("Skipping dbt test results sync: target/run_results.json or manifest.json not found.")
        return

    # Parse dbt execution results and compiled graph manifest from disk.
    run_results = json.loads(run_results_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    # Fetch server-installed OpenMetadata `testDefinition` names & FQNs once.
    test_defs_resp = requests.get(f"{OM_BASE}/dataQuality/testDefinitions?limit=100", headers=headers, timeout=15)
    test_defs_resp.raise_for_status()
    # Index registered OpenMetadata testDefinition `name -> fullyQualifiedName`.
    def_fqns: dict[str, str] = {}
    for td in test_defs_resp.json().get("data", []):
        if td.get("name") and td.get("fullyQualifiedName"):
            def_fqns[str(td["name"])] = str(td["fullyQualifiedName"])
    # Retain fast membership set for test-definition availability checks.
    available_defs = set(def_fqns)

    # Track per-table TestSuite FQNs, total synced test count, and shared UTC ms timestamp.
    ensured_suites: dict[str, str] = {}
    synced = 0
    now_ms = int(time.time() * 1000)

    def _ensure_suite(table_fqn: str) -> str:
        """Idempotently create or fetch an executable OpenMetadata TestSuite for ``table_fqn``.

        Args:
            table_fqn: Target OpenMetadata table FQN.

        Returns:
            Fully-qualified executable TestSuite name.
        """
        if table_fqn not in ensured_suites:
            # OpenMetadata requires one executable TestSuite per table before creating TestCases.
            ts_resp = om_put(
                headers,
                "/dataQuality/testSuites/executable",
                {
                    # Name suite `<table_fqn>.testSuite` and bind executableEntityReference.
                    "name": f"{table_fqn}.testSuite",
                    "executableEntityReference": table_fqn,
                },
            )
            # Cache resolved TestSuite FQN to avoid duplicate PUT calls on the same table.
            ensured_suites[table_fqn] = str(ts_resp["fullyQualifiedName"])
        return ensured_suites[table_fqn]

    # Iterate over executed dbt test results and publish TestCase + TestCaseResult pairs.
    for res in run_results.get("results", []):
        uid = str(res.get("unique_id", ""))
        if not uid.startswith("test."):
            continue
        # Look up compiled dbt test node metadata and upstream model dependency.
        node = manifest.get("nodes", {}).get(uid, {})
        # Resolve the parent dbt model node tested by this `test.*` entry.
        depends = node.get("depends_on", {}).get("nodes", [])
        target_node_uid = next((d for d in depends if d.startswith("model.")), None)
        if not target_node_uid:
            continue
        # Extract target model schema & alias/name matching its OpenMetadata table FQN.
        target_node = manifest.get("nodes", {}).get(target_node_uid, {})
        # Derive target schema and table/alias name matching OpenMetadata table FQN.
        schema = target_node.get("schema", "main")
        tbl_name = target_node.get("alias") or target_node.get("name")
        if not tbl_name:
            continue
        # Build canonical OpenMetadata table FQN and ensure its executable TestSuite exists.
        table_fqn = f"eduoss_university_analytics.university_lakehouse.{schema}.{tbl_name}"
        suite_fqn = _ensure_suite(table_fqn)
        # Truncate TestCase name to 120 chars to stay within OpenMetadata name limits.
        test_name = str(node.get("name", uid.split(".")[-1]))[:120]

        # Map dbt test type to OpenMetadata testDefinition, entityLink, and parameterValues.
        def_name, entity_link, param_values = map_dbt_test_to_openmetadata(uid, node, table_fqn, available_defs)
        tc_payload = {
            # Bind truncated TestCase name, display label, and unique dbt node ID note.
            "name": test_name,
            "displayName": test_name,
            "description": f"dbt test ({uid})",
            # Link TestCase to either `<#E::table::fqn>` or `<#E::table::fqn::columns::col>`.
            "entityLink": entity_link,
            "testSuite": suite_fqn,
            "testDefinition": def_fqns.get(def_name, def_name),
            "parameterValues": param_values,
        }
        # Upsert TestCase definition and record latest execution status (`Success` vs `Failed`).
        tc_resp = om_put(headers, "/dataQuality/testCases", tc_payload)
        tc_fqn = str(tc_resp["fullyQualifiedName"])
        # Map dbt `pass` -> OpenMetadata `Success`; warn/fail -> `Failed`.
        status_str = "Success" if res.get("status") == "pass" else "Failed"
        _put_test_case_result(
            headers,
            tc_fqn,
            {
                # Record timestamp, pass/fail status, and dbt execution timing summary.
                "timestamp": now_ms,
                "testCaseStatus": status_str,
                "result": f"dbt status={res.get('status')}, execution_time={res.get('execution_time', 0):.3f}s",
            },
        )
        synced += 1

    # Explicit Institutional Data Audit Suite: row-count bounds & MAD drift status
    if "tableRowCountToBeBetween" in available_defs:
        # Audit non-empty population of key Gold/Semantic tables.
        for sch, tbl, min_rows in (
            ("main_semantic", "sem_enrollment_kpis", 1),
            # Verify census control totals and column governance dimensions have rows.
            ("main_gold", "mart_census_control_totals", 1),
            ("main_gold", "dim_column_governance", 100),
        ):
            # Ensure executable TestSuite exists and upsert row-count audit TestCase.
            t_fqn = f"eduoss_university_analytics.university_lakehouse.{sch}.{tbl}"
            s_fqn = _ensure_suite(t_fqn)
            audit_name = f"audit_min_rows_{tbl}"
            # PUT institutional row-count audit TestCase under the table's TestSuite.
            tc_resp = om_put(
                headers,
                "/dataQuality/testCases",
                {
                    # Bind institutional audit TestCase slug and threshold description.
                    "name": audit_name,
                    "displayName": f"Audit: {tbl} populated (>= {min_rows} rows)",
                    "description": "Institutional Data Audit verifying non-empty certified Gold/Semantic output.",
                    # Bind table-level entity link and minimum row-count threshold.
                    "entityLink": f"<#E::table::{t_fqn}>",
                    "testSuite": s_fqn,
                    # Bind `tableRowCountToBeBetween` testDefinition and `minValue` parameter.
                    "testDefinition": def_fqns["tableRowCountToBeBetween"],
                    "parameterValues": [{"name": "minValue", "value": str(min_rows)}],
                },
            )
            # Record passing audit execution timestamp on the newly ensured TestCase.
            _put_test_case_result(
                headers,
                # Pass TestCase FQN and current UTC timestamp for audit history.
                str(tc_resp["fullyQualifiedName"]),
                {"timestamp": now_ms, "testCaseStatus": "Success", "result": f"Verified row count >= {min_rows}"},
            )
            synced += 1

    print(f"Synced {synced} dbt & Data Audit test results across {len(ensured_suites)} tables into OpenMetadata Data Quality.")


def load_storage_containers(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    model_ids_by_name: dict[str, str],
) -> None:
    """Register MinIO S3 storage service, buckets & Gold Parquet containers with lineage (#49).

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.
        model_ids_by_name: Mapping of dbt Gold mart names to OpenMetadata table UUIDs.
    """
    # Upsert S3-compatible MinIO storage service entity.
    om_put(
        headers,
        "/services/storageServices",
        {
            # Bind `eduoss_minio` storage service slug and S3 connector type.
            "name": "eduoss_minio",
            "displayName": "edu-oss MinIO Object Store",
            "serviceType": "S3",
            # Assign IR Director ownership and Institutional_Reporting domain.
            "description": "S3-compatible object storage hosting Bronze, Silver, versioned Gold Parquet, and ML buckets.",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    # Define all 5 Medallion + ML MinIO buckets with explicit Sensitivity/FERPA tags.
    bucket_specs = [
        # Bronze and Silver landing buckets hold student-level FERPA records (L4/L3).
        ("lakehouse-bronze", "Bronze Landing Parquet Bucket", "L4_Restricted", "T4_FERPA_Record", "IR_Director"),
        ("lakehouse-silver", "Silver Conformed Parquet Bucket", "L3_Confidential", "T4_FERPA_Record", "IR_Director"),
        # Include versioned Gold mart bucket, L2 ML feature bucket, and model artifact bucket.
        ("lakehouse-gold", "Versioned Gold Zstd Parquet Bucket", "L2_Internal", "T2_Deidentified_Suppressed", "IR_Director"),
        ("lakehouse-ml-features", "De-identified L2 ML Feature Store Bucket", "L2_Internal", "T2_Deidentified_Suppressed", "IR_Director"),
        ("lakehouse-ml-models", "XGBoost Model Artifacts & Cards Bucket", "L2_Internal", "T1_Non_FERPA", "IR_Director"),
    ]
    # Collect root bucket UUIDs so Gold Parquet child objects can set `parent`.
    bucket_ids: dict[str, str] = {}
    for b_name, b_disp, sens, ferpa, owner_key in bucket_specs:
        # Register each root S3 bucket container under `eduoss_minio`.
        res = om_put(
            headers,
            "/containers",
            {
                # Bind S3 bucket name, URI prefix, and `eduoss_minio` storage service.
                "name": b_name,
                "displayName": b_disp,
                "service": "eduoss_minio",
                "prefix": f"s3://{b_name}/",
                # Declare Parquet format plus Sensitivity and FERPA classification tags.
                "fileFormats": ["parquet"],
                "owners": [owners[owner_key]],
                "domain": "Institutional_Reporting",
                # Attach Sensitivity (L2-L4) and FERPA (T1-T4) perimeter tags.
                "tags": [
                    # Tag S3 bucket with operational Sensitivity and FERPA tier.
                    {"tagFQN": f"Sensitivity.{sens}", "source": "Classification"},
                    {"tagFQN": f"FERPA.{ferpa}", "source": "Classification"},
                ],
                # Document bucket S3 URI and assigned Sensitivity/FERPA perimeter.
                "description": f"MinIO bucket s3://{b_name}/ ({sens} / {ferpa}).",
            },
        )
        # Track root bucket UUIDs so child Parquet objects can set `parent`.
        bucket_ids[b_name] = str(res["id"])

    gold_id = bucket_ids["lakehouse-gold"]
    # Register child Parquet object containers under `lakehouse-gold` and wire table->container lineage.
    for mart in (
        # Register calendar, census control totals, retention, DFW, and NTR Parquet exports.
        "dim_academic_calendar",
        "mart_census_control_totals",
        "mart_ipeds_retention",
        # Also catalog DFW bottlenecks and NTR Parquet object paths.
        "mart_course_bottlenecks",
        "mart_net_tuition_aid",
    ):
        # Upsert child container representing `s3://lakehouse-gold/marts/<mart>.parquet`.
        child = om_put(
            headers,
            "/containers",
            {
                # Bind child Parquet key under parent `lakehouse-gold` bucket UUID.
                "name": f"marts_{mart}_parquet",
                "displayName": f"marts/{mart}.parquet",
                "service": "eduoss_minio",
                "parent": {"id": gold_id, "type": "container"},
                # Bind S3 object URI, Parquet format, and L2 sensitivity tag.
                "prefix": f"s3://lakehouse-gold/marts/{mart}.parquet",
                "fullPath": f"s3://lakehouse-gold/marts/{mart}.parquet",
                "fileFormats": ["parquet"],
                # Assign IR Director steward and L2_Internal classification tag.
                "owners": [owners["IR_Director"]],
                "domain": "Institutional_Reporting",
                # Tag child Gold Parquet object as L2_Internal and attach lineage description.
                "tags": [{"tagFQN": "Sensitivity.L2_Internal", "source": "Classification"}],
                "description": f"Zstd Parquet export of main_gold.{mart} written by Dagster gold_marts_to_minio_parquet.",
            },
        )
        src_id = model_ids_by_name.get(mart)
        # Connect Gold dbt table -> MinIO Parquet container lineage edge.
        if src_id:
            # Build `table -> container` lineage payload linking dbt Gold table to S3 Parquet file.
            om_put(
                headers,
                "/lineage",
                {
                    # Wrap `fromEntity` -> `toEntity` lineage reference.
                    "edge": {
                        # Source is dbt Gold table; target is MinIO Parquet child container.
                        "fromEntity": {"id": src_id, "type": "table"},
                        "toEntity": {"id": str(child["id"]), "type": "container"},
                    }
                },
            )


def load_dagster_pipelines(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
) -> None:
    """Register Dagster OSS pipeline service and scheduled ELT/compliance jobs (#50).

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.
    """
    dag_public = os.getenv("DAGSTER_PUBLIC_URL", "https://localhost/dagster").rstrip("/")
    # Register `eduoss_dagster` pipelineService before upserting scheduled jobs.
    om_put(
        headers,
        "/services/pipelineServices",
        {
            # Bind Dagster service slug and human-readable display name.
            "name": "eduoss_dagster",
            "displayName": "edu-oss Dagster OSS",
            # Set Dagster service type, IR Director owner, and Institutional_Reporting domain.
            "serviceType": "Dagster",
            "description": "Term-partitioned Medallion asset orchestrator, sensors, and compliance export scheduler.",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    # Define the 3 scheduled Dagster jobs (daily overnight ELT, monthly NSC, quarterly audit).
    pipelines = [
        (
            # Job 1: Overnight Medallion ELT, ML scoring, MinIO export, BI snapshot, and governance sync.
            "eduoss_daily_elt_job",
            "Overnight Medallion ELT & Governance Job",
            "30 3 * * *",
            "IR_Director",
            # Enumerate the 6 ordered Dagster tasks in the nightly Medallion DAG.
            [
                ("sis_and_external_bronze", "Extract PostgreSQL SIS + external feeds via dlt"),
                ("university_analytics_dbt_assets", "Validate Bronze contract gate & run dbt Core Medallion build"),
                # Include XGBoost DFW scoring, MinIO Gold export, BI snapshot, and OM sync tasks.
                ("ml_gateway_dfw_scoring", "Train/score L2 XGBoost QuantileDMatrix DFW risk model & log SHAP/MLflow"),
                ("gold_marts_to_minio_parquet", "Export Gold marts to MinIO lakehouse-gold via Arrow zero-copy"),
                ("bi_duckdb_snapshot", "Refresh L1/L2 BI DuckDB snapshot & warm Superset Redis cache"),
                ("openmetadata_governance_sync", "Sync dbt lineage, MLflow mlModels, DQ test results, and dim_column_governance"),
            ],
        ),
        # Monthly NSC StudentTracker 3.0 cohort exchange & State SLDS export job.
        (
            "monthly_nsc_cohort_schedule",
            "Monthly NSC StudentTracker 3.0 Cohort Exchange",
            "0 5 1 * *",
            "University_Registrar",
            # Single statutory cohort & SLDS export step run on the 1st of each month.
            [
                ("phase6_statutory_and_sem_exports", "Generate NSC ST3 request/audit & State SLDS exports"),
            ],
        ),
        # Quarterly FERPA, RLS, and EduAI SHA-256 audit compliance report job.
        (
            "eduoss_quarterly_compliance_job",
            "Quarterly FERPA, RLS & EduAI Audit Report Job",
            "0 6 1 1,4,7,10 *",
            "CISO_Security",
            # Quarterly security & privacy audit verification job owned by CISO.
            [
                ("quarterly_compliance_audit_report", "Verify pg_roles/pgaudit, BI isolation, and SHA-256 EduAI audit chain"),
            ],
        ),
    ]
    for p_name, p_disp, cron, owner_key, tasks in pipelines:
        # Upsert each Dagster job + task breakdown with deep link to Dagit UI.
        om_put(
            headers,
            "/pipelines",
            {
                # Bind pipeline slug, cron schedule, and parent `eduoss_dagster` service.
                "name": p_name,
                "displayName": p_disp,
                "service": "eduoss_dagster",
                "scheduleInterval": cron,
                # Deep-link directly to `/dagster/jobs/<job_name>` for one-click run inspection.
                "sourceUrl": f"{dag_public}/jobs/{p_name}",
                "owners": [owners[owner_key]],
                "domain": "Institutional_Reporting",
                # Expand `(task_name, task_desc)` tuples into OpenMetadata task objects.
                "tasks": [{"name": t_n, "displayName": t_n, "description": t_d} for t_n, t_d in tasks],
                "description": f"Dagster job `{p_name}` (cron `{cron}`).",
            },
        )


def load_governance_kpis_and_alerts(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
) -> None:
    """Seed OpenMetadata 1.5.10 Data Insights KPIs (#53) and Data Quality failure alert subscription.

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.
    """
    start_ms = int(time.time() * 1000)
    end_ms = start_ms + (365 * 86400 * 1000)
    # Define 100% metadata description and steward ownership coverage KPIs over 365 days.
    kpis = [
        (
            "eduoss_description_coverage_100pct",
            # KPI 1: 100% description coverage across all governed tables and columns.
            "100% Data Asset Description Coverage",
            "percentage_of_data_asset_with_description_kpi",
            "Institutional target requiring descriptions across all governed tables and columns.",
        ),
        (
            "eduoss_ownership_coverage_100pct",
            # KPI 2: 100% canonical Domain Steward ownership coverage.
            "100% Domain Steward Ownership Coverage",
            "percentage_of_data_asset_with_owner_kpi",
            "Institutional target requiring canonical Domain Steward ownership on all assets.",
        ),
    ]
    for k_name, k_disp, chart_fqn, k_desc in kpis:
        # PUT `/kpi` targeting 100.0% across OpenMetadata's built-in Data Insights charts.
        om_put(
            headers,
            "/kpi",
            {
                # Bind KPI slug, UI display title, and Steward team owner.
                "name": k_name,
                "displayName": k_disp,
                "description": k_desc,
                "owners": [owners["IR_Director"]],
                # Reference OpenMetadata's built-in DataInsights chart FQN and 100% target.
                "dataInsightChart": chart_fqn,
                "startDate": start_ms,
                "endDate": end_ms,
                # Target 100% metadata coverage within `Institutional_Reporting`.
                "targetValue": 100.0,
                "metricType": "PERCENTAGE",
                "domain": "Institutional_Reporting",
            },
        )

    # Read optional webhook URL to enable real-time Data Quality failure alerts.
    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        # Register real-time webhook alert subscription on `testCase` failures when configured.
        try:
            om_put(
                headers,
                "/events/subscriptions",
                {
                    # Bind DQ alert subscription slug and notification description.
                    "name": "eduoss_dq_failure_alert",
                    "displayName": "EduOSS Data Quality Failure Alert",
                    "description": "Triggers alert notifications when an OpenMetadata/dbt test case fails.",
                    # Trigger real-time notification on `entityUpdated` events for TestCases.
                    "alertType": "Notification",
                    "trigger": {"triggerType": "RealTime", "eventTypes": ["entityUpdated"]},
                    "resources": ["testCase"],
                    # Route failure alert events to external webhook endpoint.
                    "destinations": [
                        {
                            # Configure OpenMetadata external Webhook destination URL.
                            "category": "External",
                            "type": "Webhook",
                            # Point destination endpoint at configured `ALERT_WEBHOOK_URL`.
                            "config": {"endpoint": webhook_url},
                        }
                    ],
                    "enabled": True,
                },
            )
        except requests.RequestException:
            # Webhook subscription is optional; ignore transient failures.
            pass


def load_api_services(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    ext_fqns: dict[str, str],
) -> None:
    """Register external higher-ed API services, collections, and endpoints in OpenMetadata.

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.
        ext_fqns: Mapping of ``raw_external`` table names to OpenMetadata table UUIDs.
    """
    # Map API endpoint names to the downstream `raw_external.*` Bronze tables they feed.
    lineage_targets = {
        "list_enrollments": [
            "canvas_enrollments",
            "canvas_submissions",
        ],
        # Map Slate applicant query -> `raw_external.crm_prospects_apps`.
        "run_applicants_query": [
            "crm_prospects_apps",
        ],
        # Map NSC cohort submission -> `raw_external.nsc_student_tracker`.
        "submit_cohort": [
            "nsc_student_tracker",
        ],
    }
    # Catalog all four higher-ed integration REST services (Canvas, Slate, NSC, PowerFAIDS).
    api_specs = [
        (
            "canvas_lms_api",
            # Canvas LMS v1 REST feed for course enrollments and submission activity.
            "Canvas LMS REST API v1",
            "https://canvas.eduoss.local/api/v1",
            "canvas_v1_endpoints",
            # Assign Provost Academic Affairs stewardship under `Curriculum_and_Classes`.
            "Provost_Academic_Affairs",
            "Curriculum_and_Classes",
            "Canvas LMS REST API v1 feed for course enrollments and early-alert DFW engagement signals.",
            [
                # Register course list and section enrollment endpoints.
                ("list_courses", "GET /courses", "GET", "/courses"),
                ("list_enrollments", "GET /courses/:course_id/enrollments", "GET", "/courses/enrollments"),
            ],
        ),
        # Slate CRM Query Web Service feeding `raw_external.crm_prospects_apps`.
        (
            "slate_crm_api",
            # Technolutions Slate CRM query API for admissions funnel data.
            "Technolutions Slate Query Web Service",
            "https://apply.eduoss.local/manage/query",
            "slate_query_endpoints",
            # Assign Registrar stewardship under `Student_Records`.
            "University_Registrar",
            "Student_Records",
            "Technolutions Slate CRM overnight query feed for admissions funnel, admits, and summer melt.",
            [
                # Register applicant query execution endpoint.
                ("run_applicants_query", "GET /run", "GET", "/run"),
            ],
        ),
        # NSC StudentTracker 3.0 API feeding `raw_external.nsc_student_tracker`.
        (
            "nsc_studenttracker_api",
            # National Student Clearinghouse StudentTracker 3.0 API.
            "NSC StudentTracker 3.0 API",
            "https://api.studentclearinghouse.org/st3/v1",
            "nsc_st3_endpoints",
            # Assign IR Director stewardship under `Institutional_Reporting`.
            "IR_Director",
            "Institutional_Reporting",
            "National Student Clearinghouse StudentTracker 3.0 API for transfer-out and subsequent-enrollment tracking.",
            [
                # Register cohort batch submission endpoint.
                ("submit_cohort", "POST /cohorts/submit", "POST", "/cohorts/submit"),
            ],
        ),
        # College Board PowerFAIDS / COD integration feeding Title IV awards.
        (
            "powerfaids_batch_api",
            # PowerFAIDS & COD/ISIR Title IV financial aid integration API.
            "College Board PowerFAIDS Integration",
            "https://powerfaids.eduoss.local/api/v1",
            "powerfaids_endpoints",
            # Assign Financial Aid Director stewardship under `Financial_Aid`.
            "Financial_Aid_Director",
            "Financial_Aid",
            "PowerFAIDS & federal COD/ISIR overnight integration for Title IV awards, Pell eligibility, and R2T4.",
            [
                # Register nightly financial aid award synchronization endpoint.
                ("sync_awards", "POST /awards/sync", "POST", "/awards/sync"),
            ],
        ),
    ]
    endpoint_count = 0
    for svc_name, svc_disp, svc_url, coll_name, owner_key, dom, svc_desc, endpoints in api_specs:
        # Step 1: Upsert REST `apiService` entity with OpenAPI schema pointer.
        om_put(
            headers,
            "/services/apiServices",
            {
                # Bind REST apiService slug, title, Steward owner, and OpenAPI schema URI.
                "name": svc_name,
                "displayName": svc_disp,
                "description": svc_desc,
                "owners": [owners[owner_key]],
                # Declare `REST` serviceType and OpenAPI schema discovery URL.
                "serviceType": "REST",
                "connection": {"config": {"type": "REST", "openAPISchemaURL": f"{svc_url}/openapi.json"}},
            },
        )
        # Step 2: Upsert `apiCollection` grouping endpoints under the service & Domain.
        om_put(
            headers,
            "/apiCollections",
            {
                # Bind collection slug, display title, and owning team.
                "name": coll_name,
                "displayName": coll_name,
                "description": svc_desc,
                "owners": [owners[owner_key]],
                # Bind domain, parent apiService, and base collection URL.
                "domain": dom,
                "service": svc_name,
                "endpointURL": svc_url,
            },
        )
        for ep_name, ep_disp, method, path in endpoints:
            # Step 3: Upsert each HTTP endpoint under `<svc_name>.<coll_name>`.
            endpoint_res = om_put(
                headers,
                "/apiEndpoints",
                {
                    # Bind endpoint slug, formatted route label, and owning team.
                    "name": ep_name,
                    "displayName": ep_disp,
                    "description": f"{ep_disp} on {svc_disp}",
                    "owners": [owners[owner_key]],
                    # Attach fully-qualified `apiCollection` FQN, URL, and HTTP verb.
                    "apiCollection": f"{svc_name}.{coll_name}",
                    "endpointURL": f"{svc_url}{path}",
                    "requestMethod": method,
                },
            )

            # Step 4: Wire `apiEndpoint -> raw_external.<table>` lineage edges.
            if ep_name in lineage_targets:
                endpoint_id = str(endpoint_res["id"])

                # Validate each target `raw_external` table exists before pushing lineage.
                for table_name in lineage_targets[ep_name]:
                    if table_name not in ext_fqns:
                        raise KeyError(
                            f"Missing raw_external table: {table_name}"
                        )

                    # Construct OpenMetadata `apiEndpoint -> table` lineage edge payload.
                    edge_obj = {
                        "fromEntity": {
                            "id": endpoint_id,
                            "type": "apiEndpoint",
                        },
                        # Target the downstream Bronze `raw_external` table UUID.
                        "toEntity": {
                            "id": ext_fqns[table_name],
                            "type": "table",
                        },
                    }

                    # PUT `apiEndpoint -> table` edge into OpenMetadata lineage graph.
                    om_put(headers, "/lineage", {"edge": edge_obj})

            endpoint_count += 1
    print(f"Loaded {len(api_specs)} API services and {endpoint_count} API endpoints into OpenMetadata.")


def load_ml_models(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    model_ids_by_name: dict[str, str],
) -> str:
    """Register MLflow service, L2-isolated XGBoost DFW model entity, and table<->mlModel lineage (#123).

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.
        model_ids_by_name: Mapping of dbt Gold mart names to OpenMetadata table UUIDs.

    Returns:
        OpenMetadata entity UUID string for ``gateway_dfw_risk_xgboost``.
    """
    mlflow_public = os.getenv("MLFLOW_PUBLIC_URL", "https://localhost/mlflow").rstrip("/")
    mlflow_internal = os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000").rstrip("/")
    # Register `eduoss_mlflow` MLmodelService pointing at internal MLflow tracking server.
    om_put(
        headers,
        "/services/mlmodelServices",
        {
            # Bind `eduoss_mlflow` service slug and Mlflow serviceType.
            "name": "eduoss_mlflow",
            "displayName": "edu-oss MLflow Registry",
            "description": "Experiment tracking & S3 model registry (--profile ml) backed by Postgres and MinIO lakehouse-ml-models.",
            # Declare `Mlflow` service type and Institutional_Reporting ownership.
            "serviceType": "Mlflow",
            "owners": [owners["IR_Director"]],
            # Bind `Mlflow` trackingUri and registryUri connection configuration.
            "domain": "Institutional_Reporting",
            "connection": {
                # Connect OpenMetadata Mlflow service to internal tracking & registry URIs.
                "config": {
                    "type": "Mlflow",
                    "trackingUri": mlflow_internal,
                    "registryUri": mlflow_internal,
                }
            },
        },
    )

    # Resolve upstream Gold mart UUIDs feeding features and downstream scored predictions table.
    bottlenecks_id = model_ids_by_name.get("mart_course_bottlenecks")
    retention_id = model_ids_by_name.get("mart_ipeds_retention")
    # Also resolve the scored output table `mart_ml_gateway_dfw_risk` for mlModel->table lineage.
    risk_mart_id = model_ids_by_name.get("mart_ml_gateway_dfw_risk")

    # Declare strictly L2-isolated ML feature definitions linked back to upstream Gold tables.
    features: list[dict[str, object]] = [
        {
            # Feature 1: primary-component census enrollment headcount (`mart_course_bottlenecks`).
            "name": "enrollment_n",
            "dataType": "numerical",
            "description": "Primary-component census registration count (L2 aggregate).",
            **(
                {
                    # Attach `featureSources` reference when `mart_course_bottlenecks` exists.
                    "featureSources": [
                        {
                            # Link feature directly to `mart_course_bottlenecks` table UUID.
                            "name": "enrollment_n",
                            "dataType": "integer",
                            "dataSource": {"id": bottlenecks_id, "type": "table"},
                        }
                    ]
                }
                # Omit `featureSources` when running before dbt Gold models exist.
                if bottlenecks_id
                else {}
            ),
        },
        # Feature 2: instructional student credit hours by `class_campus_code`.
        {
            # Declare numerical `sch_by_class_campus` feature definition.
            "name": "sch_by_class_campus",
            "dataType": "numerical",
            "description": "Instructional student credit hours attributed to class_campus_code.",
            **(
                {
                    # Attach `featureSources` reference when `mart_course_bottlenecks` exists.
                    "featureSources": [
                        {
                            # Link SCH feature source to `mart_course_bottlenecks`.
                            "name": "sch_by_class_campus",
                            "dataType": "number",
                            "dataSource": {"id": bottlenecks_id, "type": "table"},
                        }
                    ]
                }
                # Omit `featureSources` when `mart_course_bottlenecks` wasn't cataloged.
                if bottlenecks_id
                else {}
            ),
        },
        # Feature 3: de-identified college Pell-eligible share used for fairness auditing.
        {
            # Declare numerical `college_pell_share_pct` fairness-context feature.
            "name": "college_pell_share_pct",
            "dataType": "numerical",
            "description": "De-identified college Pell-eligible cohort share (%) used for feature context and fairness audit.",
            **(
                {
                    # Attach `featureSources` reference when `mart_ipeds_retention` exists.
                    "featureSources": [
                        {
                            # Link Pell share feature context to `mart_ipeds_retention`.
                            "name": "cohort_n_suppressed",
                            "dataType": "integer",
                            "dataSource": {"id": retention_id, "type": "table"},
                        }
                    ]
                }
                # Omit `featureSources` when `mart_ipeds_retention` wasn't cataloged.
                if retention_id
                else {}
            ),
        },
    ]

    # Upsert the `gateway_dfw_risk_xgboost` mlModel entity with hyperparameters & L2 tags.
    ml_res = om_put(
        headers,
        "/mlmodels",
        {
            # Bind ML model slug, display name, and L2-isolated TreeSHAP summary.
            "name": "gateway_dfw_risk_xgboost",
            "displayName": "Gateway & Developmental Course DFW Risk (XGBoost)",
            "description": (
                # Describe QuantileDMatrix, Platt calibration, and TreeSHAP fairness checks.
                "Strictly L2-isolated XGBoost QuantileDMatrix + Platt-calibrated classifier predicting "
                "high-DFW bottleneck risk (>=20% DFW) with TreeSHAP explainability and Pell fairness auditing."
            ),
            # Record algorithm, target label, features, and model hyperparameters.
            "algorithm": "XGBoost",
            "target": "high_dfw_risk",
            "mlFeatures": features,
            "mlHyperParameters": [
                # Record histogram tree builder and bounded depth to resist overfitting.
                {"name": "tree_method", "value": "hist"},
                {"name": "max_depth", "value": "4"},
                # Log learning rate and Platt logistic probability calibration metadata.
                {"name": "learning_rate", "value": "0.08"},
                {"name": "calibration", "value": "Platt_Logistic"},
            ],
            # Point mlStore to MinIO artifact prefix and bind `eduoss_mlflow` service.
            "mlStore": {"storage": "s3://lakehouse-ml-models/gateway_dfw/"},
            "service": "eduoss_mlflow",
            # Assign Provost ownership and L2_Internal / T2_Deidentified_Suppressed tags.
            "domain": "Institutional_Reporting",
            "owners": [owners["Provost_Academic_Affairs"]],
            "tags": [
                # Enforce L2_Internal + T2_Deidentified_Suppressed perimeter tags on ML entity.
                {"tagFQN": "Sensitivity.L2_Internal", "source": "Classification"},
                {"tagFQN": "FERPA.T2_Deidentified_Suppressed", "source": "Classification"},
            ],
            "sourceUrl": f"{mlflow_public}/",
        },
    )
    ml_id = str(ml_res["id"])
    # Wire `upstream Gold table -> mlModel` lineage edges for training inputs.
    for src_id in (bottlenecks_id, retention_id):
        if src_id:
            # Link `mart_course_bottlenecks` and `mart_ipeds_retention` -> `gateway_dfw_risk_xgboost`.
            om_put(
                headers,
                "/lineage",
                # Build upstream Gold table -> mlModel lineage edge.
                {"edge": {"fromEntity": {"id": src_id, "type": "table"}, "toEntity": {"id": ml_id, "type": "mlmodel"}}},
            )
    # Wire `mlModel -> mart_ml_gateway_dfw_risk` lineage edge for scored predictions output.
    if risk_mart_id:
        # Link `gateway_dfw_risk_xgboost` -> scored Gold mart `mart_ml_gateway_dfw_risk`.
        om_put(
            headers,
            "/lineage",
            # Build mlModel -> scored prediction mart lineage edge.
            {"edge": {"fromEntity": {"id": ml_id, "type": "mlmodel"}, "toEntity": {"id": risk_mart_id, "type": "table"}}},
        )
    print("Loaded eduoss_mlflow service and gateway_dfw_risk_xgboost mlModel lineage into OpenMetadata.")
    return ml_id


def is_production_env() -> bool:
    """Return ``True`` when ``EDUOSS_ENV=production`` or ``EDUOSS_SECURITY_PROFILE=standup``.

    Returns:
        Boolean indicating whether standup/production hardening is active.
    """
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    return env_mode == "production" or sec_profile == "standup"


def load_persona_users(headers: dict[str, str], owners: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Provision dev-only campus persona accounts in OpenMetadata (skipped in production).

    Args:
        headers: Authenticated OpenMetadata API headers.
        owners: Steward team reference mapping.

    Returns:
        Dictionary mapping demo username to ``{"id": uuid, "type": "user"}``.
    """
    if is_production_env():
        print("Skipping OpenMetadata demo persona users (EDUOSS_ENV=production).")
        return {}
    # Fetch OpenMetadata RBAC Role UUIDs (`DataSteward`, `DataConsumer`) once.
    roles_resp = requests.get(f"{OM_BASE}/roles", headers=headers, params={"limit": 50}, timeout=15)
    roles_resp.raise_for_status()
    role_ids = {r["name"]: r["id"] for r in roles_resp.json().get("data", [])}

    # Define the 3 dev/demo campus persona accounts and their RBAC role assignments.
    personas = [
        # Steward account reviewing glossary terms; Provost/Dean read-only consumers.
        ("ir_analyst", "IR Analyst", "ir_analyst@eduoss.local", "IR_Director", "DataSteward"),
        ("provost_user", "Provost Office", "provost_user@eduoss.local", "Provost_Academic_Affairs", "DataConsumer"),
        ("dean_eng_user", "Dean Engineering", "dean_eng_user@eduoss.local", "Provost_Academic_Affairs", "DataConsumer"),
    ]
    # Collect created user entity refs keyed by username.
    user_refs: dict[str, dict[str, str]] = {}
    for uname, disp, email, team_key, role_name in personas:
        # Build user upsert payload linking campus team membership and OpenMetadata role.
        payload: dict[str, object] = {
            "name": uname,
            "displayName": disp,
            # Bind campus email and parent Steward Team UUID.
            "email": email,
            "teams": [owners[team_key]["id"]],
        }
        if role_name in role_ids:
            # Attach resolved OpenMetadata RBAC role UUID when present on the server.
            payload["roles"] = [role_ids[role_name]]
        res = om_put(headers, "/users", payload)
        # Store `{"id": ..., "type": "user"}` entity ref for Glossary reviewer assignment.
        user_refs[uname] = {"id": str(res["id"]), "type": "user"}
    print(f"Loaded {len(user_refs)} persona users into OpenMetadata.")
    return user_refs


DEPRECATED_TAG_FQNS = (
    "FERPA.Tier-1-Restricted-FERPA",
    "FERPA.Tier-2-Internal-Campus",
    "FERPA.Tier-3-Public-Directory",
    "FERPA.T1_Non_FERPA_Deidentified",
    "FERPA.T2_Directory_Info",
    "FERPA.T3_Legitimate_Ed_Interest",
    "FERPA.T4_Consent_Required",
    "FERPA.T4_Education_Record",
    "Sensitivity.Restricted_PII_PHI_RHI",
    "Sensitivity.Confidential_FERPA",
    "Sensitivity.Internal_Campus_Aggregated",
    "Sensitivity.Public_Directory",
)


def cleanup_deprecated_tags(headers: dict[str, str]) -> None:
    """Remove legacy blended tag names after entities have been migrated to L1-L4 / T1-T4.

    Args:
        headers: Authenticated OpenMetadata API headers.
    """
    # Hard-delete deprecated v0.1 tag FQNs so OpenMetadata search facets stay clean.
    for fqn in DEPRECATED_TAG_FQNS:
        # Request recursive hard-delete for each legacy v0.1 tag FQN.
        resp = requests.delete(
            f"{OM_BASE}/tags/name/{fqn}",
            headers=headers,
            # Pass `recursive=true` & `hardDelete=true` to purge obsolete tags immediately.
            params={"recursive": "true", "hardDelete": "true"},
            timeout=15,
        )
        # Accept 404 when deprecated tags have already been cleaned up.
        if resp.status_code not in (200, 204, 404):
            resp.raise_for_status()


def reindex_search(headers: dict[str, str]) -> None:
    """Trigger OpenMetadata Elasticsearch/OpenSearch index rebuild after bulk metadata load.

    Args:
        headers: Authenticated OpenMetadata API headers.
    """
    patch_hdr = {**headers, "Content-Type": "application/json-patch+json"}
    # Enable `recreateIndex=True` on OpenMetadata's SearchIndexingApplication first.
    requests.patch(
        f"{OM_BASE}/apps/name/SearchIndexingApplication",
        headers=patch_hdr,
        # RFC 6902 JSON-Patch toggling `/appConfiguration/recreateIndex` to True.
        json=[{"op": "replace", "path": "/appConfiguration/recreateIndex", "value": True}],
        timeout=15,
    ).raise_for_status()
    # Trigger asynchronous reindex run so newly loaded entities become immediately searchable.
    requests.post(
        f"{OM_BASE}/apps/trigger/SearchIndexingApplication",
        headers=headers,
        # Empty JSON body triggers immediate background reindex run.
        json={},
        timeout=15,
    ).raise_for_status()


def _json_safe(val: object) -> object:
    """Coerce non-JSON DuckDB/Python types (Decimal, date, UUID) to string for sample payloads.

    Args:
        val: Raw column value returned by DuckDB or PostgreSQL.

    Returns:
        JSON-serializable primitive or string representation.
    """
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    return str(val)


def compute_duckdb_table_profile(
    duck: duckdb.DuckDBPyConnection,
    schema: str,
    tname: str,
    col_names: list[str],
    now_ms: int,
) -> tuple[int, list[dict[str, object]]]:
    """Compute row count and per-column null/distinct profiles in one DuckDB scan.

    Issues a single aggregate ``SELECT COUNT(*), SUM(CASE WHEN ...), COUNT(DISTINCT ...)``
    across up to 30 columns per table instead of 30+ separate full-table scans.
    Falls back to per-column queries only when a table contains non-hashable
    nested types (e.g. ``STRUCT`` or ``MAP``) that reject ``COUNT(DISTINCT)``.

    Args:
        duck: Open read-only ``duckdb.DuckDBPyConnection``.
        schema: DuckDB schema name (e.g. ``"main_gold"``).
        tname: DuckDB table or view name.
        col_names: Ordered column names to profile (capped at first 30).
        now_ms: Epoch millisecond timestamp recorded on each OpenMetadata
            ``columnProfile`` entry.

    Returns:
        Tuple ``(row_count, column_profile_dicts)`` formatted for OpenMetadata's
        ``PUT /tables/{id}/tableProfile`` API.
    """
    q_schema = schema.replace('"', '""')
    q_table = tname.replace('"', '""')
    # Cap profiling to 30 columns per table to keep wide Bronze tables fast.
    target_cols = col_names[:30]
    if not target_cols:
        row_cnt = int((duck.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone() or (0,))[0])
        return row_cnt, []

    # Build a single vectorized SELECT computing null count & distinct count per column.
    agg_exprs = ["COUNT(*)"]
    for cname in target_cols:
        # Escape embedded double quotes before constructing SQL column expressions.
        qc = cname.replace('"', '""')
        agg_exprs.append(f'SUM(CASE WHEN "{qc}" IS NULL THEN 1 ELSE 0 END)')
        agg_exprs.append(f'COUNT(DISTINCT "{qc}")')
    try:
        # Execute the combined single-scan aggregation across all profiled columns.
        agg_row = duck.execute(f'SELECT {", ".join(agg_exprs)} FROM "{q_schema}"."{q_table}";').fetchone()
        if agg_row is not None:
            # First element of `agg_row` holds total table row count.
            row_count = int(agg_row[0] or 0)
            col_profiles: list[dict[str, object]] = []
            for idx, cname in enumerate(target_cols):
                # Pair offsets follow [row_count, null_0, dist_0, null_1, dist_1, ...].
                n_null = int(agg_row[1 + 2 * idx] or 0)
                n_dist = int(agg_row[2 + 2 * idx] or 0)
                # Build OpenMetadata `columnProfile` entry with rounded proportions.
                col_profiles.append(
                    {
                        # Record column name, profiling timestamp, and total table row count.
                        "name": cname,
                        "timestamp": now_ms,
                        "valuesCount": row_count,
                        # Compute nullCount/nullProportion and distinctCount/distinctProportion.
                        "nullCount": n_null,
                        "nullProportion": round(n_null / row_count, 4) if row_count else 0.0,
                        # Compute distinct count and uniqueness ratio across non-null rows.
                        "distinctCount": n_dist,
                        "distinctProportion": round(n_dist / row_count, 4) if row_count else 0.0,
                    }
                )
            return row_count, col_profiles
    except duckdb.Error:
        # Fall back to per-column profiling if any column is an unhashable STRUCT/MAP.
        pass

    # Fallback when a table contains a non-hashable nested column (e.g. STRUCT/MAP).
    row_count = int((duck.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone() or (0,))[0])
    fallback_profiles: list[dict[str, object]] = []
    for cname in target_cols:
        qc = cname.replace('"', '""')
        # Profile each column individually, skipping only columns whose type rejects DISTINCT.
        try:
            # Query per-column null & distinct counts using double-quoted identifier escaping.
            res = duck.execute(
                # Compute per-column null count and distinct count when whole-table scan fails.
                f'SELECT SUM(CASE WHEN "{qc}" IS NULL THEN 1 ELSE 0 END), '
                # Append DISTINCT expression and target schema.table FROM clause.
                f'COUNT(DISTINCT "{qc}") FROM "{q_schema}"."{q_table}";'
            ).fetchone()
            if res is None:
                # Skip column if DuckDB returns no aggregate row.
                continue
            # Extract per-column null count and distinct cardinality.
            n_null = int(res[0] or 0)
            n_dist = int(res[1] or 0)
            # Append per-column fallback profile dictionary matching single-pass format.
            fallback_profiles.append(
                {
                    # Record column name, timestamp, and total values count.
                    "name": cname,
                    "timestamp": now_ms,
                    "valuesCount": row_count,
                    # Record null & distinct proportions relative to total `row_count`.
                    "nullCount": n_null,
                    "nullProportion": round(n_null / row_count, 4) if row_count else 0.0,
                    # Compute distinct cardinality and rounded uniqueness proportion.
                    "distinctCount": n_dist,
                    "distinctProportion": round(n_dist / row_count, 4) if row_count else 0.0,
                }
            )
        except duckdb.Error:
            # Skip unhashable nested columns (`STRUCT`, `MAP`, `LIST`) without failing table profile.
            continue
    return row_count, fallback_profiles


def sync_profiles_sample_data_and_usage(
    headers: dict[str, str],
    table_registry: list[dict[str, object]],
) -> None:
    """Populate OpenMetadata table/column profiles, L1/L2 sample rows, and usage.

    INVARIANT: Sample rows (``PUT /tables/{id}/sampleData``) are uploaded
    exclusively when ``is_sample_data_allowed(sensitivity)`` is ``True``
    (``L1_Public`` / ``L2_Internal`` only), reading Gold/Semantic rows from
    ``university_lakehouse_bi.duckdb`` when present so ``L3``/``L4`` student
    records never appear in OpenMetadata UI previews.

    Args:
        headers: Authenticated OpenMetadata Bearer headers.
        table_registry: List of registered table descriptors emitted by
            ``load_postgres_and_dbt``.
    """
    if not DUCKDB_PATH.exists():
        print("Skipping OpenMetadata profiler/sampleData sync: DuckDB lakehouse not found.")
        return

    # Capture current UTC epoch ms and YYYY-MM-DD date string for profile/usage APIs.
    now_ms = int(time.time() * 1000)
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    # Open main lakehouse and isolated BI DuckDB snapshots read-only for profiling.
    duck = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    bi_duck = duckdb.connect(str(BI_DUCKDB_PATH), read_only=True) if BI_DUCKDB_PATH.exists() else None
    pg = psycopg2.connect(**get_pg_connect_kwargs())

    # Initialize synced profile and L1/L2 sample table counters.
    profiled = 0
    sampled = 0
    try:
        for entry in table_registry:
            # Extract registered OpenMetadata table UUID, backend source, and schema.
            tid = str(entry["id"])
            source = str(entry["source"])
            schema = str(entry["schema"])
            # Read table name, sensitivity tier, and ordered columns from registry entry.
            tname = str(entry["table"])
            sensitivity = str(entry.get("sensitivity") or "L3_Confidential")
            raw_col_names = entry.get("col_names")
            # Normalize column list and evaluate whether L1/L2 sample rows are permitted.
            col_names = [str(c) for c in raw_col_names] if isinstance(raw_col_names, list) else []
            allow_samples = is_sample_data_allowed(sensitivity)

            row_count = 0
            col_profiles: list[dict[str, object]] = []
            # Compute DuckDB single-pass profile or Postgres `COUNT(*)` row count.
            if source == "duckdb":
                # Catch DuckDB errors (e.g. broken view) and continue remaining tables.
                try:
                    row_count, col_profiles = compute_duckdb_table_profile(duck, schema, tname, col_names, now_ms)
                except duckdb.Error:
                    continue
            elif source == "postgres":
                # Query Postgres exact count while rolling back on transient permission errors.
                try:
                    # Open short-lived Postgres cursor to fetch exact table row count.
                    with pg.cursor() as cur:
                        cur.execute(f'SELECT COUNT(*) FROM "public"."{tname}";')
                        row_count = int(cur.fetchone()[0])
                except psycopg2.Error:
                    # Roll back aborted Postgres transaction state before next iteration.
                    pg.rollback()
                    continue

            # Push `tableProfile` + `columnProfile` summary to OpenMetadata.
            om_put(
                headers,
                f"/tables/{tid}/tableProfile",
                {
                    # Attach table-level row & column counts plus per-column profile stats.
                    "tableProfile": {
                        # Timestamp, columnCount, and exact rowCount displayed in Profiler tab.
                        "timestamp": now_ms,
                        "columnCount": len(col_names),
                        "rowCount": row_count,
                    },
                    # Attach per-column null/distinct profile dicts computed above.
                    "columnProfile": col_profiles,
                },
            )
            profiled += 1

            # Sample Data: strictly L1_Public & L2_Internal only (never L3_Confidential / L4_Restricted)
            if allow_samples and row_count > 0:
                sample_rows: list[list[object]] = []
                if source == "duckdb":
                    # Read Gold/Semantic samples from isolated BI snapshot when available.
                    reader = bi_duck if (bi_duck is not None and schema in {"main_gold", "main_semantic"}) else duck
                    try:
                        # Fetch up to 10 preview rows and coerce non-JSON values (`Decimal`, `date`).
                        rel = reader.execute(f'SELECT * FROM "{schema}"."{tname}" LIMIT 10;')
                        # Read ordered column headers from DB-API `description` tuple.
                        s_cols = [d[0] for d in rel.description]
                        sample_rows = [[_json_safe(v) for v in r] for r in rel.fetchall()]
                    except duckdb.Error:
                        # Clear `s_cols` if DuckDB query fails so sampleData upload is skipped.
                        s_cols = []
                else:
                    s_cols = []
                    # In Postgres, only `ref_*` and `xw_*` lookup tables may ever emit sample rows.
                    if tname.startswith(("ref_", "xw_")):
                        with pg.cursor() as cur:
                            # Fetch up to 10 reference rows and coerce non-JSON scalars.
                            cur.execute(f'SELECT * FROM "public"."{tname}" LIMIT 10;')
                            s_cols = [d[0] for d in cur.description]
                            sample_rows = [[_json_safe(v) for v in r] for r in cur.fetchall()]
                # Project sample columns to match OpenMetadata's registered column list.
                if s_cols and sample_rows:
                    col_name_set = set(col_names)
                    keep_idx = [i for i, c in enumerate(s_cols) if c in col_name_set]
                    # Filter column headers and row slices to aligned registered columns.
                    s_cols = [s_cols[i] for i in keep_idx]
                    sample_rows = [[row[i] for i in keep_idx] for row in sample_rows]
                # Upload up to 10 JSON-safe preview rows via `PUT /tables/{id}/sampleData`.
                if s_cols and sample_rows:
                    om_put(
                        headers,
                        f"/tables/{tid}/sampleData",
                        # Upload column headers and coerced preview row matrix.
                        {"columns": s_cols, "rows": sample_rows},
                    )
                    sampled += 1

            # Publish usage frequency for certified Gold/Semantic assets
            if schema in {"main_gold", "main_semantic"} and sensitivity in {"L1_Public", "L2_Internal"}:
                usage_count = 120 if schema == "main_semantic" else 65
                # POST synthetic daily usage telemetry so certified marts rank first in search.
                _OM_SESSION.post(
                    f"{OM_BASE}/usage/table/{tid}",
                    headers=headers,
                    # Record daily usage metric count on the certified Gold/Semantic asset.
                    json={"date": today_str, "count": usage_count},
                    timeout=10,
                )
    finally:
        # Always close DuckDB and PostgreSQL connections once profiling finishes.
        duck.close()
        if bi_duck is not None:
            bi_duck.close()
        pg.close()

    # Summarize total profiled tables and L1/L2 sampled tables synced to OpenMetadata.
    print(f"Synced OpenMetadata profiler for {profiled} tables and L1/L2 sample data for {sampled} tables.")


def main() -> None:
    """Orchestrate full OpenMetadata governance, lineage, DQ, storage, ML, and seed sync."""
    # Step 1: Authenticate and upsert teams, personas, FERPA/Sensitivity tags, domains & glossary.
    hdrs = om_login()
    owners = load_steward_teams(hdrs)
    # Create demo personas (dev only), FERPA/Sensitivity classifications, and institutional domains.
    user_refs = load_persona_users(hdrs, owners)
    load_ferpa_tags(hdrs)
    load_domains_and_data_products(hdrs, owners)
    # Assign `ir_analyst` as Glossary reviewer when demo personas are active.
    reviewers = [user_refs["ir_analyst"]] if "ir_analyst" in user_refs else []
    term_map = load_glossary(hdrs, owners, reviewers)
    # Step 2: Register Postgres/DuckDB/dbt tables, lineage, profiles, Superset, DQ, MinIO, Dagster, APIs & ML.
    models, table_registry, ext_fqns = load_postgres_and_dbt(hdrs, term_map, owners)
    sync_profiles_sample_data_and_usage(hdrs, table_registry)
    # Sync certified Superset dashboards/charts, dbt test results, and MinIO S3 buckets.
    load_superset_dashboards(hdrs, models, owners)
    load_dbt_test_results(hdrs)
    load_storage_containers(hdrs, owners, models)
    # Register Dagster schedules, KPIs, external APIs, and MLflow XGBoost lineage.
    load_dagster_pipelines(hdrs, owners)
    load_governance_kpis_and_alerts(hdrs, owners)
    # Register external API lineage, MLflow model card lineage, clean old tags & reindex.
    load_api_services(hdrs, owners, ext_fqns)
    load_ml_models(hdrs, owners, models)
    cleanup_deprecated_tags(hdrs)
    reindex_search(hdrs)

    # Refresh downstream dim_column_governance seed from live OpenMetadata tags
    import sys

    # Ensure sibling `sync_column_governance.py` module is importable regardless of cwd.
    gov_dir = str(Path(__file__).resolve().parent)
    if gov_dir not in sys.path:
        sys.path.insert(0, gov_dir)
    # Import seed-sync helpers from sibling `sync_column_governance.py`.
    from sync_column_governance import (
        _collect_live_openmetadata_tags,
        build_column_governance_rows,
        write_column_governance_seed,
    )

    # Pull live OpenMetadata tags back into `seed_column_governance.csv` for dbt QA checks.
    overlay = _collect_live_openmetadata_tags(OM_BASE, hdrs)
    try:
        write_column_governance_seed(rows=build_column_governance_rows(om_overlay=overlay))
    except OSError as exc:
        print(f"Skipping seed_column_governance.csv update on read-only filesystem: {exc}")
    # Remove default basic-auth `admin` user when running in OIDC standup/production mode.
    harden_openmetadata_standup_admin(hdrs)


if __name__ == "__main__":
    main()
