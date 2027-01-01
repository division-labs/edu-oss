"""Canonical declarative Row-Level Security (RLS) scope parser and SQL predicate compiler.

Shared single source of truth across EduAI (`:memory:` DuckDB views & LLM prompt constraints),
Apache Superset RLS filter provisioning, and `authz-pdp` / `RbacPolicyStore` role evaluation.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from eduoss.authz.store import RbacPolicyStore

RlsDimension = Literal["all", "college", "campus", "dept"]

_VALID_DIMENSION_RE = re.compile(r"^(college|campus|dept)$")
_VALID_VALUE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Built-in fallback scopes for default demo/template role IDs when no SQLite store is present.
DEFAULT_ROLE_RLS_SCOPES: dict[str, str] = {
    "admin": "all",
    "ir_analyst_user": "all",
    "provost_user": "all",
    "dean_eng_user": "college:ENG",
    "auditor_readonly": "all",
}


@dataclass(frozen=True)
class RlsScopeSpec:
    """Validated declarative Row-Level Security scope parsed from `rls_scope`."""

    raw: str
    dimension: RlsDimension
    values: tuple[str, ...] = ()

    @property
    def is_unrestricted(self) -> bool:
        """Return True when the principal may query across all colleges, campuses, and departments."""
        return self.dimension == "all"

    @property
    def is_restricted(self) -> bool:
        """Return True when row-level filtering applies to this role."""
        return self.dimension != "all"

    def sql_predicate(self, column_name: str) -> str:
        """Compile a safe, injection-proof SQL `WHERE` predicate for `column_name`.

        Args:
            column_name: Target SQL column identifier (e.g., `college_code`).

        Returns:
            SQL `WHERE` predicate fragment, or empty string when unrestricted.
        """
        # Unrestricted roles require no row-level SQL predicate.
        if self.is_unrestricted:
            return ""
        # Validate column identifier against a strict alphanumeric whitelist.
        col = column_name.strip()
        if not _SAFE_IDENT_RE.fullmatch(col):
            raise ValueError(f"Unsafe RLS column identifier: {column_name!r}")
        # Emit an equality predicate for single-value scopes and an IN clause for multi-value scopes.
        if len(self.values) == 1:
            return f"{col} = '{self.values[0]}'"
        quoted = ", ".join(f"'{v}'" for v in self.values)
        return f"{col} IN ({quoted})"

    def prompt_constraint(self, columns: Sequence[str] = ("college_code", "entry_college_code")) -> str:
        """Format a human-readable RLS instruction for LLM prompt context.

        Args:
            columns: Candidate SQL column names to render into constraint clauses.

        Returns:
            Natural-language RLS instruction string, or empty string when unrestricted.
        """
        # Omit prompt restrictions entirely for unrestricted roles.
        if self.is_unrestricted:
            return ""
        # Compile safe SQL clauses for every valid candidate column and format into prompt text.
        preds = [self.sql_predicate(c) for c in columns if _SAFE_IDENT_RE.fullmatch(c.strip())]
        if not preds:
            return f"RLS Constraint: You only have access to {self.raw}."
        return "RLS Constraint: You only have access to " + " / ".join(preds) + "."


def parse_rls_scope(raw_scope: str | None) -> RlsScopeSpec:
    """Parse and validate a declarative `rls_scope` expression (e.g. `all`, `college:ENG`, `college:BUS,CAS`).

    Args:
        raw_scope: Raw scope string from a role definition or HTTP header.

    Returns:
        Validated immutable `RlsScopeSpec`.
    """
    # Normalize blank or `all` values to the unrestricted sentinel scope.
    cleaned = (raw_scope or "all").strip()
    if not cleaned or cleaned.lower() == "all":
        return RlsScopeSpec(raw="all", dimension="all", values=())
    # Split `<dimension>:<values>` and reject malformed expressions.
    if ":" not in cleaned:
        raise ValueError(f"Invalid rls_scope {raw_scope!r}; expected 'all' or '<dimension>:<VALUE[,VALUE]>'.")
    dim_raw, vals_raw = cleaned.split(":", 1)
    dim = dim_raw.strip().lower()
    # Restrict dimensions to the canonical higher-ed organizational hierarchy.
    if not _VALID_DIMENSION_RE.fullmatch(dim):
        raise ValueError(f"Unsupported rls_scope dimension {dim_raw!r}; expected college, campus, or dept.")
    # Deduplicate and validate each comma-separated scope token against strict syntax rules.
    values: list[str] = []
    for part in vals_raw.split(","):
        # Strip surrounding whitespace and skip empty comma slots.
        tok = part.strip()
        if not tok:
            continue
        # Reject characters that could break SQL quoting or Superset filter expressions.
        if not _VALID_VALUE_RE.fullmatch(tok):
            raise ValueError(f"Invalid rls_scope value {tok!r}; only alphanumerics, '_' and '-' are permitted.")
        if tok not in values:
            values.append(tok)
    # Require at least one concrete code when a scoped dimension is declared.
    if not values:
        raise ValueError(f"Empty value list in rls_scope {raw_scope!r}.")
    dim_lit: RlsDimension = "college" if dim == "college" else ("campus" if dim == "campus" else "dept")
    return RlsScopeSpec(raw=f"{dim_lit}:{','.join(values)}", dimension=dim_lit, values=tuple(values))


def resolve_role_rls_scope(
    role: str,
    *,
    explicit_rls_scope: str | None = None,
    store: RbacPolicyStore | None = None,
) -> tuple[bool, RlsScopeSpec]:
    """Resolve `(is_known_role, RlsScopeSpec)` dynamically from `RbacPolicyStore` or built-in defaults.

    Args:
        role: Canonical role identifier (e.g., `dean_eng_user` or a custom campus role).
        explicit_rls_scope: Optional explicit `X-Eduoss-RLS-Scope` override header value.
        store: Optional pre-opened `RbacPolicyStore` instance for direct lookups.

    Returns:
        Tuple `(is_known_role, RlsScopeSpec)` indicating whether the role matched a definition.
    """
    # Honor explicit header overrides before consulting persisted RBAC stores.
    if explicit_rls_scope is not None and explicit_rls_scope.strip():
        return True, parse_rls_scope(explicit_rls_scope)
    # Reject empty role strings as unknown.
    key = (role or "").strip()
    if not key:
        return False, parse_rls_scope("all")
    # Query the caller-supplied store first when provided.
    if store is not None:
        role_def = store.get_role(key)
        if role_def is not None:
            return True, parse_rls_scope(role_def.permissions.data_perimeter.rls_scope)
    # Fall back to built-in starter defaults when no persisted override is required.
    if key in DEFAULT_ROLE_RLS_SCOPES:
        return True, parse_rls_scope(DEFAULT_ROLE_RLS_SCOPES[key])
    # Attempt dynamic SQLite RBAC store lookup only when an active RBAC DB already exists on disk.
    try:
        from eduoss.authz.store import DEFAULT_RBAC_DB_PATH, RbacPolicyStore as _Store

        # Read the on-disk SQLite store lazily to avoid creating side-effect DBs in tests.
        if DEFAULT_RBAC_DB_PATH.is_file():
            disk_store = _Store(DEFAULT_RBAC_DB_PATH)
            # Parse the persisted role's `rls_scope` when the custom role exists.
            role_def = disk_store.get_role(key)
            if role_def is not None:
                return True, parse_rls_scope(role_def.permissions.data_perimeter.rls_scope)
    except (OSError, ValueError, ImportError):
        # Fail closed as an unknown role when the RBAC database cannot be read.
        pass
    return False, parse_rls_scope("all")
