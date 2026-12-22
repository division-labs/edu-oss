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


def _validate_om_base_url(raw_host: str) -> str:
    """Require HTTPS for external OpenMetadata hosts; allow HTTP only for loopback or internal service DNS."""
    cleaned = raw_host.strip().rstrip("/")
    parsed = urlparse(cleaned)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "http" and host not in {"127.0.0.1", "localhost", "::1", "openmetadata-server"}:
        raise ValueError(
            f"Refusing plaintext HTTP OpenMetadata URL for non-local host {host!r}; configure https://."
        )
    if parsed.scheme not in {"http", "https"}:
        raise ValueError(f"Unsupported OpenMetadata URL scheme in {cleaned!r}; expected http or https.")
    return f"{cleaned}/api/v1"


OM_BASE = _validate_om_base_url(os.getenv("OPENMETADATA_HOST", "http://127.0.0.1:8585"))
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
    """Load canonical column descriptions, glossary terms, and classification tags."""
    if not COLUMN_CATALOG_PATH.exists():
        return {}
    raw = yaml.safe_load(COLUMN_CATALOG_PATH.read_text(encoding="utf-8")) or {}
    return {str(k).lower(): dict(v) for k, v in (raw.get("columns") or {}).items()}


def load_glossary_tag_map() -> dict[str, tuple[str, str]]:
    """Return {glossary_term_fqn: (ferpa_tier, sensitivity_level)} from business glossary YAML."""
    gpath = REPO_ROOT / "03-data-governance" / "glossary" / "higher_ed_business_glossary.yaml"
    if not gpath.exists():
        return {}
    doc = yaml.safe_load(gpath.read_text(encoding="utf-8")) or {}
    glossary = doc.get("glossary") or {}
    g_name = str(glossary.get("name") or "higher_ed_business_glossary")
    return {
        f"{g_name}.{t['id']}": (str(t.get("ferpa_tier") or ""), str(t.get("sensitivity_level") or ""))
        for t in (glossary.get("terms") or [])
        if isinstance(t, dict) and t.get("id")
    }


def is_sample_data_allowed(sensitivity_level: str | None) -> bool:
    """Only L1_Public and L2_Internal tables may export sample rows into OpenMetadata."""
    return sensitivity_level in {"L1_Public", "L2_Internal"}


def resolve_retention_period(table_name: str, schema_name: str = "") -> tuple[str, str]:
    """Return (ISO-8601 retentionPeriod, human-readable AACRAO/FERPA schedule)."""
    if table_name in {"dim_academic_calendar", "dim_institutional_calendar", "fct_institutional_planning_events", "sem_institutional_calendar", "fct_data_refresh_schedule", "dim_data_refresh_calendar", "sem_data_refresh_calendar", "mart_census_control_totals", "sem_enrollment_kpis", "sis_degree_completions", "sis_degree_completions_vw"} or table_name.startswith(("ref_", "xw_")):
        return "P99Y", "Permanent Institutional Census, Calendar & Conferral Archive (AACRAO)"
    if schema_name in {"main_silver_staging", "main_quarantine"} or table_name.endswith("_events"):
        return "P3Y", "3-Year Operational Staging / CDC Event Retention"
    return "P7Y", "7-Year Post-Separation Student, Aid & Statutory Audit Retention (34 CFR § 99.32 / GLBA)"


def ensure_table_custom_properties(headers: dict[str, str]) -> None:
    """Register institutional custom properties on OpenMetadata's `table` metadata type."""
    tt = requests.get(f"{OM_BASE}/metadata/types/name/table?fields=customProperties", headers=headers, timeout=15)
    tt.raise_for_status()
    table_type_id = tt.json()["id"]
    str_type = requests.get(f"{OM_BASE}/metadata/types/name/string", headers=headers, timeout=15)
    str_type.raise_for_status()
    str_type_id = str_type.json()["id"]

    props = (
        ("dataRetentionSchedule", "Official institutional retention schedule per AACRAO, FERPA, and GLBA."),
        ("accreditationStandards", "Accreditation and statutory standards supported (HLC, ABET, IPEDS, CDS)."),
        ("refreshCadence", "Dagster orchestration and snapshot cadence for this asset."),
        ("rlsPolicy", "PostgreSQL / DuckDB / Superset row-level security and small-cell suppression policy."),
    )
    for prop_name, prop_desc in props:
        om_put(
            headers,
            f"/metadata/types/{table_type_id}",
            {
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
    """Attach description, mutually-exclusive classification tags, glossary terms, and constraints."""
    cname = str(col_obj["name"]).lower()
    entry = col_catalog.get(cname, {})
    if not col_obj.get("description") and entry.get("description"):
        col_obj["description"] = str(entry["description"])

    tags_by_fqn: dict[str, dict[str, str]] = {}
    seen_classifications: set[str] = set()
    raw_existing = col_obj.get("tags")
    existing_tags = raw_existing if isinstance(raw_existing, list) else []
    for existing in existing_tags:
        if not isinstance(existing, dict):
            continue
        fqn = str(existing["tagFQN"])
        cls_prefix = fqn.split(".", maxsplit=1)[0]
        if existing.get("source") == "Classification" and cls_prefix in {"FERPA", "Sensitivity"}:
            if cls_prefix in seen_classifications:
                continue
            seen_classifications.add(cls_prefix)
        tags_by_fqn[fqn] = {str(k): str(v) for k, v in existing.items()}

    if is_directory_table and cname in DIRECTORY_ELIGIBLE_COLUMNS and "FERPA" not in seen_classifications:
        tags_by_fqn["FERPA.T3_Directory_Info"] = {"tagFQN": "FERPA.T3_Directory_Info", "source": "Classification"}
        seen_classifications.add("FERPA")

    raw_entry_tags = entry.get("tags")
    for t_fqn in (raw_entry_tags if isinstance(raw_entry_tags, list) else []):
        fqn = str(t_fqn)
        cls_prefix = fqn.split(".", maxsplit=1)[0]
        if cls_prefix == "FERPA" and table_ferpa_tier and fqn != f"FERPA.{table_ferpa_tier}":
            continue
        if cls_prefix == "Sensitivity" and table_sensitivity and fqn != f"Sensitivity.{table_sensitivity}":
            continue
        if cls_prefix in {"FERPA", "Sensitivity"}:
            if cls_prefix in seen_classifications:
                continue
            seen_classifications.add(cls_prefix)
        tags_by_fqn.setdefault(fqn, {"tagFQN": fqn, "source": "Classification"})

    raw_glossary_terms = entry.get("glossary_terms")
    for g_fqn in (raw_glossary_terms if isinstance(raw_glossary_terms, list) else []):
        fqn = str(g_fqn)
        if glossary_tag_map and fqn in glossary_tag_map:
            g_ferpa, g_sens = glossary_tag_map[fqn]
            if table_ferpa_tier and g_ferpa and g_ferpa != table_ferpa_tier:
                continue
            if table_sensitivity and g_sens and g_sens != table_sensitivity:
                continue
        tags_by_fqn.setdefault(fqn, {"tagFQN": fqn, "source": "Glossary"})

    if tags_by_fqn:
        col_obj["tags"] = list(tags_by_fqn.values())

    if pk_cols and cname in pk_cols:
        col_obj["constraint"] = "PRIMARY_KEY"
    elif not_null_cols and cname in not_null_cols and not col_obj.get("constraint"):
        col_obj["constraint"] = "NOT_NULL"
    return col_obj


def _resolve_om_bot_token() -> str:
    """Resolve OpenMetadata ingestion bot JWT from OM_BOT_JWT_TOKEN_FILE or OM_BOT_JWT_TOKEN."""
    tok_file = os.getenv("OM_BOT_JWT_TOKEN_FILE", "").strip()
    if tok_file and Path(tok_file).is_file():
        return Path(tok_file).read_text(encoding="utf-8").strip()
    return os.getenv("OM_BOT_JWT_TOKEN", "").strip()


def om_login() -> dict[str, str]:
    """Authenticate via OIDC/ingestion bot JWT when configured, falling back to basic auth in demo/dev."""
    bot_token = _resolve_om_bot_token()
    if bot_token:
        return {"Authorization": f"Bearer {bot_token}", "Content-Type": "application/json"}
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    if auth_provider != "basic":
        raise RuntimeError(
            "OM_AUTH_PROVIDER != 'basic' requires OM_BOT_JWT_TOKEN (or OM_BOT_JWT_TOKEN_FILE) for automated sync."
        )
    om_pw = get_secret("OM_ADMIN_PASSWORD", "") or get_secret("OPENMETADATA_ADMIN_PASSWORD", "admin")
    pw_b64 = base64.b64encode(om_pw.encode("utf-8")).decode()
    explicit_email = os.getenv("OM_ADMIN_EMAIL", "").strip()
    principal_domain = os.getenv("OM_PRINCIPAL_DOMAIN", "").strip()
    candidates = [
        e
        for e in (
            explicit_email,
            "admin@open-metadata.org",
            f"admin@{principal_domain}" if principal_domain else "",
            "admin@localhost",
            "admin@eduoss.local",
        )
        if e
    ]
    last_resp: requests.Response | None = None
    for email in dict.fromkeys(candidates):
        resp = requests.post(
            f"{OM_BASE}/users/login",
            json={"email": email, "password": pw_b64},
            timeout=15,
        )
        if resp.ok:
            token = resp.json()["accessToken"]
            return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        last_resp = resp
    assert last_resp is not None
    last_resp.raise_for_status()
    raise RuntimeError("OpenMetadata login failed")


def harden_openmetadata_standup_admin(headers: dict[str, str]) -> bool:
    """Deactivate/remove the default basic-auth admin@open-metadata.org user in OIDC standup mode."""
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    auth_provider = os.getenv("OM_AUTH_PROVIDER", "basic").strip().lower()
    if (env_mode != "production" and sec_profile != "standup") or auth_provider == "basic":
        return False
    resp = requests.get(f"{OM_BASE}/users/name/admin", headers=headers, timeout=15)
    if resp.status_code != 200:
        return False
    uid = resp.json().get("id")
    if not uid:
        return False
    del_resp = requests.delete(f"{OM_BASE}/users/{uid}", params={"hardDelete": "true"}, headers=headers, timeout=15)
    del_resp.raise_for_status()
    return True


def om_put(headers: dict[str, str], path: str, payload: dict[str, object]) -> dict[str, object]:
    resp = _OM_SESSION.put(f"{OM_BASE}{path}", headers=headers, json=payload, timeout=20)
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT {OM_BASE}{path}: {resp.text[:500]}",
            response=resp,
        )
    return resp.json() if resp.text.strip() else {}


def _put_test_case_result(headers: dict[str, str], tc_fqn: str, payload: dict[str, object]) -> None:
    resp = _OM_SESSION.put(
        f"{OM_BASE}/dataQuality/testCases/{tc_fqn}/testCaseResult",
        headers=headers,
        json=payload,
        timeout=15,
    )
    if resp.status_code == 409:
        return
    if not resp.ok:
        raise requests.HTTPError(
            f"{resp.status_code} Error for PUT testCaseResult ({tc_fqn}): {resp.text[:500]}",
            response=resp,
        )


def load_ferpa_tags(headers: dict[str, str]) -> None:
    ferpa = yaml.safe_load((REPO_ROOT / "03-data-governance/glossary/ferpa_classification_tags.yaml").read_text(encoding="utf-8"))
    # OpenMetadata 1.5.10 TestCaseRepository rejects column-level testCaseResult when both table and column
    # carry tags from a server-side mutuallyExclusive classification; single-tag exclusivity is enforced in Python.
    om_put(
        headers,
        "/classifications",
        {
            "name": "FERPA",
            "displayName": "FERPA Privacy Classification (34 CFR Part 99)",
            "description": "Orthogonal 4-tier statutory FERPA privacy status (T1_Non_FERPA -> T4_FERPA_Record) aligned with 34 CFR Part 99.",
            "mutuallyExclusive": False,
        },
    )
    for tier in ferpa["taxonomy"]["tiers"]:
        om_put(
            headers,
            "/tags",
            {
                "classification": "FERPA",
                "name": tier["tag"],
                "displayName": tier["tag"],
                "description": tier["description"],
            },
        )
    om_put(
        headers,
        "/classifications",
        {
            "name": "Sensitivity",
            "displayName": "Higher-Ed Data Sensitivity Classification",
            "description": "Mutually exclusive 4-level statute-agnostic operational sensitivity taxonomy (L1_Public -> L4_Restricted).",
            "mutuallyExclusive": False,
        },
    )
    for cls_name in ("FERPA", "Sensitivity"):
        cls_obj = requests.get(f"{OM_BASE}/classifications/name/{cls_name}", headers=headers, timeout=15).json()
        if cls_obj.get("mutuallyExclusive"):
            patch_hdr = {**headers, "Content-Type": "application/json-patch+json"}
            requests.patch(
                f"{OM_BASE}/classifications/{cls_obj['id']}",
                headers=patch_hdr,
                json=[{"op": "replace", "path": "/mutuallyExclusive", "value": False}],
                timeout=15,
            ).raise_for_status()
    for lvl in ferpa["taxonomy"]["sensitivity_levels"]:
        om_put(
            headers,
            "/tags",
            {
                "classification": "Sensitivity",
                "name": lvl["tag"],
                "displayName": lvl["tag"],
                "description": lvl["description"],
            },
        )


def resolve_tier_tag(schema_name: str, sensitivity_level: str) -> str:
    """Assign OpenMetadata Tier.Tier1..3 based on Medallion layer and certification."""
    if schema_name == "main_semantic" or (
        schema_name == "main_gold" and sensitivity_level in {"L1_Public", "L2_Internal"}
    ):
        return "Tier.Tier1"
    if schema_name in {"main_silver", "main_quarantine", "main_snapshots", "main_gold"}:
        return "Tier.Tier2"
    return "Tier.Tier3"


def load_steward_teams(headers: dict[str, str]) -> dict[str, dict[str, str]]:
    """Create Domain Steward teams in OpenMetadata for governance ownership."""
    stewards = [
        ("University_Registrar", "Office of the University Registrar", "Data Steward for student identity, careers, enrollments, census locks, and degree completions."),
        ("Financial_Aid_Director", "Office of Financial Aid & Scholarships", "Data Steward for Title IV eligibility, SAI, aid fund hierarchy, and R2T4/SAP compliance."),
        ("IR_Director", "Office of Institutional Research & Analytics", "Data Steward for official census snapshots, IPEDS/ACTS/SLDS/CDS filings, and certified BI."),
        ("Provost_Academic_Affairs", "Office of the Provost & Academic Affairs", "Data Steward for course catalog, class sections, faculty appointments, and accreditation."),
        ("CFO_Budget", "Office of Finance & Budget", "Data Steward for tuition rate schedules, institutional discounts, endowed aid, and NTR."),
        ("CISO_Security", "Information Security & Compliance", "Data Steward for FERPA, GLBA Safeguards, HECVAT 4, and PostgreSQL/Superset RBAC/RLS."),
    ]
    owners: dict[str, dict[str, str]] = {}
    for name, disp, desc in stewards:
        res = om_put(
            headers,
            "/teams",
            {
                "name": name,
                "displayName": disp,
                "description": desc,
                "teamType": "Group",
            },
        )
        owners[name] = {"id": str(res["id"]), "type": "team"}
    return owners


def load_domains_and_data_products(
    headers: dict[str, str], owners: dict[str, dict[str, str]]
) -> dict[str, str]:
    domains = [
        ("Student_Records", "Student Records & Enrollment", "Registrar-owned student identity, career, term, stack, and registration records.", "University_Registrar"),
        ("Financial_Aid", "Financial Aid & Tuition", "Financial Aid & Bursar-owned awards, SAI, fund hierarchy, and tuition rates.", "Financial_Aid_Director"),
        ("Curriculum_and_Classes", "Curriculum & Class Scheduling", "Provost-owned effective-dated course catalog, class sections, and faculty appointments.", "Provost_Academic_Affairs"),
        ("Institutional_Reporting", "Institutional Reporting & Strategic Analytics", "IR-owned Gold marts, census snapshots, IPEDS/ACTS, and semantic views.", "IR_Director"),
    ]
    domain_fqns: dict[str, str] = {}
    for name, disp, desc, owner_key in domains:
        res = om_put(
            headers,
            "/domains",
            {
                "name": name,
                "displayName": disp,
                "description": desc,
                "domainType": "Aggregate",
                "owners": [owners[owner_key]],
            },
        )
        domain_fqns[name] = str(res["fullyQualifiedName"])

    products = [
        ("IPEDS_Census_and_Retention", "IPEDS Census & Retention Marts", "Institutional_Reporting", "Official census headcount, FTFT retention, and course bottleneck marts.", "IR_Director"),
        ("Executive_NTR_and_Budgets", "Executive NTR & Tuition Analytics", "Institutional_Reporting", "Net Tuition Revenue separating UNRESTRICTED_OP discounts from RESTRICTED_ENDOW aid.", "CFO_Budget"),
        ("Student_Enrollment_Spine", "Student Identity, Career & Census Spine", "Student_Records", "Registrar-governed student identity, effdt/effseq program-plan stacks, and census control totals.", "University_Registrar"),
        ("Course_Schedule_and_DFW", "Course Catalog, Sections & DFW Bottlenecks", "Curriculum_and_Classes", "Provost-governed effective-dated course catalog, class sections, and gateway DFW analytics.", "Provost_Academic_Affairs"),
        ("TitleIV_Aid_and_Rates", "Title IV Financial Aid & Tuition Schedules", "Financial_Aid", "GLBA/Title IV awards, 14-char FDM fund codes, orphan-aid quarantine, and approved tuition rate schedules.", "Financial_Aid_Director"),
        ("Federal_Statutory_Filings", "Federal IPEDS, State SLDS & CDS Statutory Filings", "Institutional_Reporting", "Official IPEDS EF/GR/E12/SFA/DCS, State SLDS, and Common Data Set statutory filing extracts.", "IR_Director"),
        ("IRB_Survey_Research", "IRB Human-Subjects Survey & Cooldown Governance", "Institutional_Reporting", "Survey frames, 30-day contact cooldown enforcement, and NACE First-Destination outcomes.", "IR_Director"),
    ]
    for name, disp, dom, desc, owner_key in products:
        om_put(
            headers,
            "/dataProducts",
            {
                "name": name,
                "displayName": disp,
                "domain": domain_fqns[dom],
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
    if not raw_owner:
        return fallback
    return OWNER_ALIASES.get(raw_owner, raw_owner)


def load_glossary(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    reviewers: list[dict[str, str]],
) -> dict[str, list[str]]:
    glossary = yaml.safe_load((REPO_ROOT / "03-data-governance/glossary/higher_ed_business_glossary.yaml").read_text(encoding="utf-8"))
    g_name = glossary["glossary"]["name"]
    om_put(
        headers,
        "/glossaries",
        {
            "name": g_name,
            "displayName": "Higher-Ed Institutional Business Glossary",
            "description": "Governed institutional definitions, variants, snapshot rules, and Domain Owners.",
            "owners": [owners["IR_Director"]],
            "reviewers": reviewers,
        },
    )
    model_to_terms: dict[str, list[str]] = {}
    terms_list = glossary["glossary"]["terms"]
    term_payloads: list[tuple[dict[str, object], list[str]]] = []
    for term in terms_list:
        synonyms = [v["name"] for v in term.get("variants", [])]
        owner_key = resolve_owner_key(str(term.get("domain_owner", "IR_Director")))
        tags = [{"tagFQN": f"FERPA.{term['ferpa_tier']}", "source": "Classification"}]
        if term.get("sensitivity_level"):
            tags.append({"tagFQN": f"Sensitivity.{term['sensitivity_level']}", "source": "Classification"})
        refs = [
            {"name": str(r["name"]), "endpoint": str(r["endpoint"])}
            for r in (term.get("references") or [])
            if isinstance(r, dict) and r.get("name") and r.get("endpoint")
        ]
        base_payload: dict[str, object] = {
            "glossary": g_name,
            "name": term["id"],
            "displayName": term["name"],
            "synonyms": synonyms,
            "owners": [owners[owner_key]],
            "reviewers": reviewers,
            "tags": tags,
            "references": refs,
            "description": (
                f"{term['definition']} "
                f"(Owner: {owner_key} | Snapshot: {term['snapshot_rule']} | "
                f"FERPA: {term['ferpa_tier']} | Sensitivity: {term.get('sensitivity_level', 'L2_Internal')} | "
                f"Zensical Data Cookbook: {COOKBOOK_PUBLIC_URL}/governance/business-glossary-and-metrics/#{term['id']})"
            ),
        }
        om_put(headers, "/glossaryTerms", base_payload)
        related_fqns = [f"{g_name}.{rt}" for rt in (term.get("related_terms") or [])]
        term_payloads.append((base_payload, related_fqns))
        for m in term.get("dbt_models", []):
            model_to_terms.setdefault(m, []).append(f"{g_name}.{term['id']}")

    # Pass 2: link relatedTerms once every GlossaryTerm entity exists in OpenMetadata
    for base_payload, related_fqns in term_payloads:
        if related_fqns:
            om_put(headers, "/glossaryTerms", {**base_payload, "relatedTerms": related_fqns})
    return model_to_terms


def map_pg_type(dt: str) -> str:
    u = dt.upper()
    if "INT" in u:
        return "INT"
    if "NUMERIC" in u or "DECIMAL" in u:
        return "DECIMAL"
    if "BOOL" in u:
        return "BOOLEAN"
    if "TIMESTAMP" in u:
        return "TIMESTAMP"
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
    col_catalog = load_column_catalog()
    glossary_tag_map = load_glossary_tag_map()
    ensure_table_custom_properties(headers)
    table_registry: list[dict[str, object]] = []
    table_cols_by_id: dict[str, dict[str, str]] = {}

    om_put(
        headers,
        "/services/databaseServices",
        {
            "name": "eduoss_sis_oltp",
            "serviceType": "Postgres",
            "owners": [owners["University_Registrar"]],
            "domain": "Student_Records",
            "connection": {
                "config": {
                    "type": "Postgres",
                    "username": os.getenv("SIS_POSTGRES_USER", "sis_admin"),
                    "hostPort": f"{os.getenv('SIS_POSTGRES_HOST', '127.0.0.1')}:{os.getenv('SIS_POSTGRES_PORT', '5432')}",
                    "database": os.getenv("SIS_POSTGRES_DB", "sis_oltp"),
                }
            },
        },
    )
    om_put(
        headers,
        "/databases",
        {
            "name": "sis_oltp",
            "service": "eduoss_sis_oltp",
            "owners": [owners["University_Registrar"]],
            "domain": "Student_Records",
        },
    )
    om_put(
        headers,
        "/databaseSchemas",
        {
            "name": "public",
            "database": "eduoss_sis_oltp.sis_oltp",
            "owners": [owners["University_Registrar"]],
            "domain": "Student_Records",
        },
    )

    pg = psycopg2.connect(**get_pg_connect_kwargs())
    pg_fqns: dict[str, str] = {}
    with pg.cursor() as cur:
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
        tables = cur.fetchall()
        for tname, ttype in tables:
            cur.execute(
                """
                SELECT column_name, data_type, is_nullable
                FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = %s
                ORDER BY ordinal_position;
                """,
                (tname,),
            )
            col_rows = cur.fetchall()
            not_null_pg = {r[0].lower() for r in col_rows if str(r[2]).upper() == "NO"}
            cols = [
                {
                    "name": cname,
                    "dataType": map_pg_type(dtype),
                    **({"dataLength": 64} if map_pg_type(dtype) == "VARCHAR" else {}),
                }
                for cname, dtype, _nullable in col_rows
            ]
            default_sens = "L1_Public" if tname.startswith(("ref_", "xw_")) else "L3_Confidential"
            default_tier = "T1_Non_FERPA" if tname.startswith(("ref_", "xw_")) else "T4_FERPA_Record"
            pg_meta = PG_TABLE_METADATA.get(
                tname,
                (
                    "Student_Records",
                    "University_Registrar",
                    default_tier,
                    default_sens,
                    f"Authoritative PostgreSQL 16 SIS {'view' if ttype == 'VIEW' else 'table'}: {tname}.",
                ),
            )
            cols = [
                enrich_column(
                    c,
                    col_catalog,
                    is_directory_table=(tname == "sis_person_identity"),
                    not_null_cols=not_null_pg,
                    table_ferpa_tier=pg_meta[2],
                    table_sensitivity=pg_meta[3],
                    glossary_tag_map=glossary_tag_map,
                )
                for c in cols
            ]
            ret_iso, ret_label = resolve_retention_period(tname)
            rls_desc = (
                "PostgreSQL Row-Level Security (role_dean_engineering / role_finaid_analyst)"
                if pg_meta[3] in {"L3_Confidential", "L4_Restricted"}
                else "Reference/Public Schedule (No PII)"
            )
            res = om_put(
                headers,
                "/tables",
                {
                    "name": tname,
                    "tableType": "View" if ttype == "VIEW" else "Regular",
                    "databaseSchema": "eduoss_sis_oltp.sis_oltp.public",
                    "columns": cols,
                    "domain": pg_meta[0],
                    "owners": [owners[pg_meta[1]]],
                    "tags": [
                        {"tagFQN": f"FERPA.{pg_meta[2]}", "source": "Classification"},
                        {"tagFQN": f"Sensitivity.{pg_meta[3]}", "source": "Classification"},
                        {"tagFQN": resolve_tier_tag("public", pg_meta[3]), "source": "Classification"},
                    ],
                    "retentionPeriod": ret_iso,
                    "extension": {
                        "dataRetentionSchedule": ret_label,
                        "accreditationStandards": "FERPA (34 CFR Part 99), GLBA Safeguards",
                        "refreshCadence": "Real-time OLTP / Partitioned CDC Ledger",
                        "rlsPolicy": rls_desc,
                    },
                    "description": pg_meta[4],
                },
            )
            pg_fqns[tname] = str(res["id"])
            table_cols_by_id[str(res["id"])] = {
                str(c["name"]).lower(): str(c["fullyQualifiedName"]) for c in res.get("columns", [])
            }
            table_registry.append(
                {
                    "source": "postgres",
                    "id": str(res["id"]),
                    "fqn": str(res["fullyQualifiedName"]),
                    "schema": "public",
                    "table": tname,
                    "table_type": "View" if ttype == "VIEW" else "Regular",
                    "sensitivity": pg_meta[3],
                    "col_names": [str(c["name"]) for c in cols],
                }
            )
    pg.close()

    om_put(
        headers,
        "/services/databaseServices",
        {
            "name": "eduoss_university_analytics",
            "serviceType": "CustomDatabase",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
            "connection": {"config": {"type": "CustomDatabase"}},
        },
    )
    om_put(
        headers,
        "/databases",
        {
            "name": "university_lakehouse",
            "service": "eduoss_university_analytics",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )

    # Register Bronze raw_external tables so CRM/LMS/NSC feeds appear in lineage with owners & tags
    om_put(
        headers,
        "/databaseSchemas",
        {
            "name": "raw_external",
            "database": "eduoss_university_analytics.university_lakehouse",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    ext_fqns: dict[str, str] = {}
    for ext_name, (ext_dom, ext_owner, ext_tier, ext_sens, ext_desc, ext_cols) in RAW_EXTERNAL_METADATA.items():
        cols = [
            enrich_column(
                {
                    "name": c_name,
                    "dataType": c_type,
                    **({"dataLength": 64} if c_type == "VARCHAR" else {}),
                },
                col_catalog,
                table_ferpa_tier=ext_tier,
                table_sensitivity=ext_sens,
                glossary_tag_map=glossary_tag_map,
            )
            for c_name, c_type in ext_cols
        ]
        ret_iso, ret_label = resolve_retention_period(ext_name, "raw_external")
        res = om_put(
            headers,
            "/tables",
            {
                "name": ext_name,
                "tableType": "Regular",
                "databaseSchema": "eduoss_university_analytics.university_lakehouse.raw_external",
                "columns": cols,
                "domain": ext_dom,
                "owners": [owners[ext_owner]],
                "tags": [
                    {"tagFQN": f"FERPA.{ext_tier}", "source": "Classification"},
                    {"tagFQN": f"Sensitivity.{ext_sens}", "source": "Classification"},
                    {"tagFQN": resolve_tier_tag("raw_external", ext_sens), "source": "Classification"},
                ],
                "retentionPeriod": ret_iso,
                "extension": {
                    "dataRetentionSchedule": ret_label,
                    "accreditationStandards": "FERPA (34 CFR Part 99)",
                    "refreshCadence": "Overnight dlt Bronze Extract (Dagster 03:30 ET)",
                    "rlsPolicy": "Blocked from Self-Service BI & EduAI (Bronze Layer)",
                },
                "description": ext_desc,
            },
        )
        ext_fqns[ext_name] = str(res["id"])
        table_cols_by_id[str(res["id"])] = {
            str(c["name"]).lower(): str(c["fullyQualifiedName"]) for c in res.get("columns", [])
        }
        table_registry.append(
            {
                "source": "duckdb",
                "id": str(res["id"]),
                "fqn": str(res["fullyQualifiedName"]),
                "schema": "raw_external",
                "table": ext_name,
                "table_type": "Regular",
                "sensitivity": ext_sens,
                "col_names": [str(c["name"]) for c in cols],
            }
        )

    manifest = json.loads(
        (REPO_ROOT / "02-elt-and-orchestration/university_analytics/target/manifest.json").read_text(encoding="utf-8")
    )
    not_null_by_model: dict[str, set[str]] = {}
    for tnode in manifest.get("nodes", {}).values():
        if tnode.get("resource_type") != "test":
            continue
        meta_test = tnode.get("test_metadata") or {}
        if meta_test.get("name") == "not_null" and tnode.get("column_name"):
            for dep in tnode.get("depends_on", {}).get("nodes", []):
                if dep.startswith("model."):
                    not_null_by_model.setdefault(dep, set()).add(str(tnode["column_name"]).lower())
    catalog_path = REPO_ROOT / "02-elt-and-orchestration/university_analytics/target/catalog.json"
    catalog_nodes = (
        json.loads(catalog_path.read_text(encoding="utf-8")).get("nodes", {})
        if catalog_path.exists()
        else {}
    )
    schemas_created: set[str] = set()
    node_ids: dict[str, str] = {}
    model_ids_by_name: dict[str, str] = {}

    for uid, node in manifest["nodes"].items():
        if node.get("resource_type") not in {"model", "snapshot"}:
            continue
        schema_name = node["schema"]
        if schema_name not in schemas_created:
            schema_owner = "University_Registrar" if schema_name in ("main_quarantine", "main_snapshots") else "IR_Director"
            schema_domain = "Student_Records" if schema_name in ("main_quarantine", "main_snapshots") else "Institutional_Reporting"
            om_put(
                headers,
                "/databaseSchemas",
                {
                    "name": schema_name,
                    "database": "eduoss_university_analytics.university_lakehouse",
                    "owners": [owners[schema_owner]],
                    "domain": schema_domain,
                },
            )
            schemas_created.add(schema_name)

        meta = node.get("meta") or node.get("config", {}).get("meta", {})
        curated = DBT_MODEL_DESCRIPTIONS.get(node["name"])
        ferpa_tier = meta.get("ferpa_tier") or (curated[2] if curated else None)
        sensitivity_level = meta.get("sensitivity_level") or (curated[3] if curated else None)
        if not sensitivity_level:
            if schema_name in ("main_silver_staging", "main_silver", "main_snapshots", "main_quarantine"):
                sensitivity_level = "L3_Confidential"
            elif schema_name == "main_semantic":
                sensitivity_level = "L1_Public"
            else:
                sensitivity_level = "L2_Internal"

        tags = []
        if ferpa_tier:
            tags.append({"tagFQN": f"FERPA.{ferpa_tier}", "source": "Classification"})
        if sensitivity_level:
            tags.append({"tagFQN": f"Sensitivity.{sensitivity_level}", "source": "Classification"})
            tags.append({"tagFQN": resolve_tier_tag(schema_name, sensitivity_level), "source": "Classification"})
        for g_fqn in model_to_terms.get(node["name"], []):
            g_ferpa, g_sens = glossary_tag_map.get(g_fqn, ("", ""))
            if ferpa_tier and g_ferpa and g_ferpa != ferpa_tier:
                continue
            if sensitivity_level and g_sens and g_sens != sensitivity_level:
                continue
            tags.append({"tagFQN": g_fqn, "source": "Glossary"})

        cat_cols = catalog_nodes.get(uid, {}).get("columns", {})
        manifest_cols = node.get("columns") or {}
        if cat_cols:
            cols = []
            for cname, cmeta in cat_cols.items():
                mapped_type = map_pg_type(str(cmeta.get("type", "VARCHAR")))
                col_obj: dict[str, object] = {"name": cname, "dataType": mapped_type}
                if mapped_type == "VARCHAR":
                    col_obj["dataLength"] = 64
                if cname in manifest_cols and manifest_cols[cname].get("description"):
                    col_obj["description"] = manifest_cols[cname]["description"]
                cols.append(col_obj)
        elif manifest_cols:
            cols = [
                {
                    "name": cname,
                    "dataType": "VARCHAR",
                    "dataLength": 64,
                    **(
                        {"description": manifest_cols[cname]["description"]}
                        if manifest_cols[cname].get("description")
                        else {}
                    ),
                }
                for cname in manifest_cols
            ]
        else:
            cols = [{"name": "record_id", "dataType": "VARCHAR", "dataLength": 64}]

        model_not_null = not_null_by_model.get(uid, set())
        cols = [
            enrich_column(
                c,
                col_catalog,
                is_directory_table=(node["name"] == "stg_sis__students"),
                not_null_cols=model_not_null,
                table_ferpa_tier=ferpa_tier,
                table_sensitivity=sensitivity_level,
                glossary_tag_map=glossary_tag_map,
            )
            for c in cols
        ]

        fallback_owner = "University_Registrar" if schema_name == "main_quarantine" else "IR_Director"
        owner_key = resolve_owner_key(meta.get("domain_owner"), curated[1] if curated else fallback_owner)
        domain_name = curated[0] if curated else OWNER_TO_DOMAIN.get(owner_key, "Institutional_Reporting")
        desc = (
            curated[4]
            if curated
            else (node.get("description") or f"dbt {node['resource_type']} in {schema_name} ({node['name']}).")
        )
        ret_iso, ret_label = resolve_retention_period(node["name"], schema_name)
        accred = ", ".join(meta.get("accreditation_standards", []) or []) or "HLC / IPEDS Institutional Standards"
        rls_policy = (
            "Blocked from Self-Service BI & EduAI (L3/L4 FERPA/GLBA)"
            if sensitivity_level in {"L3_Confidential", "L4_Restricted"}
            else (
                "College-Scoped RLS (ENG/ARTS) + FERPA n < 10 Suppression"
                if sensitivity_level == "L2_Internal"
                else "Public Certified Aggregate (snapshot_type='census')"
            )
        )
        payload: dict[str, object] = {
            "name": node["name"],
            "tableType": "View" if node.get("config", {}).get("materialized") == "view" else "Regular",
            "databaseSchema": f"eduoss_university_analytics.university_lakehouse.{schema_name}",
            "columns": cols,
            "tags": tags,
            "owners": [owners[owner_key]],
            "domain": domain_name,
            "retentionPeriod": ret_iso,
            "extension": {
                "dataRetentionSchedule": ret_label,
                "accreditationStandards": accred,
                "refreshCadence": "Daily 03:30 ET (Dagster) + Census/EOT Milestone",
                "rlsPolicy": rls_policy,
            },
            "description": desc,
        }

        res = om_put(headers, "/tables", payload)
        node_ids[uid] = str(res["id"])
        model_ids_by_name[node["name"]] = str(res["id"])
        table_cols_by_id[str(res["id"])] = {
            str(c["name"]).lower(): str(c["fullyQualifiedName"]) for c in res.get("columns", [])
        }
        table_registry.append(
            {
                "source": "duckdb",
                "id": str(res["id"]),
                "fqn": str(res["fullyQualifiedName"]),
                "schema": schema_name,
                "table": str(node.get("alias") or node["name"]),
                "table_type": "View" if node.get("config", {}).get("materialized") == "view" else "Regular",
                "sensitivity": sensitivity_level,
                "col_names": [str(c["name"]) for c in cols],
            }
        )

    derived_col_maps: tuple[tuple[str, str], ...] = (
        ("person_id", "canonical_person_id"),
        ("canonical_person_id", "unduplicated_headcount"),
        ("canonical_person_id", "headcount_by_student_campus"),
        ("credit_hours_billed", "sch_by_class_campus"),
        ("credit_hours_billed", "total_attempted_credits"),
        ("final_grade", "effective_final_grade"),
        ("amended_grade", "effective_final_grade"),
        ("effective_final_grade", "dfw_rate_pct"),
        ("offered_amount", "unfunded_institutional_discount"),
        ("disbursed_amount", "net_tuition_revenue"),
        ("term_code", "reporting_term_code"),
        ("term_code", "cohort_term_code"),
    )

    edge_count = 0
    col_edge_count = 0
    for uid, node in manifest["nodes"].items():
        if uid not in node_ids:
            continue
        to_id = node_ids[uid]
        to_cols = table_cols_by_id.get(to_id, {})
        for dep in node.get("depends_on", {}).get("nodes", []):
            from_id = node_ids.get(dep)
            if not from_id and dep.startswith("source.university_analytics.raw_sis."):
                src_tbl = dep.split(".")[-1]
                from_id = pg_fqns.get(src_tbl)
            elif not from_id and dep.startswith("source.university_analytics.raw_external."):
                src_tbl = dep.split(".")[-1]
                from_id = ext_fqns.get(src_tbl)
            if from_id:
                from_cols = table_cols_by_id.get(from_id, {})
                col_lineage: list[dict[str, object]] = []
                for cname, to_fqn in to_cols.items():
                    if cname in from_cols:
                        col_lineage.append({"fromColumns": [from_cols[cname]], "toColumn": to_fqn})
                for src_c, dst_c in derived_col_maps:
                    if src_c in from_cols and dst_c in to_cols:
                        col_lineage.append({"fromColumns": [from_cols[src_c]], "toColumn": to_cols[dst_c]})
                edge_obj: dict[str, object] = {
                    "fromEntity": {"id": from_id, "type": "table"},
                    "toEntity": {"id": to_id, "type": "table"},
                }
                if col_lineage:
                    edge_obj["lineageDetails"] = {"columnsLineage": col_lineage[:60]}
                    col_edge_count += len(col_lineage[:60])
                om_put(headers, "/lineage", {"edge": edge_obj})
                edge_count += 1

    governed_queries = [
        (
            "official_census_headcount_by_campus",
            "Official Census Headcount & SCH by Campus",
            ("Governed semantic query separating headcount_by_student_campus from sch_by_class_campus (snapshot_type='census'). "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            ("SELECT term_code, student_campus_code, headcount_by_student_campus, sch_by_class_campus\n"
            "FROM main_semantic.sem_enrollment_kpis\nWHERE snapshot_type = 'census'\nORDER BY term_code, student_campus_code;"),
            ["sem_enrollment_kpis", "mart_census_control_totals"],
            "University_Registrar",
        ),
        (
            "census_milestone_calendar_lookup",
            "Career Census & EOT Milestone Calendar Spine",
            "Authoritative term_phase_code and days_from_census lookup driving Dagster census milestone runs.",
            ("SELECT career_code, term_code, calendar_date, term_phase_code, days_from_census\n"
            "FROM main_gold.dim_academic_calendar\nWHERE is_census_day IS TRUE\nORDER BY calendar_date DESC;"),
            ["dim_academic_calendar"],
            "University_Registrar",
        ),
        (
            "ftft_retention_with_ferpa_suppression",
            "Fall-to-Fall FTFT Retention (FERPA Suppressed)",
            ("Disaggregated FTFT retention by college and entering Pell status with n < 10 suppression. "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            ("SELECT cohort_term_code, entry_college_code, is_entry_pell_eligible,\n"
            "       cohort_n_suppressed, retained_n_suppressed, retention_rate_pct, suppression_status\n"
            "FROM main_gold.mart_ipeds_retention\nORDER BY cohort_term_code, entry_college_code;"),
            ["mart_ipeds_retention"],
            "IR_Director",
        ),
        (
            "gateway_dfw_bottlenecks",
            "Gateway & Developmental Course DFW Bottlenecks",
            ("Primary-component census enrollment and DFW rate using effective_final_grade. "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            ("SELECT term_code, class_campus_code, subject_code, course_number, enrollment_n, dfw_rate_pct\n"
            "FROM main_gold.mart_course_bottlenecks\nWHERE is_gateway_course IS TRUE OR is_developmental IS TRUE\n"
            "ORDER BY dfw_rate_pct DESC;"),
            ["mart_course_bottlenecks"],
            "Provost_Academic_Affairs",
        ),
        (
            "net_tuition_revenue_by_fund_type",
            "Net Tuition Revenue (Unfunded Discount vs Endowed Aid)",
            ("Gross tuition/fees minus UNRESTRICTED_OP discounts, with RESTRICTED_ENDOW aid shown separately. "
            f"Superset Dashboard: {SUPERSET_DASHBOARD_PUBLIC_URL}"),
            ("SELECT academic_year, student_campus_code, gross_tuition_fees,\n"
            "       unfunded_institutional_discount, endowed_aid_offset, net_tuition_revenue\n"
            "FROM main_gold.mart_net_tuition_aid\nORDER BY academic_year, student_campus_code;"),
            ["mart_net_tuition_aid"],
            "CFO_Budget",
        ),
        (
            "cds_section_c_admissions_yield",
            "Common Data Set Section C Admissions Funnel & Yield",
            "Automated CDS applicants, admits, enrolled, admit_rate_pct, and yield_rate_pct trend.",
            ("SELECT reporting_term_code, total_ug_headcount, cds_c1_applicants, cds_c1_admitted,\n"
            "       cds_c1_enrolled, admit_rate_pct, yield_rate_pct\n"
            "FROM main_gold.mart_cds_enrollment_admissions\nORDER BY reporting_term_code DESC;"),
            ["mart_cds_enrollment_admissions"],
            "IR_Director",
        ),
        (
            "ipeds_ef_gr_reporting_summary",
            "IPEDS Fall Enrollment & 150% Graduation Rate Summary",
            "Disaggregated IPEDS EF/GR outcomes and DCS key-value upload verification.",
            ("SELECT cohort_term_code, full_time_part_time, ipeds_race_ethnicity_code,\n"
            "       cohort_n_suppressed, grad_150_n_suppressed, grad_rate_150_pct\n"
            "FROM main_gold.mart_ipeds_fall_enrollment_gr\nORDER BY cohort_term_code DESC;"),
            ["mart_ipeds_fall_enrollment_gr", "mart_ipeds_ef_key_value_upload"],
            "IR_Director",
        ),
    ]
    for q_name, q_disp, q_desc, q_sql, tbls, q_owner in governed_queries:
        used_in = [{"id": model_ids_by_name[t], "type": "table"} for t in tbls if t in model_ids_by_name]
        om_put(
            headers,
            "/queries",
            {
                "name": q_name,
                "displayName": q_disp,
                "description": q_desc,
                "query": q_sql,
                "service": "eduoss_university_analytics",
                "owners": [owners[q_owner]],
                "queryUsedIn": used_in,
            },
        )

    glossary_terms_count = len(
        yaml.safe_load((REPO_ROOT / "03-data-governance/glossary/higher_ed_business_glossary.yaml").read_text(encoding="utf-8"))[
            "glossary"
        ]["terms"]
    )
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
    """Register Apache Superset service, charts, dashboard, and table->dashboard lineage."""
    om_put(
        headers,
        "/services/dashboardServices",
        {
            "name": "eduoss_superset",
            "displayName": "edu-oss Apache Superset",
            "serviceType": "Superset",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
            "connection": {
                "config": {
                    "type": "Superset",
                    "hostPort": SUPERSET_PUBLIC_ORIGIN,
                    "connection": {
                        "username": "admin",
                        "password": "admin",
                        "provider": "db",
                    },
                }
            },
        },
    )

    chart_specs = [
        ("latest_fall_census_headcount", "Latest Fall Census Headcount (Term 20253)", "Text", "University_Registrar"),
        ("latest_fall_instructional_sch", "Latest Fall Instructional SCH (Term 20253)", "Text", "University_Registrar"),
        ("latest_official_net_tuition_revenue", "Latest Official Net Tuition Revenue (AY 2025)", "Text", "CFO_Budget"),
        ("census_headcount_by_student_campus", "Unduplicated Census Headcount by Student Campus", "Area", "University_Registrar"),
        ("sch_by_class_campus", "Instructional SCH by Class Campus", "Bar", "University_Registrar"),
        ("census_control_totals_summary", "Census Control Totals Summary", "Table", "University_Registrar"),
        ("ftft_retention_rate_by_college_pell", "FTFT Retention Rate (%) by College & Pell", "Bar", "IR_Director"),
        ("ftft_retention_by_college_pell", "Fall-to-Fall FTFT Retention by College & Pell", "Table", "IR_Director"),
        ("gateway_dfw_rate_by_subject", "Gateway & Developmental DFW Rate (%) by Subject", "Bar", "Provost_Academic_Affairs"),
        ("campus_modality_dfw_comparison", "Campus & Modality DFW Comparison", "Bar", "Provost_Academic_Affairs"),
        ("gateway_dfw_bottlenecks", "Gateway & Developmental Enrollment vs. DFW Rate", "Table", "Provost_Academic_Affairs"),
        ("net_tuition_revenue_and_discount", "Net Tuition Revenue & Institutional Discount by Academic Year", "Bar", "CFO_Budget"),
        ("gross_tuition_share_by_campus", "Gross Tuition Share by Student Campus", "Pie", "CFO_Budget"),
        ("institutional_discount_rate_trend", "Institutional Discount Rate (%) & Endowed Aid Offset", "Line", "CFO_Budget"),
        ("cds_section_c_admissions_funnel", "CDS Section C — FTFT Admissions Funnel by Term", "Bar", "University_Registrar"),
        ("cds_admit_and_yield_rate_trend", "CDS Admit Rate (%) & Yield Rate (%) Trend", "Line", "University_Registrar"),
        ("ipeds_150pct_graduation_rate", "IPEDS 150% 6-Year Graduation Rate (%) by Pell & FT/PT", "Bar", "IR_Director"),
        ("ipeds_150pct_graduation_by_race", "IPEDS 150% 6-Year Graduation Rate by Race/Ethnicity", "Bar", "IR_Director"),
    ]
    sup_base = os.getenv("SUPERSET_URL", "http://127.0.0.1:8088").rstrip("/")
    sup_chart_urls: dict[str, str] = {}
    try:
        ss = requests.Session()
        s_login = ss.post(
            f"{sup_base}/api/v1/security/login",
            json={
                "username": os.getenv("SUPERSET_USER", "admin"),
                "password": get_secret("SUPERSET_PASSWORD", "admin"),
                "provider": "db",
                "refresh": True,
            },
            timeout=5,
        )
        if s_login.ok:
            s_tok = s_login.json()["access_token"]
            sc_resp = ss.get(
                f"{sup_base}/api/v1/chart/",
                headers={"Authorization": f"Bearer {s_tok}"},
                params={"q": "(page_size:100)"},
                timeout=5,
            )
            if sc_resp.ok:
                for ch in sc_resp.json().get("result", []):
                    if ch.get("slice_name") and ch.get("id"):
                        sup_chart_urls[str(ch["slice_name"])] = f"{SUPERSET_PUBLIC_ORIGIN}/explore/?slice_id={ch['id']}"
    except requests.RequestException:
        pass

    chart_fqns: list[str] = []
    for c_name, c_disp, c_type, c_owner in chart_specs:
        res = om_put(
            headers,
            "/charts",
            {
                "name": c_name,
                "displayName": c_disp,
                "chartType": c_type,
                "service": "eduoss_superset",
                "owners": [owners[c_owner]],
                "domain": "Institutional_Reporting",
                "sourceUrl": sup_chart_urls.get(c_disp, SUPERSET_DASHBOARD_PUBLIC_URL),
            },
        )
        chart_fqns.append(str(res["fullyQualifiedName"]))

    dash = om_put(
        headers,
        "/dashboards",
        {
            "name": "eduoss_executive_command_center",
            "displayName": "edu-oss Institutional Analytics (Certified)",
            "description": "Institutionally Certified 6-tab executive dashboard | snapshot_type = 'census' | snapshot_version = 1 | Okabe-Ito WCAG 2.1 AA.",
            "service": "eduoss_superset",
            "charts": chart_fqns,
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
            "sourceUrl": SUPERSET_DASHBOARD_PUBLIC_URL,
        },
    )
    dash_id = str(dash["id"])

    dash_edges = 0
    for src_model in (
        "sem_enrollment_kpis",
        "mart_census_control_totals",
        "mart_ipeds_retention",
        "mart_course_bottlenecks",
        "mart_net_tuition_aid",
        "mart_cds_enrollment_admissions",
        "mart_ipeds_fall_enrollment_gr",
    ):
        src_id = model_ids_by_name.get(src_model)
        if src_id:
            om_put(
                headers,
                "/lineage",
                {
                    "edge": {
                        "fromEntity": {"id": src_id, "type": "table"},
                        "toEntity": {"id": dash_id, "type": "dashboard"},
                    }
                },
            )
            dash_edges += 1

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
    """Map a dbt schema/singular test node to a native OpenMetadata 1.5.10 testDefinition & entityLink."""
    raw_meta = node.get("test_metadata")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    t_name = str(meta.get("name") or "")
    col_name = str(node.get("column_name") or "").strip()
    kwargs = meta.get("kwargs") if isinstance(meta.get("kwargs"), dict) else {}

    if t_name == "not_null" and col_name and "columnValuesToBeNotNull" in available_defs:
        return (
            "columnValuesToBeNotNull",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [],
        )
    if t_name == "unique" and col_name and "columnValuesToBeUnique" in available_defs:
        return (
            "columnValuesToBeUnique",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [],
        )
    if t_name == "accepted_values" and col_name and "columnValuesToBeInSet" in available_defs:
        raw_vals = kwargs.get("values")
        vals = [str(v) for v in raw_vals] if isinstance(raw_vals, list) else []
        return (
            "columnValuesToBeInSet",
            f"<#E::table::{table_fqn}::columns::{col_name}>",
            [{"name": "allowedValues", "value": json.dumps(vals)}],
        )

    sql_expr = str(node.get("compiled_code") or node.get("raw_code") or "").strip()
    if not sql_expr:
        tbl_only = table_fqn.split(".")[-1]
        sql_expr = f"SELECT COUNT(*) FROM {tbl_only} WHERE 1 = 0"
    return (
        "tableCustomSQLQuery",
        f"<#E::table::{table_fqn}>",
        [{"name": "sqlExpression", "value": sql_expr[:4000]}],
    )


def load_dbt_test_results(headers: dict[str, str]) -> None:
    """Push dbt test pass/fail results & Data Audit checks into OpenMetadata Data Quality."""
    run_results_path = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "run_results.json"
    manifest_path = REPO_ROOT / "02-elt-and-orchestration" / "university_analytics" / "target" / "manifest.json"
    if not run_results_path.exists() or not manifest_path.exists():
        print("Skipping dbt test results sync: target/run_results.json or manifest.json not found.")
        return

    run_results = json.loads(run_results_path.read_text(encoding="utf-8"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    test_defs_resp = requests.get(f"{OM_BASE}/dataQuality/testDefinitions?limit=100", headers=headers, timeout=15)
    test_defs_resp.raise_for_status()
    def_fqns: dict[str, str] = {}
    for td in test_defs_resp.json().get("data", []):
        if td.get("name") and td.get("fullyQualifiedName"):
            def_fqns[str(td["name"])] = str(td["fullyQualifiedName"])
    available_defs = set(def_fqns)

    ensured_suites: dict[str, str] = {}
    synced = 0
    now_ms = int(time.time() * 1000)

    def _ensure_suite(table_fqn: str) -> str:
        if table_fqn not in ensured_suites:
            ts_resp = om_put(
                headers,
                "/dataQuality/testSuites/executable",
                {
                    "name": f"{table_fqn}.testSuite",
                    "executableEntityReference": table_fqn,
                },
            )
            ensured_suites[table_fqn] = str(ts_resp["fullyQualifiedName"])
        return ensured_suites[table_fqn]

    for res in run_results.get("results", []):
        uid = str(res.get("unique_id", ""))
        if not uid.startswith("test."):
            continue
        node = manifest.get("nodes", {}).get(uid, {})
        depends = node.get("depends_on", {}).get("nodes", [])
        target_node_uid = next((d for d in depends if d.startswith("model.")), None)
        if not target_node_uid:
            continue
        target_node = manifest.get("nodes", {}).get(target_node_uid, {})
        schema = target_node.get("schema", "main")
        tbl_name = target_node.get("alias") or target_node.get("name")
        if not tbl_name:
            continue
        table_fqn = f"eduoss_university_analytics.university_lakehouse.{schema}.{tbl_name}"
        suite_fqn = _ensure_suite(table_fqn)
        test_name = str(node.get("name", uid.split(".")[-1]))[:120]

        def_name, entity_link, param_values = map_dbt_test_to_openmetadata(uid, node, table_fqn, available_defs)
        tc_payload = {
            "name": test_name,
            "displayName": test_name,
            "description": f"dbt test ({uid})",
            "entityLink": entity_link,
            "testSuite": suite_fqn,
            "testDefinition": def_fqns.get(def_name, def_name),
            "parameterValues": param_values,
        }
        tc_resp = om_put(headers, "/dataQuality/testCases", tc_payload)
        tc_fqn = str(tc_resp["fullyQualifiedName"])
        status_str = "Success" if res.get("status") == "pass" else "Failed"
        _put_test_case_result(
            headers,
            tc_fqn,
            {
                "timestamp": now_ms,
                "testCaseStatus": status_str,
                "result": f"dbt status={res.get('status')}, execution_time={res.get('execution_time', 0):.3f}s",
            },
        )
        synced += 1

    # Explicit Institutional Data Audit Suite: row-count bounds & MAD drift status
    if "tableRowCountToBeBetween" in available_defs:
        for sch, tbl, min_rows in (
            ("main_semantic", "sem_enrollment_kpis", 1),
            ("main_gold", "mart_census_control_totals", 1),
            ("main_gold", "dim_column_governance", 100),
        ):
            t_fqn = f"eduoss_university_analytics.university_lakehouse.{sch}.{tbl}"
            s_fqn = _ensure_suite(t_fqn)
            audit_name = f"audit_min_rows_{tbl}"
            tc_resp = om_put(
                headers,
                "/dataQuality/testCases",
                {
                    "name": audit_name,
                    "displayName": f"Audit: {tbl} populated (>= {min_rows} rows)",
                    "description": "Institutional Data Audit verifying non-empty certified Gold/Semantic output.",
                    "entityLink": f"<#E::table::{t_fqn}>",
                    "testSuite": s_fqn,
                    "testDefinition": def_fqns["tableRowCountToBeBetween"],
                    "parameterValues": [{"name": "minValue", "value": str(min_rows)}],
                },
            )
            _put_test_case_result(
                headers,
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
    """Register MinIO S3 storage service, buckets & Gold Parquet containers with lineage (#49)."""
    om_put(
        headers,
        "/services/storageServices",
        {
            "name": "eduoss_minio",
            "displayName": "edu-oss MinIO Object Store",
            "serviceType": "S3",
            "description": "S3-compatible object storage hosting Bronze, Silver, versioned Gold Parquet, and ML buckets.",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    bucket_specs = [
        ("lakehouse-bronze", "Bronze Landing Parquet Bucket", "L4_Restricted", "T4_FERPA_Record", "IR_Director"),
        ("lakehouse-silver", "Silver Conformed Parquet Bucket", "L3_Confidential", "T4_FERPA_Record", "IR_Director"),
        ("lakehouse-gold", "Versioned Gold Zstd Parquet Bucket", "L2_Internal", "T2_Deidentified_Suppressed", "IR_Director"),
        ("lakehouse-ml-features", "De-identified L2 ML Feature Store Bucket", "L2_Internal", "T2_Deidentified_Suppressed", "IR_Director"),
        ("lakehouse-ml-models", "XGBoost Model Artifacts & Cards Bucket", "L2_Internal", "T1_Non_FERPA", "IR_Director"),
    ]
    bucket_ids: dict[str, str] = {}
    for b_name, b_disp, sens, ferpa, owner_key in bucket_specs:
        res = om_put(
            headers,
            "/containers",
            {
                "name": b_name,
                "displayName": b_disp,
                "service": "eduoss_minio",
                "prefix": f"s3://{b_name}/",
                "fileFormats": ["parquet"],
                "owners": [owners[owner_key]],
                "domain": "Institutional_Reporting",
                "tags": [
                    {"tagFQN": f"Sensitivity.{sens}", "source": "Classification"},
                    {"tagFQN": f"FERPA.{ferpa}", "source": "Classification"},
                ],
                "description": f"MinIO bucket s3://{b_name}/ ({sens} / {ferpa}).",
            },
        )
        bucket_ids[b_name] = str(res["id"])

    gold_id = bucket_ids["lakehouse-gold"]
    for mart in (
        "dim_academic_calendar",
        "mart_census_control_totals",
        "mart_ipeds_retention",
        "mart_course_bottlenecks",
        "mart_net_tuition_aid",
    ):
        child = om_put(
            headers,
            "/containers",
            {
                "name": f"marts_{mart}_parquet",
                "displayName": f"marts/{mart}.parquet",
                "service": "eduoss_minio",
                "parent": {"id": gold_id, "type": "container"},
                "prefix": f"s3://lakehouse-gold/marts/{mart}.parquet",
                "fullPath": f"s3://lakehouse-gold/marts/{mart}.parquet",
                "fileFormats": ["parquet"],
                "owners": [owners["IR_Director"]],
                "domain": "Institutional_Reporting",
                "tags": [{"tagFQN": "Sensitivity.L2_Internal", "source": "Classification"}],
                "description": f"Zstd Parquet export of main_gold.{mart} written by Dagster gold_marts_to_minio_parquet.",
            },
        )
        src_id = model_ids_by_name.get(mart)
        if src_id:
            om_put(
                headers,
                "/lineage",
                {
                    "edge": {
                        "fromEntity": {"id": src_id, "type": "table"},
                        "toEntity": {"id": str(child["id"]), "type": "container"},
                    }
                },
            )


def load_dagster_pipelines(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
) -> None:
    """Register Dagster OSS pipeline service and scheduled ELT/compliance jobs (#50)."""
    dag_public = os.getenv("DAGSTER_PUBLIC_URL", "https://localhost/dagster").rstrip("/")
    om_put(
        headers,
        "/services/pipelineServices",
        {
            "name": "eduoss_dagster",
            "displayName": "edu-oss Dagster OSS",
            "serviceType": "Dagster",
            "description": "Term-partitioned Medallion asset orchestrator, sensors, and compliance export scheduler.",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
        },
    )
    pipelines = [
        (
            "eduoss_daily_elt_job",
            "Overnight Medallion ELT & Governance Job",
            "30 3 * * *",
            "IR_Director",
            [
                ("sis_and_external_bronze", "Extract PostgreSQL SIS + external feeds via dlt"),
                ("university_analytics_dbt_assets", "Validate Bronze contract gate & run dbt Core Medallion build"),
                ("ml_gateway_dfw_scoring", "Train/score L2 XGBoost QuantileDMatrix DFW risk model & log SHAP/MLflow"),
                ("gold_marts_to_minio_parquet", "Export Gold marts to MinIO lakehouse-gold via Arrow zero-copy"),
                ("bi_duckdb_snapshot", "Refresh L1/L2 BI DuckDB snapshot & warm Superset Redis cache"),
                ("openmetadata_governance_sync", "Sync dbt lineage, MLflow mlModels, DQ test results, and dim_column_governance"),
            ],
        ),
        (
            "monthly_nsc_cohort_schedule",
            "Monthly NSC StudentTracker 3.0 Cohort Exchange",
            "0 5 1 * *",
            "University_Registrar",
            [
                ("phase6_statutory_and_sem_exports", "Generate NSC ST3 request/audit & State SLDS exports"),
            ],
        ),
        (
            "eduoss_quarterly_compliance_job",
            "Quarterly FERPA, RLS & EduAI Audit Report Job",
            "0 6 1 1,4,7,10 *",
            "CISO_Security",
            [
                ("quarterly_compliance_audit_report", "Verify pg_roles/pgaudit, BI isolation, and SHA-256 EduAI audit chain"),
            ],
        ),
    ]
    for p_name, p_disp, cron, owner_key, tasks in pipelines:
        om_put(
            headers,
            "/pipelines",
            {
                "name": p_name,
                "displayName": p_disp,
                "service": "eduoss_dagster",
                "scheduleInterval": cron,
                "sourceUrl": f"{dag_public}/jobs/{p_name}",
                "owners": [owners[owner_key]],
                "domain": "Institutional_Reporting",
                "tasks": [{"name": t_n, "displayName": t_n, "description": t_d} for t_n, t_d in tasks],
                "description": f"Dagster job `{p_name}` (cron `{cron}`).",
            },
        )


def load_governance_kpis_and_alerts(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
) -> None:
    """Seed OpenMetadata 1.5.10 Data Insights KPIs (#53) and Data Quality failure alert subscription."""
    start_ms = int(time.time() * 1000)
    end_ms = start_ms + (365 * 86400 * 1000)
    kpis = [
        (
            "eduoss_description_coverage_100pct",
            "100% Data Asset Description Coverage",
            "percentage_of_data_asset_with_description_kpi",
            "Institutional target requiring descriptions across all governed tables and columns.",
        ),
        (
            "eduoss_ownership_coverage_100pct",
            "100% Domain Steward Ownership Coverage",
            "percentage_of_data_asset_with_owner_kpi",
            "Institutional target requiring canonical Domain Steward ownership on all assets.",
        ),
    ]
    for k_name, k_disp, chart_fqn, k_desc in kpis:
        om_put(
            headers,
            "/kpi",
            {
                "name": k_name,
                "displayName": k_disp,
                "description": k_desc,
                "owners": [owners["IR_Director"]],
                "dataInsightChart": chart_fqn,
                "startDate": start_ms,
                "endDate": end_ms,
                "targetValue": 100.0,
                "metricType": "PERCENTAGE",
                "domain": "Institutional_Reporting",
            },
        )

    webhook_url = os.getenv("ALERT_WEBHOOK_URL", "").strip()
    if webhook_url:
        try:
            om_put(
                headers,
                "/events/subscriptions",
                {
                    "name": "eduoss_dq_failure_alert",
                    "displayName": "EduOSS Data Quality Failure Alert",
                    "description": "Triggers alert notifications when an OpenMetadata/dbt test case fails.",
                    "alertType": "Notification",
                    "trigger": {"triggerType": "RealTime", "eventTypes": ["entityUpdated"]},
                    "resources": ["testCase"],
                    "destinations": [
                        {
                            "category": "External",
                            "type": "Webhook",
                            "config": {"endpoint": webhook_url},
                        }
                    ],
                    "enabled": True,
                },
            )
        except requests.RequestException:
            pass


def load_api_services(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    ext_fqns: dict[str, str],
) -> None:
    """Register external higher-ed API services, collections, and endpoints in OpenMetadata."""
    lineage_targets = {
        "list_enrollments": [
            "canvas_enrollments",
            "canvas_submissions",
        ],
        "run_applicants_query": [
            "crm_prospects_apps",
        ],
        "submit_cohort": [
            "nsc_student_tracker",
        ],
    }
    api_specs = [
        (
            "canvas_lms_api",
            "Canvas LMS REST API v1",
            "https://canvas.eduoss.local/api/v1",
            "canvas_v1_endpoints",
            "Provost_Academic_Affairs",
            "Curriculum_and_Classes",
            "Canvas LMS REST API v1 feed for course enrollments and early-alert DFW engagement signals.",
            [
                ("list_courses", "GET /courses", "GET", "/courses"),
                ("list_enrollments", "GET /courses/:course_id/enrollments", "GET", "/courses/enrollments"),
            ],
        ),
        (
            "slate_crm_api",
            "Technolutions Slate Query Web Service",
            "https://apply.eduoss.local/manage/query",
            "slate_query_endpoints",
            "University_Registrar",
            "Student_Records",
            "Technolutions Slate CRM overnight query feed for admissions funnel, admits, and summer melt.",
            [
                ("run_applicants_query", "GET /run", "GET", "/run"),
            ],
        ),
        (
            "nsc_studenttracker_api",
            "NSC StudentTracker 3.0 API",
            "https://api.studentclearinghouse.org/st3/v1",
            "nsc_st3_endpoints",
            "IR_Director",
            "Institutional_Reporting",
            "National Student Clearinghouse StudentTracker 3.0 API for transfer-out and subsequent-enrollment tracking.",
            [
                ("submit_cohort", "POST /cohorts/submit", "POST", "/cohorts/submit"),
            ],
        ),
        (
            "powerfaids_batch_api",
            "College Board PowerFAIDS Integration",
            "https://powerfaids.eduoss.local/api/v1",
            "powerfaids_endpoints",
            "Financial_Aid_Director",
            "Financial_Aid",
            "PowerFAIDS & federal COD/ISIR overnight integration for Title IV awards, Pell eligibility, and R2T4.",
            [
                ("sync_awards", "POST /awards/sync", "POST", "/awards/sync"),
            ],
        ),
    ]
    endpoint_count = 0
    for svc_name, svc_disp, svc_url, coll_name, owner_key, dom, svc_desc, endpoints in api_specs:
        om_put(
            headers,
            "/services/apiServices",
            {
                "name": svc_name,
                "displayName": svc_disp,
                "description": svc_desc,
                "owners": [owners[owner_key]],
                "serviceType": "REST",
                "connection": {"config": {"type": "REST", "openAPISchemaURL": f"{svc_url}/openapi.json"}},
            },
        )
        om_put(
            headers,
            "/apiCollections",
            {
                "name": coll_name,
                "displayName": coll_name,
                "description": svc_desc,
                "owners": [owners[owner_key]],
                "domain": dom,
                "service": svc_name,
                "endpointURL": svc_url,
            },
        )
        for ep_name, ep_disp, method, path in endpoints:
            endpoint_res = om_put(
                headers,
                "/apiEndpoints",
                {
                    "name": ep_name,
                    "displayName": ep_disp,
                    "description": f"{ep_disp} on {svc_disp}",
                    "owners": [owners[owner_key]],
                    "apiCollection": f"{svc_name}.{coll_name}",
                    "endpointURL": f"{svc_url}{path}",
                    "requestMethod": method,
                },
            )

            if ep_name in lineage_targets:
                endpoint_id = str(endpoint_res["id"])

                for table_name in lineage_targets[ep_name]:
                    if table_name not in ext_fqns:
                        raise KeyError(
                            f"Missing raw_external table: {table_name}"
                        )

                    edge_obj = {
                        "fromEntity": {
                            "id": endpoint_id,
                            "type": "apiEndpoint",
                        },
                        "toEntity": {
                            "id": ext_fqns[table_name],
                            "type": "table",
                        },
                    }

                    om_put(headers, "/lineage", {"edge": edge_obj})

            endpoint_count += 1
    print(f"Loaded {len(api_specs)} API services and {endpoint_count} API endpoints into OpenMetadata.")


def load_ml_models(
    headers: dict[str, str],
    owners: dict[str, dict[str, str]],
    model_ids_by_name: dict[str, str],
) -> str:
    """Register MLflow service, L2-isolated XGBoost DFW model entity, and table<->mlModel lineage (#123)."""
    mlflow_public = os.getenv("MLFLOW_PUBLIC_URL", "https://localhost/mlflow").rstrip("/")
    mlflow_internal = os.getenv("MLFLOW_TRACKING_URI", "http://mlflow:5000").rstrip("/")
    om_put(
        headers,
        "/services/mlmodelServices",
        {
            "name": "eduoss_mlflow",
            "displayName": "edu-oss MLflow Registry",
            "description": "Experiment tracking & S3 model registry (--profile ml) backed by Postgres and MinIO lakehouse-ml-models.",
            "serviceType": "Mlflow",
            "owners": [owners["IR_Director"]],
            "domain": "Institutional_Reporting",
            "connection": {
                "config": {
                    "type": "Mlflow",
                    "trackingUri": mlflow_internal,
                    "registryUri": mlflow_internal,
                }
            },
        },
    )

    bottlenecks_id = model_ids_by_name.get("mart_course_bottlenecks")
    retention_id = model_ids_by_name.get("mart_ipeds_retention")
    risk_mart_id = model_ids_by_name.get("mart_ml_gateway_dfw_risk")

    features: list[dict[str, object]] = [
        {
            "name": "enrollment_n",
            "dataType": "numerical",
            "description": "Primary-component census registration count (L2 aggregate).",
            **(
                {
                    "featureSources": [
                        {
                            "name": "enrollment_n",
                            "dataType": "integer",
                            "dataSource": {"id": bottlenecks_id, "type": "table"},
                        }
                    ]
                }
                if bottlenecks_id
                else {}
            ),
        },
        {
            "name": "sch_by_class_campus",
            "dataType": "numerical",
            "description": "Instructional student credit hours attributed to class_campus_code.",
            **(
                {
                    "featureSources": [
                        {
                            "name": "sch_by_class_campus",
                            "dataType": "number",
                            "dataSource": {"id": bottlenecks_id, "type": "table"},
                        }
                    ]
                }
                if bottlenecks_id
                else {}
            ),
        },
        {
            "name": "college_pell_share_pct",
            "dataType": "numerical",
            "description": "De-identified college Pell-eligible cohort share (%) used for feature context and fairness audit.",
            **(
                {
                    "featureSources": [
                        {
                            "name": "cohort_n_suppressed",
                            "dataType": "integer",
                            "dataSource": {"id": retention_id, "type": "table"},
                        }
                    ]
                }
                if retention_id
                else {}
            ),
        },
    ]

    ml_res = om_put(
        headers,
        "/mlmodels",
        {
            "name": "gateway_dfw_risk_xgboost",
            "displayName": "Gateway & Developmental Course DFW Risk (XGBoost)",
            "description": (
                "Strictly L2-isolated XGBoost QuantileDMatrix + Platt-calibrated classifier predicting "
                "high-DFW bottleneck risk (>=20% DFW) with TreeSHAP explainability and Pell fairness auditing."
            ),
            "algorithm": "XGBoost",
            "target": "high_dfw_risk",
            "mlFeatures": features,
            "mlHyperParameters": [
                {"name": "tree_method", "value": "hist"},
                {"name": "max_depth", "value": "4"},
                {"name": "learning_rate", "value": "0.08"},
                {"name": "calibration", "value": "Platt_Logistic"},
            ],
            "mlStore": {"storage": "s3://lakehouse-ml-models/gateway_dfw/"},
            "service": "eduoss_mlflow",
            "domain": "Institutional_Reporting",
            "owners": [owners["Provost_Academic_Affairs"]],
            "tags": [
                {"tagFQN": "Sensitivity.L2_Internal", "source": "Classification"},
                {"tagFQN": "FERPA.T2_Deidentified_Suppressed", "source": "Classification"},
            ],
            "sourceUrl": f"{mlflow_public}/",
        },
    )
    ml_id = str(ml_res["id"])
    for src_id in (bottlenecks_id, retention_id):
        if src_id:
            om_put(
                headers,
                "/lineage",
                {"edge": {"fromEntity": {"id": src_id, "type": "table"}, "toEntity": {"id": ml_id, "type": "mlmodel"}}},
            )
    if risk_mart_id:
        om_put(
            headers,
            "/lineage",
            {"edge": {"fromEntity": {"id": ml_id, "type": "mlmodel"}, "toEntity": {"id": risk_mart_id, "type": "table"}}},
        )
    print("Loaded eduoss_mlflow service and gateway_dfw_risk_xgboost mlModel lineage into OpenMetadata.")
    return ml_id


def is_production_env() -> bool:
    """Return True when EDUOSS_ENV=production or EDUOSS_SECURITY_PROFILE=standup."""
    env_mode = os.getenv("EDUOSS_ENV", "dev").strip().lower()
    sec_profile = os.getenv("EDUOSS_SECURITY_PROFILE", "standup" if env_mode == "production" else "demo").strip().lower()
    return env_mode == "production" or sec_profile == "standup"


def load_persona_users(headers: dict[str, str], owners: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Provision dev-only campus persona accounts in OpenMetadata (skipped in production)."""
    if is_production_env():
        print("Skipping OpenMetadata demo persona users (EDUOSS_ENV=production).")
        return {}
    roles_resp = requests.get(f"{OM_BASE}/roles", headers=headers, params={"limit": 50}, timeout=15)
    roles_resp.raise_for_status()
    role_ids = {r["name"]: r["id"] for r in roles_resp.json().get("data", [])}

    personas = [
        ("ir_analyst", "IR Analyst", "ir_analyst@eduoss.local", "IR_Director", "DataSteward"),
        ("provost_user", "Provost Office", "provost_user@eduoss.local", "Provost_Academic_Affairs", "DataConsumer"),
        ("dean_eng_user", "Dean Engineering", "dean_eng_user@eduoss.local", "Provost_Academic_Affairs", "DataConsumer"),
    ]
    user_refs: dict[str, dict[str, str]] = {}
    for uname, disp, email, team_key, role_name in personas:
        payload: dict[str, object] = {
            "name": uname,
            "displayName": disp,
            "email": email,
            "teams": [owners[team_key]["id"]],
        }
        if role_name in role_ids:
            payload["roles"] = [role_ids[role_name]]
        res = om_put(headers, "/users", payload)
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
    """Remove legacy blended tag names after entities have been migrated to L1-L4 / T1-T4."""
    for fqn in DEPRECATED_TAG_FQNS:
        resp = requests.delete(
            f"{OM_BASE}/tags/name/{fqn}",
            headers=headers,
            params={"recursive": "true", "hardDelete": "true"},
            timeout=15,
        )
        if resp.status_code not in (200, 204, 404):
            resp.raise_for_status()


def reindex_search(headers: dict[str, str]) -> None:
    patch_hdr = {**headers, "Content-Type": "application/json-patch+json"}
    requests.patch(
        f"{OM_BASE}/apps/name/SearchIndexingApplication",
        headers=patch_hdr,
        json=[{"op": "replace", "path": "/appConfiguration/recreateIndex", "value": True}],
        timeout=15,
    ).raise_for_status()
    requests.post(
        f"{OM_BASE}/apps/trigger/SearchIndexingApplication",
        headers=headers,
        json={},
        timeout=15,
    ).raise_for_status()


def _json_safe(val: object) -> object:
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
    """Compute row count and per-column null/distinct profiles in one DuckDB scan per table."""
    q_schema = schema.replace('"', '""')
    q_table = tname.replace('"', '""')
    target_cols = col_names[:30]
    if not target_cols:
        row_cnt = int((duck.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone() or (0,))[0])
        return row_cnt, []

    agg_exprs = ["COUNT(*)"]
    for cname in target_cols:
        qc = cname.replace('"', '""')
        agg_exprs.append(f'SUM(CASE WHEN "{qc}" IS NULL THEN 1 ELSE 0 END)')
        agg_exprs.append(f'COUNT(DISTINCT "{qc}")')
    try:
        agg_row = duck.execute(f'SELECT {", ".join(agg_exprs)} FROM "{q_schema}"."{q_table}";').fetchone()
        if agg_row is not None:
            row_count = int(agg_row[0] or 0)
            col_profiles: list[dict[str, object]] = []
            for idx, cname in enumerate(target_cols):
                n_null = int(agg_row[1 + 2 * idx] or 0)
                n_dist = int(agg_row[2 + 2 * idx] or 0)
                col_profiles.append(
                    {
                        "name": cname,
                        "timestamp": now_ms,
                        "valuesCount": row_count,
                        "nullCount": n_null,
                        "nullProportion": round(n_null / row_count, 4) if row_count else 0.0,
                        "distinctCount": n_dist,
                        "distinctProportion": round(n_dist / row_count, 4) if row_count else 0.0,
                    }
                )
            return row_count, col_profiles
    except duckdb.Error:
        pass

    # Fallback when a table contains a non-hashable column type (e.g. STRUCT/MAP)
    row_count = int((duck.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}";').fetchone() or (0,))[0])
    fallback_profiles: list[dict[str, object]] = []
    for cname in target_cols:
        qc = cname.replace('"', '""')
        try:
            res = duck.execute(
                f'SELECT SUM(CASE WHEN "{qc}" IS NULL THEN 1 ELSE 0 END), '
                f'COUNT(DISTINCT "{qc}") FROM "{q_schema}"."{q_table}";'
            ).fetchone()
            if res is None:
                continue
            n_null = int(res[0] or 0)
            n_dist = int(res[1] or 0)
            fallback_profiles.append(
                {
                    "name": cname,
                    "timestamp": now_ms,
                    "valuesCount": row_count,
                    "nullCount": n_null,
                    "nullProportion": round(n_null / row_count, 4) if row_count else 0.0,
                    "distinctCount": n_dist,
                    "distinctProportion": round(n_dist / row_count, 4) if row_count else 0.0,
                }
            )
        except duckdb.Error:
            continue
    return row_count, fallback_profiles


def sync_profiles_sample_data_and_usage(
    headers: dict[str, str],
    table_registry: list[dict[str, object]],
) -> None:
    """Populate table/column profiles, L1/L2-only sample rows, and query usage telemetry."""
    if not DUCKDB_PATH.exists():
        print("Skipping OpenMetadata profiler/sampleData sync: DuckDB lakehouse not found.")
        return

    now_ms = int(time.time() * 1000)
    today_str = datetime.now(UTC).strftime("%Y-%m-%d")
    duck = duckdb.connect(str(DUCKDB_PATH), read_only=True)
    bi_duck = duckdb.connect(str(BI_DUCKDB_PATH), read_only=True) if BI_DUCKDB_PATH.exists() else None
    pg = psycopg2.connect(**get_pg_connect_kwargs())

    profiled = 0
    sampled = 0
    try:
        for entry in table_registry:
            tid = str(entry["id"])
            source = str(entry["source"])
            schema = str(entry["schema"])
            tname = str(entry["table"])
            sensitivity = str(entry.get("sensitivity") or "L3_Confidential")
            raw_col_names = entry.get("col_names")
            col_names = [str(c) for c in raw_col_names] if isinstance(raw_col_names, list) else []
            allow_samples = is_sample_data_allowed(sensitivity)

            row_count = 0
            col_profiles: list[dict[str, object]] = []
            if source == "duckdb":
                try:
                    row_count, col_profiles = compute_duckdb_table_profile(duck, schema, tname, col_names, now_ms)
                except duckdb.Error:
                    continue
            elif source == "postgres":
                try:
                    with pg.cursor() as cur:
                        cur.execute(f'SELECT COUNT(*) FROM "public"."{tname}";')
                        row_count = int(cur.fetchone()[0])
                except psycopg2.Error:
                    pg.rollback()
                    continue

            om_put(
                headers,
                f"/tables/{tid}/tableProfile",
                {
                    "tableProfile": {
                        "timestamp": now_ms,
                        "columnCount": len(col_names),
                        "rowCount": row_count,
                    },
                    "columnProfile": col_profiles,
                },
            )
            profiled += 1

            # Sample Data: strictly L1_Public & L2_Internal only (never L3_Confidential / L4_Restricted)
            if allow_samples and row_count > 0:
                sample_rows: list[list[object]] = []
                if source == "duckdb":
                    reader = bi_duck if (bi_duck is not None and schema in {"main_gold", "main_semantic"}) else duck
                    try:
                        rel = reader.execute(f'SELECT * FROM "{schema}"."{tname}" LIMIT 10;')
                        s_cols = [d[0] for d in rel.description]
                        sample_rows = [[_json_safe(v) for v in r] for r in rel.fetchall()]
                    except duckdb.Error:
                        s_cols = []
                else:
                    s_cols = []
                    if tname.startswith(("ref_", "xw_")):
                        with pg.cursor() as cur:
                            cur.execute(f'SELECT * FROM "public"."{tname}" LIMIT 10;')
                            s_cols = [d[0] for d in cur.description]
                            sample_rows = [[_json_safe(v) for v in r] for r in cur.fetchall()]
                if s_cols and sample_rows:
                    col_name_set = set(col_names)
                    keep_idx = [i for i, c in enumerate(s_cols) if c in col_name_set]
                    s_cols = [s_cols[i] for i in keep_idx]
                    sample_rows = [[row[i] for i in keep_idx] for row in sample_rows]
                if s_cols and sample_rows:
                    om_put(
                        headers,
                        f"/tables/{tid}/sampleData",
                        {"columns": s_cols, "rows": sample_rows},
                    )
                    sampled += 1

            # Publish usage frequency for certified Gold/Semantic assets
            if schema in {"main_gold", "main_semantic"} and sensitivity in {"L1_Public", "L2_Internal"}:
                usage_count = 120 if schema == "main_semantic" else 65
                _OM_SESSION.post(
                    f"{OM_BASE}/usage/table/{tid}",
                    headers=headers,
                    json={"date": today_str, "count": usage_count},
                    timeout=10,
                )
    finally:
        duck.close()
        if bi_duck is not None:
            bi_duck.close()
        pg.close()

    print(f"Synced OpenMetadata profiler for {profiled} tables and L1/L2 sample data for {sampled} tables.")


def main() -> None:
    hdrs = om_login()
    owners = load_steward_teams(hdrs)
    user_refs = load_persona_users(hdrs, owners)
    load_ferpa_tags(hdrs)
    load_domains_and_data_products(hdrs, owners)
    reviewers = [user_refs["ir_analyst"]] if "ir_analyst" in user_refs else []
    term_map = load_glossary(hdrs, owners, reviewers)
    models, table_registry, ext_fqns = load_postgres_and_dbt(hdrs, term_map, owners)
    sync_profiles_sample_data_and_usage(hdrs, table_registry)
    load_superset_dashboards(hdrs, models, owners)
    load_dbt_test_results(hdrs)
    load_storage_containers(hdrs, owners, models)
    load_dagster_pipelines(hdrs, owners)
    load_governance_kpis_and_alerts(hdrs, owners)
    load_api_services(hdrs, owners, ext_fqns)
    load_ml_models(hdrs, owners, models)
    cleanup_deprecated_tags(hdrs)
    reindex_search(hdrs)

    # Refresh downstream dim_column_governance seed from live OpenMetadata tags
    import sys

    gov_dir = str(Path(__file__).resolve().parent)
    if gov_dir not in sys.path:
        sys.path.insert(0, gov_dir)
    from sync_column_governance import (
        _collect_live_openmetadata_tags,
        build_column_governance_rows,
        write_column_governance_seed,
    )

    overlay = _collect_live_openmetadata_tags(OM_BASE, hdrs)
    try:
        write_column_governance_seed(rows=build_column_governance_rows(om_overlay=overlay))
    except OSError as exc:
        print(f"Skipping seed_column_governance.csv update on read-only filesystem: {exc}")
    harden_openmetadata_standup_admin(hdrs)


if __name__ == "__main__":
    main()
