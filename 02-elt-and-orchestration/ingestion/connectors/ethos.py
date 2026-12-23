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
    """Build a ``dlt`` column-hint dictionary anchored with UUID ``id`` as ``text``.

    Args:
        **extra: Keyword mapping of EEDM JSON field names to ``dlt`` SQL column
            types (e.g., ``text``, ``json``, ``double``, ``bigint``).

    Returns:
        Column-hint dict suitable for ``dlt.resource(..., columns=...)``.
    """
    # Every Ellucian Ethos EEDM record carries a UUID `id` primary key.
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
    """Return active Ethos EEDM specs for ``ingestion_tier`` and optional allowlist.

    Args:
        ingestion_tier: Progressive onboarding tier (``1`` core, ``2`` mid, ``3`` full).
        configured_resources: Optional sequence of EEDM resource names overriding
            the ``ETHOS_RESOURCES`` environment variable.

    Returns:
        Tuple of ``EthosResourceSpec`` items matching tier and allowlist filters.
    """
    allowlist: set[str] | None = None
    # Normalize hyphenated Ethos path names (`academic-periods`) to snake_case table names.
    if configured_resources is not None:
        cleaned = {r.strip().lower().replace("-", "_") for r in configured_resources if r.strip()}
        if cleaned:
            allowlist = cleaned
    else:
        # Fall back to comma-separated `ETHOS_RESOURCES` env var when no override is passed.
        raw_env = os.getenv("ETHOS_RESOURCES", "").strip()
        if raw_env:
            allowlist = {r.strip().lower().replace("-", "_") for r in raw_env.split(",") if r.strip()}

    # Filter catalog specs inclusively by onboarding tier and optional resource allowlist.
    return tuple(
        spec
        for spec in ETHOS_RESOURCE_SPECS
        if spec.tier <= ingestion_tier and (allowlist is None or spec.table_name in allowlist)
    )


def _get_secret(key: str, default: str = "") -> str:
    """Resolve an Ethos credential via ``runtime_secrets.get_secret`` (``_FILE`` or env).

    Args:
        key: Environment variable / Docker secret base key name.
        default: Fallback string returned if neither secret file nor env var is set.

    Returns:
        Resolved secret string value.
    """
    # Ensure `scripts/` is on `sys.path` when Ethos connector runs standalone.
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    # Delegate `_FILE` vs env lookup to shared `scripts/runtime_secrets.py`.
    from runtime_secrets import get_secret

    return get_secret(key, default)


def _resolve_destination(config: ConnectorConfig) -> Any:
    """Resolve ``dlt`` destination (Server 1 Postgres ODS or Server 2 DuckDB).

    Args:
        config: Active ``ConnectorConfig`` specifying target and DuckDB path.

    Returns:
        Configured ``dlt`` destination object.
    """
    if config.ingestion_target == "postgres_ods":
        # Add `scripts/` so `runtime_secrets` resolves ODS/SIS Postgres credentials.
        scripts_dir = str(REPO_ROOT / "scripts")
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        from runtime_secrets import get_pg_connect_kwargs, get_secret

        # Allow dedicated `ODS_POSTGRES_*` overrides while inheriting SIS defaults.
        kw = get_pg_connect_kwargs()
        host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
        port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
        db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
        # URL-encode credentials so special symbols never corrupt the Postgres DSN.
        user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
        pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
        # Preserve configured TLS `sslmode` when constructing the dlt Postgres URI.
        sslmode = str(kw.get("sslmode", "prefer"))
        return dlt.destinations.postgres(f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}")

    from ingestion.connectors.router import make_duckdb_destination

    # Default target lands in Server 2 DuckDB (`raw_ethos.*`).
    return make_duckdb_destination(config.duckdb_path)


def exchange_ethos_api_key(base_url: str, api_key: str, timeout: int = 15) -> str:
    """Exchange an Ellucian Ethos Integration API key via ``POST /auth`` for a JWT.

    Args:
        base_url: Ethos Integration API root URL.
        api_key: Long-lived Ethos application API key.
        timeout: HTTP timeout in seconds for the ``/auth`` token exchange.

    Returns:
        Short-lived Bearer JWT string returned by Ethos Integration.

    Raises:
        requests.HTTPError: If Ethos ``/auth`` returns a non-2xx status.
        RuntimeError: If Ethos ``/auth`` responds 200 with an empty token body.
    """
    # Ethos Integration exchanges the API key in `Authorization: Bearer <api_key>`
    # for a ~5-minute JWT returned as plain text in the response body.
    resp = requests.post(
        base_url.rstrip("/") + "/auth",
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=timeout,
    )
    # Raise immediately on HTTP 401/403/5xx from Ethos `/auth`.
    resp.raise_for_status()
    token = resp.text.strip()
    # Guard against proxies returning 200 HTML/empty body instead of a JWT string.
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
    """Build declarative ``RESTAPIConfig`` for active-tier Ellucian Ethos EEDM APIs.

    Configures each EEDM resource with its pinned ``Accept`` media-type header
    (``application/vnd.hedtech.integration.v<N>+json``), ``OffsetPaginator``,
    and ``merge`` disposition keyed by EEDM UUID ``id``.

    Args:
        base_url: Ethos Integration API root URL.
        bearer_token: Short-lived JWT obtained from ``POST /auth``.
        ingestion_tier: Progressive ingestion tier (``1``, ``2``, or ``3``).
        page_limit: Maximum records requested per paginated HTTP GET.
        configured_resources: Optional explicit resource allowlist override.

    Returns:
        ``RESTAPIConfig`` dictionary consumable by ``dlt.sources.rest_api.rest_api_source``.
    """
    # Filter Ethos EEDM resource catalog down to the active onboarding tier/allowlist.
    active_specs = get_ethos_resource_specs(
        ingestion_tier=ingestion_tier,
        configured_resources=configured_resources,
    )
    # Build one paginated dlt resource config per active Ethos EEDM endpoint.
    resources: list[Any] = []
    for spec in active_specs:
        # Ethos EEDM endpoints paginate with ?offset=<N>&limit=<M> and return []
        # when exhausted; stop_after_empty_page=True avoids relying on total-count headers.
        paginator = OffsetPaginator(
            # Set Ethos page size (`limit`) and initial 0-based `offset`.
            limit=page_limit,
            offset=0,
            # Name `offset` and `limit` query parameters per Ethos REST convention.
            offset_param="offset",
            # Use Ethos query parameter names (`offset`, `limit`) for paging.
            limit_param="limit",
            # Stop only when Ethos returns an empty JSON array (`[]`).
            total_path=None,
            stop_after_empty_page=True,
        )
        # Register one dlt REST resource per EEDM endpoint with merge-by-UUID hints.
        resources.append(
            {
                # Map EEDM table name, UUID primary key, and `merge` disposition.
                "name": spec.table_name,
                "primary_key": "id",
                "write_disposition": "merge",
                # Pin explicit column types so empty EEDM fields still create typed columns.
                "columns": spec.columns,
                # Configure resource endpoint with versioned EEDM Accept header & offset paginator.
                "endpoint": {
                    "path": spec.endpoint_path,
                    "headers": {
                        # Ethos requires version-negotiated media types per EEDM entity.
                        "Accept": f"application/vnd.hedtech.integration.v{spec.version}+json",
                    },
                    "paginator": paginator,
                },
            }
        )

    # Assemble root `RESTAPIConfig` sharing the base URL and short-lived Bearer JWT.
    return {
        "client": {
            # Normalize trailing slash so relative `api/...` resource paths join cleanly.
            "base_url": base_url.rstrip("/") + "/",
            "auth": {"type": "bearer", "token": bearer_token},
        },
        # Include all tier-filtered EEDM resource definitions built above.
        "resources": resources,
    }


def run_ethos_connector(
    config: ConnectorConfig,
    base_url: str | None = None,
    api_key: str | None = None,
    bearer_token: str | None = None,
    configured_resources: list[str] | tuple[str, ...] | None = None,
) -> dict[str, object]:
    """Extract Ellucian Ethos EEDM JSON resources into ``raw_ethos.*``.

    Args:
        config: Active ``ConnectorConfig`` specifying target and ingestion tier.
        base_url: Optional Ethos API base URL override.
        api_key: Optional Ethos Integration API key exchanged via ``/auth``.
        bearer_token: Optional pre-minted Ethos JWT skipping ``/auth``.
        configured_resources: Optional resource subset filter.

    Returns:
        Dictionary summarizing loaded EEDM tables, target dataset, and load
        package count (or ``status="deferred"`` during peak blackout windows).

    Raises:
        RuntimeError: If neither ``ETHOS_API_KEY`` nor ``ETHOS_BEARER_TOKEN`` is set.
    """
    from ingestion.connectors.sql_sis import get_source_pacing_config, is_in_peak_blackout_window

    # Respect campus peak registration blackout windows before hammering Ethos APIs.
    _, _, allow_blackout = get_source_pacing_config()
    in_blackout, active_win = is_in_peak_blackout_window()
    if in_blackout and not allow_blackout:
        # Return structured deferred status so Dagster sensors/logs record the skip cleanly.
        return {
            "tables": [],
            "dataset": "raw_ethos",
            "destination": config.ingestion_target,
            # Surface active blackout window name for operator run-history visibility.
            "status": "deferred",
            "reason": "peak_blackout_window",
            "active_window": active_win,
        }
    # Resolve pre-minted JWT or API key from explicit overrides / secret files.
    resolved_token = bearer_token if bearer_token is not None else _get_secret("ETHOS_BEARER_TOKEN", "")
    resolved_key = api_key if api_key is not None else _get_secret("ETHOS_API_KEY", "")
    # Fail fast with actionable env var instructions when neither credential is present.
    if not resolved_token and not resolved_key:
        raise RuntimeError(
            "Missing Ellucian Ethos credentials: set ETHOS_API_KEY (or ETHOS_API_KEY_FILE) "
            "or ETHOS_BEARER_TOKEN."
        )

    # Exchange long-lived API key via `POST /auth` when no pre-minted JWT was supplied.
    resolved_url = (
        # Default to Ellucian's standard cloud Ethos Integration base URL.
        base_url or os.getenv("ETHOS_BASE_URL", "https://integrate.elluciancloud.com")
    ).strip()
    if not resolved_token:
        resolved_token = exchange_ethos_api_key(resolved_url, resolved_key)

    # Clamp page size >= 1 (default 500 matches Ethos Integration max page limit).
    page_limit = max(1, int(os.getenv("ETHOS_PAGE_LIMIT", "500").strip() or "500"))
    # Resolve active EEDM specs for reporting loaded table names after `pipeline.run`.
    active_specs = get_ethos_resource_specs(
        ingestion_tier=config.ingestion_tier,
        configured_resources=configured_resources,
    )
    # Build declarative `RESTAPIConfig` covering active EEDM endpoints for this tier.
    rest_cfg = build_ethos_rest_config(
        base_url=resolved_url,
        bearer_token=resolved_token,
        ingestion_tier=config.ingestion_tier,
        # Forward configured page size and optional resource allowlist.
        page_limit=page_limit,
        configured_resources=configured_resources,
    )
    from ingestion.connectors.router import reconcile_pending_dlt_packages, resolve_dlt_schema_contract

    # INVARIANT: `max_table_nesting=0` keeps nested EEDM objects (names, credentials,
    # academicPeriod refs) as raw JSON columns on the top-level table so dbt Ethos
    # adapter views (`json_extract_string`) receive predictable paths without child tables.
    source = rest_api_source(rest_cfg, max_table_nesting=0)
    # Initialize dlt pipeline targeting `raw_ethos` on DuckDB or Postgres ODS.
    pipeline = dlt.pipeline(
        pipeline_name=f"campus_ethos_{config.ingestion_target}",
        destination=_resolve_destination(config),
        dataset_name="raw_ethos",
    )
    # Flush any orphaned load packages before executing the new merge batch.
    reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
    # Apply `schema_contract` to guard against unexpected EEDM payload drift.
    load_info = pipeline.run(
        source,
        schema_contract=resolve_dlt_schema_contract(),
    )
    # Record loaded EEDM table names for downstream ODS sync and Dagster lineage.
    loaded_tables = [s.table_name for s in active_specs]
    # Return summary dictionary consumed by `router.py` and Dagster asset metadata.
    return {
        # Report loaded EEDM table names, target dataset, and load-package count.
        "tables": loaded_tables,
        "dataset": "raw_ethos",
        "destination": config.ingestion_target,
        # Mark `ods_synced=False` so router triggers ODS -> DuckDB sync when applicable.
        "ods_synced": False,
        "load_packages": len(load_info.loads_ids),
    }


def register_ethos_connector() -> None:
    """Register the shared Ellucian Ethos EEDM REST connector on the campus router."""
    from ingestion.connectors.router import register_campus_connector

    register_campus_connector("ethos", run_ethos_connector)
