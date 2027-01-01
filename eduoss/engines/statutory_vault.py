"""MinIO Statutory Filing Vault, Dual-Control Census Restatement Gate, and Quiet Platform Freshness Status (#292)."""

from __future__ import annotations

from eduoss.core.clients import connect_duckdb

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

REPO_ROOT = Path(__file__).resolve().parents[2]
_BI_DIR = str(REPO_ROOT / "04-bi-and-analytics")
_AI_DIR = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
_TICKET_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
for _p in (str(REPO_ROOT), _BI_DIR, _AI_DIR, _TICKET_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ai_assistant import audit_ledger as _audit_ledger
from eduoss.contracts.api import ExportBundleManifest
from eduoss.authz.store import RbacPolicyStore

DEFAULT_STATUTORY_BUCKET = os.getenv("MINIO_BUCKET_STATUTORY", "lakehouse-statutory-filings").strip() or "lakehouse-statutory-filings"
DEFAULT_VAULT_MIRROR_DIR = REPO_ROOT / "data" / "exports" / "statutory_vault"
DEFAULT_RECONCILE_REPORT_PATH = REPO_ROOT / "data" / "exports" / "reconciliation_report.json"
DEFAULT_PLATFORM_STATUS_PATH = REPO_ROOT / "data" / "exports" / "platform_status.json"
DEFAULT_RESTATEMENT_LEDGER_PATH = REPO_ROOT / "data" / "audit" / "restatement_ledger.jsonl"

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")

ReconciliationBadge = Literal["Reconciled", "Unverified Baseline", "Variance Detected"]
HealthState = Literal["ok", "warn", "error"]
DEFAULT_DAGSTER_FAILURE_ALERTS_PATH = REPO_ROOT / "data" / "audit" / "dagster_failure_alerts.jsonl"


class _MinioClientLike(Protocol):
    """Minimal MinIO/S3 client protocol satisfied by `minio.Minio` and test doubles."""

    def bucket_exists(self, bucket_name: str) -> bool: ...
    def make_bucket(self, bucket_name: str) -> object: ...
    def fput_object(self, bucket_name: str, object_name: str, file_path: str) -> object: ...


class _FrappeCommentClientLike(Protocol):
    """Minimal Frappe Helpdesk client protocol for posting statutory reconciliation comments."""

    def add_ticket_comment(self, ticket_id: str, comment_text: str) -> object: ...


class DualControlRestatementRequest(BaseModel):
    """Validated two-principal approval contract for post-freeze census restatement (`snapshot_version > 1`)."""

    model_config = ConfigDict(extra="forbid")

    term_code: str = Field(..., min_length=3, max_length=24)
    prev_snapshot_version: int = Field(default=1, ge=1, le=99)
    new_snapshot_version: int = Field(default=2, ge=2, le=100)
    approver_1_email: str = Field(..., min_length=3, max_length=160)
    approver_2_email: str = Field(..., min_length=3, max_length=160)
    frappe_ticket_id: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=8, max_length=2000)
    epic_id: str = Field(default="", max_length=64)
    sop_id: str = Field(default="SOP-01", max_length=32)

    @field_validator("term_code", "frappe_ticket_id", "reason", "epic_id", "sop_id")
    @classmethod
    def _strip_text(cls, val: str) -> str:
        return val.strip()

    @field_validator("approver_1_email", "approver_2_email")
    @classmethod
    def _norm_email(cls, val: str) -> str:
        cleaned = val.strip().lower()
        if "@" not in cleaned or " " in cleaned:
            raise ValueError(f"Invalid approver email {val!r}.")
        return cleaned

    @model_validator(mode="after")
    def _check_monotonic_and_distinct(self) -> DualControlRestatementRequest:
        if self.new_snapshot_version <= self.prev_snapshot_version:
            raise ValueError("new_snapshot_version must exceed prev_snapshot_version (preserving prior snapshots immutably).")
        if self.approver_1_email == self.approver_2_email:
            raise ValueError(
                "Dual-control restatement requires two distinct approver principals (self-approval is forbidden)."
            )
        return self


class PlatformStatusSummary(BaseModel):
    """Quiet single-line operational freshness summary rendered on Portal (`/`) and EduAI (`/eduai/`)."""

    model_config = ConfigDict(extra="forbid")

    refreshed_at_utc: str = Field(..., min_length=10, max_length=64)
    refreshed_display: str = Field(..., min_length=2, max_length=48)
    active_term_code: str = Field(default="", max_length=24)
    active_term_label: str = Field(default="", max_length=48)
    snapshot_version: int = Field(default=1, ge=1, le=100)
    reconciliation_status: ReconciliationBadge = "Unverified Baseline"
    quarantine_count: int = Field(default=0, ge=0)
    open_failure_ticket_id: str = Field(default="", max_length=64)
    delay_note: str = Field(default="", max_length=160)

    def format_quiet_line(self) -> str:
        """Format the subtle single-line freshness metadata string (zero loud banners)."""
        if self.open_failure_ticket_id or self.delay_note:
            note = self.delay_note or "Overnight refresh delayed"
            trk = f" · Tracking #{self.open_failure_ticket_id.lstrip('#')}" if self.open_failure_ticket_id else ""
            return f"{note}{trk}"
        parts = [f"Refreshed {self.refreshed_display}"]
        term_txt = self.active_term_label or self.active_term_code
        if term_txt:
            parts.append(f"{term_txt} Census v{self.snapshot_version}")
        parts.append(self.reconciliation_status)
        if self.quarantine_count > 0:
            parts.append(f"{self.quarantine_count} quarantined")
        return " · ".join(parts)

    def format_compact_line(self) -> str:
        """Format an ultra-concise freshness string for narrow sidebars."""
        if self.open_failure_ticket_id or self.delay_note:
            trk = f" #{self.open_failure_ticket_id.lstrip('#')}" if self.open_failure_ticket_id else ""
            return f"Refresh delayed{trk}"
        short_date = self.refreshed_display.split(",", 1)[0].strip()
        term_txt = self.active_term_label or self.active_term_code
        parts = [short_date]
        if term_txt:
            parts.append(f"{term_txt} v{self.snapshot_version}")
        parts.append(self.reconciliation_status)
        return " · ".join(parts)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_git_sha() -> str:
    env_sha = os.getenv("EDUOSS_GIT_SHA", "").strip()
    if env_sha:
        return env_sha[:40]
    try:
        out = subprocess.check_output(
            ["git", "--no-pager", "rev-parse", "--short=12", "HEAD"],
            cwd=str(REPO_ROOT),
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        return out or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _clean_segment(val: str, field_name: str) -> str:
    cleaned = val.strip()
    if not _SAFE_SEGMENT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {field_name} segment {val!r}.")
    return cleaned


def load_reconciliation_proof(report_path: Path = DEFAULT_RECONCILE_REPORT_PATH) -> dict[str, Any]:
    """Read `#325` `reconciliation_report.json` cleanly, defaulting to `Unverified Baseline` if absent."""
    if not report_path.is_file():
        return {
            "status": "Unverified Baseline",
            "variance_zero": False,
            "checked_marts": 0,
            "rows": [],
            "report_sha256": "",
        }
    raw = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {
            "status": "Unverified Baseline",
            "variance_zero": False,
            "checked_marts": 0,
            "rows": [],
            "report_sha256": "",
        }
    raw_status = str(raw.get("overall_status") or raw.get("status") or "").strip().upper()
    if raw_status in {"PASS", "RECONCILED", "VERIFIED", "OK"}:
        badge: ReconciliationBadge = "Reconciled"
        var_zero = True
    elif raw_status in {"FAIL", "VARIANCE_DETECTED", "ERROR"}:
        badge = "Variance Detected"
        var_zero = False
    else:
        badge = "Unverified Baseline"
        var_zero = False
    raw_marts = raw.get("marts")
    marts: list[Any] = raw_marts if isinstance(raw_marts, list) else []
    summary_rows: list[dict[str, object]] = []
    for item in marts[:12]:
        if isinstance(item, dict):
            summary_rows.append(
                {
                    "mart": str(item.get("mart") or item.get("name") or ""),
                    "status": str(item.get("status") or ""),
                    "row_count": int(item.get("row_count") or item.get("actual_rows") or 0),
                    "variance": item.get("max_abs_diff", item.get("variance", 0)),
                }
            )
    return {
        "status": badge,
        "variance_zero": var_zero,
        "checked_marts": len(marts),
        "rows": summary_rows,
        "report_sha256": _sha256_file(report_path),
    }


def format_reconciliation_markdown(
    *,
    cycle: str,
    term_code: str,
    snapshot_version: int,
    bucket: str,
    prefix: str,
    manifest_sha256: str,
    artifact_hashes: dict[str, str],
    reconciliation: dict[str, Any],
    minio_public_url: str = "",
) -> str:
    """Render a concise Markdown control-total reconciliation table for Frappe Helpdesk sign-off comments."""
    base_minio = (minio_public_url or os.getenv("MINIO_PUBLIC_URL", "https://localhost/minio")).rstrip("/")
    vault_url = f"{base_minio}/browser/{bucket}/{prefix}"
    lines = [
        f"### Statutory Filing Vault Published (`{cycle}` / `{term_code}` · Census `v{snapshot_version}`)",
        "",
        f"- **Vault Location:** [{bucket}/{prefix}]({vault_url})",
        f"- **Manifest SHA-256:** `{manifest_sha256}`",
        f"- **Reconciliation Status:** **{reconciliation['status']}** (`variance_zero={reconciliation['variance_zero']}`)",
        "",
        "| Deliverable | SHA-256 (prefix) |",
        "| :--- | :--- |",
    ]
    for fname, digest in sorted(artifact_hashes.items()):
        lines.append(f"| `{fname}` | `{digest[:16]}` |")
    rec_rows = reconciliation.get("rows")
    if isinstance(rec_rows, list) and rec_rows:
        lines.extend(
            [
                "",
                "| Reconciled Mart | Status | Rows | Variance |",
                "| :--- | :--- | ---: | ---: |",
            ]
        )
        for r in rec_rows:
            if isinstance(r, dict):
                lines.append(f"| `{r['mart']}` | {r['status']} | {r['row_count']} | {r['variance']} |")
    lines.append("")
    lines.append("_Archive external NCES DCS / State confirmation receipts under `receipts/` before ticket closure._")
    return "\n".join(lines)


def publish_statutory_filing_vault(
    *,
    cycle: str,
    term_code: str,
    artifact_paths: list[Path],
    snapshot_version: int = 1,
    invocation_id: str = "",
    epic_id: str = "",
    sop_id: str = "SOP-01",
    frappe_ticket_id: str = "",
    bucket: str = DEFAULT_STATUTORY_BUCKET,
    minio_client: _MinioClientLike | None = None,
    frappe_client: _FrappeCommentClientLike | None = None,
    reconcile_report_path: Path = DEFAULT_RECONCILE_REPORT_PATH,
    mirror_dir: Path = DEFAULT_VAULT_MIRROR_DIR,
    minio_public_url: str = "",
) -> dict[str, Any]:
    """Publish statutory deliverables + `ExportBundleManifest` (`manifest.json` & `MANIFEST.sha256`) to MinIO + Frappe."""
    clean_cycle = _clean_segment(cycle, "cycle")
    clean_term = _clean_segment(term_code, "term_code")
    prefix = f"{clean_cycle}/{clean_term}/"

    existing_files = [p for p in artifact_paths if p.is_file()]
    if not existing_files:
        raise ValueError("No existing statutory artifact files supplied for vault publication.")

    reconciliation = load_reconciliation_proof(reconcile_report_path)
    target_mirror = mirror_dir / clean_cycle / clean_term
    target_mirror.mkdir(parents=True, exist_ok=True)

    artifact_hashes: dict[str, str] = {}
    staged_files: list[Path] = []
    for src in existing_files:
        fname = src.name
        if not _SAFE_FILENAME_RE.fullmatch(fname):
            raise ValueError(f"Unsafe statutory artifact filename {fname!r}.")
        dst = target_mirror / fname
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        artifact_hashes[fname] = _sha256_file(dst)
        staged_files.append(dst)

    manifest = ExportBundleManifest(
        profile="statutory",
        created_at_utc=_utc_now_iso(),
        git_sha=_resolve_git_sha(),
        artifact_hashes=artifact_hashes,
        metadata={
            "cycle": clean_cycle,
            "term_code": clean_term,
            "snapshot_version": snapshot_version,
            "invocation_id": invocation_id or f"inv-{clean_cycle}-{clean_term}",
            "reconciliation_status": reconciliation["status"],
            "variance_zero": bool(reconciliation["variance_zero"]),
            "reconciliation_report_sha256": reconciliation["report_sha256"],
            "epic_id": epic_id.strip(),
            "sop_id": sop_id.strip(),
            "frappe_ticket_id": frappe_ticket_id.strip(),
        },
    )
    manifest_path = target_mirror / "manifest.json"
    manifest_path.write_text(json.dumps(manifest.model_dump(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    manifest_sha = _sha256_file(manifest_path)

    sha_lines = [f"{digest}  {fname}" for fname, digest in sorted(artifact_hashes.items())]
    sha_lines.append(f"{manifest_sha}  manifest.json")
    sha_manifest_path = target_mirror / "MANIFEST.sha256"
    sha_manifest_path.write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    uploaded_keys: list[str] = []
    if minio_client is not None:
        if not minio_client.bucket_exists(bucket):
            minio_client.make_bucket(bucket)
        for up_file in [*staged_files, manifest_path, sha_manifest_path]:
            obj_key = f"{prefix}{up_file.name}"
            minio_client.fput_object(bucket, obj_key, str(up_file))
            uploaded_keys.append(obj_key)

    comment_md = format_reconciliation_markdown(
        cycle=clean_cycle,
        term_code=clean_term,
        snapshot_version=snapshot_version,
        bucket=bucket,
        prefix=prefix,
        manifest_sha256=manifest_sha,
        artifact_hashes=artifact_hashes,
        reconciliation=reconciliation,
        minio_public_url=minio_public_url,
    )
    frappe_posted = False
    if frappe_client is not None and frappe_ticket_id.strip():
        frappe_client.add_ticket_comment(frappe_ticket_id.strip(), comment_md)
        frappe_posted = True

    return {
        "bucket": bucket,
        "prefix": prefix,
        "mirror_dir": str(target_mirror),
        "manifest_sha256": manifest_sha,
        "artifact_count": len(artifact_hashes),
        "uploaded_keys": uploaded_keys,
        "reconciliation_status": reconciliation["status"],
        "variance_zero": bool(reconciliation["variance_zero"]),
        "frappe_posted": frappe_posted,
        "comment_markdown": comment_md,
        "manifest": manifest.model_dump(),
    }


def archive_filing_receipt(
    *,
    cycle: str,
    term_code: str,
    receipt_path: Path,
    confirmation_number: str = "",
    archived_by: str = "",
    bucket: str = DEFAULT_STATUTORY_BUCKET,
    minio_client: _MinioClientLike | None = None,
    mirror_dir: Path = DEFAULT_VAULT_MIRROR_DIR,
) -> dict[str, object]:
    """Archive an external NCES DCS / State confirmation receipt under `<cycle>/<term>/receipts/`."""
    clean_cycle = _clean_segment(cycle, "cycle")
    clean_term = _clean_segment(term_code, "term_code")
    if not receipt_path.is_file():
        raise FileNotFoundError(f"Confirmation receipt file not found: {receipt_path}")
    fname = receipt_path.name
    if not _SAFE_FILENAME_RE.fullmatch(fname):
        raise ValueError(f"Unsafe confirmation receipt filename {fname!r}.")

    receipts_dir = mirror_dir / clean_cycle / clean_term / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)
    dst = receipts_dir / fname
    if receipt_path.resolve() != dst.resolve():
        shutil.copy2(receipt_path, dst)
    digest = _sha256_file(dst)

    record: dict[str, object] = {
        "filename": fname,
        "sha256": digest,
        "confirmation_number": confirmation_number.strip(),
        "archived_by": archived_by.strip().lower(),
        "archived_at_utc": _utc_now_iso(),
    }
    manifest_file = receipts_dir / "receipts_manifest.json"
    existing: list[dict[str, object]] = []
    if manifest_file.is_file():
        loaded = json.loads(manifest_file.read_text(encoding="utf-8"))
        if isinstance(loaded, list):
            existing = [x for x in loaded if isinstance(x, dict)]
    existing.append(record)
    manifest_file.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    obj_key = f"{clean_cycle}/{clean_term}/receipts/{fname}"
    if minio_client is not None:
        if not minio_client.bucket_exists(bucket):
            minio_client.make_bucket(bucket)
        minio_client.fput_object(bucket, obj_key, str(dst))
        minio_client.fput_object(bucket, f"{clean_cycle}/{clean_term}/receipts/receipts_manifest.json", str(manifest_file))

    return {**record, "bucket": bucket, "object_key": obj_key}


def _principal_can_dual_approve(rbac_store: RbacPolicyStore, email: str) -> tuple[bool, str]:
    """Verify via `RbacPolicyStore` that `email` is active (not paused/revoked) and holds `workflow.restatement_dual_approve`."""
    eff = rbac_store.resolve_effective_access(email=email)
    status = eff.status.strip().lower()
    if status in {"paused", "revoked", "unassigned"}:
        return False, f"Principal {email!r} is currently {status}."
    if bool(eff.permissions.workflows.restatement_dual_approve):
        return True, ""
    return False, f"Principal {email!r} does not hold workflows.restatement_dual_approve."


def validate_and_record_restatement(
    request: DualControlRestatementRequest,
    *,
    rbac_store: RbacPolicyStore,
    ledger_path: Path = DEFAULT_RESTATEMENT_LEDGER_PATH,
) -> dict[str, object]:
    """Enforce two distinct `workflow.restatement_dual_approve` principals and append hash-chained ledger proof."""
    for approver in (request.approver_1_email, request.approver_2_email):
        ok, err = _principal_can_dual_approve(rbac_store, approver)
        if not ok:
            raise PermissionError(err)

    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    prev_hash = "GENESIS"
    if ledger_path.is_file():
        lines = [ln for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        if lines:
            last = json.loads(lines[-1])
            if isinstance(last, dict) and last.get("entry_sha256"):
                prev_hash = str(last["entry_sha256"])

    payload: dict[str, object] = {
        "approved_at_utc": _utc_now_iso(),
        "approver_1_email": request.approver_1_email,
        "approver_2_email": request.approver_2_email,
        "epic_id": request.epic_id,
        "frappe_ticket_id": request.frappe_ticket_id,
        "new_snapshot_version": request.new_snapshot_version,
        "prev_sha256": prev_hash,
        "prev_snapshot_version": request.prev_snapshot_version,
        "reason": request.reason,
        "sop_id": request.sop_id,
        "term_code": request.term_code,
    }
    entry_sha = _audit_ledger.canonical_entry_hash(payload)
    record = {**payload, "entry_sha256": entry_sha}
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
    return record


def write_platform_status(
    summary: PlatformStatusSummary,
    *,
    status_path: Path = DEFAULT_PLATFORM_STATUS_PATH,
) -> Path:
    """Persist quiet operational freshness metadata (`data/exports/platform_status.json`) atomically."""
    status_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        **summary.model_dump(),
        "status_line": summary.format_quiet_line(),
        "compact_line": summary.format_compact_line(),
    }
    tmp = status_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(status_path)
    return status_path


def load_platform_status(status_path: Path = DEFAULT_PLATFORM_STATUS_PATH) -> dict[str, object] | None:
    """Load `data/exports/platform_status.json` cleanly, returning `None` if not yet emitted."""
    if not status_path.is_file():
        return None
    try:
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        cleaned = {k: v for k, v in raw.items() if k not in {"status_line", "compact_line"}}
        model = PlatformStatusSummary.model_validate(cleaned)
        return {
            **model.model_dump(),
            "status_line": model.format_quiet_line(),
            "compact_line": model.format_compact_line(),
        }
    except (OSError, ValueError):
        return None


def _parse_iso_utc(raw: object) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _resolve_tz(tz_name: str) -> Any:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo((tz_name or "America/New_York").strip() or "America/New_York")
    except ZoneInfoNotFoundError:
        return UTC


def format_campus_clock(tz_name: str = "America/New_York", *, now_utc: datetime | None = None) -> str:
    """Format current time with seconds in the campus timezone (`HH:MM:SS TZ`)."""
    local_dt = (now_utc or datetime.now(UTC)).astimezone(_resolve_tz(tz_name))
    tz_abbr = local_dt.tzname() or "UTC"
    return f"{local_dt.strftime('%H:%M:%S')} {tz_abbr}"


def format_portal_refresh_line(
    plat_status: dict[str, object] | None,
    *,
    tz_name: str = "America/New_York",
    now_utc: datetime | None = None,
) -> str:
    """Format the concise Portal footer freshness line with seconds in the campus timezone."""
    if not isinstance(plat_status, dict):
        return "Status unavailable"
    delay_note = str(plat_status.get("delay_note") or "").strip()
    ticket_id = str(plat_status.get("open_failure_ticket_id") or "").strip()
    if delay_note or ticket_id:
        note = delay_note or "Refresh delayed"
        trk = f" · #{ticket_id.lstrip('#')}" if ticket_id else ""
        return f"{note}{trk}"

    tz = _resolve_tz(tz_name)
    ref_utc = _parse_iso_utc(plat_status.get("refreshed_at_utc"))
    now_local = (now_utc or datetime.now(UTC)).astimezone(tz)
    if ref_utc is not None:
        ref_local = ref_utc.astimezone(tz)
        tz_abbr = ref_local.tzname() or "UTC"
        if ref_local.date() == now_local.date():
            ref_txt = f"Refreshed {ref_local.strftime('%H:%M:%S')} {tz_abbr}"
        else:
            mon_day = ref_local.strftime("%b %d").replace(" 0", " ")
            ref_txt = f"Refreshed {mon_day}, {ref_local.strftime('%H:%M:%S')} {tz_abbr}"
    else:
        fallback = str(plat_status.get("refreshed_display") or "").strip()
        ref_txt = f"Refreshed {fallback}" if fallback else "Status ready"

    parts = [ref_txt]
    term_txt = str(plat_status.get("active_term_label") or plat_status.get("active_term_code") or "").strip()
    if term_txt:
        parts.append(f"Term {term_txt}" if term_txt.isdigit() else term_txt)
    q_count = int(str(plat_status.get("quarantine_count") or 0))
    parts.append(f"{q_count} Quarantined")
    return " · ".join(parts)


def _latest_dagster_failure_utc(alerts_path: Path) -> datetime | None:
    if not alerts_path.is_file():
        return None
    latest: datetime | None = None
    try:
        for line in alerts_path.read_text(encoding="utf-8").splitlines()[-50:]:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            ts = _parse_iso_utc(rec.get("timestamp_utc") or rec.get("timestamp")) if isinstance(rec, dict) else None
            if ts is not None and (latest is None or ts > latest):
                latest = ts
    except OSError:
        return None
    return latest


def evaluate_platform_health(
    plat_status: dict[str, object] | None,
    *,
    eduoss_env: str = "demo",
    failure_alerts_path: Path = DEFAULT_DAGSTER_FAILURE_ALERTS_PATH,
    now_utc: datetime | None = None,
) -> dict[str, str]:
    """Evaluate unified Portal health state (`ok`, `warn`, `error`) and a concise tooltip."""
    now = now_utc or datetime.now(UTC)
    if not isinstance(plat_status, dict):
        return {"state": "error", "tooltip": "Incident · Status unavailable"}

    ref_utc = _parse_iso_utc(plat_status.get("refreshed_at_utc"))
    if ref_utc is None:
        return {"state": "error", "tooltip": "Incident · Refresh timestamp invalid"}

    age_hours = max(0.0, (now - ref_utc).total_seconds() / 3600.0)
    recon = str(plat_status.get("reconciliation_status") or "Unverified Baseline").strip()
    q_count = int(str(plat_status.get("quarantine_count") or 0))
    delay_note = str(plat_status.get("delay_note") or "").strip()
    ticket_id = str(plat_status.get("open_failure_ticket_id") or "").strip()

    latest_fail = _latest_dagster_failure_utc(failure_alerts_path)
    if latest_fail is not None and (now - latest_fail).total_seconds() <= 86400 and latest_fail >= ref_utc:
        return {"state": "error", "tooltip": "Incident · Dagster failure (24h)"}
    if ticket_id:
        return {"state": "error", "tooltip": f"Incident · Open ticket #{ticket_id.lstrip('#')}"}
    if recon == "Variance Detected" and eduoss_env.strip().lower() == "production":
        return {"state": "error", "tooltip": "Incident · Variance detected"}
    if age_hours > 48.0:
        return {"state": "error", "tooltip": "Incident · Refresh >48h stale"}

    if delay_note:
        return {"state": "warn", "tooltip": "Attention · Refresh delayed"}
    if recon == "Variance Detected":
        return {"state": "warn", "tooltip": "Attention · Variance detected"}
    if q_count > 0:
        return {"state": "warn", "tooltip": f"Attention · {q_count} quarantined"}
    if age_hours > 26.0:
        return {"state": "warn", "tooltip": f"Attention · Refresh {int(age_hours)}h ago"}

    age_label = "<1h ago" if age_hours < 1.0 else f"{int(age_hours)}h ago"
    return {"state": "ok", "tooltip": f"Healthy · {age_label}"}


def build_platform_status_from_lakehouse(
    duckdb_path: Path,
    *,
    reconcile_report_path: Path = DEFAULT_RECONCILE_REPORT_PATH,
    snapshot_version: int = 1,
    active_term_code: str = "",
    active_term_label: str = "",
    open_failure_ticket_id: str = "",
    delay_note: str = "",
) -> PlatformStatusSummary:
    """Construct a `PlatformStatusSummary` directly from the current DuckDB snapshot and reconciliation proof."""
    import duckdb

    now = datetime.now(UTC)
    refreshed_iso = now.isoformat(timespec="seconds")
    refreshed_display = now.strftime("%b %d, %H:%M UTC").replace(" 0", " ")
    quarantine_count = 0
    inferred_term = active_term_code
    if duckdb_path.is_file():
        try:
            con = connect_duckdb(duckdb_path, read_only=True)
            try:
                for q_schema, q_table in (
                    ("main_quarantine", "quarantine_unmapped_programs"),
                    ("main_quarantine", "quarantine_orphan_aid"),
                    ("main_silver", "quarantine_unmapped_cip_codes"),
                ):
                    q_exists = con.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = ? AND table_name = ?",
                        [q_schema, q_table],
                    ).fetchone()
                    if q_exists and int(q_exists[0]) > 0:
                        q_row = con.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}"').fetchone()
                        quarantine_count += int(q_row[0]) if q_row else 0
                if not inferred_term:
                    c_exists = con.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = 'main_gold' AND table_name = 'mart_census_control_totals'"
                    ).fetchone()
                    if c_exists and int(c_exists[0]) > 0:
                        t_row = con.execute(
                            "SELECT MAX(term_code) FROM main_gold.mart_census_control_totals"
                        ).fetchone()
                        if t_row and t_row[0]:
                            inferred_term = str(t_row[0])
                if inferred_term and not active_term_label:
                    cal_exists = con.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
                    ).fetchone()
                    if cal_exists and int(cal_exists[0]) > 0:
                        lbl_row = con.execute(
                            "SELECT term_season_name, MAX(calendar_year)::INTEGER "
                            "FROM main_gold.dim_academic_calendar WHERE term_code = ? "
                            "GROUP BY term_season_name LIMIT 1",
                            [inferred_term],
                        ).fetchone()
                        if lbl_row and lbl_row[0] and lbl_row[1]:
                            active_term_label = f"{str(lbl_row[0]).strip().title()} {int(lbl_row[1])}"
            finally:
                con.close()
        except (duckdb.Error, OSError):
            pass

    proof = load_reconciliation_proof(reconcile_report_path)
    raw_status = str(proof.get("status") or "Unverified Baseline")
    badge: ReconciliationBadge = (
        "Reconciled"
        if raw_status == "Reconciled"
        else ("Variance Detected" if raw_status == "Variance Detected" else "Unverified Baseline")
    )
    return PlatformStatusSummary(
        refreshed_at_utc=refreshed_iso,
        refreshed_display=refreshed_display,
        active_term_code=inferred_term,
        active_term_label=active_term_label or inferred_term,
        snapshot_version=snapshot_version,
        reconciliation_status=badge,
        quarantine_count=quarantine_count,
        open_failure_ticket_id=open_failure_ticket_id,
        delay_note=delay_note,
    )


def list_vault_bundles(
    mirror_dir: Path = DEFAULT_VAULT_MIRROR_DIR,
    *,
    bucket: str = DEFAULT_STATUTORY_BUCKET,
    limit: int = 12,
) -> list[dict[str, object]]:
    """Return mirrored statutory filing manifests sorted newest first."""
    if not mirror_dir.is_dir():
        return []
    bundles: list[dict[str, object]] = []
    for manifest_file in sorted(mirror_dir.glob("*/*/manifest.json")):
        try:
            raw = json.loads(manifest_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            raw_meta = raw.get("metadata")
            meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
            raw_hashes = raw.get("artifact_hashes")
            hashes: dict[str, Any] = raw_hashes if isinstance(raw_hashes, dict) else {}
            cycle = str(meta.get("cycle") or manifest_file.parents[1].name)
            term_code = str(meta.get("term_code") or manifest_file.parent.name)
            receipts_dir = manifest_file.parent / "receipts"
            receipts = (
                sorted(
                    p.name
                    for p in receipts_dir.iterdir()
                    if p.is_file() and p.name != "receipts_manifest.json"
                )
                if receipts_dir.is_dir()
                else []
            )
            bundles.append(
                {
                    "cycle": cycle,
                    "term_code": term_code,
                    "created_at_utc": str(raw.get("created_at_utc") or ""),
                    "git_sha": str(raw.get("git_sha") or ""),
                    "artifact_count": len(hashes),
                    "artifacts": sorted(str(k) for k in hashes),
                    "reconciliation_status": str(meta.get("reconciliation_status") or "Unverified Baseline"),
                    "snapshot_version": int(meta.get("snapshot_version") or 1),
                    "s3_prefix": f"s3://{bucket}/{cycle}/{term_code}/",
                    "manifest_sha256": _sha256_file(manifest_file),
                    "receipts": receipts,
                }
            )
        except (OSError, ValueError):
            continue
    bundles.sort(key=lambda item: str(item.get("created_at_utc") or ""), reverse=True)
    return bundles[:limit]


def list_recent_restatements(
    ledger_path: Path = DEFAULT_RESTATEMENT_LEDGER_PATH,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Read the most recent hash-chained dual-control restatement entries (newest first)."""
    if not ledger_path.is_file():
        return []
    entries: list[dict[str, object]] = []
    try:
        for line in ledger_path.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if not clean:
                continue
            obj = json.loads(clean)
            if isinstance(obj, dict):
                entries.append(obj)
    except (OSError, ValueError):
        return []
    entries.reverse()
    return entries[:limit]

