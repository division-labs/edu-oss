"""Superset RBAC role permission filters, RLS filter provisioning, and dev persona seeding."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
BI_ROOT = Path(__file__).resolve().parents[1]
for _p in (str(REPO_ROOT), str(BI_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from scripts.runtime_env import is_production_env
from scripts.structured_log import get_logger, log_event
from superset.client import SupersetClient
from superset.duckdb_snapshots import resolve_analyst_access_policy

SUP_LOGGER = get_logger("eduoss.superset")


def filter_provost_role_permissions(
    all_perms: list[dict[str, Any]],
    alpha_perm_ids: list[int],
    bi_db_name: str = "eduoss_duckdb_bi",
) -> list[int]:
    """Scope EduOSS_Provost strictly to the L1/L2 BI database.

    Strips wildcard ``all_database_access`` and ``all_datasource_access`` grants
    from Alpha permissions and adds an explicit ``database_access`` grant for
    the specified BI DuckDB connection.

    Args:
        all_perms: Full Superset permission-resource catalog entries.
        alpha_perm_ids: Baseline permission IDs inherited from the Alpha role.
        bi_db_name: Superset database display name for the BI DuckDB snapshot.

    Returns:
        Sorted list of unique Superset permission-view-menu IDs for Provost.
    """
    wildcard_perm_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in {"all_database_access", "all_datasource_access"}
    }
    # Locate explicit database_access grant scoped strictly to the L1/L2 BI DuckDB.
    bi_db_perm_ids = [
        int(p["id"])
        for p in all_perms
        # Match database_access entries prefixed with the BI database name.
        if (p.get("permission") or {}).get("name") == "database_access"
        and str((p.get("view_menu") or {}).get("name", "")).startswith(f"[{bi_db_name}].")
    ]
    # Combine narrowed Alpha permissions with the explicit BI database grant.
    base_alpha = [pid for pid in alpha_perm_ids if pid not in wildcard_perm_ids]
    return sorted(set(base_alpha + bi_db_perm_ids))


def filter_analyst_role_permissions(
    all_perms: list[dict[str, Any]],
    alpha_perm_ids: list[int],
    sql_lab_perm_ids: list[int],
    allowed_db_names: tuple[str, ...] = ("eduoss_duckdb_bi", "eduoss_duckdb_analyst"),
    allow_csv: bool = True,
) -> list[int]:
    """Grant EduOSS_IR_Analyst read-only SQL Lab and dataset access on allowed DBs.

    Args:
        all_perms: Full Superset permission-resource catalog entries.
        alpha_perm_ids: Baseline permission IDs inherited from the Alpha role.
        sql_lab_perm_ids: Permission IDs inherited from the ``sql_lab`` role.
        allowed_db_names: Superset database names permitted for the analyst role.
        allow_csv: Whether CSV export permissions remain enabled.

    Returns:
        Sorted list of unique Superset permission-view-menu IDs for IR Analyst.
    """
    disallowed = {"all_database_access", "all_datasource_access"}
    if not allow_csv:
        disallowed.update({"can_csv", "can_export_csv"})
    # Resolve numeric IDs for every blocked permission name.
    blocked_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed
    }
    # Match explicit database_access entries for the allowed BI and Analyst databases.
    db_perm_ids = [
        int(p["id"])
        for p in all_perms
        # Require explicit database_access matching one of allowed_db_names.
        if (p.get("permission") or {}).get("name") == "database_access"
        and any(str((p.get("view_menu") or {}).get("name", "")).startswith(f"[{dbn}].") for dbn in allowed_db_names)
    ]
    # Merge filtered Alpha and SQL Lab permissions with explicit database access IDs.
    base = [pid for pid in (alpha_perm_ids + sql_lab_perm_ids) if pid not in blocked_ids]
    return sorted(set(base + db_perm_ids))


def filter_dean_role_permissions(
    all_perms: list[dict[str, Any]],
    gamma_perm_ids: list[int],
    dean_allowed_ids: set[str],
) -> list[int]:
    """Build Dean_ENG permissions from Gamma and allowed datasources without CSV export.

    Args:
        all_perms: Full Superset permission-resource catalog entries.
        gamma_perm_ids: Baseline permission IDs inherited from the Gamma role.
        dean_allowed_ids: Dataset ID strings exposed under Engineering RLS rules.

    Returns:
        Sorted list of unique Superset permission-view-menu IDs for Dean_ENG.
    """
    disallowed_perm_names = {"can_csv", "can_export_csv"}
    # Collect numeric permission IDs corresponding to CSV export actions.
    csv_perm_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed_perm_names
    }
    # Grant datasource_access strictly to the datasets covered by Engineering RLS rules.
    dean_ds_perm_ids = [
        int(p["id"])
        for p in all_perms
        # Match Superset datasource_access view menus referencing an allowed dataset ID.
        if (p.get("permission") or {}).get("name") == "datasource_access"
        and any(f"(id:{ds_id})" in str((p.get("view_menu") or {}).get("name", "")) for ds_id in dean_allowed_ids)
    ]
    # Merge restricted Gamma permissions with the allowed dataset grants.
    base_gamma = [pid for pid in gamma_perm_ids if pid not in csv_perm_ids]
    return sorted(set(base_gamma + dean_ds_perm_ids))


def ensure_rls_personas(
    client: SupersetClient,
    datasets: dict[str, int],
    dash_id: int | None = None,
) -> dict[str, int]:
    """Seed institutional Superset roles, RLS filters, and dev-only demo users.

    Provisions ``EduOSS_Provost``, ``EduOSS_IR_Analyst``, and ``EduOSS_Dean_ENG``
    with least-privilege permissions, attaches college-scoped RLS filters, and
    creates local demo users only in non-production environments.

    Args:
        client: Authenticated Superset REST API client.
        datasets: Mapping from dataset table name to Superset dataset ID.
        dash_id: Optional certified executive dashboard ID to bind to roles.

    Returns:
        Summary counts dictionary with keys ``roles``, ``users``, and ``rls_rules``.
    """
    # Fetch existing Superset roles so baseline templates and targets can be resolved.
    roles_resp = client.session.get(f"{client.base_url}/api/v1/security/roles/?q=(page_size:200)", timeout=15)
    if not roles_resp.ok:
        return {"roles": 0, "users": 0, "rls_rules": 0}
    roles_by_name = {r["name"]: int(r["id"]) for r in roles_resp.json().get("result", [])}

    def _role_perm_ids(role_id: int) -> list[int]:
        """Fetch existing permission-view-menu IDs assigned to a Superset role.

        Args:
            role_id: Numeric Superset security role identifier.

        Returns:
            List of permission-view-menu IDs currently attached to ``role_id``.
        """
        pr = client.session.get(f"{client.base_url}/api/v1/security/roles/{role_id}/permissions/", timeout=15)
        if not pr.ok:
            return []
        return [int(p["id"]) for p in pr.json().get("result", [])]

    # Paginate through the full Superset permission-resource catalog for exact ID matching.
    all_perms: list[dict[str, Any]] = []
    page = 0
    while True:
        # Request 100 permission-resource rows per page until exhausted.
        pr = client.session.get(
            f"{client.base_url}/api/v1/security/permissions-resources/?q=(page:{page},page_size:100)",
            timeout=15,
        ).json()
        # Break out of pagination loop when the server returns an empty page.
        batch = pr.get("result", [])
        if not batch:
            break
        # Accumulate batch and stop once total count from API metadata is reached.
        all_perms.extend(batch)
        if len(all_perms) >= int(pr.get("count", 0) or 0):
            break
        page += 1

    # Discover college-scoped models from the governance manifest for Dean RLS.
    from scripts.governance_manifest import load_governance_manifest

    gov = load_governance_manifest()
    college_scoped = gov.get_college_scoped_models()

    # Seed baseline datasets plus every college-scoped dataset known to Superset.
    dean_allowed_ids = {
        str(datasets["sem_enrollment_kpis"]),
        str(datasets["mart_ipeds_retention"]),
        str(datasets["mart_course_bottlenecks"]),
    }
    # Add dynamic college-scoped datasets discovered in the governance manifest.
    for fq in college_scoped:
        tbl = fq.split(".", maxsplit=1)[-1]
        if tbl in datasets:
            dean_allowed_ids.add(str(datasets[tbl]))

    # Load baseline Alpha, Gamma, and sql_lab permission sets plus active analyst DB policy.
    alpha_perms = _role_perm_ids(roles_by_name["Alpha"]) if "Alpha" in roles_by_name else []
    gamma_perms = _role_perm_ids(roles_by_name["Gamma"]) if "Gamma" in roles_by_name else []
    sql_lab_perms = _role_perm_ids(roles_by_name["sql_lab"]) if "sql_lab" in roles_by_name else []
    analyst_pol = resolve_analyst_access_policy()
    # Include eduoss_duckdb_analyst only when operator policy enables Superset analyst DB.
    analyst_dbs: tuple[str, ...] = (
        ("eduoss_duckdb_bi", "eduoss_duckdb_analyst")
        if analyst_pol.get("enable_superset_analyst_db", True)
        else ("eduoss_duckdb_bi",)
    )

    # Compute exact least-privilege permission ID lists for the three institutional roles.
    role_specs = {
        # Scope Provost strictly to BI-only Alpha permissions without wildcard grants.
        "EduOSS_Provost": filter_provost_role_permissions(all_perms, alpha_perms, bi_db_name="eduoss_duckdb_bi"),
        # Build IR Analyst permissions from Alpha + sql_lab scoped to allowed DBs.
        "EduOSS_IR_Analyst": filter_analyst_role_permissions(
            all_perms,
            alpha_perms,
            sql_lab_perms,
            # Bind analyst DB list and CSV export policy resolved from environment flags.
            allowed_db_names=analyst_dbs,
            allow_csv=bool(analyst_pol.get("allow_analyst_csv_export", True)),
        ),
        # Engineering Dean gets Gamma without CSV export scoped to RLS-protected datasets.
        "EduOSS_Dean_ENG": filter_dean_role_permissions(all_perms, gamma_perms, dean_allowed_ids),
    }
    # Create missing roles and synchronize each role's permission-view-menu bindings.
    for r_name, perm_ids in role_specs.items():
        if r_name not in roles_by_name:
            # Provision the institutional role record before assigning permissions.
            cr = client.session.post(f"{client.base_url}/api/v1/security/roles/", json={"name": r_name}, timeout=15)
            cr.raise_for_status()
            roles_by_name[r_name] = int(cr.json()["id"])
        # Push deterministic permission list whenever at least one permission resolved.
        if perm_ids:
            # Overwrite role permission set via Superset security roles endpoint.
            client.session.post(
                f"{client.base_url}/api/v1/security/roles/{roles_by_name[r_name]}/permissions",
                json={"permission_view_menu_ids": perm_ids},
                # Enforce bounded timeout and raise on Superset security API errors.
                timeout=15,
            ).raise_for_status()

    # Define non-production demo persona accounts mapped to institutional Superset roles.
    persona_users = [
        ("provost_user", "provost", "Provost", "Office", "provost_user@eduoss.local", "EduOSS_Provost"),
        ("dean_eng_user", "deaneng", "Dean", "Engineering", "dean_eng_user@eduoss.local", "EduOSS_Dean_ENG"),
        ("ir_analyst", "analyst", "IR", "Analyst", "ir_analyst@eduoss.local", "EduOSS_IR_Analyst"),
    ]
    # Seed demo accounts strictly outside production environments (OIDC governs production).
    users_created = 0
    if not is_production_env():
        # Query existing users so pre-existing personas have their roles updated in place.
        users_resp = client.session.get(f"{client.base_url}/api/v1/security/users/?q=(page_size:200)", timeout=15)
        existing_users = {u["username"]: int(u["id"]) for u in users_resp.json().get("result", [])}
        for uname, pwd, fn, ln, email, r_name in persona_users:
            # Re-bind role assignment on existing demo users instead of recreating them.
            if uname in existing_users:
                # Update existing persona user's role list to match role_specs.
                client.session.put(
                    f"{client.base_url}/api/v1/security/users/{existing_users[uname]}",
                    json={"roles": [roles_by_name[r_name]]},
                    # Raise on failure and skip user creation branch for existing users.
                    timeout=15,
                ).raise_for_status()
                continue
            # Provision missing local demo persona user with active role binding.
            ur = client.session.post(
                f"{client.base_url}/api/v1/security/users/",
                json={
                    # Supply demo login credentials and profile display names.
                    "username": uname,
                    "password": pwd,
                    "first_name": fn,
                    "last_name": ln,
                    # Attach synthetic local email, active status, and institutional role ID.
                    "email": email,
                    "active": True,
                    "roles": [roles_by_name[r_name]],
                },
                # Enforce bounded HTTP timeout on user creation request.
                timeout=15,
            )
            # Confirm user creation succeeded and increment newly created counter.
            ur.raise_for_status()
            users_created += 1

    # Inspect existing Row-Level Security filters so Engineering Dean rules upsert idempotently.
    rls_existing = {
        r["name"]: int(r["id"])
        # Fetch up to 200 existing RLS rules keyed by rule name.
        for r in client.session.get(f"{client.base_url}/api/v1/rowlevelsecurity/?q=(page_size:200)", timeout=15)
        .json()
        .get("result", [])
    }
    # Define college-level RLS clauses restricting EduOSS_Dean_ENG strictly to ENG rows.
    rls_specs = [
        ("RLS_Dean_ENG_Retention", "Scope Engineering Dean to entry_college_code = 'ENG'", datasets["mart_ipeds_retention"], roles_by_name["EduOSS_Dean_ENG"], "entry_college_code = 'ENG'"),
        ("RLS_Dean_ENG_Bottlenecks", "Scope Engineering Dean to college_code = 'ENG'", datasets["mart_course_bottlenecks"], roles_by_name["EduOSS_Dean_ENG"], "college_code = 'ENG'"),
    ]
    # Append dynamic RLS clauses for additional college-scoped datasets from governance.
    seen_rls_ds = {datasets["mart_ipeds_retention"], datasets["mart_course_bottlenecks"]}
    for fq, rls_col in sorted(college_scoped.items()):
        if not rls_col:
            continue
        # Resolve dataset ID for the unqualified table name if registered in Superset.
        tbl = fq.split(".", maxsplit=1)[-1]
        ds_id = datasets.get(tbl)
        if ds_id is not None and ds_id not in seen_rls_ds:
            seen_rls_ds.add(ds_id)
            # Register regular ENG filter rule bound to the Dean role and RLS column.
            rls_specs.append(
                (
                    f"RLS_Dean_ENG_{tbl}",
                    f"Scope Engineering Dean on {tbl} to {rls_col} = 'ENG'",
                    ds_id,
                    # Bind rule to EduOSS_Dean_ENG role ID and ENG equality filter.
                    roles_by_name["EduOSS_Dean_ENG"],
                    f"{rls_col} = 'ENG'",
                )
            )
    for name, desc, tbl_id, role_id, clause in rls_specs:
        payload = {
            # Identify RLS filter name, description, and Regular filter mode.
            "name": name,
            "description": desc,
            "filter_type": "Regular",
            # Bind target dataset ID, scoped role ID, and SQL WHERE predicate clause.
            "tables": [tbl_id],
            "roles": [role_id],
            "clause": clause,
        }
        # Update existing RLS rule in place or create a new filter if absent.
        if name in rls_existing:
            client.session.put(f"{client.base_url}/api/v1/rowlevelsecurity/{rls_existing[name]}", json=payload, timeout=15).raise_for_status()
        else:
            client.session.post(f"{client.base_url}/api/v1/rowlevelsecurity/", json=payload, timeout=15).raise_for_status()

    # Grant dashboard RBAC access explicitly to all three institutional roles.
    if dash_id is not None:
        # Bind the certified executive dashboard to Provost, Dean (ENG), and IR Analyst.
        client.session.put(
            f"{client.base_url}/api/v1/dashboard/{dash_id}",
            json={
                "roles": [
                    # Bind Provost, Engineering Dean, and IR Analyst roles to the dashboard.
                    roles_by_name["EduOSS_Provost"],
                    roles_by_name["EduOSS_Dean_ENG"],
                    roles_by_name["EduOSS_IR_Analyst"],
                ]
            },
            # Verify dashboard role binding PUT succeeds before logging completion.
            timeout=15,
        ).raise_for_status()

    # Emit structured audit log summarizing provisioned roles, users, and RLS filters.
    log_event(
        SUP_LOGGER,
        logging.INFO,
        "Superset RLS personas synced",
        # Attach summary counters for operational visibility during bootstrap runs.
        roles=len(role_specs),
        users_created=users_created,
        rls_rules=len(rls_specs),
    )
    # Return provisioned RBAC summary counts to the caller.
    return {"roles": len(role_specs), "users": users_created, "rls_rules": len(rls_specs)}
