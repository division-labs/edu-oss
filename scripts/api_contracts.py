"""Canonical Pydantic v2 HTTP API, JSON manifest, project capacity, retention, and export contracts (#379)."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_OFFICE_RE = re.compile(r"^$|^[a-z0-9][a-z0-9_-]{1,31}$")
_ISO_DATE_RE = re.compile(r"^$|^\d{4}-\d{2}-\d{2}$")
_SHA_HEX_RE = re.compile(r"^[0-9a-f]{64,96}$")


def format_validation_error(exc: Exception) -> str:
    """Render a concise single-line 400 error message from a Pydantic ValidationError."""
    errors_fn = getattr(exc, "errors", None)
    if callable(errors_fn):
        raw_errors = errors_fn()
        if isinstance(raw_errors, list) and raw_errors:
            first = raw_errors[0]
            if isinstance(first, dict):
                loc_parts = [str(p) for p in (first.get("loc") or ()) if str(p)]
                loc_str = ".".join(loc_parts)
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

    @field_validator("question", mode="before")
    @classmethod
    def _coerce_question(cls, val: object) -> str:
        if val is None:
            return ""
        if not isinstance(val, str):
            raise ValueError("question must be a string.")
        return val.strip()


class EduAiEscalateRequest(BaseModel):
    """Validated JSON request payload for `/api/escalate` Frappe/Superset escalation."""

    model_config = ConfigDict(extra="ignore")

    question: str = Field(default="", max_length=4000)
    sql: str = Field(default="", max_length=32000)

    @field_validator("question", "sql", mode="before")
    @classmethod
    def _validate_str_field(cls, val: object) -> str:
        if val is None:
            return ""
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
        cleaned = val.strip().lower()
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid custom tab slug {val!r}.")
        return cleaned

    @field_validator("title")
    @classmethod
    def _clean_title(cls, val: str) -> str:
        cleaned = re.sub(r"\s+", " ", val.strip())
        if not cleaned:
            raise ValueError("Tab title is required.")
        return cleaned

    @field_validator("owner_office")
    @classmethod
    def _validate_owner_office(cls, val: str) -> str:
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
        if val is None:
            return ""
        if not isinstance(val, str):
            raise ValueError("title must be a string.")
        return re.sub(r"\s+", " ", val.strip())

    @field_validator("owner_office", mode="before")
    @classmethod
    def _clean_office(cls, val: object) -> str:
        if val is None:
            return ""
        if not isinstance(val, str):
            raise ValueError("owner_office must be a string.")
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
        if val is None:
            return ""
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
        if val is None:
            return ""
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
        if val is None:
            return ""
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
        if val is None:
            return ""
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
        cleaned = val.strip().upper()
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,95}", cleaned):
            raise ValueError(f"Invalid alert_code {val!r}.")
        return cleaned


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
        cleaned = val.strip()
        if cleaned == "GENESIS" or _SHA_HEX_RE.fullmatch(cleaned.lower()):
            return cleaned
        raise ValueError(f"Invalid prev_sha256 digest {val!r}.")

    @field_validator("entry_sha256")
    @classmethod
    def _validate_entry_hash(cls, val: str) -> str:
        cleaned = val.strip().lower()
        if not _SHA_HEX_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid entry_sha256 digest {val!r}.")
        return cleaned


# ---------------------------------------------------------------------------
# 5. Shared `/projects/`, Retention & Export Contracts (M0.6.2 -> v1.0.0)
# ---------------------------------------------------------------------------

WorkCategory = Literal[
    "statutory_reporting",
    "strategic_project",
    "ad_hoc_request",
    "data_quality_ops",
    "governance_sops",
]
TimeTrackingMode = Literal["flow_derived", "coarse_fte_blocks", "explicit_hours"]
EpicStatus = Literal["planned", "active", "on_hold", "completed", "archived"]
ExportProfile = Literal["gitops", "statutory", "offramp", "support"]


class EffortBandSpec(BaseModel):
    """Single configurable work-day effort band (days-first display, e.g., `2-3d · S`)."""

    band: str = Field(..., min_length=1, max_length=16)
    min_days: float = Field(..., ge=0.25, le=90.0)
    max_days: float = Field(..., ge=0.25, le=120.0)
    default_days: float = Field(..., ge=0.25, le=120.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> EffortBandSpec:
        if self.min_days > self.max_days:
            raise ValueError("EffortBandSpec min_days cannot exceed max_days.")
        if not (self.min_days <= self.default_days <= self.max_days):
            raise ValueError("EffortBandSpec default_days must fall within [min_days, max_days].")
        return self

    def display_label(self) -> str:
        """Render days-first label (`1d · XS`, `2-3d · S`, `5-7d · M`, `10-15d · L`)."""
        lo = int(self.min_days) if self.min_days.is_integer() else self.min_days
        hi = int(self.max_days) if self.max_days.is_integer() else self.max_days
        span = f"{lo}d" if lo == hi else f"{lo}-{hi}d"
        return f"{span} · {self.band}"


class CoordinationBufferConfig(BaseModel):
    """Configurable business-day wait buffers for higher-ed cross-office and vendor handoffs."""

    internal_days: int = Field(default=0, ge=0, le=60)
    cross_office_days: int = Field(default=10, ge=0, le=60)
    external_vendor_days: int = Field(default=15, ge=0, le=90)


def default_effort_bands() -> list[EffortBandSpec]:
    """Return conservative default work-day effort bands (`1d · XS` through `10-15d · L`)."""
    return [
        EffortBandSpec(band="XS", min_days=1.0, max_days=1.0, default_days=1.0),
        EffortBandSpec(band="S", min_days=2.0, max_days=3.0, default_days=2.5),
        EffortBandSpec(band="M", min_days=5.0, max_days=7.0, default_days=6.0),
        EffortBandSpec(band="L", min_days=10.0, max_days=15.0, default_days=12.0),
    ]


class EffortScaleConfig(BaseModel):
    """Pluggable work-sizing and time-tracking configuration for `/projects/` (#301)."""

    mode: Literal["tshirt_days", "none", "custom"] = "tshirt_days"
    time_tracking_mode: TimeTrackingMode = "flow_derived"
    bands: list[EffortBandSpec] = Field(default_factory=default_effort_bands)
    coordination_buffers: CoordinationBufferConfig = Field(default_factory=CoordinationBufferConfig)


class EpicSpec(BaseModel):
    """Canonical `/projects/` Epic & Gantt specification aligned with Frappe, Cookbook, and MinIO vaults."""

    epic_id: str = Field(..., min_length=2, max_length=64)
    title: str = Field(..., min_length=2, max_length=160)
    work_category: WorkCategory = "strategic_project"
    owner_office: str = Field(default="", max_length=32)
    requesting_unit: str = Field(default="", max_length=120)
    initiative_id: str = Field(default="", max_length=64)
    epic_fte: float = Field(default=0.5, gt=0.0, le=20.0)
    start_date: str = Field(default="", max_length=10)
    target_end_date: str = Field(default="", max_length=10)
    status: EpicStatus = "planned"
    sop_id: str = Field(default="", max_length=32)
    statutory_manifest_sha256: str = Field(default="", max_length=96)
    linked_ticket_ids: list[str] = Field(default_factory=list)

    @field_validator("epic_id")
    @classmethod
    def _validate_epic_id(cls, val: str) -> str:
        cleaned = val.strip().lower()
        if not _SLUG_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid epic_id {val!r}.")
        return cleaned

    @field_validator("owner_office")
    @classmethod
    def _validate_office(cls, val: str) -> str:
        cleaned = val.strip().lower()
        if not _OFFICE_RE.fullmatch(cleaned):
            raise ValueError(f"Invalid owner_office {val!r}.")
        return cleaned

    @field_validator("start_date", "target_end_date")
    @classmethod
    def _validate_iso_date(cls, val: str) -> str:
        cleaned = val.strip()
        if not _ISO_DATE_RE.fullmatch(cleaned):
            raise ValueError(f"Expected YYYY-MM-DD date string (got {val!r}).")
        return cleaned


class WorkReportSummary(BaseModel):
    """Office/Category-level executive Work Report aggregate (zero per-individual ranking fields)."""

    model_config = ConfigDict(extra="forbid")

    period_label: str = Field(..., min_length=2, max_length=64)
    owner_office: str = Field(default="all", max_length=32)
    time_tracking_mode: TimeTrackingMode = "flow_derived"
    fte_share_by_category: dict[WorkCategory, float] = Field(default_factory=dict)
    tickets_by_requesting_unit: dict[str, int] = Field(default_factory=dict)
    median_active_business_days: float = Field(default=0.0, ge=0.0)
    median_wait_on_hold_days: float = Field(default=0.0, ge=0.0)
    kb_deflection_views: int = Field(default=0, ge=0)
    completed_epics: int = Field(default=0, ge=0)


class RetentionPolicyRule(BaseModel):
    """Declarative records retention & defensible disposition rule for `#302` (GLBA / HEA Title IV)."""

    record_class: str = Field(..., min_length=2, max_length=96)
    authority: str = Field(..., min_length=2, max_length=160)
    min_retention_days: int = Field(..., ge=0, le=36500)
    max_retention_days: int | None = Field(default=None, ge=1, le=36500)
    disposition_action: Literal["archive_worm", "purge_verified", "hold"] = "archive_worm"

    @model_validator(mode="after")
    def _validate_window(self) -> RetentionPolicyRule:
        if self.max_retention_days is not None and self.max_retention_days < self.min_retention_days:
            raise ValueError("max_retention_days cannot be less than min_retention_days.")
        return self


class ExportBundleManifest(BaseModel):
    """Shared provenance manifest for statutory vaults (#292), unified exports (#349), off-ramp (#350), and support (#355)."""

    profile: ExportProfile
    schema_version: Literal["1.0"] = "1.0"
    created_at_utc: str = Field(..., min_length=10, max_length=64)
    git_sha: str = Field(..., min_length=4, max_length=64)
    artifact_hashes: dict[str, str] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
