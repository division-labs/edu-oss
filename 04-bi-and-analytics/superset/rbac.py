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

from eduoss.core.env import is_production_env
from eduoss.core.logging import get_logger, log_event
from superset.client import SupersetClient
from superset.duckdb_snapshots import resolve_analyst_access_policy

SUP_LOGGER = get_logger("eduoss.superset")


def filter_provost_role_permissions(
    all_perms: list[dict[str, Any]],
    alpha_perm_ids: list[int],
    bi_db_name: str = "eduoss_duckdb_bi",
) -> list[int]:
    """Scope EduOSS_Provost strictly to L1/L2 BI database (strip all_database_access / all_datasource_access)."""
    wildcard_perm_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in {"all_database_access", "all_datasource_access"}
    }
    bi_db_perm_ids = [
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") == "database_access"
        and str((p.get("view_menu") or {}).get("name", "")).startswith(f"[{bi_db_name}].")
    ]
    base_alpha = [pid for pid in alpha_perm_ids if pid not in wildcard_perm_ids]
    return sorted(set(base_alpha + bi_db_perm_ids))


def filter_analyst_role_permissions(
    all_perms: list[dict[str, Any]],
    alpha_perm_ids: list[int],
    sql_lab_perm_ids: list[int],
    allowed_db_names: tuple[str, ...] = ("eduoss_duckdb_bi", "eduoss_duckdb_analyst"),
    allow_csv: bool = True,
) -> list[int]:
    """Grant EduOSS_IR_Analyst explicit read-only SQL Lab & Virtual Dataset access on allowed DBs only."""
    disallowed = {"all_database_access", "all_datasource_access"}
    if not allow_csv:
        disallowed.update({"can_csv", "can_export_csv"})
    blocked_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed
    }
    db_perm_ids = [
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") == "database_access"
        and any(str((p.get("view_menu") or {}).get("name", "")).startswith(f"[{dbn}].") for dbn in allowed_db_names)
    ]
    base = [pid for pid in (alpha_perm_ids + sql_lab_perm_ids) if pid not in blocked_ids]
    return sorted(set(base + db_perm_ids))


def filter_dean_role_permissions(
    all_perms: list[dict[str, Any]],
    gamma_perm_ids: list[int],
    dean_allowed_ids: set[str],
) -> list[int]:
    """Build Dean_ENG permissions from Gamma + allowed datasources while stripping CSV export rights."""
    disallowed_perm_names = {"can_csv", "can_export_csv"}
    csv_perm_ids = {
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") in disallowed_perm_names
    }
    dean_ds_perm_ids = [
        int(p["id"])
        for p in all_perms
        if (p.get("permission") or {}).get("name") == "datasource_access"
        and any(f"(id:{ds_id})" in str((p.get("view_menu") or {}).get("name", "")) for ds_id in dean_allowed_ids)
    ]
    base_gamma = [pid for pid in gamma_perm_ids if pid not in csv_perm_ids]
    return sorted(set(base_gamma + dean_ds_perm_ids))


def build_scoped_rls_specs(
    *,
    datasets: dict[str, int],
    college_scoped: dict[str, str],
    roles_by_name: dict[str, int],
    scoped_role_bindings: list[tuple[str, str, str]] | None = None,
) -> list[tuple[str, str, int, int, str]]:
    """Compile Superset RLS filter tuples from declarative `rls_scope` specs via `eduoss.authz.rls`."""
    from eduoss.authz.rls import parse_rls_scope

    bindings: list[tuple[str, str, str]] = (
        list(scoped_role_bindings)
        if scoped_role_bindings is not None
        else [("EduOSS_Dean_ENG", "Dean_ENG", "college:ENG")]
    )
    if scoped_role_bindings is None:
        try:
            from eduoss.authz.store import DEFAULT_RBAC_DB_PATH, RbacPolicyStore

            if DEFAULT_RBAC_DB_PATH.is_file():
                store = RbacPolicyStore(DEFAULT_RBAC_DB_PATH)
                for rdef in store.list_roles():
                    scope = parse_rls_scope(rdef.permissions.data_perimeter.rls_scope)
                    if not scope.is_restricted or rdef.role_id == "dean_eng_user":
                        continue
                    sup_role = f"EduOSS_{rdef.role_id}"
                    if sup_role in roles_by_name:
                        bindings.append((sup_role, rdef.role_id, scope.raw))
        except (OSError, ValueError, ImportError):
            pass

    rls_specs: list[tuple[str, str, int, int, str]] = []
    for sup_role_name, rule_prefix, raw_scope in bindings:
        role_id = roles_by_name.get(sup_role_name)
        if role_id is None:
            continue
        scope_spec = parse_rls_scope(raw_scope)
        if scope_spec.is_unrestricted:
            continue
        seen_rls_ds: set[int] = set()
        for tbl_name, rls_col, label in (
            ("mart_ipeds_retention", "entry_college_code", "Retention"),
            ("mart_course_bottlenecks", "college_code", "Bottlenecks"),
        ):
            ds_id = datasets.get(tbl_name)
            if ds_id is not None:
                clause = scope_spec.sql_predicate(rls_col)
                seen_rls_ds.add(ds_id)
                rls_specs.append(
                    (f"RLS_{rule_prefix}_{label}", f"Scope {sup_role_name} to {clause}", ds_id, role_id, clause)
                )
        for fq, rls_col in sorted(college_scoped.items()):
            if not rls_col:
                continue
            tbl = fq.split(".", maxsplit=1)[-1]
            ds_id = datasets.get(tbl)
            if ds_id is not None and ds_id not in seen_rls_ds:
                seen_rls_ds.add(ds_id)
                clause = scope_spec.sql_predicate(rls_col)
                rls_specs.append(
                    (f"RLS_{rule_prefix}_{tbl}", f"Scope {sup_role_name} on {tbl} to {clause}", ds_id, role_id, clause)
                )
    return rls_specs


def ensure_rls_personas(
    client: SupersetClient,
    datasets: dict[str, int],
    dash_id: int | None = None,
) -> dict[str, int]:
    """Seed EduOSS_Provost, EduOSS_IR_Analyst, and EduOSS_Dean_ENG roles, RLS filters, and dev-only demo users."""
    roles_resp = client.session.get(f"{client.base_url}/api/v1/security/roles/?q=(page_size:200)", timeout=15)
    if not roles_resp.ok:
        return {"roles": 0, "users": 0, "rls_rules": 0}
    roles_by_name = {r["name"]: int(r["id"]) for r in roles_resp.json().get("result", [])}

    def _role_perm_ids(role_id: int) -> list[int]:
        pr = client.session.get(f"{client.base_url}/api/v1/security/roles/{role_id}/permissions/", timeout=15)
        if not pr.ok:
            return []
        return [int(p["id"]) for p in pr.json().get("result", [])]

    all_perms: list[dict[str, Any]] = []
    page = 0
    while True:
        pr = client.session.get(
            f"{client.base_url}/api/v1/security/permissions-resources/?q=(page:{page},page_size:100)",
            timeout=15,
        ).json()
        batch = pr.get("result", [])
        if not batch:
            break
        all_perms.extend(batch)
        if len(all_perms) >= int(pr.get("count", 0) or 0):
            break
        page += 1

    from eduoss.contracts.governance import load_governance_manifest

    gov = load_governance_manifest()
    college_scoped = gov.get_college_scoped_models()

    dean_allowed_ids = {
        str(datasets["sem_enrollment_kpis"]),
        str(datasets["mart_ipeds_retention"]),
        str(datasets["mart_course_bottlenecks"]),
    }
    for fq in college_scoped:
        tbl = fq.split(".", maxsplit=1)[-1]
        if tbl in datasets:
            dean_allowed_ids.add(str(datasets[tbl]))

    alpha_perms = _role_perm_ids(roles_by_name["Alpha"]) if "Alpha" in roles_by_name else []
    gamma_perms = _role_perm_ids(roles_by_name["Gamma"]) if "Gamma" in roles_by_name else []
    sql_lab_perms = _role_perm_ids(roles_by_name["sql_lab"]) if "sql_lab" in roles_by_name else []
    analyst_pol = resolve_analyst_access_policy()
    analyst_dbs: tuple[str, ...] = (
        ("eduoss_duckdb_bi", "eduoss_duckdb_analyst")
        if analyst_pol.get("enable_superset_analyst_db", True)
        else ("eduoss_duckdb_bi",)
    )

    role_specs = {
        "EduOSS_Provost": filter_provost_role_permissions(all_perms, alpha_perms, bi_db_name="eduoss_duckdb_bi"),
        "EduOSS_IR_Analyst": filter_analyst_role_permissions(
            all_perms,
            alpha_perms,
            sql_lab_perms,
            allowed_db_names=analyst_dbs,
            allow_csv=bool(analyst_pol.get("allow_analyst_csv_export", True)),
        ),
        "EduOSS_Dean_ENG": filter_dean_role_permissions(all_perms, gamma_perms, dean_allowed_ids),
    }
    for r_name, perm_ids in role_specs.items():
        if r_name not in roles_by_name:
            cr = client.session.post(f"{client.base_url}/api/v1/security/roles/", json={"name": r_name}, timeout=15)
            cr.raise_for_status()
            roles_by_name[r_name] = int(cr.json()["id"])
        if perm_ids:
            client.session.post(
                f"{client.base_url}/api/v1/security/roles/{roles_by_name[r_name]}/permissions",
                json={"permission_view_menu_ids": perm_ids},
                timeout=15,
            ).raise_for_status()

    persona_users = [
        ("provost_user", "provost", "Provost", "Office", "provost_user@eduoss.local", "EduOSS_Provost"),
        ("dean_eng_user", "deaneng", "Dean", "Engineering", "dean_eng_user@eduoss.local", "EduOSS_Dean_ENG"),
        ("ir_analyst", "analyst", "IR", "Analyst", "ir_analyst@eduoss.local", "EduOSS_IR_Analyst"),
    ]
    users_created = 0
    if not is_production_env():
        users_resp = client.session.get(f"{client.base_url}/api/v1/security/users/?q=(page_size:200)", timeout=15)
        existing_users = {u["username"]: int(u["id"]) for u in users_resp.json().get("result", [])}
        for uname, pwd, fn, ln, email, r_name in persona_users:
            if uname in existing_users:
                client.session.put(
                    f"{client.base_url}/api/v1/security/users/{existing_users[uname]}",
                    json={"roles": [roles_by_name[r_name]]},
                    timeout=15,
                ).raise_for_status()
                continue
            ur = client.session.post(
                f"{client.base_url}/api/v1/security/users/",
                json={
                    "username": uname,
                    "password": pwd,
                    "first_name": fn,
                    "last_name": ln,
                    "email": email,
                    "active": True,
                    "roles": [roles_by_name[r_name]],
                },
                timeout=15,
            )
            ur.raise_for_status()
            users_created += 1

    rls_existing = {
        r["name"]: int(r["id"])
        for r in client.session.get(f"{client.base_url}/api/v1/rowlevelsecurity/?q=(page_size:200)", timeout=15)
        .json()
        .get("result", [])
    }
    rls_specs = build_scoped_rls_specs(
        datasets=datasets,
        college_scoped=college_scoped,
        roles_by_name=roles_by_name,
    )
    for name, desc, tbl_id, role_id, clause in rls_specs:
        payload = {
            "name": name,
            "description": desc,
            "filter_type": "Regular",
            "tables": [tbl_id],
            "roles": [role_id],
            "clause": clause,
        }
        if name in rls_existing:
            client.session.put(f"{client.base_url}/api/v1/rowlevelsecurity/{rls_existing[name]}", json=payload, timeout=15).raise_for_status()
        else:
            client.session.post(f"{client.base_url}/api/v1/rowlevelsecurity/", json=payload, timeout=15).raise_for_status()

    if dash_id is not None:
        client.session.put(
            f"{client.base_url}/api/v1/dashboard/{dash_id}",
            json={
                "roles": [
                    roles_by_name["EduOSS_Provost"],
                    roles_by_name["EduOSS_Dean_ENG"],
                    roles_by_name["EduOSS_IR_Analyst"],
                ]
            },
            timeout=15,
        ).raise_for_status()

    log_event(
        SUP_LOGGER,
        logging.INFO,
        "Superset RLS personas synced",
        roles=len(role_specs),
        users_created=users_created,
        rls_rules=len(rls_specs),
    )
    return {"roles": len(role_specs), "users": users_created, "rls_rules": len(rls_specs)}
