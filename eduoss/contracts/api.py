"""Canonical Pydantic v2 HTTP API, JSON manifest, project capacity, retention, and export contracts (#379)."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_TAG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,47}$")
_OFFICE_RE = re.compile(r"^$|^[a-z0-9][a-z0-9_-]{1,31}$")
_ISO_DATE_RE = re.compile(r"^$|^\d{4}-\d{2}-\d{2}$")
_SHA_HEX_RE = re.compile(r"^[0-9a-f]{64,96}$")
_QUERY_ID_RE = re.compile(r"^$|^[0-9a-f-]{8,64}$")


def _normalize_tags(raw: list[str]) -> list[str]:
    """Validate, lowercase, and deduplicate optional tag lists while preserving order.

    Args:
        raw: Candidate tag strings supplied by an API caller or YAML/JSON manifest.

    Returns:
        Deduplicated lowercase tag list validated against ``_TAG_RE``.
    """
    # Track seen tags to preserve caller order while removing duplicates.
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        tag = item.strip().lower()
        # Skip blank entries quietly so form inputs with empty tokens stay ergonomic.
        if not tag:
            continue
        if not _TAG_RE.fullmatch(tag):
            raise ValueError(f"Invalid tag {item!r}; use lowercase letters, digits, '.', '_', or '-'.")
        # Append first occurrence of each validated tag.
        if tag not in seen:
            seen.add(tag)
            cleaned.append(tag)
    # Enforce upper bound on tag cardinality to keep manifests and SQL slices bounded.
    if len(cleaned) > 24:
        raise ValueError("Tag lists may contain at most 24 distinct tags.")
    return cleaned


def format_validation_error(exc: Exception) -> str:
    """Render a concise single-line 400 error message from a Pydantic ValidationError.

    Args:
        exc: Raised Pydantic ``ValidationError`` (or generic exception fallback).

    Returns:
        Human-readable single-line error description suitable for HTTP 400 JSON bodies.
    """
    # Prefer Pydantic's structured `.errors()` list when available.
    errors_fn = getattr(exc, "errors", None)
    if callable(errors_fn):
        raw_errors = errors_fn()
        if isinstance(raw_errors, list) and raw_errors:
            # Surface the first failing field path and message concisely.
            first = raw_errors[0]
            if isinstance(first, dict):
                loc_parts = [str(p) for p in (first.get("loc") or ()) if str(p)]
                loc_str = ".".join(loc_parts)
                # Combine dotted field path with message when a field location is present.
                msg = str(first.get("msg") or "Invalid input")
                return f"{loc_str}: {msg}" if loc_str else msg
    return str(exc)


# ---------------------------------------------------------------------------
# 1. EduAI HTTP Request Contracts (`web_app.py`)
# ---------------------------------------------------------------------------


class EduAiQueryRequest(BaseModel):
    """Validated JSON request payload for EduAI query submission."""

    model_config = ConfigDict(extra="ignore")

    question: str = Field(default="", max_length=8000)
    force_mode: Literal["auto", "data_sql", "policy_qa"] = "auto"

    @field_validator("question", mode="before")
    @classmethod
    def _coerce_question(cls, val: object) -> str:
        """Trim incoming question text and reject non-string payloads.

        Args:
            val: Raw ``question`` field value from the JSON request body.

        Returns:
            Trimmed question string (empty when JSON null was supplied).
        """
        # Treat explicit JSON null as an empty string so handlers return a uniform 400.
        if val is None:
            return ""
        # Reject non-string types before stripping outer whitespace.
        if not isinstance(val, str):
            raise ValueError("question must be a string.")
        return val.strip()

    @field_validator("force_mode", mode="before")
    @classmethod
    def _coerce_force_mode(cls, val: object) -> str:
        """Normalize empty or omitted ``force_mode`` values to ``auto``.

        Args:
            val: Raw ``force_mode`` field value from the JSON payload.

        Returns:
            Lowercased mode string ready for Literal validation.
        """
        # Default blank or null values to automatic System-1 routing.
        if val is None or val == "":
            return "auto"
        # Reject non-string inputs before trimming and lowercasing.
        if not isinstance(val, str):
            raise ValueError("force_mode must be a string.")
        return val.strip().lower()


class EduAiFeedbackRequest(BaseModel):
    """Zero-PII leadership response feedback contract for MLflow prompt A/B analysis (#268 / #288)."""

    model_config = ConfigDict(extra="forbid")

    helpful: bool
    query_id: str = Field(default="", max_length=64)
    mode: Literal["data_sql", "policy_qa"] = "data_sql"
    recipe_id: str = Field(default="", max_length=80)
    prompt_sha256: str = Field(default="", max_length=32)
    model: str = Field(default="", max_length=120)
    rag_mode: str = Field(default="", max_length=24)
    rerank_mode: str = Field(default="", max_length=24)

    @field_validator("query_id", mode="before")
    @classmethod
    def _validate_query_id(cls, val: object) -> str:
        """Validate optional zero-PII ``query_id`` correlation tokens.

        Args:
            val: Raw ``query_id`` supplied by the feedback client.

        Returns:
            Normalized lowercase hex UUID string or empty string.
        """
        # Treat omitted query IDs as empty strings for backward-compatible clients.
        if val is None:
            return ""
        if not isinstance(val, str):
            raise ValueError("query_id must be a string.")
        # Enforce strict hex/hyphen format so feedback tokens cannot carry free-text PII.
        cleaned = val.strip().lower()
        if not _QUERY_ID_RE.fullmatch(cleaned):
            raise ValueError("query_id must be an empty string or hex UUID.")
        return cleaned


class EduAiEscalateRequest(BaseModel):
    """Validated JSON request payload for `/api/escalate` Frappe/Superset escalation."""

    model_config = ConfigDict(extra="ignore")

    question: str = Field(default="", max_length=4000)
    sql: str = Field(default="", max_length=32000)

    @field_validator("question", "sql", mode="before")
    @classmethod
    def _validate_str_field(cls, val: object) -> str:
        """Require string values for escalation fields and trim outer whitespace.

        Args:
            val: Raw ``question`` or ``sql`` value from the escalation payload.

        Returns:
            Trimmed string value (empty when JSON null was supplied).
        """
        # Normalize null inputs to empty strings while rejecting non-string JSON types.
        if val is None:
            return ""
        # Enforce strict string type before trimming whitespace.
        if not isinstance(val, str):
            raise ValueError("Field must be a string.")
        return val.strip()


# ---------------------------------------------------------------------------
# 2. Cookbook CMS HTTP & `_custom_tabs.json` Contracts (`cookbook_api.py`)
# ---------------------------------------------------------------------------


class CustomTabSpec(BaseModel):
    """Persisted entry schema for `docs/cookbook/_custom_tabs.json`."""

    model_config = ConfigDict(extra="ignore")

    slug: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=120)
    owner_office: str = Field(default="", max_length=32)

    @field_validator("slug")
    @classmethod
    def _validate_slug(cls, val: str) -> str:
        """Enforce URL-safe lowercase tab slugs.

        Args:
            val: Candidate custom tab slug from ``_custom_tabs.json``.

        Returns:
            Normalized lowercase slug matching ``_SLUG_RE``.
        """
        # Lowercase and validate against URL-safe slug pattern.
        cleaned = val.strip().lower()
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid custom tab slug {val!r}.")
        return cleaned

    @field_validator("title")
    @classmethod
    def _clean_title(cls, val: str) -> str:
        """Collapse internal whitespace and require a non-empty tab title.

        Args:
            val: Raw custom tab display title.

        Returns:
            Single-spaced non-empty display title.
        """
        # Collapse repeated whitespace and reject blank titles.
        cleaned = re.sub(r"\s+", " ", val.strip())
        if not cleaned:
            raise ValueError("Tab title is required.")
        return cleaned

    @field_validator("owner_office")
    @classmethod
    def _validate_owner_office(cls, val: str) -> str:
        """Normalize optional modular office desk binding slug.

        Args:
            val: Optional ``owner_office`` slug from the custom tab manifest.

        Returns:
            Normalized lowercase office slug or empty string when unbound.
        """
        # Validate optional office identifier against `_OFFICE_RE`.
        cleaned = val.strip().lower()
        if not _OFFICE_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid owner_office {val!r}.")
        return cleaned


class CookbookCreateTabRequest(BaseModel):
    """Validated JSON request payload for `POST /cookbook-api/create-tab`."""

    model_config = ConfigDict(extra="ignore")

    title: str = Field(default="", max_length=120)
    owner_office: str = Field(default="", max_length=32)

    @field_validator("title", mode="before")
    @classmethod
    def _clean_title(cls, val: object) -> str:
        """Validate and whitespace-normalize incoming tab titles.

        Args:
            val: Raw ``title`` field from the create-tab JSON request.

        Returns:
            Whitespace-normalized title string.
        """
        # Coerce null to empty string and reject non-string types before regex cleanup.
        if val is None:
            return ""
        # Require string type before collapsing internal whitespace.
        if not isinstance(val, str):
            raise ValueError("title must be a string.")
        return re.sub(r"\s+", " ", val.strip())

    @field_validator("owner_office", mode="before")
    @classmethod
    def _clean_office(cls, val: object) -> str:
        """Validate optional office-desk slug binding for a new Cookbook tab.

        Args:
            val: Raw ``owner_office`` field from the create-tab JSON request.

        Returns:
            Normalized lowercase office slug or empty string when unbound.
        """
        # Treat null as unbound (empty string) and reject non-string JSON types.
        if val is None:
            return ""
        if not isinstance(val, str):
            raise ValueError("owner_office must be a string.")
        # Enforce lowercase identifier pattern matching `OfficeWorkspaceSpec.office_id`.
        cleaned = val.strip().lower()
        if not _OFFICE_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid owner_office {val!r}.")
        return cleaned


class CookbookCreatePageRequest(BaseModel):
    """Validated JSON request payload for `POST /cookbook-api/create`."""

    model_config = ConfigDict(extra="ignore")

    section: str = Field(default="", max_length=64)
    title: str = Field(default="", max_length=160)
    brief: str = Field(default="", max_length=600)

    @field_validator("section", "title", "brief", mode="before")
    @classmethod
    def _check_str(cls, val: object) -> str:
        """Require string inputs for page creation fields and collapse whitespace.

        Args:
            val: Raw ``section``, ``title``, or ``brief`` value from the request.

        Returns:
            Whitespace-collapsed string value.
        """
        # Normalize null to empty string while rejecting non-string JSON payloads.
        if val is None:
            return ""
        # Enforce string type before whitespace normalization.
        if not isinstance(val, str):
            raise ValueError("Field must be a string.")
        return re.sub(r"\s+", " ", val.strip())


class CookbookPathRequest(BaseModel):
    """Base validated payload carrying a Cookbook relative Markdown path."""

    model_config = ConfigDict(extra="ignore")

    path: str = Field(default="", max_length=256)

    @field_validator("path", mode="before")
    @classmethod
    def _check_path(cls, val: object) -> str:
        """Validate relative Cookbook Markdown path as a trimmed string.

        Args:
            val: Raw ``path`` field from a Cookbook CMS JSON request.

        Returns:
            Trimmed relative path string.
        """
        # Coerce null to empty string and reject non-string types cleanly.
        if val is None:
            return ""
        # Require string path before trimming outer whitespace.
        if not isinstance(val, str):
            raise ValueError("path must be a string.")
        return val.strip()


class CookbookDeleteTabRequest(BaseModel):
    """Validated JSON request payload for `POST /cookbook-api/delete-tab`."""

    model_config = ConfigDict(extra="ignore")

    slug: str = Field(default="", max_length=64)

    @field_validator("slug", mode="before")
    @classmethod
    def _check_slug(cls, val: object) -> str:
        """Validate custom tab slug string prior to deletion checks.

        Args:
            val: Raw ``slug`` field from the delete-tab JSON request.

        Returns:
            Trimmed custom tab slug string.
        """
        # Normalize null to empty string and reject non-string JSON types.
        if val is None:
            return ""
        # Require string slug before trimming whitespace.
        if not isinstance(val, str):
            raise ValueError("slug must be a string.")
        return val.strip()


class CookbookUnlockRequest(CookbookPathRequest):
    """Validated JSON request payload for `POST /cookbook-api/unlock`."""

    force: bool = False


class CookbookSaveRequest(CookbookPathRequest):
    """Validated JSON request payload for `POST /cookbook-api/save` (with #347 expected_revision seam)."""

    content: str
    frontmatter: dict[str, Any] | None = None
    expected_revision: int | None = Field(default=None, ge=0)

    @field_validator("content", mode="before")
    @classmethod
    def _require_content_str(cls, val: object) -> str:
        """Reject non-string Markdown body payloads without stripping intentional newlines."""
        if not isinstance(val, str):
            raise ValueError("content must be a string.")
        return val


class CookbookCycleRunRequest(CookbookPathRequest):
    """Validated JSON request payload for `POST /cookbook-api/cycle-run`."""

    cycle_label: str = Field(default="", max_length=120)
    epic_id: str = Field(default="", max_length=64)

    @field_validator("cycle_label", "epic_id", mode="before")
    @classmethod
    def _check_optional_str(cls, val: object) -> str:
        """Trim optional cycle-run metadata strings and reject non-string inputs.

        Args:
            val: Raw ``cycle_label`` or ``epic_id`` value from the cycle-run request.

        Returns:
            Trimmed metadata string.
        """
        # Convert null values to empty strings while rejecting numeric/list inputs.
        if val is None:
            return ""
        # Enforce string type before trimming outer whitespace.
        if not isinstance(val, str):
            raise ValueError("Field must be a string.")
        return val.strip()


# ---------------------------------------------------------------------------
# 3. Workspace Broker & Quarantine Webhook Contracts
# ---------------------------------------------------------------------------


class WorkspaceResolveQuery(BaseModel):
    """Validated query + identity assertion contract for `workspace_broker.py` resolve requests."""

    model_config = ConfigDict(extra="ignore")

    kind: Literal["ide", "tabularis"] = "ide"
    email: str = Field(..., min_length=3, max_length=160)
    groups: tuple[str, ...] = ()

    @field_validator("email")
    @classmethod
    def _validate_email(cls, val: str) -> str:
        """Normalize verified OIDC principal email and reject whitespace or missing `@`.

        Args:
            val: Verified caller email forwarded from OIDC headers.

        Returns:
            Lowercase trimmed email address.
        """
        # Lowercase email and reject malformed addresses containing spaces or no `@`.
        cleaned = val.strip().lower()
        if "@" not in cleaned or " " in cleaned:
            raise ValueError(f"Invalid verified principal email {val!r}.")
        return cleaned


class QuarantineAlertPayload(BaseModel):
    """Validated Dagster quarantine / failure alert payload for `frappe_webhook_router.py`."""

    model_config = ConfigDict(extra="ignore")

    alert_code: str = Field(..., min_length=2, max_length=96)
    details: str = Field(default="", max_length=8000)
    source_asset: str = Field(default="", max_length=160)
    run_id: str = Field(default="", max_length=96)

    @field_validator("alert_code")
    @classmethod
    def _validate_code(cls, val: str) -> str:
        """Normalize and validate uppercase Dagster quarantine alert identifiers.

        Args:
            val: Raw quarantine ``alert_code`` string.

        Returns:
            Uppercase validated alert identifier.
        """
        # Uppercase and verify alert identifier matches canonical rule naming.
        cleaned = val.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,95}", cleaned):
            raise ValueError(f"Invalid alert_code {val!r}.")
        return cleaned


class SlaTierConfig(BaseModel):
    """SLA response/resolution policy definition inside `intake_schemas.yaml`."""

    model_config = ConfigDict(extra="allow")

    first_response_hours: int = Field(..., ge=1)
    target_resolution_hours: int | None = Field(default=None, ge=1)
    escalation: list[str] = Field(default_factory=list)


class StewardRoutingRule(BaseModel):
    """Domain steward routing metadata inside `intake_schemas.yaml`."""

    model_config = ConfigDict(extra="allow")

    openmetadata_domain: str = Field(..., min_length=1, max_length=120)
    steward_role: str = Field(..., min_length=1, max_length=96)
    steward_title: str = Field(default="", max_length=160)
    queue: str = Field(..., min_length=1, max_length=96)


class QuarantineWebhookRule(BaseModel):
    """Declarative alert/quarantine/job-failure routing rule inside `intake_schemas.yaml`."""

    model_config = ConfigDict(extra="allow")

    alert_code: str = Field(..., min_length=2, max_length=96)
    quarantine_table: str = Field(default="", max_length=120)
    default_sla: str = Field(..., min_length=2, max_length=48)
    target_domain: str = Field(..., min_length=1, max_length=120)
    steward_role: str = Field(..., min_length=1, max_length=96)
    dual_control_required: bool = False
    auto_attach_runbook: str = Field(default="", max_length=160)

    @field_validator("alert_code")
    @classmethod
    def _validate_rule_code(cls, val: str) -> str:
        """Normalize and validate alert rule identifier format.

        Args:
            val: Raw alert rule code string from ``intake_schemas.yaml``.

        Returns:
            Normalized uppercase alert code string.
        """
        cleaned = val.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,95}", cleaned):
            raise ValueError(f"Invalid alert_code {val!r}.")
        return cleaned


class IntakeSchemasConfig(BaseModel):
    """Validated root Pydantic contract for `05-service-delivery-and-pm/ticketing/intake_schemas.yaml`."""

    model_config = ConfigDict(extra="allow")

    version: str = Field(default="1.0")
    platform: str = Field(default="")
    default_queue: str = Field(default="admin", min_length=1, max_length=96)
    sla_tiers: dict[str, SlaTierConfig] = Field(default_factory=dict)
    steward_routing_by_domain: dict[str, StewardRoutingRule] = Field(default_factory=dict)
    quarantine_webhook_routing: list[QuarantineWebhookRule] = Field(default_factory=list)
    intake_forms: list[dict[str, Any]] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# 4. Persisted Verification Attestation Ledger Contract (`verification_ledger.py`)
# ---------------------------------------------------------------------------

AttestationStatus = Literal["PASS", "FAIL", "PROVISIONAL", "WAIVED"]
AttestationTier = Literal["tier1_ci", "tier2_live_local", "tier3_operator_cutover"]


class VerificationLedgerEntry(BaseModel):
    """Validated tamper-evident hash-chained row in `data/audit/verification_ledger.jsonl`."""

    model_config = ConfigDict(extra="forbid")

    timestamp_utc: str = Field(..., min_length=10, max_length=64)
    suite: str = Field(..., min_length=1, max_length=96)
    standard_id: str = Field(..., min_length=1, max_length=120)
    tier: AttestationTier
    status: AttestationStatus
    mode: str = Field(..., min_length=1, max_length=48)
    target: str = Field(..., min_length=1, max_length=256)
    git_commit: str = Field(..., min_length=1, max_length=64)
    host_os: str = Field(..., min_length=1, max_length=48)
    host_arch: str = Field(..., min_length=1, max_length=48)
    detail: str = Field(default="", max_length=4000)
    evidence: dict[str, Any] = Field(default_factory=dict)
    hash_alg: Literal["sha256", "sha384", "sha512"] = "sha256"
    prev_sha256: str = Field(..., min_length=1, max_length=128)
    entry_sha256: str = Field(..., min_length=64, max_length=128)

    @field_validator("prev_sha256")
    @classmethod
    def _validate_prev_hash(cls, val: str) -> str:
        """Accept either the GENESIS sentinel or a valid hex digest for hash chaining.

        Args:
            val: Previous ledger row digest or ``"GENESIS"``.

        Returns:
            Validated predecessor hash string.
        """
        # Allow GENESIS for the first row or a 64-96 hex digest for chained rows.
        cleaned = val.strip()
        if cleaned == "GENESIS" or _SHA_HEX_RE.fullmatch(cleaned.lower()):
            return cleaned
        raise ValueError(f"Invalid prev_sha256 digest {val!r}.")

    @field_validator("entry_sha256")
    @classmethod
    def _validate_entry_hash(cls, val: str) -> str:
        """Require lowercase hexadecimal SHA-256/384/512 digest on persisted ledger rows.

        Args:
            val: Computed canonical entry digest string.

        Returns:
            Lowercase hexadecimal digest string.
        """
        # Enforce strict hex digest format before persisting tamper-evident JSONL.
        cleaned = val.strip().lower()
        if not _SHA_HEX_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid entry_sha256 digest {val!r}.")
        return cleaned


# ---------------------------------------------------------------------------
# 5. Shared `/projects/`, Retention & Export Contracts (M0.6.2 -> v1.0.0)
# ---------------------------------------------------------------------------

WorkCategory = Literal[
    "statutory_reporting",
    "accreditation_review",
    "strategic_project",
    "surveys_assessment",
    "integrations_onboarding",
    "governance_sops",
    "data_quality_ops",
    "ad_hoc_request",
]

WORK_CATEGORY_LABELS: dict[WorkCategory, str] = {
    "statutory_reporting": "Statutory & Regulatory",
    "accreditation_review": "Accreditation & Program Review",
    "strategic_project": "Strategic Initiative",
    "surveys_assessment": "Surveys & Assessment",
    "integrations_onboarding": "Integrations & Onboarding",
    "governance_sops": "Governance & SOPs",
    "data_quality_ops": "Data Quality & Operations",
    "ad_hoc_request": "Ad-Hoc Request",
}
EffortUnit = Literal["hours", "days", "weeks", "terms"]
ReportWindowKind = Literal["monthly", "quarterly", "academic_term", "fiscal_year", "custom"]
TimeTrackingMode = Literal["flow_derived", "coarse_fte_blocks", "explicit_hours"]
EpicStatus = Literal["planned", "active", "on_hold", "completed", "archived"]
ExportProfile = Literal["gitops", "statutory", "offramp", "support"]


class TimeScaleConversions(BaseModel):
    """Institution-configurable conversion ratios normalizing any time unit to canonical work-days."""

    hours_per_day: float = Field(default=8.0, gt=0.0, le=24.0)
    days_per_week: float = Field(default=5.0, gt=0.0, le=7.0)
    days_per_term: float = Field(default=60.0, gt=0.0, le=260.0)

    def to_work_days(self, value: float, unit: EffortUnit) -> float:
        """Convert a duration in `hours`, `days`, `weeks`, or `terms` to canonical work-days.

        Args:
            value: Numeric effort magnitude expressed in ``unit``.
            unit: Time-scale unit (``hours``, ``days``, ``weeks``, or ``terms``).

        Returns:
            Equivalent effort expressed in canonical work-days.
        """
        # Convert hours and days directly using configured daily ratio.
        if unit == "hours":
            return value / self.hours_per_day
        if unit == "days":
            return value
        # Scale multi-day units (`weeks` and `terms`) to work-days for Gantt rollups.
        if unit == "weeks":
            return value * self.days_per_week
        return value * self.days_per_term


class EffortBandSpec(BaseModel):
    """Explicit opt-in effort band supporting flexible time units and associated tags (e.g., `2-3d · S`, `2-4h · Quick`)."""

    band: str = Field(..., min_length=1, max_length=24)
    unit: EffortUnit = "days"
    min_value: float = Field(..., ge=0.25, le=365.0)
    max_value: float = Field(..., ge=0.25, le=365.0)
    default_value: float = Field(..., ge=0.25, le=365.0)
    tags: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, val: list[str]) -> list[str]:
        """Normalize and deduplicate band-level tags."""
        return _normalize_tags(val)

    @model_validator(mode="after")
    def _validate_bounds(self) -> EffortBandSpec:
        """Enforce monotonic `[min_value, default_value, max_value]` ordering.

        Returns:
            Validated ``EffortBandSpec`` instance.
        """
        # Reject inverted effort ranges before Gantt math consumes the band.
        if self.min_value > self.max_value:
            raise ValueError("EffortBandSpec min_value cannot exceed max_value.")
        # Require default_value to lie inside the declared [min_value, max_value] range.
        if not (self.min_value <= self.default_value <= self.max_value):
            raise ValueError("EffortBandSpec default_value must fall within [min_value, max_value].")
        return self

    def normalized_days(self, conversions: TimeScaleConversions | None = None) -> float:
        """Return `default_value` normalized to canonical work-days for Gantt and FTE rollups."""
        conv = conversions or TimeScaleConversions()
        return conv.to_work_days(self.default_value, self.unit)

    def display_label(self) -> str:
        """Render time-first label (`2-4h · Quick`, `1d · XS`, `2-3d · S`, `4-6w · Phase`, `1 term · Program`).

        Returns:
            Formatted time-first display string with band label trailing.
        """
        # Drop trailing `.0` on whole-number endpoints for compact UI badges.
        lo = int(self.min_value) if self.min_value.is_integer() else self.min_value
        hi = int(self.max_value) if self.max_value.is_integer() else self.max_value
        range_str = f"{lo}" if lo == hi else f"{lo}-{hi}"
        # Attach unit abbreviation (`h`, `d`, `w`) or singular/plural `term(s)`.
        if self.unit == "hours":
            span = f"{range_str}h"
        elif self.unit == "days":
            # Render days with compact `d` suffix.
            span = f"{range_str}d"
        elif self.unit == "weeks":
            # Render weeks with compact `w` suffix.
            span = f"{range_str}w"
        else:
            # Render singular `term` for exact 1-term bands and `terms` otherwise.
            suffix = "term" if lo == hi and lo == 1 else "terms"
            span = f"{range_str} {suffix}"
        # Place time estimate first and band tag second per Higher-Ed UX convention.
        return f"{span} · {self.band}"


class CoordinationBufferConfig(BaseModel):
    """Configurable business-day wait buffers for higher-ed cross-office and vendor handoffs."""

    internal_days: int = Field(default=0, ge=0, le=60)
    cross_office_days: int = Field(default=10, ge=0, le=60)
    external_vendor_days: int = Field(default=15, ge=0, le=90)


def default_effort_bands() -> list[EffortBandSpec]:
    """Return conservative default work-day effort bands (`1d · XS` through `10-15d · L`).

    Returns:
        Four-tier list of ``EffortBandSpec`` defaults calibrated for higher-ed analytics.
    """
    # Conservative higher-ed work-day defaults designed to avoid over-promising timelines.
    return [
        EffortBandSpec(band="XS", unit="days", min_value=1.0, max_value=1.0, default_value=1.0, tags=["quick-turn"]),
        EffortBandSpec(band="S", unit="days", min_value=2.0, max_value=3.0, default_value=2.5, tags=["standard"]),
        EffortBandSpec(band="M", unit="days", min_value=5.0, max_value=7.0, default_value=6.0, tags=["cross-office"]),
        # Large band captures multi-week strategic or cross-office deliverables.
        EffortBandSpec(band="L", unit="days", min_value=10.0, max_value=15.0, default_value=12.0, tags=["strategic"]),
    ]


class EffortScaleConfig(BaseModel):
    """Pluggable work-sizing scale with flexible time units, associated tags, and explicit opt-in sizing (#301)."""

    scale_id: str = Field(default="default", min_length=1, max_length=48)
    mode: Literal["banded", "none", "custom"] = "banded"
    default_unit: EffortUnit = "days"
    time_tracking_mode: TimeTrackingMode = "flow_derived"
    conversions: TimeScaleConversions = Field(default_factory=TimeScaleConversions)
    bands: list[EffortBandSpec] = Field(default_factory=default_effort_bands)
    coordination_buffers: CoordinationBufferConfig = Field(default_factory=CoordinationBufferConfig)

    @field_validator("scale_id")
    @classmethod
    def _validate_scale_id(cls, val: str) -> str:
        """Validate lowercase slug identifier for named office/institution effort scales.

        Args:
            val: Candidate scale identifier slug.

        Returns:
            Normalized lowercase scale identifier.
        """
        # Enforce URL-safe lowercase slug format for persisted scale configs.
        cleaned = val.strip().lower()
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid scale_id {val!r}.")
        return cleaned


class EpicSpec(BaseModel):
    """Canonical `/projects/` Epic & Gantt specification aligned with Frappe, Cookbook, and MinIO vaults."""

    epic_id: str = Field(..., min_length=2, max_length=64)
    title: str = Field(..., min_length=2, max_length=160)
    work_category: WorkCategory = "strategic_project"
    owner_office: str = Field(default="", max_length=32)
    requesting_unit: str = Field(default="", max_length=120)
    initiative_id: str = Field(default="", max_length=64)
    academic_term: str = Field(default="", max_length=16)
    effort_scale_id: str = Field(default="default", max_length=48)
    effort_band: str = Field(default="", max_length=24)
    tags: list[str] = Field(default_factory=list)
    epic_fte: float = Field(default=0.5, gt=0.0, le=20.0)
    start_date: str = Field(default="", max_length=10)
    target_end_date: str = Field(default="", max_length=10)
    status: EpicStatus = "planned"
    sop_id: str = Field(default="", max_length=32)
    statutory_manifest_sha256: str = Field(default="", max_length=96)
    linked_ticket_ids: list[str] = Field(default_factory=list)

    @field_validator("epic_id", "effort_scale_id")
    @classmethod
    def _validate_slug(cls, val: str) -> str:
        """Enforce lowercase URL-safe identifiers for epics and referenced effort scales.

        Args:
            val: Candidate ``epic_id`` or ``effort_scale_id`` slug.

        Returns:
            Normalized lowercase identifier slug.
        """
        # Lowercase and verify identifier against `_SLUG_RE`.
        cleaned = val.strip().lower()
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid identifier {val!r}.")
        return cleaned

    @field_validator("owner_office")
    @classmethod
    def _validate_office(cls, val: str) -> str:
        """Validate optional owning office desk slug.

        Args:
            val: Candidate ``owner_office`` slug.

        Returns:
            Normalized lowercase office slug or empty string.
        """
        # Match optional office identifier against `_OFFICE_RE`.
        cleaned = val.strip().lower()
        if not _OFFICE_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid owner_office {val!r}.")
        return cleaned

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, val: list[str]) -> list[str]:
        """Normalize and deduplicate epic-level tags."""
        return _normalize_tags(val)

    @field_validator("start_date", "target_end_date")
    @classmethod
    def _validate_iso_date(cls, val: str) -> str:
        """Validate optional ISO-8601 `YYYY-MM-DD` Gantt schedule boundary dates.

        Args:
            val: Candidate ISO date string (or empty string when unscheduled).

        Returns:
            Trimmed ``YYYY-MM-DD`` string or empty string.
        """
        # Accept blank unscheduled dates or strict ISO-8601 `YYYY-MM-DD` format.
        cleaned = val.strip()
        if not _ISO_DATE_RE.fullmatch(cleaned):
            raise ValueError(f"Expected YYYY-MM-DD date string (got {val!r}).")
        return cleaned


class BandCalibrationStats(BaseModel):
    """Band-level planned vs. observed Frappe flow calibration (system calibration, zero individual ranking)."""

    model_config = ConfigDict(extra="forbid")

    band: str = Field(..., min_length=1, max_length=24)
    unit: EffortUnit = "days"
    sized_item_count: int = Field(default=0, ge=0)
    target_min_days: float = Field(default=0.0, ge=0.0)
    target_max_days: float = Field(default=0.0, ge=0.0)
    observed_median_active_days: float = Field(default=0.0, ge=0.0)
    observed_p85_active_days: float = Field(default=0.0, ge=0.0)
    observed_median_hold_days: float = Field(default=0.0, ge=0.0)
    tags: list[str] = Field(default_factory=list)

    @field_validator("tags")
    @classmethod
    def _validate_tags(cls, val: list[str]) -> list[str]:
        """Normalize and deduplicate calibration tag filters."""
        return _normalize_tags(val)


class FrappeFlowMetrics(BaseModel):
    """Observed Frappe Helpdesk ticket flow statistics (explicitly separating sized vs. unsized volume)."""

    model_config = ConfigDict(extra="forbid")

    tickets_opened: int = Field(default=0, ge=0)
    tickets_closed: int = Field(default=0, ge=0)
    sized_ticket_count: int = Field(default=0, ge=0)
    unsized_ticket_count: int = Field(default=0, ge=0)
    median_first_response_hours: float = Field(default=0.0, ge=0.0)
    median_active_business_days: float = Field(default=0.0, ge=0.0)
    p85_active_business_days: float = Field(default=0.0, ge=0.0)
    median_wait_on_hold_days: float = Field(default=0.0, ge=0.0)
    p85_wait_on_hold_days: float = Field(default=0.0, ge=0.0)
    sla_attainment_pct: float | None = Field(default=None, ge=0.0, le=100.0)
    tickets_by_type: dict[str, int] = Field(default_factory=dict)
    tickets_by_tag: dict[str, int] = Field(default_factory=dict)
    tickets_by_band: dict[str, int] = Field(default_factory=dict)


class WorkReportSummary(BaseModel):
    """Office/Category/Tag-level executive Work Report aggregate (zero per-individual ranking fields)."""

    model_config = ConfigDict(extra="forbid")

    period_label: str = Field(..., min_length=2, max_length=64)
    window_kind: ReportWindowKind = "academic_term"
    academic_term: str = Field(default="", max_length=16)
    owner_office: str = Field(default="all", max_length=32)
    time_tracking_mode: TimeTrackingMode = "flow_derived"
    small_bucket_threshold: int = Field(default=3, ge=0, le=50)
    fte_share_by_category: dict[WorkCategory, float] = Field(default_factory=dict)
    tickets_by_requesting_unit: dict[str, int] = Field(default_factory=dict)
    frappe_flow: FrappeFlowMetrics = Field(default_factory=FrappeFlowMetrics)
    band_calibration: list[BandCalibrationStats] = Field(default_factory=list)
    kb_deflection_views: int = Field(default=0, ge=0)
    completed_epics: int = Field(default=0, ge=0)


_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")

RetentionAnchorKind = Literal[
    "term_turnover",
    "award_year_end",
    "last_attended_award_year_end",
    "final_financial_report",
    "agreement_expiration",
    "completion_date",
    "fiscal_year_close",
    "last_use",
    "underlying_record",
    "permanent",
]
SanitizationMethod = Literal["clear", "crypto_erase", "protected_permanent"]
DispositionMode = Literal["report_only", "approved_execute"]


class RetentionPolicyRule(BaseModel):
    """Declarative records retention & defensible disposition rule (GLBA / HEA Title IV / FERPA / NIST SP 800-88)."""

    record_class: str = Field(..., min_length=2, max_length=96)
    data_store: str = Field(default="", max_length=160)
    authority: str = Field(..., min_length=2, max_length=200)
    authority_verified_as_of: str = Field(default="", max_length=16)
    jurisdiction_schedule_ref: str = Field(default="", max_length=120)
    retention_anchor: RetentionAnchorKind = "fiscal_year_close"
    min_retention_days: int = Field(..., ge=0, le=36500)
    max_retention_days: int | None = Field(default=None, ge=1, le=36500)
    disposition_action: Literal["archive_worm", "purge_verified", "archival_review", "hold"] = "archive_worm"
    sanitization_method: SanitizationMethod = "clear"
    never_purge: bool = False
    external_attestation_required: bool = False
    statutory_erasure_exemption: str = Field(default="", max_length=200)
    notes: str = Field(default="", max_length=400)

    @field_validator("authority_verified_as_of")
    @classmethod
    def _validate_authority_date(cls, value: str) -> str:
        """Validate optional per-rule regulatory verification date format."""
        if not _ISO_DATE_RE.fullmatch(value):
            raise ValueError("authority_verified_as_of must be YYYY-MM-DD or empty.")
        return value

    @model_validator(mode="after")
    def _validate_window(self) -> RetentionPolicyRule:
        """Ensure retention ceiling and permanent-protection rules remain internally consistent.

        Returns:
            Validated ``RetentionPolicyRule`` instance.
        """
        # Reject ceiling values shorter than the statutory minimum retention floor.
        if self.max_retention_days is not None and self.max_retention_days < self.min_retention_days:
            raise ValueError("max_retention_days cannot be less than min_retention_days.")
        # Permanent records marked never_purge cannot request automated purge execution.
        if self.never_purge and self.disposition_action == "purge_verified":
            raise ValueError("never_purge=True cannot pair with disposition_action='purge_verified'.")
        return self


class LegalHoldSpec(BaseModel):
    """Active or released litigation, FERPA inspection (`34 CFR § 99.10(e)`), or Title IV audit hold (`34 CFR § 668.24(e)(3)`)."""

    hold_id: str = Field(..., min_length=2, max_length=64)
    hold_type: Literal["legal_hold", "ferpa_inspection_request", "title_iv_audit", "irb_hold"] = "legal_hold"
    reason: str = Field(..., min_length=3, max_length=300)
    issued_by: str = Field(..., min_length=2, max_length=120)
    issued_at_utc: str = Field(..., min_length=10, max_length=64)
    scope_record_classes: list[str] = Field(default_factory=list)
    scope_term_codes: list[str] = Field(default_factory=list)
    scope_offices: list[str] = Field(default_factory=list)
    scope_record_ids: list[str] = Field(default_factory=list)
    scope_custodians: list[str] = Field(default_factory=list)
    review_due_utc: str = Field(default="", max_length=64)
    released_by: str = Field(default="", max_length=120)
    released_at_utc: str = Field(default="", max_length=64)
    release_reason: str = Field(default="", max_length=300)
    active: bool = True

    @model_validator(mode="after")
    def _validate_release_audit(self) -> LegalHoldSpec:
        """Ensure released legal holds always capture both approver and release timestamp."""
        if not self.active and (bool(self.released_by) != bool(self.released_at_utc)):
            raise ValueError("Released legal holds must record both released_by and released_at_utc.")
        return self


class RetentionPolicyConfig(BaseModel):
    """Platform-wide declarative retention & disposition policy (`deploy/retention_policy.json`)."""

    schema_version: Literal["1.0"] = "1.0"
    policy_verified_as_of: str = Field(default="2026-12-23", max_length=16)
    kanban_sweep_after_days: int = Field(default=7, ge=1, le=90)
    frappe_warm_days: int = Field(default=365, ge=30, le=3650)
    disposition_mode: DispositionMode = "report_only"
    require_dual_control_approval: bool = True
    glba_annual_review_required: bool = True
    itsm_archive_bucket: str = Field(default="lakehouse-itsm-archive", min_length=3, max_length=63)
    rules: list[RetentionPolicyRule] = Field(default_factory=list)
    active_holds: list[LegalHoldSpec] = Field(default_factory=list)

    @field_validator("policy_verified_as_of")
    @classmethod
    def _validate_policy_date(cls, value: str) -> str:
        """Validate policy-level regulatory currency date in ISO YYYY-MM-DD format."""
        if not _ISO_DATE_RE.fullmatch(value):
            raise ValueError("policy_verified_as_of must be YYYY-MM-DD.")
        return value


class ArchivedTicketRecord(BaseModel):
    """Lossless cold SQL archive record preserving multi-year Work Report flow stats and retention metadata."""

    ticket_id: str = Field(..., min_length=1, max_length=64)
    subject: str = Field(default="", max_length=300)
    status: str = Field(default="Archived", max_length=32)
    ticket_type: str = Field(default="", max_length=96)
    priority: str = Field(default="Medium", max_length=32)
    agent_group: str = Field(default="", max_length=64)
    creation: str = Field(default="", max_length=64)
    first_responded_on: str = Field(default="", max_length=64)
    resolution_date: str = Field(default="", max_length=64)
    closed_at: str = Field(default="", max_length=64)
    total_hold_time: float = Field(default=0.0, ge=0.0)
    agreement_status: str = Field(default="", max_length=32)
    user_tags: list[str] = Field(default_factory=list)
    effort_band: str | None = Field(default=None, max_length=24)
    effort_scale_id: str | None = Field(default=None, max_length=48)
    epic_id: str = Field(default="", max_length=64)
    work_category: str = Field(default="", max_length=64)
    owner_office: str = Field(default="", max_length=32)
    academic_term: str = Field(default="", max_length=16)
    academic_year: str = Field(default="", max_length=16)
    requesting_unit: str = Field(default="", max_length=120)
    active_business_days: float = Field(default=0.0, ge=0.0)
    wait_on_hold_days: float = Field(default=0.0, ge=0.0)
    hours_logged: float | None = Field(default=None, ge=0.0)
    retention_class: str = Field(default="general_helpdesk_tickets", max_length=96)
    retain_until_fy: str = Field(default="", max_length=16)
    legal_hold: bool = False
    archived_to_sql_at_utc: str = Field(..., min_length=10, max_length=64)
    payload_sha256: str = Field(..., min_length=64, max_length=64)


class ArchivedCommunicationRecord(BaseModel):
    """Cold SQL archive record for ticket comments / email correspondence (`archive_itsm.communications`)."""

    comm_id: str = Field(..., min_length=1, max_length=64)
    ticket_id: str = Field(..., min_length=1, max_length=64)
    academic_year: str = Field(default="", max_length=16)
    term_code: str = Field(default="", max_length=16)
    sender_role: str = Field(default="", max_length=64)
    sent_at_utc: str = Field(default="", max_length=64)
    content_sha256: str = Field(..., min_length=64, max_length=64)
    content: str = Field(default="")


class ArchivedAttachmentRecord(BaseModel):
    """Cold SQL + MinIO WORM archive metadata for ticket attachments (`archive_itsm.attachments`)."""

    attachment_id: str = Field(..., min_length=1, max_length=64)
    ticket_id: str = Field(..., min_length=1, max_length=64)
    academic_year: str = Field(default="", max_length=16)
    term_code: str = Field(default="", max_length=16)
    file_name: str = Field(..., min_length=1, max_length=255)
    worm_object_key: str = Field(..., min_length=1, max_length=512)
    size_bytes: int = Field(default=0, ge=0)
    content_sha256: str = Field(..., min_length=64, max_length=64)


class DispositionCandidate(BaseModel):
    """Evaluated record/partition candidate in an Annual Disposition Review Manifest."""

    record_id: str = Field(..., min_length=1, max_length=128)
    record_class: str = Field(..., min_length=2, max_length=96)
    authority: str = Field(..., min_length=2, max_length=200)
    anchor_date: str = Field(..., min_length=10, max_length=16)
    eligible_after_date: str = Field(..., min_length=10, max_length=16)
    sanitization_method: SanitizationMethod
    status: Literal[
        "eligible_for_disposition",
        "pending_archival_review",
        "retained_within_floor",
        "held_suspended",
        "protected_permanent",
    ]
    hold_ids: list[str] = Field(default_factory=list)
    reason: str = Field(default="", max_length=300)


class DispositionReviewManifest(BaseModel):
    """Annual FY-close Disposition Review Manifest (`report_only` default, `16 CFR § 314.4(c)(6)(ii)`)."""

    manifest_id: str = Field(..., min_length=4, max_length=64)
    generated_at_utc: str = Field(..., min_length=10, max_length=64)
    as_of_date: str = Field(..., min_length=10, max_length=16)
    disposition_mode: DispositionMode
    glba_annual_policy_review_due: bool = True
    eligible_count: int = Field(default=0, ge=0)
    archival_review_count: int = Field(default=0, ge=0)
    held_count: int = Field(default=0, ge=0)
    retained_count: int = Field(default=0, ge=0)
    protected_permanent_count: int = Field(default=0, ge=0)
    candidates: list[DispositionCandidate] = Field(default_factory=list)
    manifest_sha256: str = Field(..., min_length=64, max_length=64)


class SanitizationCertificate(BaseModel):
    """Immutable, zero-PII, hash-chained NIST SP 800-88 Rev. 2 Certificate of Sanitization / Destruction."""

    certificate_id: str = Field(..., min_length=4, max_length=64)
    manifest_id: str = Field(..., min_length=4, max_length=64)
    manifest_sha256: str = Field(..., min_length=64, max_length=64)
    executed_at_utc: str = Field(..., min_length=10, max_length=64)
    approver_1: str = Field(..., min_length=2, max_length=120)
    approver_2: str = Field(..., min_length=2, max_length=120)
    purged_record_ids: list[str] = Field(default_factory=list)
    purged_by_class: dict[str, int] = Field(default_factory=dict)
    sanitization_methods: dict[str, SanitizationMethod] = Field(default_factory=dict)
    held_skipped_count: int = Field(default=0, ge=0)
    agreement_ref: str = Field(default="", max_length=120)
    external_attestation_required: bool = False
    prev_sha256: str = Field(..., min_length=64, max_length=64)
    entry_sha256: str = Field(..., min_length=64, max_length=64)

    @field_validator("purged_record_ids")
    @classmethod
    def _reject_direct_pii_in_permanent_certificate(cls, values: list[str]) -> list[str]:
        """Enforce zero-PII hygiene on permanent Certificates of Destruction.

        Args:
            values: List of opaque ticket IDs, partition keys, or salted digests.

        Returns:
            Validated list guaranteed free of raw email addresses and SSN tokens.
        """
        # Reject raw emails or SSN patterns so permanent certificates never leak PII.
        for item in values:
            if "@" in item or _SSN_RE.search(item):
                # Raise a clear validation error guiding callers to opaque IDs or salted hashes.
                raise ValueError(
                    "SanitizationCertificate.purged_record_ids must never contain raw PII "
                    "(emails or SSNs); record opaque ticket IDs, partition keys, or salted digests."
                )
        return values


class MlflowExperimentSpec(BaseModel):
    """Composable Pydantic v2 contract for MLflow experiment metadata and taxonomy-resolved governance tags."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=128)
    description: str = Field(default="", max_length=1000)
    sensitivity_level: str = Field(default="", max_length=64)
    ferpa_tier: str = Field(default="", max_length=64)
    ml_family: str = Field(default="", max_length=64)
    domain_owner: str = Field(default="", max_length=96)
    extra_tags: dict[str, str] = Field(default_factory=dict)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, val: str) -> str:
        """Strip whitespace and reject empty MLflow experiment names.

        Args:
            val: Candidate MLflow experiment name.

        Returns:
            Trimmed non-empty experiment name string.
        """
        cleaned = val.strip()
        if not cleaned:
            raise ValueError("MLflow experiment name must be non-empty.")
        return cleaned

    def to_experiment_tags(self) -> dict[str, str]:
        """Build canonical MLflow experiment tag dictionary omitting empty fields.

        Returns:
            Mapping of normalized experiment tag keys to non-empty string values.
        """
        # Seed tags from caller-provided extra_tags while filtering blank values.
        tags: dict[str, str] = {str(k): str(v) for k, v in self.extra_tags.items() if str(v).strip()}
        if self.sensitivity_level.strip():
            tags.setdefault("sensitivity_level", self.sensitivity_level.strip())
        # Populate FERPA tier tag if configured on the request payload.
        if self.ferpa_tier.strip():
            tags.setdefault("ferpa_tier", self.ferpa_tier.strip())
        # Populate optional ML family and domain owner metadata when specified.
        if self.ml_family.strip():
            tags.setdefault("ml_family", self.ml_family.strip())
        if self.domain_owner.strip():
            tags.setdefault("domain_owner", self.domain_owner.strip())
        # Return merged tag mapping ready for MLflow experiment metadata.
        return tags


class MlflowChampionModelRecord(BaseModel):
    """Typed MLflow 3.x `@champion` registered model summary shared by REST & OpenMetadata sync."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=160)
    version: str = Field(default="1", min_length=1, max_length=32)
    run_id: str = Field(default="", max_length=128)
    algorithm: str = Field(default="XGBoost", min_length=1, max_length=128)
    target: str = Field(default="risk_score", min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    input_tables: tuple[str, ...] = ()
    output_table: str = Field(default="", max_length=160)
    domain_owner: str = Field(default="", max_length=96)
    sensitivity_level: str = Field(default="", max_length=64)
    ferpa_tier: str = Field(default="", max_length=64)
    fairlearn_status: Literal["PASS", "ALERT", "UNAUDITED"] = "UNAUDITED"
    demographic_parity_diff: float | None = None
    max_psi: float | None = None
    roc_auc: float | None = None
    source_url: str = Field(default="", max_length=512)
    storage: str = Field(default="", max_length=512)


class ExportBundleManifest(BaseModel):
    """Shared provenance manifest for statutory vaults (#292), unified exports (#349), off-ramp (#350), and support (#355)."""

    profile: ExportProfile
    schema_version: Literal["1.0"] = "1.0"
    created_at_utc: str = Field(..., min_length=10, max_length=64)
    git_sha: str = Field(..., min_length=4, max_length=64)
    artifact_hashes: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
