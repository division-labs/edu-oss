"""Shared Ellucian Ethos Data Model (EEDM) REST connector for Banner & Colleague (Issue #59 / M0.2.3-06).

Implements a single declarative `dlt.sources.rest_api.rest_api_source` pipeline against
Ellucian Ethos Integration (`POST /auth` API-key -> JWT exchange, `offset`/`limit` paging,
and versioned `Accept: application/vnd.hedtech.integration.v{N}+json` media types) covering
both API-only **Banner** and **Colleague** campuses.

Nested EEDM JSON payloads are preserved (`max_table_nesting=0`) inside `raw_ethos.*` and
flattened purely in SQL by dbt views under `models/adapters/ethos/`.

References:
  - Ellucian Ethos Integration API (`ellucian-developer/integration-postman`)
  - Ellucian Ethos Data Model (`ellucian-developer/integration-sdk-java-objects/eedm`)
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote_plus

import dlt
import requests
from dlt.sources.helpers.rest_client.paginators import OffsetPaginator
from dlt.sources.rest_api import rest_api_source
from dlt.sources.rest_api.typing import RESTAPIConfig

if TYPE_CHECKING:
    from ingestion.connectors.router import ConnectorConfig

REPO_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class EthosResourceSpec:
    """EEDM endpoint specification with versioned media-type header and onboarding tier."""

    table_name: str
    endpoint_path: str
    version: int
    tier: Literal[1, 2, 3]
    columns: dict[str, dict[str, str]]


def _cols(**extra: str) -> dict[str, dict[str, str]]:
    base: dict[str, dict[str, str]] = {"id": {"data_type": "text"}}
    for name, dtype in extra.items():
        base[name] = {"data_type": dtype}
    return base


ETHOS_RESOURCE_SPECS: tuple[EthosResourceSpec, ...] = (
    # --- Tier 1: Core Student, Term, Curriculum, Registration, Grades & GUID Lookups ---
    EthosResourceSpec(
        "persons",
        "api/persons",
        12,
        1,
        _cols(
            names="json",
            credentials="json",
            dateOfBirth="text",
            gender="text",
            ethnicity="json",
            races="json",
            citizenshipStatus="json",
            veteranStatus="json",
            privacyStatus="json",
        ),
    ),
    EthosResourceSpec(
        "academic_periods",
        "api/academic-periods",
        16,
        1,
        _cols(
            code="text",
            title="text",
            startOn="text",
            endOn="text",
            censusDates="json",
            category="json",
        ),
    ),
    EthosResourceSpec(
        "student_academic_programs",
        "api/student-academic-programs",
        17,
        1,
        _cols(
            student="json",
            program="json",
            programOwner="json",
            site="json",
            academicLevel="json",
            disciplines="json",
            startOn="text",
            endOn="text",
            academicPeriods="json",
            enrollmentStatus="json",
            preference="text",
        ),
    ),
    EthosResourceSpec(
        "student_academic_period_profiles",
        "api/student-academic-period-profiles",
        11,
        1,
        _cols(
            person="json",
            academicPeriod="json",
            studentStatus="json",
            residency="json",
            type="json",
            academicPeriodEnrollmentStatus="json",
            academicLoad="text",
        ),
    ),
    EthosResourceSpec(
        "student_grade_point_averages",
        "api/student-grade-point-averages",
        1,
        1,
        _cols(student="json", periodBased="json", cumulative="json"),
    ),
    EthosResourceSpec(
        "student_academic_standings",
        "api/student-academic-standings",
        8,
        1,
        _cols(
            student="json",
            level="json",
            program="json",
            academicPeriod="json",
            standing="json",
            overrideStanding="json",
        ),
    ),
    EthosResourceSpec(
        "courses",
        "api/courses",
        16,
        1,
        _cols(
            titles="json",
            subject="json",
            number="text",
            courseLevels="json",
            academicLevels="json",
            owningInstitutionUnits="json",
        ),
    ),
    EthosResourceSpec(
        "sections",
        "api/sections",
        16,
        1,
        _cols(
            code="text",
            number="text",
            academicPeriod="json",
            course="json",
            site="json",
            instructionalMethodDetails="json",
            academicLevels="json",
            startOn="text",
            endOn="text",
        ),
    ),
    EthosResourceSpec(
        "section_registrations",
        "api/section-registrations",
        16,
        1,
        _cols(
            registrant="json",
            section="json",
            academicLevel="json",
            originallyRegisteredOn="text",
            status="json",
            statusDate="text",
            credit="json",
            gradingOption="json",
        ),
    ),
    EthosResourceSpec(
        "student_transcript_grades",
        "api/student-transcript-grades",
        1,
        1,
        _cols(
            student="json",
            course="json",
            academicPeriod="json",
            grade="json",
            unverifiedGrade="json",
            credit="json",
            recordedOn="text",
        ),
    ),
    EthosResourceSpec("subjects", "api/subjects", 6, 1, _cols(abbreviation="text", title="text")),
    EthosResourceSpec("academic_levels", "api/academic-levels", 6, 1, _cols(code="text", title="text")),
    EthosResourceSpec(
        "academic_programs",
        "api/academic-programs",
        15,
        1,
        _cols(code="text", title="text", academicLevel="json", disciplines="json"),
    ),
    EthosResourceSpec(
        "academic_disciplines",
        "api/academic-disciplines",
        15,
        1,
        _cols(abbreviation="text", title="text", type="text", reporting="json"),
    ),
    EthosResourceSpec("sites", "api/sites", 6, 1, _cols(code="text", title="text")),
    EthosResourceSpec(
        "educational_institution_units",
        "api/educational-institution-units",
        12,
        1,
        _cols(code="text", title="text", type="text", parents="json"),
    ),
    EthosResourceSpec(
        "instructional_methods",
        "api/instructional-methods",
        6,
        1,
        _cols(abbreviation="text", title="text"),
    ),
    EthosResourceSpec(
        "grade_definitions",
        "api/grade-definitions",
        6,
        1,
        _cols(scheme="json", grade="json", credit="json"),
    ),
    EthosResourceSpec(
        "section_registration_statuses",
        "api/section-registration-statuses",
        8,
        1,
        _cols(code="text", title="text", status="text", headcountStatus="text"),
    ),
    EthosResourceSpec(
        "academic_period_enrollment_statuses",
        "api/academic-period-enrollment-statuses",
        7,
        1,
        _cols(code="text", title="text"),
    ),
    EthosResourceSpec("residency_types", "api/residency-types", 7, 1, _cols(code="text", title="text")),
    EthosResourceSpec("student_types", "api/student-types", 7, 1, _cols(code="text", title="text")),
    EthosResourceSpec("academic_standings", "api/academic-standings", 8, 1, _cols(code="text", title="text")),
    # --- Tier 2: Conferred Degrees, Transfer Credits & Faculty Appointments ---
    EthosResourceSpec(
        "student_academic_credentials",
        "api/student-academic-credentials",
        1,
        2,
        _cols(
            student="json",
            studentProgram="json",
            academicLevel="json",
            credentials="json",
            disciplines="json",
            recognitions="json",
            graduatedOn="text",
            graduationAcademicPeriod="json",
        ),
    ),
    EthosResourceSpec(
        "academic_credentials",
        "api/academic-credentials",
        6,
        2,
        _cols(abbreviation="text", title="text", type="text"),
    ),
    EthosResourceSpec(
        "student_course_transfers",
        "api/student-course-transfers",
        13,
        2,
        _cols(
            student="json",
            equivalentCourse="json",
            transferredFrom="json",
            academicLevel="json",
            academicPeriod="json",
            grade="json",
            credit="json",
            status="json",
        ),
    ),
    EthosResourceSpec(
        "section_instructors",
        "api/section-instructors",
        10,
        2,
        _cols(instructor="json", section="json", responsibilityPercentage="double", workLoad="double"),
    ),
    EthosResourceSpec(
        "instructors",
        "api/instructors",
        9,
        2,
        _cols(
            instructor="json",
            institutionalUnits="json",
            primaryLocation="json",
            category="json",
            staffType="json",
            tenure="json",
        ),
    ),
    # --- Tier 3: Admissions Funnel & Financial Aid ---
    EthosResourceSpec(
        "admission_applications",
        "api/admission-applications",
        16,
        3,
        _cols(
            referenceId="text",
            applicant="json",
            applicationAcademicPrograms="json",
            type="json",
            academicPeriod="json",
            site="json",
            appliedOn="text",
            admittedOn="text",
            matriculatedOn="text",
            withdrawal="json",
        ),
    ),
    EthosResourceSpec(
        "admission_decisions",
        "api/admission-decisions",
        11,
        3,
        _cols(application="json", decisionType="json", decidedOn="text"),
    ),
    EthosResourceSpec(
        "admission_application_types",
        "api/admission-application-types",
        6,
        3,
        _cols(code="text", title="text"),
    ),
    EthosResourceSpec(
        "admission_decision_types",
        "api/admission-decision-types",
        11,
        3,
        _cols(code="text", title="text", decisionCategories="json"),
    ),
    EthosResourceSpec(
        "student_financial_aid_awards",
        "api/student-financial-aid-awards",
        11,
        3,
        _cols(
            student="json",
            awardFund="json",
            aidYear="json",
            originallyOfferedOn="text",
            awardsByPeriod="json",
        ),
    ),
    EthosResourceSpec(
        "student_financial_aid_need_summaries",
        "api/student-financial-aid-need-summaries",
        9,
        3,
        _cols(applicant="json", aidYear="json", needsByMethodology="json"),
    ),
    EthosResourceSpec(
        "financial_aid_funds",
        "api/financial-aid-funds",
        9,
        3,
        _cols(code="text", title="text", source="text", aidType="text", classifications="json"),
    ),
    EthosResourceSpec(
        "financial_aid_years",
        "api/financial-aid-years",
        7,
        3,
        _cols(code="text", title="text", startOn="text", endOn="text"),
    ),
    # --- Tier 2/3 Expanded IR Domains: HR, Student Success, Pre-College, Bursar/GL, Space, Housing, Advancement ---
    EthosResourceSpec(
        "employees",
        "api/employees",
        12,
        2,
        _cols(person="json", campus="json", homeOrganization="json", contract="json", status="text"),
    ),
    EthosResourceSpec(
        "institution_jobs",
        "api/institution-jobs",
        12,
        2,
        _cols(
            person="json",
            department="json",
            startOn="text",
            endOn="text",
            fullTimeEquivalent="double",
            appointmentPercentage="double",
            salaries="json",
        ),
    ),
    EthosResourceSpec(
        "student_cohorts",
        "api/student-cohorts",
        7,
        2,
        _cols(code="text", title="text", type="text"),
    ),
    EthosResourceSpec(
        "student_cohort_assignments",
        "api/student-cohort-assignments",
        1,
        2,
        _cols(
            person="json",
            cohort="json",
            academicLevel="json",
            startAdministrativePeriod="json",
            endAdministrativePeriod="json",
            participationStatus="text",
        ),
    ),
    EthosResourceSpec(
        "person_hold_types",
        "api/person-hold-types",
        6,
        2,
        _cols(code="text", title="text", category="text"),
    ),
    EthosResourceSpec(
        "person_holds",
        "api/person-holds",
        6,
        2,
        _cols(person="json", type="json", startOn="text", endOn="text", comment="text"),
    ),
    EthosResourceSpec(
        "student_advisor_relationships",
        "api/student-advisor-relationships",
        10,
        2,
        _cols(
            advisor="json",
            student="json",
            advisorType="json",
            startOn="text",
            endOn="text",
            assignedPriority="text",
            startAcademicPeriod="json",
        ),
    ),
    EthosResourceSpec(
        "aptitude_assessments",
        "api/aptitude-assessments",
        6,
        3,
        _cols(code="text", title="text", assessmentType="json"),
    ),
    EthosResourceSpec(
        "student_aptitude_assessments",
        "api/student-aptitude-assessments",
        16,
        3,
        _cols(
            student="json",
            assessment="json",
            assessedOn="text",
            score="double",
            preference="text",
            reported="json",
        ),
    ),
    EthosResourceSpec(
        "educational_institutions",
        "api/educational-institutions",
        6,
        3,
        _cols(title="text", type="text", standardizedCodes="json", addresses="json"),
    ),
    EthosResourceSpec(
        "person_external_education",
        "api/person-external-education",
        1,
        3,
        _cols(
            person="json",
            institution="json",
            performanceMeasure="text",
            classSize="bigint",
            classRank="bigint",
            graduationDetails="json",
        ),
    ),
    EthosResourceSpec(
        "account_receivable_types",
        "api/account-receivable-types",
        6,
        3,
        _cols(code="text", title="text"),
    ),
    EthosResourceSpec(
        "student_charges",
        "api/student-charges",
        16,
        3,
        _cols(
            student="json",
            fundingSource="json",
            fundingDestination="json",
            academicPeriod="json",
            chargeableOn="text",
            chargedAmount="json",
        ),
    ),
    EthosResourceSpec(
        "student_payments",
        "api/student-payments",
        16,
        3,
        _cols(
            student="json",
            fundingSource="json",
            academicPeriod="json",
            paymentType="text",
            paidOn="text",
            amount="json",
        ),
    ),
    EthosResourceSpec(
        "general_ledger_transactions",
        "api/general-ledger-transactions",
        12,
        3,
        _cols(processMode="text", transactions="json"),
    ),
    EthosResourceSpec(
        "buildings",
        "api/buildings",
        11,
        3,
        _cols(code="text", title="text", site="json"),
    ),
    EthosResourceSpec(
        "rooms",
        "api/rooms",
        10,
        3,
        _cols(number="text", roomTypes="json", occupancies="json", building="json"),
    ),
    EthosResourceSpec(
        "instructional_events",
        "api/instructional-events",
        11,
        3,
        _cols(section="json", workLoad="double", recurrence="json", locations="json"),
    ),
    EthosResourceSpec(
        "housing_assignments",
        "api/housing-assignments",
        16,
        3,
        _cols(
            person="json",
            room="json",
            academicPeriod="json",
            startOn="text",
            endOn="text",
            status="text",
            roomRates="json",
        ),
    ),
    EthosResourceSpec(
        "meal_plan_assignments",
        "api/meal-plan-assignments",
        16,
        3,
        _cols(
            person="json",
            mealPlan="json",
            academicPeriod="json",
            status="text",
            assignedRates="json",
        ),
    ),
    EthosResourceSpec(
        "constituent_persons",
        "api/constituent-persons",
        12,
        3,
        _cols(person="json", affiliation="json"),
    ),
    EthosResourceSpec(
        "contributions",
        "api/contributions",
        16,
        3,
        _cols(
            type="text",
            activityDates="json",
            fiscalYear="json",
            amounts="json",
            allocations="json",
        ),
    ),
)


def get_ethos_resource_specs(
    ingestion_tier: int = 3,
    configured_resources: list[str] | tuple[str, ...] | None = None,
) -> tuple[EthosResourceSpec, ...]:
    """Return active Ethos EEDM specs for `ingestion_tier` and optional `ETHOS_RESOURCES` allowlist."""
    allowlist: set[str] | None = None
    if configured_resources is not None:
        cleaned = {r.strip().lower().replace("-", "_") for r in configured_resources if r.strip()}
        if cleaned:
            allowlist = cleaned
    else:
        raw_env = os.getenv("ETHOS_RESOURCES", "").strip()
        if raw_env:
            allowlist = {r.strip().lower().replace("-", "_") for r in raw_env.split(",") if r.strip()}

    return tuple(
        spec
        for spec in ETHOS_RESOURCE_SPECS
        if spec.tier <= ingestion_tier and (allowlist is None or spec.table_name in allowlist)
    )


def _get_secret(key: str, default: str = "") -> str:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_secret

    return get_secret(key, default)


def _resolve_destination(config: ConnectorConfig) -> Any:
    if config.ingestion_target == "postgres_ods":
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from runtime_secrets import get_pg_connect_kwargs, get_secret

        kw = get_pg_connect_kwargs()
        host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
        port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
        db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
        user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
        pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    from ingestion.connectors.router import make_duckdb_destination

    return make_duckdb_destination(config.duckdb_path)


def exchange_ethos_api_key(base_url: str, api_key: str, timeout: int = 15) -> str:
    """Exchange an Ellucian Ethos Integration API key via `POST /auth` for a short-lived JWT."""
    resp = requests.post(
        base_url.rstrip("/") + "/auth",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )
    resp.raise_for_status()
    token = resp.text.strip()
    if not token:
        raise RuntimeError("Ellucian Ethos /auth returned an empty access token.")
    return token


def build_ethos_rest_config(
    base_url: str,
    bearer_token: str,
    ingestion_tier: int = 3,
    page_limit: int = 500,
    configured_resources: list[str] | tuple[str, ...] | None = None,
) -> RESTAPIConfig:
    """Build declarative `RESTAPIConfig` for the active tier of EEDM resources."""
    active_specs = get_ethos_resource_specs(
        ingestion_tier=ingestion_tier,
        configured_resources=configured_resources,
    )
    resources: list[Any] = []
    for spec in active_specs:
        paginator = OffsetPaginator(
            limit=page_limit,
            offset=0,
            offset_param="offset",
            limit_param="limit",
            total_path=None,
            stop_after_empty_page=True,
        )
        resources.append(
            {
                "name": spec.table_name,
                "primary_key": "id",
                "write_disposition": "merge",
                "columns": spec.columns,
                "endpoint": {
                    "path": spec.endpoint_path,
                    "headers": {
                        "Accept": f"application/vnd.hedtech.integration.v{spec.version}+json",
                    },
                    "paginator": paginator,
                },
            }
        )

    return {
        "client": {
            "base_url": base_url.rstrip("/") + "/",
            "auth": {"type": "bearer", "token": bearer_token},
        },
        "resources": resources,
    }


def run_ethos_connector(
    config: ConnectorConfig,
    base_url: str | None = None,
    api_key: str | None = None,
    bearer_token: str | None = None,
    configured_resources: list[str] | tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Extract Ellucian Ethos EEDM JSON resources into `raw_ethos.*`."""
    from ingestion.connectors.sql_sis import get_source_pacing_config, is_in_peak_blackout_window

    _, _, allow_blackout = get_source_pacing_config()
    in_blackout, active_win = is_in_peak_blackout_window()
    if in_blackout and not allow_blackout:
        return {
            "tables": [],
            "dataset": "raw_ethos",
            "destination": config.ingestion_target,
            "status": "deferred",
            "reason": "peak_blackout_window",
            "active_window": active_win,
        }
    resolved_token = bearer_token if bearer_token is not None else _get_secret("ETHOS_BEARER_TOKEN", "")
    resolved_key = api_key if api_key is not None else _get_secret("ETHOS_API_KEY", "")
    if not resolved_token and not resolved_key:
        raise RuntimeError(
            "Missing Ellucian Ethos credentials: set ETHOS_API_KEY (or ETHOS_API_KEY_FILE) "
            "or ETHOS_BEARER_TOKEN."
        )

    resolved_url = (
        base_url or os.getenv("ETHOS_BASE_URL", "https://integrate.elluciancloud.com")
    ).strip()
    if not resolved_token:
        resolved_token = exchange_ethos_api_key(resolved_url, resolved_key)

    page_limit = max(1, int(os.getenv("ETHOS_PAGE_LIMIT", "500").strip() or "500"))
    active_specs = get_ethos_resource_specs(
        ingestion_tier=config.ingestion_tier,
        configured_resources=configured_resources,
    )
    rest_cfg = build_ethos_rest_config(
        base_url=resolved_url,
        bearer_token=resolved_token,
        ingestion_tier=config.ingestion_tier,
        page_limit=page_limit,
        configured_resources=configured_resources,
    )
    from ingestion.connectors.router import reconcile_pending_dlt_packages, resolve_dlt_schema_contract

    source = rest_api_source(rest_cfg, max_table_nesting=0)
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_ethos_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_ethos",
    )
    reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
    load_info = pipeline.run(
        source,
        schema_contract=resolve_dlt_schema_contract(),
    )
    loaded_tables = [s.table_name for s in active_specs]
    return {
        "tables": loaded_tables,
        "dataset": "raw_ethos",
        "destination": config.ingestion_target,
        "ods_synced": False,
        "load_packages": len(load_info.loads_ids),
    }


def register_ethos_connector() -> None:
    """Register the shared Ellucian Ethos EEDM REST connector on the campus router."""
    from ingestion.connectors.router import register_campus_connector

    register_campus_connector("ethos", run_ethos_connector)
