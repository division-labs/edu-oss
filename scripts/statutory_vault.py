"""MinIO Statutory Filing Vault, Dual-Control Census Restatement Gate, and Quiet Platform Freshness Status (#292)."""

from __future__ import annotations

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

REPO_ROOT = Path(__file__).resolve().parents[1]
_BI_DIR = str(REPO_ROOT / "04-bi-and-analytics")
_AI_DIR = str(REPO_ROOT / "04-bi-and-analytics" / "ai_assistant")
_TICKET_DIR = str(REPO_ROOT / "05-service-delivery-and-pm" / "ticketing")
for _p in (str(REPO_ROOT), str(REPO_ROOT / "scripts"), _BI_DIR, _AI_DIR, _TICKET_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from ai_assistant import audit_ledger as _audit_ledger
from scripts.api_contracts import ExportBundleManifest
from scripts.rbac_store import RbacPolicyStore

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
        """Normalize an approver email address and reject malformed principals.

        Args:
            val: Raw email string supplied for either dual-control approver.

        Returns:
            Lowercased, trimmed approver email string.
        """
        # Canonicalize email casing before distinct-approver and RBAC lookups.
        cleaned = val.strip().lower()
        if "@" not in cleaned or " " in cleaned:
            raise ValueError(f"Invalid approver email {val!r}.")
        return cleaned

    @model_validator(mode="after")
    def _check_monotonic_and_distinct(self) -> DualControlRestatementRequest:
        """Verify monotonic census snapshot progression and distinct dual-control approvers.

        Returns:
            Validated `DualControlRestatementRequest` instance.
        """
        # Enforce strictly increasing snapshot versions so frozen census baselines stay immutable.
        if self.new_snapshot_version <= self.prev_snapshot_version:
            raise ValueError("new_snapshot_version must exceed prev_snapshot_version (preserving prior snapshots immutably).")
        # Require two independent principals so no single steward can self-approve a restatement.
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
        """Format the subtle single-line freshness metadata string (zero loud banners).

        Returns:
            Human-readable single-line freshness summary for the Portal header.
        """
        # Surface delayed-refresh metadata quietly when an active failure ticket or delay note exists.
        if self.open_failure_ticket_id or self.delay_note:
            note = self.delay_note or "Overnight refresh delayed"
            trk = f" · Tracking #{self.open_failure_ticket_id.lstrip('#')}" if self.open_failure_ticket_id else ""
            return f"{note}{trk}"
        # Assemble standard freshness segments: refresh timestamp, active census version, and badge.
        parts = [f"Refreshed {self.refreshed_display}"]
        term_txt = self.active_term_label or self.active_term_code
        if term_txt:
            parts.append(f"{term_txt} Census v{self.snapshot_version}")
        # Append reconciliation status and optional quarantine count only when rows are quarantined.
        parts.append(self.reconciliation_status)
        if self.quarantine_count > 0:
            parts.append(f"{self.quarantine_count} quarantined")
        return " · ".join(parts)

    def format_compact_line(self) -> str:
        """Format an ultra-concise freshness string for narrow sidebars.

        Returns:
            Compact freshness summary tailored for narrow EduAI sidebar rails.
        """
        # Keep narrow sidebar alerts minimal when overnight refreshes are delayed.
        if self.open_failure_ticket_id or self.delay_note:
            trk = f" #{self.open_failure_ticket_id.lstrip('#')}" if self.open_failure_ticket_id else ""
            return f"Refresh delayed{trk}"
        # Strip the time-of-day suffix so the date and census version fit narrow navigation rails.
        short_date = self.refreshed_display.split(",", 1)[0].strip()
        term_txt = self.active_term_label or self.active_term_code
        parts = [short_date]
        # Include active term version when known, followed by the canonical reconciliation badge.
        if term_txt:
            parts.append(f"{term_txt} v{self.snapshot_version}")
        parts.append(self.reconciliation_status)
        return " · ".join(parts)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resolve_git_sha() -> str:
    """Resolve the active Git commit SHA from `EDUOSS_GIT_SHA` or local `git rev-parse`.

    Returns:
        Short or full Git commit SHA string, or `"unknown"` if Git metadata is unavailable.
    """
    # Prefer CI/container-injected SHA so immutable Docker builds without `.git` stay traceable.
    env_sha = os.getenv("EDUOSS_GIT_SHA", "").strip()
    if env_sha:
        return env_sha[:40]
    try:
        # Query local Git repository with a tight timeout when running in a developer checkout.
        out = subprocess.check_output(
            ["git", "--no-pager", "rev-parse", "--short=12", "HEAD"],
            cwd=str(REPO_ROOT),
            text=True,
            # Suppress Git stderr and bound execution time so degraded environments never stall.
            stderr=subprocess.DEVNULL,
            timeout=3,
        ).strip()
        return out or "unknown"
    # Fall back cleanly when Git is unavailable or the workspace has no commit history.
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _clean_segment(val: str, field_name: str) -> str:
    """Validate an S3/filesystem path segment against traversal or unsafe characters.

    Args:
        val: Raw path segment such as a filing cycle or academic term code.
        field_name: Descriptive field label included in validation error messages.

    Returns:
        Trimmed, allowlist-validated path segment safe for local and MinIO object keys.
    """
    # Enforce alphanumeric-leading segment characters to block path traversal.
    cleaned = val.strip()
    if not _SAFE_SEGMENT_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid {field_name} segment {val!r}.")
    return cleaned


def load_reconciliation_proof(report_path: Path = DEFAULT_RECONCILE_REPORT_PATH) -> dict[str, Any]:
    """Read `reconciliation_report.json` cleanly, defaulting to `Unverified Baseline` if absent.

    Args:
        report_path: Path to the JSON reconciliation report emitted by the parity engine.

    Returns:
        Normalized reconciliation proof dictionary containing badge status, variance flag,
        checked mart count, bounded mart summary rows, and report SHA-256 digest.
    """
    # Degrade gracefully when no shadow reconciliation report has been emitted yet.
    if not report_path.is_file():
        return {
            "status": "Unverified Baseline",
            "variance_zero": False,
            # Report zero checked marts and an empty digest until a baseline run completes.
            "checked_marts": 0,
            "rows": [],
            "report_sha256": "",
        }
    # Parse the JSON report and reject non-object payloads defensively.
    raw = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {
            "status": "Unverified Baseline",
            # Treat malformed report payloads identically to a missing baseline.
            "variance_zero": False,
            "checked_marts": 0,
            "rows": [],
            "report_sha256": "",
        }
    # Normalize upstream status vocabulary into the three canonical badge states.
    raw_status = str(raw.get("overall_status") or raw.get("status") or "").strip().upper()
    if raw_status in {"PASS", "RECONCILED", "VERIFIED", "OK"}:
        badge: ReconciliationBadge = "Reconciled"
        var_zero = True
    # Flag any explicit reconciliation failure or detected variance so stewards investigate.
    elif raw_status in {"FAIL", "VARIANCE_DETECTED", "ERROR"}:
        badge = "Variance Detected"
        var_zero = False
    else:
        # Default unrecognized or pending status tokens to Unverified Baseline.
        badge = "Unverified Baseline"
        var_zero = False
    # Extract up to 12 mart-level variance summaries for concise Frappe sign-off tables.
    raw_marts = raw.get("marts")
    marts: list[Any] = raw_marts if isinstance(raw_marts, list) else []
    summary_rows: list[dict[str, object]] = []
    # Cap rendered mart rows to keep Helpdesk sign-off comments readable for stewards.
    for item in marts[:12]:
        if isinstance(item, dict):
            summary_rows.append(
                {
                    # Normalize alternate key names emitted by different reconciliation runners.
                    "mart": str(item.get("mart") or item.get("name") or ""),
                    "status": str(item.get("status") or ""),
                    "row_count": int(item.get("row_count") or item.get("actual_rows") or 0),
                    "variance": item.get("max_abs_diff", item.get("variance", 0)),
                }
            )
    # Stamp the SHA-256 digest of the reconciliation report for end-to-end filing provenance.
    return {
        "status": badge,
        "variance_zero": var_zero,
        "checked_marts": len(marts),
        # Include bounded mart rows and cryptographic file digest for audit verification.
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
    """Render a concise Markdown control-total reconciliation table for Frappe Helpdesk sign-off comments.

    Args:
        cycle: Statutory filing cycle identifier such as `ipeds-fall`.
        term_code: Academic term code for the census snapshot.
        snapshot_version: Monotonic census snapshot version integer.
        bucket: Target MinIO statutory vault bucket name.
        prefix: Object key prefix `<cycle>/<term_code>/` within the bucket.
        manifest_sha256: Full SHA-256 digest of the published `manifest.json`.
        artifact_hashes: Mapping of deliverable filename to full SHA-256 digest.
        reconciliation: Normalized reconciliation proof dictionary from `load_reconciliation_proof`.
        minio_public_url: Optional public MinIO console base URL for clickable links.

    Returns:
        Markdown-formatted sign-off comment listing vault links, artifact hashes, and mart totals.
    """
    # Build direct browser link to the MinIO vault prefix for steward inspection.
    base_minio = (minio_public_url or os.getenv("MINIO_PUBLIC_URL", "https://localhost/minio")).rstrip("/")
    vault_url = f"{base_minio}/browser/{bucket}/{prefix}"
    # Compose the filing header block with vault URI and manifest digest.
    lines = [
        f"### Statutory Filing Vault Published (`{cycle}` / `{term_code}` · Census `v{snapshot_version}`)",
        "",
        f"- **Vault Location:** [{bucket}/{prefix}]({vault_url})",
        # Include manifest hash and reconciliation status ahead of the artifact table.
        f"- **Manifest SHA-256:** `{manifest_sha256}`",
        f"- **Reconciliation Status:** **{reconciliation['status']}** (`variance_zero={reconciliation['variance_zero']}`)",
        "",
        # Open the Markdown deliverable checksum table.
        "| Deliverable | SHA-256 (prefix) |",
        "| :--- | :--- |",
    ]
    # List every published statutory deliverable alongside its truncated SHA-256 prefix.
    for fname, digest in sorted(artifact_hashes.items()):
        lines.append(f"| `{fname}` | `{digest[:16]}` |")
    # Append mart-level reconciliation proof rows when a shadow reconciliation report is available.
    rec_rows = reconciliation.get("rows")
    if isinstance(rec_rows, list) and rec_rows:
        lines.extend(
            [
                "",
                # Format right-aligned numeric columns for row counts and variance totals.
                "| Reconciled Mart | Status | Rows | Variance |",
                "| :--- | :--- | ---: | ---: |",
            ]
        )
        # Emit one Markdown row per validated mart summary dictionary.
        for r in rec_rows:
            if isinstance(r, dict):
                lines.append(f"| `{r['mart']}` | {r['status']} | {r['row_count']} | {r['variance']} |")
    # Remind stewards to archive external portal receipts before closing the filing ticket.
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
    """Publish statutory deliverables + `ExportBundleManifest` (`manifest.json` & `MANIFEST.sha256`) to MinIO + Frappe.

    Args:
        cycle: Statutory reporting cycle slug such as `ipeds-fall`.
        term_code: Academic term code for the filing bundle.
        artifact_paths: Local file paths of generated statutory deliverables to stage.
        snapshot_version: Monotonic census snapshot version for this filing.
        invocation_id: Optional pipeline run identifier recorded in manifest metadata.
        epic_id: Optional service-delivery epic reference linked to the filing.
        sop_id: Standard operating procedure identifier governing the filing cycle.
        frappe_ticket_id: Optional Frappe Helpdesk ticket ID to receive the proof comment.
        bucket: Target MinIO bucket name for statutory vault storage.
        minio_client: Optional MinIO client used to upload staged artifacts and manifests.
        frappe_client: Optional Frappe client used to post the reconciliation summary comment.
        reconcile_report_path: Path to the shadow reconciliation report JSON file.
        mirror_dir: Local filesystem directory mirroring the MinIO vault prefix layout.
        minio_public_url: Optional public MinIO console base URL for comment hyperlinks.

    Returns:
        Publication summary dictionary with bucket coordinates, SHA-256 digests, upload keys,
        reconciliation status, Helpdesk posting status, and serialized manifest payload.
    """
    # Validate path segments before creating mirror directories or S3 object keys.
    clean_cycle = _clean_segment(cycle, "cycle")
    clean_term = _clean_segment(term_code, "term_code")
    prefix = f"{clean_cycle}/{clean_term}/"

    # Require at least one concrete artifact on disk before staging a filing bundle.
    existing_files = [p for p in artifact_paths if p.is_file()]
    if not existing_files:
        raise ValueError("No existing statutory artifact files supplied for vault publication.")

    # Load shadow reconciliation proof and stage all verified deliverables locally.
    reconciliation = load_reconciliation_proof(reconcile_report_path)
    target_mirror = mirror_dir / clean_cycle / clean_term
    target_mirror.mkdir(parents=True, exist_ok=True)

    # Copy each artifact into the deterministic mirror layout and record its SHA-256 hash.
    artifact_hashes: dict[str, str] = {}
    staged_files: list[Path] = []
    for src in existing_files:
        fname = src.name
        # Reject filenames with path separators or characters outside the safe S3 allowlist.
        if not _SAFE_FILENAME_RE.fullmatch(fname):
            raise ValueError(f"Unsafe statutory artifact filename {fname!r}.")
        dst = target_mirror / fname
        # Skip self-copy when the artifact already resides inside the target vault mirror.
        if src.resolve() != dst.resolve():
            shutil.copy2(src, dst)
        artifact_hashes[fname] = _sha256_file(dst)
        staged_files.append(dst)

    # Emit the canonical Pydantic-validated `ExportBundleManifest` alongside `MANIFEST.sha256`.
    manifest = ExportBundleManifest(
        profile="statutory",
        created_at_utc=_utc_now_iso(),
        git_sha=_resolve_git_sha(),
        # Attach per-file digests and structured statutory filing provenance metadata.
        artifact_hashes=artifact_hashes,
        metadata={
            "cycle": clean_cycle,
            "term_code": clean_term,
            # Record census snapshot lineage and invocation identifier for replay traceability.
            "snapshot_version": snapshot_version,
            "invocation_id": invocation_id or f"inv-{clean_cycle}-{clean_term}",
            "reconciliation_status": reconciliation["status"],
            "variance_zero": bool(reconciliation["variance_zero"]),
            # Bind reconciliation report hash and service-delivery workflow references.
            "reconciliation_report_sha256": reconciliation["report_sha256"],
            "epic_id": epic_id.strip(),
            "sop_id": sop_id.strip(),
            "frappe_ticket_id": frappe_ticket_id.strip(),
        },
    )
    # Persist deterministic sorted-key JSON and hash the final manifest file itself.
    manifest_path = target_mirror / "manifest.json"
    manifest_path.write_text(json.dumps(manifest.model_dump(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    manifest_sha = _sha256_file(manifest_path)

    # Write GNU `sha256sum`-compatible checksum manifest covering deliverables + `manifest.json`.
    sha_lines = [f"{digest}  {fname}" for fname, digest in sorted(artifact_hashes.items())]
    sha_lines.append(f"{manifest_sha}  manifest.json")
    sha_manifest_path = target_mirror / "MANIFEST.sha256"
    sha_manifest_path.write_text("\n".join(sha_lines) + "\n", encoding="utf-8")

    # Upload staged deliverables and manifests to MinIO `lakehouse-statutory-filings` when configured.
    uploaded_keys: list[str] = []
    if minio_client is not None:
        if not minio_client.bucket_exists(bucket):
            minio_client.make_bucket(bucket)
        # Upload deliverables alongside `manifest.json` and `MANIFEST.sha256` under `<cycle>/<term>/`.
        for up_file in [*staged_files, manifest_path, sha_manifest_path]:
            obj_key = f"{prefix}{up_file.name}"
            minio_client.fput_object(bucket, obj_key, str(up_file))
            uploaded_keys.append(obj_key)

    # Render Markdown proof table and optionally post it onto the tracking Frappe Helpdesk ticket.
    comment_md = format_reconciliation_markdown(
        cycle=clean_cycle,
        term_code=clean_term,
        snapshot_version=snapshot_version,
        # Provide MinIO coordinates and cryptographic hashes for steward sign-off links.
        bucket=bucket,
        prefix=prefix,
        manifest_sha256=manifest_sha,
        artifact_hashes=artifact_hashes,
        # Pass parsed reconciliation rows and optional public MinIO base URL.
        reconciliation=reconciliation,
        minio_public_url=minio_public_url,
    )
    # Post the Markdown control-total table to Frappe Helpdesk only when both client and ticket exist.
    frappe_posted = False
    if frappe_client is not None and frappe_ticket_id.strip():
        frappe_client.add_ticket_comment(frappe_ticket_id.strip(), comment_md)
        frappe_posted = True

    # Return complete publication receipt covering storage coordinates, digests, and ticket state.
    return {
        "bucket": bucket,
        "prefix": prefix,
        "mirror_dir": str(target_mirror),
        # Include manifest digest, artifact count, and uploaded MinIO object keys.
        "manifest_sha256": manifest_sha,
        "artifact_count": len(artifact_hashes),
        "uploaded_keys": uploaded_keys,
        "reconciliation_status": reconciliation["status"],
        # Expose variance flag, Helpdesk posting status, rendered comment, and full manifest payload.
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
    """Archive an external NCES DCS / State confirmation receipt under `<cycle>/<term>/receipts/`.

    Args:
        cycle: Statutory filing cycle slug matching the published bundle.
        term_code: Academic term code matching the published bundle.
        receipt_path: Local path to the downloaded external portal confirmation file.
        confirmation_number: Optional confirmation or submission reference number from the portal.
        archived_by: Optional steward email recorded for audit attribution.
        bucket: Target MinIO statutory vault bucket name.
        minio_client: Optional MinIO client used to upload the receipt and receipt manifest.
        mirror_dir: Local filesystem directory mirroring the MinIO vault prefix layout.

    Returns:
        Archived receipt metadata dictionary including SHA-256 digest, bucket, and object key.
    """
    # Validate cycle, term, and receipt filename before writing to mirror or MinIO.
    clean_cycle = _clean_segment(cycle, "cycle")
    clean_term = _clean_segment(term_code, "term_code")
    if not receipt_path.is_file():
        raise FileNotFoundError(f"Confirmation receipt file not found: {receipt_path}")
    # Enforce safe filename characters before constructing mirror and S3 paths.
    fname = receipt_path.name
    if not _SAFE_FILENAME_RE.fullmatch(fname):
        raise ValueError(f"Unsafe confirmation receipt filename {fname!r}.")

    # Copy receipt into the append-only `receipts/` subdirectory and compute its SHA-256 digest.
    receipts_dir = mirror_dir / clean_cycle / clean_term / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)
    dst = receipts_dir / fname
    # Avoid overwriting in place when the source file is already staged under `receipts/`.
    if receipt_path.resolve() != dst.resolve():
        shutil.copy2(receipt_path, dst)
    digest = _sha256_file(dst)

    # Append receipt metadata into `receipts_manifest.json` so multiple portal confirmations stack cleanly.
    record: dict[str, object] = {
        "filename": fname,
        "sha256": digest,
        "confirmation_number": confirmation_number.strip(),
        # Capture steward attribution and UTC archival timestamp for audit trails.
        "archived_by": archived_by.strip().lower(),
        "archived_at_utc": _utc_now_iso(),
    }
    # Load any prior receipt entries so resupplied or amended portal receipts accumulate chronologically.
    manifest_file = receipts_dir / "receipts_manifest.json"
    existing: list[dict[str, object]] = []
    if manifest_file.is_file():
        loaded = json.loads(manifest_file.read_text(encoding="utf-8"))
        # Filter to valid mapping entries before appending the new confirmation record.
        if isinstance(loaded, list):
            existing = [x for x in loaded if isinstance(x, dict)]
    existing.append(record)
    manifest_file.write_text(json.dumps(existing, indent=2) + "\n", encoding="utf-8")

    # Upload both receipt and updated `receipts_manifest.json` under the `statutory-reader` prefix.
    obj_key = f"{clean_cycle}/{clean_term}/receipts/{fname}"
    if minio_client is not None:
        if not minio_client.bucket_exists(bucket):
            minio_client.make_bucket(bucket)
        # Push the binary receipt first, then update the cumulative manifest index in MinIO.
        minio_client.fput_object(bucket, obj_key, str(dst))
        minio_client.fput_object(bucket, f"{clean_cycle}/{clean_term}/receipts/receipts_manifest.json", str(manifest_file))

    return {**record, "bucket": bucket, "object_key": obj_key}


def _principal_can_dual_approve(rbac_store: RbacPolicyStore, email: str) -> tuple[bool, str]:
    """Verify via `RbacPolicyStore` that `email` is active (not paused/revoked) and holds `workflow.restatement_dual_approve`.

    Args:
        rbac_store: Authoritative RBAC policy store queried for effective user permissions.
        email: Normalized approver email address to check.

    Returns:
        Tuple of `(allowed, error_message)` where `error_message` is empty when permitted.
    """
    # Resolve live effective permissions including Pause/Revoke overrides from `rbac_policy.db`.
    eff = rbac_store.resolve_effective_access(email=email)
    status = eff.status.strip().lower()
    if status in {"paused", "revoked", "unassigned"}:
        return False, f"Principal {email!r} is currently {status}."
    # Confirm the active principal holds the explicit dual-control restatement approval grant.
    if bool(eff.permissions.workflows.restatement_dual_approve):
        return True, ""
    return False, f"Principal {email!r} does not hold workflows.restatement_dual_approve."


def validate_and_record_restatement(
    request: DualControlRestatementRequest,
    *,
    rbac_store: RbacPolicyStore,
    ledger_path: Path = DEFAULT_RESTATEMENT_LEDGER_PATH,
) -> dict[str, object]:
    """Enforce two distinct `workflow.restatement_dual_approve` principals and append hash-chained ledger proof.

    Args:
        request: Validated dual-control restatement request specifying versions, approvers, and reason.
        rbac_store: Authoritative RBAC policy store used to verify both approver principals.
        ledger_path: Path to the append-only JSONL restatement audit ledger.

    Returns:
        Sealed ledger record dictionary containing both approvers, chain pointer, and `entry_sha256`.
    """
    # Fail closed if either approver is paused, revoked, or lacks `restatement_dual_approve`.
    for approver in (request.approver_1_email, request.approver_2_email):
        ok, err = _principal_can_dual_approve(rbac_store, approver)
        if not ok:
            raise PermissionError(err)

    # Read prior entry hash to maintain tamper-evident SHA-256 chain continuity.
    ledger_path.parent.mkdir(parents=True, exist_ok=True)
    prev_hash = "GENESIS"
    if ledger_path.is_file():
        lines = [ln for ln in ledger_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        # Link this record to the tail `entry_sha256` when prior ledger entries exist.
        if lines:
            last = json.loads(lines[-1])
            if isinstance(last, dict) and last.get("entry_sha256"):
                prev_hash = str(last["entry_sha256"])

    # Canonicalize restatement metadata, seal with `canonical_entry_hash`, and append atomically.
    payload: dict[str, object] = {
        "approved_at_utc": _utc_now_iso(),
        "approver_1_email": request.approver_1_email,
        "approver_2_email": request.approver_2_email,
        # Link the approval to service-delivery governance tickets and version transitions.
        "epic_id": request.epic_id,
        "frappe_ticket_id": request.frappe_ticket_id,
        "new_snapshot_version": request.new_snapshot_version,
        "prev_sha256": prev_hash,
        # Record the prior snapshot version, justification text, SOP code, and academic term.
        "prev_snapshot_version": request.prev_snapshot_version,
        "reason": request.reason,
        "sop_id": request.sop_id,
        "term_code": request.term_code,
    }
    # Compute the tamper-evident hash digest and append the sealed JSONL line to the ledger.
    entry_sha = _audit_ledger.canonical_entry_hash(payload)
    record = {**payload, "entry_sha256": entry_sha}
    with ledger_path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, sort_keys=True) + "\n")
    # Return the sealed ledger record for caller confirmation and ticket logging.
    return record


def write_platform_status(
    summary: PlatformStatusSummary,
    *,
    status_path: Path = DEFAULT_PLATFORM_STATUS_PATH,
) -> Path:
    """Persist quiet operational freshness metadata (`data/exports/platform_status.json`) atomically.

    Args:
        summary: Validated operational freshness summary model to serialize.
        status_path: Destination JSON file path for Portal and EduAI readers.

    Returns:
        Destination `Path` where the atomic status payload was persisted.
    """
    # Pre-render both Portal (`status_line`) and narrow EduAI sidebar (`compact_line`) strings.
    status_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        **summary.model_dump(),
        # Attach formatted display lines so static UI consumers do not duplicate formatting logic.
        "status_line": summary.format_quiet_line(),
        "compact_line": summary.format_compact_line(),
    }
    # Write via temp file + atomic rename so readers never observe half-written JSON.
    tmp = status_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(status_path)
    return status_path


def load_platform_status(status_path: Path = DEFAULT_PLATFORM_STATUS_PATH) -> dict[str, object] | None:
    """Load `data/exports/platform_status.json` cleanly, returning `None` if not yet emitted.

    Args:
        status_path: Path to the persisted operational freshness JSON file.

    Returns:
        Validated status dictionary with recomputed display lines, or `None` if absent or invalid.
    """
    if not status_path.is_file():
        return None
    try:
        # Re-validate persisted JSON through `PlatformStatusSummary` to enforce schema safety.
        raw = json.loads(status_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        # Strip pre-rendered display keys before validation because the model forbids extra fields.
        cleaned = {k: v for k, v in raw.items() if k not in {"status_line", "compact_line"}}
        model = PlatformStatusSummary.model_validate(cleaned)
        # Recompute quiet and compact status lines from the validated model fields.
        return {
            **model.model_dump(),
            "status_line": model.format_quiet_line(),
            "compact_line": model.format_compact_line(),
        }
    # Treat missing, unreadable, or schema-invalid status files as absent.
    except (OSError, ValueError):
        return None


def _parse_iso_utc(raw: object) -> datetime | None:
    """Parse an ISO-8601 timestamp into a timezone-aware UTC ``datetime``.

    Args:
        raw: Raw timestamp value from JSON or status payloads.

    Returns:
        UTC ``datetime`` when valid, otherwise ``None``.
    """
    # Normalize blank inputs before invoking `datetime.fromisoformat`.
    text = str(raw or "").strip()
    if not text:
        return None
    # Convert trailing Z and attach UTC if naive.
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo is not None else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def _resolve_tz(tz_name: str) -> Any:
    """Resolve an IANA timezone name to ``ZoneInfo``, falling back to ``UTC``.

    Args:
        tz_name: IANA timezone identifier such as ``America/New_York``.

    Returns:
        Resolved ``ZoneInfo`` or ``datetime.UTC`` fallback.
    """
    # Import `zoneinfo` lazily and fall back cleanly on invalid timezone names.
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    try:
        return ZoneInfo((tz_name or "America/New_York").strip() or "America/New_York")
    except ZoneInfoNotFoundError:
        return UTC


def format_campus_clock(tz_name: str = "America/New_York", *, now_utc: datetime | None = None) -> str:
    """Format current time with seconds in the campus timezone (`HH:MM:SS TZ`).

    Args:
        tz_name: Campus IANA timezone identifier.
        now_utc: Optional UTC timestamp override for deterministic testing.

    Returns:
        Formatted ``HH:MM:SS TZ`` clock string.
    """
    # Convert reference UTC instant into campus local timezone with short abbreviation.
    local_dt = (now_utc or datetime.now(UTC)).astimezone(_resolve_tz(tz_name))
    tz_abbr = local_dt.tzname() or "UTC"
    return f"{local_dt.strftime('%H:%M:%S')} {tz_abbr}"


def format_portal_refresh_line(
    plat_status: dict[str, object] | None,
    *,
    tz_name: str = "America/New_York",
    now_utc: datetime | None = None,
) -> str:
    """Format the concise Portal top-bar freshness line with seconds in campus timezone.

    Args:
        plat_status: Serialized platform status payload or ``None``.
        tz_name: Campus IANA timezone identifier.
        now_utc: Optional UTC reference timestamp for deterministic formatting.

    Returns:
        Single-line operational status readout (refresh time, term, quarantine count).
    """
    # Degrade cleanly when platform status has not been written yet.
    if not isinstance(plat_status, dict):
        return "Status unavailable"
    # Surface explicit delay notes or open incident tickets ahead of normal freshness text.
    delay_note = str(plat_status.get("delay_note") or "").strip()
    ticket_id = str(plat_status.get("open_failure_ticket_id") or "").strip()
    # Format delay note with optional linked Frappe ticket ID when present.
    if delay_note or ticket_id:
        note = delay_note or "Refresh delayed"
        trk = f" · #{ticket_id.lstrip('#')}" if ticket_id else ""
        return f"{note}{trk}"

    # Convert refresh timestamp into campus local timezone with seconds precision.
    tz = _resolve_tz(tz_name)
    ref_utc = _parse_iso_utc(plat_status.get("refreshed_at_utc"))
    now_local = (now_utc or datetime.now(UTC)).astimezone(tz)
    # Render localized HH:MM:SS TZ string whenever a valid UTC timestamp exists.
    if ref_utc is not None:
        ref_local = ref_utc.astimezone(tz)
        tz_abbr = ref_local.tzname() or "UTC"
        # Omit month/day prefix when the refresh occurred on the current local calendar day.
        if ref_local.date() == now_local.date():
            ref_txt = f"Refreshed {ref_local.strftime('%H:%M:%S')} {tz_abbr}"
        else:
            mon_day = ref_local.strftime("%b %d").replace(" 0", " ")
            ref_txt = f"Refreshed {mon_day}, {ref_local.strftime('%H:%M:%S')} {tz_abbr}"
    else:
        # Fall back to pre-formatted display string when ISO UTC timestamp is absent.
        fallback = str(plat_status.get("refreshed_display") or "").strip()
        ref_txt = f"Refreshed {fallback}" if fallback else "Status ready"

    # Assemble Refreshed timestamp, human or numeric Term label, and Quarantine count.
    parts = [ref_txt]
    term_txt = str(plat_status.get("active_term_label") or plat_status.get("active_term_code") or "").strip()
    if term_txt:
        parts.append(f"Term {term_txt}" if term_txt.isdigit() else term_txt)
    # Always append canonical quarantine count for immediate steward visibility.
    q_count = int(str(plat_status.get("quarantine_count") or 0))
    parts.append(f"{q_count} Quarantined")
    return " · ".join(parts)


def _latest_dagster_failure_utc(alerts_path: Path) -> datetime | None:
    """Scan the tail of the Dagster failure alert JSONL ledger for the newest timestamp.

    Args:
        alerts_path: Path to ``data/audit/dagster_failure_alerts.jsonl``.

    Returns:
        Latest UTC failure ``datetime`` if present, otherwise ``None``.
    """
    # Return early when no failure alert ledger exists on disk.
    if not alerts_path.is_file():
        return None
    latest: datetime | None = None
    # Inspect the last 50 JSONL records defensively, skipping malformed lines.
    try:
        for line in alerts_path.read_text(encoding="utf-8").splitlines()[-50:]:
            line = line.strip()
            if not line:
                continue
            # Decode each JSONL alert record and track the maximum UTC timestamp.
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            # Keep the newest parseable UTC timestamp seen in the tail window.
            ts = _parse_iso_utc(rec.get("timestamp_utc") or rec.get("timestamp")) if isinstance(rec, dict) else None
            if ts is not None and (latest is None or ts > latest):
                latest = ts
    # Degrade safely if the alert file cannot be read during concurrent rotation.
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
    """Evaluate unified Portal health state (`ok`, `warn`, `error`) and a concise tooltip.

    Args:
        plat_status: Serialized platform status payload or ``None``.
        eduoss_env: Active runtime tier (``demo``, ``sandbox``, or ``production``).
        failure_alerts_path: Shared Dagster failure JSONL ledger path.
        now_utc: Optional UTC reference timestamp for deterministic checks.

    Returns:
        Dictionary with ``state`` (``ok``/``warn``/``error``) and concise ``tooltip``.
    """
    # Fail closed to red when status metadata or refresh timestamp is missing/invalid.
    now = now_utc or datetime.now(UTC)
    if not isinstance(plat_status, dict):
        return {"state": "error", "tooltip": "Incident · Status unavailable"}

    # Validate the ISO UTC refresh timestamp before computing staleness age.
    ref_utc = _parse_iso_utc(plat_status.get("refreshed_at_utc"))
    if ref_utc is None:
        return {"state": "error", "tooltip": "Incident · Refresh timestamp invalid"}

    # Extract freshness age, reconciliation status, quarantine count, and delay fields.
    age_hours = max(0.0, (now - ref_utc).total_seconds() / 3600.0)
    recon = str(plat_status.get("reconciliation_status") or "Unverified Baseline").strip()
    q_count = int(str(plat_status.get("quarantine_count") or 0))
    # Pull optional incident ticket and delay annotations from the status payload.
    delay_note = str(plat_status.get("delay_note") or "").strip()
    ticket_id = str(plat_status.get("open_failure_ticket_id") or "").strip()

    # Red states: recent Dagster crash since last refresh, open failure ticket, prod variance, >48h stale.
    latest_fail = _latest_dagster_failure_utc(failure_alerts_path)
    if latest_fail is not None and (now - latest_fail).total_seconds() <= 86400 and latest_fail >= ref_utc:
        return {"state": "error", "tooltip": "Incident · Dagster failure (24h)"}
    # Any open platform failure ticket elevates the dot directly to red.
    if ticket_id:
        return {"state": "error", "tooltip": f"Incident · Open ticket #{ticket_id.lstrip('#')}"}
    # Treat reconciliation variance as red in production and >48h staleness as an incident.
    if recon == "Variance Detected" and eduoss_env.strip().lower() == "production":
        return {"state": "error", "tooltip": "Incident · Variance detected"}
    if age_hours > 48.0:
        return {"state": "error", "tooltip": "Incident · Refresh >48h stale"}

    # Amber states: delay note, non-prod variance, quarantined records, or 26-48h refresh lag.
    if delay_note:
        return {"state": "warn", "tooltip": "Attention · Refresh delayed"}
    if recon == "Variance Detected":
        return {"state": "warn", "tooltip": "Attention · Variance detected"}
    # Flag quarantined steward records and >26h SLA drift as amber attention states.
    if q_count > 0:
        return {"state": "warn", "tooltip": f"Attention · {q_count} quarantined"}
    if age_hours > 26.0:
        return {"state": "warn", "tooltip": f"Attention · Refresh {int(age_hours)}h ago"}

    # Healthy green state with concise relative refresh age.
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
    """Construct a `PlatformStatusSummary` directly from the current DuckDB snapshot and reconciliation proof.

    Args:
        duckdb_path: Path to the local DuckDB lakehouse database file.
        reconcile_report_path: Path to the shadow reconciliation report JSON file.
        snapshot_version: Active census snapshot version integer.
        active_term_code: Optional explicit academic term code overriding lakehouse discovery.
        active_term_label: Optional human-friendly term label such as `Fall 2026`.
        open_failure_ticket_id: Optional open Frappe incident ticket ID if refresh is delayed.
        delay_note: Optional concise delay explanation displayed instead of routine freshness text.

    Returns:
        Validated `PlatformStatusSummary` combining DuckDB metrics and reconciliation badge state.
    """
    import duckdb

    # Capture current UTC timestamp in ISO-8601 and concise human-readable display formats.
    now = datetime.now(UTC)
    refreshed_iso = now.isoformat(timespec="seconds")
    refreshed_display = now.strftime("%b %d, %H:%M UTC").replace(" 0", " ")
    # Initialize lakehouse-derived metrics before inspecting optional DuckDB tables.
    quarantine_count = 0
    inferred_term = active_term_code
    # Query read-only DuckDB for active quarantine row count and latest official census term.
    if duckdb_path.is_file():
        try:
            con = duckdb.connect(str(duckdb_path), read_only=True)
            try:
                # Sum quarantined rows across all three dbt quarantine tables safely.
                for q_schema, q_table in (
                    ("main_quarantine", "quarantine_unmapped_programs"),
                    ("main_quarantine", "quarantine_orphan_aid"),
                    # Include the legacy Silver unmapped CIP quarantine table as well.
                    ("main_silver", "quarantine_unmapped_cip_codes"),
                ):
                    # Verify each quarantine table exists before counting rows.
                    q_exists = con.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = ? AND table_name = ?",
                        # Bind schema and table identifiers via parameterized query.
                        [q_schema, q_table],
                    ).fetchone()
                    # Accumulate row counts across all populated quarantine views.
                    if q_exists and int(q_exists[0]) > 0:
                        q_row = con.execute(f'SELECT COUNT(*) FROM "{q_schema}"."{q_table}"').fetchone()
                        quarantine_count += int(q_row[0]) if q_row else 0
                # Fall back to the newest term in `mart_census_control_totals` when not explicitly supplied.
                if not inferred_term:
                    # Confirm the Gold census mart exists before querying the latest term code.
                    c_exists = con.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = 'main_gold' AND table_name = 'mart_census_control_totals'"
                    ).fetchone()
                    # Read the maximum term code from the Gold census control-totals mart when present.
                    if c_exists and int(c_exists[0]) > 0:
                        t_row = con.execute(
                            "SELECT MAX(term_code) FROM main_gold.mart_census_control_totals"
                        ).fetchone()
                        # Store the discovered term code as the active census reporting period.
                        if t_row and t_row[0]:
                            inferred_term = str(t_row[0])
                # Resolve human-readable term label from the multi-calendar-neutral academic spine.
                if inferred_term and not active_term_label:
                    cal_exists = con.execute(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        # Confirm `dim_academic_calendar` exists before reading season metadata.
                        "WHERE table_schema = 'main_gold' AND table_name = 'dim_academic_calendar'"
                    ).fetchone()
                    # Format `Season YYYY` when `dim_academic_calendar` holds matching term metadata.
                    if cal_exists and int(cal_exists[0]) > 0:
                        lbl_row = con.execute(
                            "SELECT term_season_name, MAX(calendar_year)::INTEGER "
                            "FROM main_gold.dim_academic_calendar WHERE term_code = ? "
                            # Group by season name and parameterize active term lookup safely.
                            "GROUP BY term_season_name LIMIT 1",
                            [inferred_term],
                        ).fetchone()
                        # Build display label such as `Fall 2026` from season name and start year.
                        if lbl_row and lbl_row[0] and lbl_row[1]:
                            active_term_label = f"{str(lbl_row[0]).strip().title()} {int(lbl_row[1])}"
            finally:
                con.close()
        # Degrade quietly when DuckDB is locked or unavailable during an active write cycle.
        except (duckdb.Error, OSError):
            pass

    # Merge reconciliation proof status into the validated `PlatformStatusSummary` contract.
    proof = load_reconciliation_proof(reconcile_report_path)
    raw_status = str(proof.get("status") or "Unverified Baseline")
    # Narrow the string status to the typed `ReconciliationBadge` literal union.
    badge: ReconciliationBadge = (
        "Reconciled"
        if raw_status == "Reconciled"
        else ("Variance Detected" if raw_status == "Variance Detected" else "Unverified Baseline")
    )
    # Assemble the validated freshness payload for Portal and EduAI rendering.
    return PlatformStatusSummary(
        refreshed_at_utc=refreshed_iso,
        refreshed_display=refreshed_display,
        active_term_code=inferred_term,
        # Fall back to the raw term code when a friendly label was not supplied.
        active_term_label=active_term_label or inferred_term,
        snapshot_version=snapshot_version,
        reconciliation_status=badge,
        quarantine_count=quarantine_count,
        # Preserve optional failure-tracking fields so delayed refreshes link to Frappe tickets.
        open_failure_ticket_id=open_failure_ticket_id,
        delay_note=delay_note,
    )


def list_vault_bundles(
    mirror_dir: Path = DEFAULT_VAULT_MIRROR_DIR,
    *,
    bucket: str = DEFAULT_STATUTORY_BUCKET,
    limit: int = 12,
) -> list[dict[str, object]]:
    """Return mirrored statutory filing manifests sorted newest first.

    Args:
        mirror_dir: Local filesystem directory holding mirrored `<cycle>/<term>/manifest.json` files.
        bucket: MinIO bucket name used to construct canonical `s3://` URIs.
        limit: Maximum number of newest filing bundles to return.

    Returns:
        List of bundle summary dictionaries ordered descending by UTC creation timestamp.
    """
    if not mirror_dir.is_dir():
        return []
    bundles: list[dict[str, object]] = []
    # Walk `<cycle>/<term>/manifest.json` mirrors and attach archived submission receipt filenames.
    for manifest_file in sorted(mirror_dir.glob("*/*/manifest.json")):
        try:
            raw = json.loads(manifest_file.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            # Extract optional metadata and artifact hash maps with safe dictionary defaults.
            raw_meta = raw.get("metadata")
            meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
            raw_hashes = raw.get("artifact_hashes")
            hashes: dict[str, Any] = raw_hashes if isinstance(raw_hashes, dict) else {}
            # Fall back to directory names when legacy manifests omit explicit cycle or term metadata.
            cycle = str(meta.get("cycle") or manifest_file.parents[1].name)
            term_code = str(meta.get("term_code") or manifest_file.parent.name)
            # Exclude internal `receipts_manifest.json` so callers see only actual confirmation files.
            receipts_dir = manifest_file.parent / "receipts"
            receipts = (
                sorted(
                    p.name
                    # List only concrete confirmation files under the bundle's `receipts/` folder.
                    for p in receipts_dir.iterdir()
                    if p.is_file() and p.name != "receipts_manifest.json"
                )
                if receipts_dir.is_dir()
                else []
            )
            # Summarize manifest provenance, artifact count, S3 URI, and receipt inventory.
            bundles.append(
                {
                    "cycle": cycle,
                    "term_code": term_code,
                    "created_at_utc": str(raw.get("created_at_utc") or ""),
                    # Include Git commit SHA and sorted deliverable inventory from the manifest.
                    "git_sha": str(raw.get("git_sha") or ""),
                    "artifact_count": len(hashes),
                    "artifacts": sorted(str(k) for k in hashes),
                    "reconciliation_status": str(meta.get("reconciliation_status") or "Unverified Baseline"),
                    # Expose census version, MinIO prefix, manifest digest, and archived receipts.
                    "snapshot_version": int(meta.get("snapshot_version") or 1),
                    "s3_prefix": f"s3://{bucket}/{cycle}/{term_code}/",
                    "manifest_sha256": _sha256_file(manifest_file),
                    "receipts": receipts,
                }
            )
        # Skip unreadable or malformed manifest files without aborting the bundle listing.
        except (OSError, ValueError):
            continue
    # Sort descending by UTC creation timestamp and bound output size.
    bundles.sort(key=lambda item: str(item.get("created_at_utc") or ""), reverse=True)
    return bundles[:limit]


def list_recent_restatements(
    ledger_path: Path = DEFAULT_RESTATEMENT_LEDGER_PATH,
    *,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Read the most recent hash-chained dual-control restatement entries (newest first).

    Args:
        ledger_path: Path to the append-only JSONL restatement audit ledger.
        limit: Maximum number of most recent restatement entries to return.

    Returns:
        List of parsed restatement ledger dictionaries ordered newest first.
    """
    if not ledger_path.is_file():
        return []
    entries: list[dict[str, object]] = []
    # Parse append-only JSONL records safely and reverse so newest approvals surface first.
    try:
        for line in ledger_path.read_text(encoding="utf-8").splitlines():
            clean = line.strip()
            if not clean:
                continue
            # Keep only dictionary records so malformed lines cannot break caller rendering.
            obj = json.loads(clean)
            if isinstance(obj, dict):
                entries.append(obj)
    # Return an empty list if the ledger file is unreadable or contains corrupt JSON.
    except (OSError, ValueError):
        return []
    # Reverse chronological order and enforce the caller's result limit.
    entries.reverse()
    return entries[:limit]

