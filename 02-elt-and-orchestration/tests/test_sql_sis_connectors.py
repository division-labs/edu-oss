"""Incremental dlt sql_database connector & dbt SQL adapter integration tests (Issue #9)."""

from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import ClassVar, Self
from zoneinfo import ZoneInfo

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ELT_ROOT = REPO_ROOT / "02-elt-and-orchestration"
DBT_DIR = ELT_ROOT / "university_analytics"
if str(ELT_ROOT) not in sys.path:
    sys.path.insert(0, str(ELT_ROOT))

from ingestion.connectors import (
    ConnectorConfig,
    build_sql_erp_connection_uri,
    get_source_pacing_config,
    get_table_specs_for_erp,
    is_in_peak_blackout_window,
    reconcile_soft_deletes_pk_diff,
    reset_campus_connectors,
    route_bronze_ingestion,
    run_sql_sis_connector,
    sync_postgres_ods_to_duckdb,
)


@pytest.fixture(autouse=True)
def _clean_connectors() -> object:
    reset_campus_connectors()
    yield
    reset_campus_connectors()


def test_table_specs_tier_allowlist_and_ssn_exclusion() -> None:
    banner_t1 = get_table_specs_for_erp("banner", ingestion_tier=1)
    banner_t3 = get_table_specs_for_erp("banner", ingestion_tier=3)
    assert len(banner_t1) < len(banner_t3)
    assert all(s.tier == 1 for s in banner_t1)
    assert any(s.table_name == "SHRDGMR" for s in get_table_specs_for_erp("banner", 2))
    assert any(s.table_name == "RPRAWRD" for s in banner_t3)

    filtered = get_table_specs_for_erp("banner", 3, configured_tables=["SPRIDEN", "SGBSTDN"])
    assert [s.table_name for s in filtered] == ["SPRIDEN", "SGBSTDN"]

    for erp in ("banner", "peoplesoft", "jenzabar"):
        for spec in get_table_specs_for_erp(erp, 3):  # type: ignore[arg-type]
            cols_upper = {c.upper() for c in spec.included_columns}
            assert not any("SSN" in c for c in cols_upper), f"Raw SSN leaked in {erp}.{spec.table_name}"


def test_build_sql_erp_connection_uri_dialects_and_file_secret(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pw_file = tmp_path / "erp_pw"
    pw_file.write_text("Campus_RO_Pw!99", encoding="utf-8")

    monkeypatch.delenv("CAMPUS_SQL_URI", raising=False)
    monkeypatch.delenv("CAMPUS_SQL_HOST", raising=False)
    with pytest.raises(RuntimeError, match="CAMPUS_SQL_URI"):
        build_sql_erp_connection_uri("banner")

    monkeypatch.setenv("CAMPUS_SQL_HOST", "banner-db.campus.edu")
    monkeypatch.setenv("CAMPUS_SQL_DIALECT", "oracle")
    monkeypatch.setenv("CAMPUS_ORACLE_SERVICE", "BANPROD")
    monkeypatch.setenv("CAMPUS_SQL_USER", "ir_ro")
    monkeypatch.setenv("CAMPUS_SQL_PASSWORD_FILE", str(pw_file))
    uri_ora = build_sql_erp_connection_uri("banner")
    assert uri_ora.startswith("oracle+oracledb://ir_ro:Campus_RO_Pw%2199@banner-db.campus.edu:1521/")
    assert "service_name=BANPROD" in uri_ora

    monkeypatch.setenv("CAMPUS_SQL_DIALECT", "mssql")
    monkeypatch.setenv("CAMPUS_SQL_DB", "JenzabarProd")
    uri_ms = build_sql_erp_connection_uri("jenzabar")
    assert uri_ms == "mssql+pymssql://ir_ro:Campus_RO_Pw%2199@banner-db.campus.edu:1433/JenzabarProd"


def _seed_banner_sqlite(db_path: Path) -> None:
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE STVTERM (
            STVTERM_CODE TEXT PRIMARY KEY, STVTERM_DESC TEXT, STVTERM_START_DATE TEXT,
            STVTERM_END_DATE TEXT, STVTERM_ACYR_CODE TEXT, STVTERM_TRMT_CODE TEXT,
            STVTERM_ACTIVITY_DATE TEXT
        );
        INSERT INTO STVTERM VALUES ('202530', 'Fall 2025', '2025-08-25', '2025-12-12', '2025', 'FA', '2025-01-01T00:00:00');

        CREATE TABLE STVCAMP (STVCAMP_CODE TEXT PRIMARY KEY, STVCAMP_DESC TEXT, STVCAMP_ACTIVITY_DATE TEXT);
        INSERT INTO STVCAMP VALUES ('CAMP_01', 'Main', '2025-01-01T00:00:00');

        CREATE TABLE STVRSTS (
            STVRSTS_CODE TEXT PRIMARY KEY, STVRSTS_DESC TEXT,
            STVRSTS_INCL_SECT_ENRL TEXT, STVRSTS_WITHDRAW_IND TEXT, STVRSTS_ACTIVITY_DATE TEXT
        );
        INSERT INTO STVRSTS VALUES ('RE', 'Registered', 'Y', 'N', '2025-01-01T00:00:00');

        CREATE TABLE STVESTS (
            STVESTS_CODE TEXT PRIMARY KEY, STVESTS_DESC TEXT,
            STVESTS_WD_IND TEXT, STVESTS_ACTIVITY_DATE TEXT
        );
        INSERT INTO STVESTS VALUES ('EL', 'Eligible', 'N', '2025-01-01T00:00:00');

        CREATE TABLE SHRGRDE (
            SHRGRDE_CODE TEXT, SHRGRDE_LEVL_CODE TEXT, SHRGRDE_QUALITY_POINTS REAL,
            SHRGRDE_GPA_IND TEXT, SHRGRDE_PASSED_IND TEXT, SHRGRDE_COMPLETED_IND TEXT,
            SHRGRDE_ACTIVITY_DATE TEXT, PRIMARY KEY (SHRGRDE_CODE, SHRGRDE_LEVL_CODE)
        );
        INSERT INTO SHRGRDE VALUES ('A', 'UG', 4.0, 'Y', 'Y', 'Y', '2025-01-01T00:00:00');

        CREATE TABLE SPRIDEN (
            SPRIDEN_PIDM INTEGER, SPRIDEN_ID TEXT, SPRIDEN_LAST_NAME TEXT,
            SPRIDEN_FIRST_NAME TEXT, SPRIDEN_MI TEXT, SPRIDEN_CHANGE_IND TEXT,
            SPRIDEN_ENTITY_IND TEXT, SPRIDEN_USER TEXT, SPRIDEN_ACTIVITY_DATE TEXT,
            SPRIDEN_DATA_ORIGIN TEXT, SPRIDEN_SSN TEXT
        );
        INSERT INTO SPRIDEN VALUES (101, 'U000101', 'Lovelace', 'Ada', 'A', NULL, 'P', 'BAN', '2025-08-01T08:00:00', 'BANNER', '999-99-9999');
        INSERT INTO SPRIDEN VALUES (102, 'U000102', 'Hopper', 'Grace', NULL, NULL, 'P', 'BAN', '2025-08-01T08:00:00', 'BANNER', '888-88-8888');

        CREATE TABLE SPBPERS (
            SPBPERS_PIDM INTEGER PRIMARY KEY, SPBPERS_BIRTH_DATE TEXT, SPBPERS_SEX TEXT,
            SPBPERS_ETHN_CDE TEXT, SPBPERS_CONFID_IND TEXT, SPBPERS_PREF_FIRST_NAME TEXT,
            SPBPERS_CITZ_CODE TEXT, SPBPERS_VETC_FILE_NUMBER TEXT, SPBPERS_ACTIVITY_DATE TEXT
        );
        INSERT INTO SPBPERS VALUES (101, '2006-05-01', 'F', '1', 'N', NULL, 'US', NULL, '2025-08-01T08:00:00');
        INSERT INTO SPBPERS VALUES (102, '2006-06-01', 'F', '1', 'N', NULL, 'US', NULL, '2025-08-01T08:00:00');

        CREATE TABLE GORPRAC (
            GORPRAC_PIDM INTEGER, GORPRAC_RACE_CDE TEXT, GORPRAC_ACTIVITY_DATE TEXT,
            PRIMARY KEY (GORPRAC_PIDM, GORPRAC_RACE_CDE)
        );
        INSERT INTO GORPRAC VALUES (101, '5', '2025-08-01T08:00:00');
        INSERT INTO GORPRAC VALUES (102, '5', '2025-08-01T08:00:00');

        CREATE TABLE SGBSTDN (
            SGBSTDN_PIDM INTEGER, SGBSTDN_TERM_CODE_EFF TEXT, SGBSTDN_STST_CODE TEXT,
            SGBSTDN_LEVL_CODE TEXT, SGBSTDN_STYP_CODE TEXT, SGBSTDN_TERM_CODE_ADMIT TEXT,
            SGBSTDN_ADMT_CODE TEXT, SGBSTDN_CAMP_CODE TEXT, SGBSTDN_RESD_CODE TEXT,
            SGBSTDN_ASTD_CODE TEXT, SGBSTDN_FULL_PART_IND TEXT, SGBSTDN_PROGRAM_1 TEXT,
            SGBSTDN_MAJR_CODE_1 TEXT, SGBSTDN_MAJR_CODE_CONC_1 TEXT,
            SGBSTDN_ACTIVITY_DATE TEXT, SGBSTDN_USER_ID TEXT,
            PRIMARY KEY (SGBSTDN_PIDM, SGBSTDN_TERM_CODE_EFF)
        );
        INSERT INTO SGBSTDN VALUES (101, '202530', 'EL', 'UG', 'FTFT', '202530', 'FTFT', 'CAMP_01', 'IN', 'GOOD', 'FT', 'BS-ENG', 'CSCI', NULL, '2025-08-10T10:00:00', 'REG');
        INSERT INTO SGBSTDN VALUES (102, '202530', 'EL', 'UG', 'FTFT', '202530', 'FTFT', 'CAMP_01', 'IN', 'GOOD', 'FT', 'BS-ENG', 'CSCI', NULL, '2025-08-10T10:00:00', 'REG');

        CREATE TABLE SORLCUR (
            SORLCUR_PIDM INTEGER, SORLCUR_SEQNO INTEGER, SORLCUR_LMOD_CODE TEXT,
            SORLCUR_TERM_CODE TEXT, SORLCUR_PRIORITY_NO INTEGER, SORLCUR_LEVL_CODE TEXT,
            SORLCUR_CAMP_CODE TEXT, SORLCUR_PROGRAM TEXT, SORLCUR_CACT_CODE TEXT,
            SORLCUR_CURRENT_CDE TEXT, SORLCUR_ACTIVITY_DATE TEXT, SORLCUR_USER_ID TEXT,
            PRIMARY KEY (SORLCUR_PIDM, SORLCUR_SEQNO)
        );
        INSERT INTO SORLCUR VALUES (101, 1, 'LEARNER', '202530', 1, 'UG', 'CAMP_01', 'BS-ENG', 'ACTV', 'Y', '2025-08-10T10:00:00', 'REG');
        INSERT INTO SORLCUR VALUES (102, 1, 'LEARNER', '202530', 1, 'UG', 'CAMP_01', 'BS-ENG', 'ACTV', 'Y', '2025-08-10T10:00:00', 'REG');

        CREATE TABLE SORLFOS (
            SORLFOS_PIDM INTEGER, SORLFOS_LCUR_SEQNO INTEGER, SORLFOS_SEQNO INTEGER,
            SORLFOS_CSTS_CODE TEXT, SORLFOS_CACT_CODE TEXT, SORLFOS_TERM_CODE TEXT,
            SORLFOS_MAJR_CODE TEXT, SORLFOS_LFST_CODE TEXT, SORLFOS_PRIORITY_NO INTEGER,
            SORLFOS_ACTIVITY_DATE TEXT, SORLFOS_USER_ID TEXT,
            PRIMARY KEY (SORLFOS_PIDM, SORLFOS_LCUR_SEQNO, SORLFOS_SEQNO)
        );
        INSERT INTO SORLFOS VALUES (101, 1, 1, 'INPROGRESS', 'ACTV', '202530', 'CSCI', 'MAJOR', 1, '2025-08-10T10:00:00', 'REG');
        INSERT INTO SORLFOS VALUES (102, 1, 1, 'INPROGRESS', 'ACTV', '202530', 'CSCI', 'MAJOR', 1, '2025-08-10T10:00:00', 'REG');

        CREATE TABLE SCBCRSE (
            SCBCRSE_SUBJ_CODE TEXT, SCBCRSE_CRSE_NUMB TEXT, SCBCRSE_EFF_TERM TEXT,
            SCBCRSE_COLL_CODE TEXT, SCBCRSE_DEPT_CODE TEXT, SCBCRSE_TITLE TEXT,
            SCBCRSE_CREDIT_HR_LOW REAL, SCBCRSE_CSTA_CODE TEXT, SCBCRSE_CIPC_CODE TEXT,
            SCBCRSE_ACTIVITY_DATE TEXT, PRIMARY KEY (SCBCRSE_SUBJ_CODE, SCBCRSE_CRSE_NUMB, SCBCRSE_EFF_TERM)
        );
        INSERT INTO SCBCRSE VALUES ('CS', '101', '202530', 'ENG', 'CSCI', 'Intro CS', 3.0, 'A', '11.0701', '2025-01-01T00:00:00');

        CREATE TABLE SSBSECT (
            SSBSECT_TERM_CODE TEXT, SSBSECT_CRN TEXT, SSBSECT_SUBJ_CODE TEXT,
            SSBSECT_CRSE_NUMB TEXT, SSBSECT_CAMP_CODE TEXT, SSBSECT_INSM_CODE TEXT,
            SSBSECT_SCHD_CODE TEXT, SSBSECT_PTRM_CODE TEXT, SSBSECT_SSTS_CODE TEXT,
            SSBSECT_MAX_ENRL INTEGER, SSBSECT_ENRL INTEGER, SSBSECT_ACTIVITY_DATE TEXT,
            PRIMARY KEY (SSBSECT_TERM_CODE, SSBSECT_CRN)
        );
        INSERT INTO SSBSECT VALUES ('202530', '10001', 'CS', '101', 'CAMP_01', 'F2F', 'LEC', '1', 'A', 30, 2, '2025-08-01T00:00:00');

        CREATE TABLE SFRSTCR (
            SFRSTCR_PIDM INTEGER, SFRSTCR_TERM_CODE TEXT, SFRSTCR_CRN TEXT,
            SFRSTCR_LEVL_CODE TEXT, SFRSTCR_RSTS_CODE TEXT, SFRSTCR_RSTS_DATE TEXT,
            SFRSTCR_BILL_HR REAL, SFRSTCR_CREDIT_HR REAL, SFRSTCR_GMOD_CODE TEXT,
            SFRSTCR_GRDE_CODE_MID TEXT, SFRSTCR_GRDE_CODE TEXT, SFRSTCR_ADD_DATE TEXT,
            SFRSTCR_ACTIVITY_DATE TEXT, SFRSTCR_USER TEXT,
            PRIMARY KEY (SFRSTCR_PIDM, SFRSTCR_TERM_CODE, SFRSTCR_CRN)
        );
        INSERT INTO SFRSTCR VALUES (101, '202530', '10001', 'UG', 'RE', '2025-08-25', 3.0, 3.0, 'STD', 'A', 'A', '2025-08-25T09:00:00', '2025-09-01T09:00:00', 'REG');
        INSERT INTO SFRSTCR VALUES (102, '202530', '10001', 'UG', 'RE', '2025-08-25', 3.0, 3.0, 'STD', 'A', 'A', '2025-08-25T09:00:00', '2025-09-01T09:00:00', 'REG');

        CREATE TABLE SHRDGMR (
            SHRDGMR_PIDM INTEGER, SHRDGMR_SEQ_NO INTEGER, SHRDGMR_LEVL_CODE TEXT,
            SHRDGMR_TERM_CODE_GRAD TEXT, SHRDGMR_CAMP_CODE TEXT, SHRDGMR_PROGRAM TEXT,
            SHRDGMR_MAJR_CODE_1 TEXT, SHRDGMR_MAJR_CODE_CONC_1 TEXT, SHRDGMR_DEGS_CODE TEXT,
            SHRDGMR_GRAD_DATE TEXT, SHRDGMR_HONR_CODE TEXT, SHRDGMR_ACTIVITY_DATE TEXT,
            PRIMARY KEY (SHRDGMR_PIDM, SHRDGMR_SEQ_NO)
        );
        INSERT INTO SHRDGMR VALUES (101, 1, 'UG', '202530', 'CAMP_01', 'BS-ENG', 'CSCI', NULL, 'AW', '2025-12-12', NULL, '2025-12-12T00:00:00');

        CREATE TABLE RFRBASE (
            RFRBASE_FUND_CODE TEXT PRIMARY KEY, RFRBASE_FUND_TITLE TEXT, RFRBASE_FTYP_CODE TEXT,
            RFRBASE_FSRC_CODE TEXT, RFRBASE_FED_FUND_ID TEXT, RFRBASE_ACTIVITY_DATE TEXT
        );
        INSERT INTO RFRBASE VALUES ('PELL', 'Federal Pell Grant', 'NEED', 'FED', 'PELL', '2025-01-01T00:00:00');

        CREATE TABLE RPRAWRD (
            RPRAWRD_PIDM INTEGER, RPRAWRD_AIDY_CODE TEXT, RPRAWRD_FUND_CODE TEXT,
            RPRAWRD_AWST_CODE TEXT, RPRAWRD_OFFER_AMT REAL, RPRAWRD_ACCEPT_AMT REAL,
            RPRAWRD_PAID_AMT REAL, RPRAWRD_OFFER_DATE TEXT, RPRAWRD_PAID_DATE TEXT,
            RPRAWRD_ACTIVITY_DATE TEXT, PRIMARY KEY (RPRAWRD_PIDM, RPRAWRD_AIDY_CODE, RPRAWRD_FUND_CODE)
        );
        INSERT INTO RPRAWRD VALUES (101, '2025', 'PELL', 'ACPT', 3500.0, 3500.0, 3500.0, '2025-07-01', '2025-08-26', '2025-08-26T00:00:00');

        CREATE TABLE SARADAP (
            SARADAP_PIDM INTEGER, SARADAP_TERM_CODE_ENTRY TEXT, SARADAP_APPL_NO INTEGER,
            SARADAP_ADMT_CODE TEXT, SARADAP_CAMP_CODE TEXT, SARADAP_LEVL_CODE TEXT,
            SARADAP_PROGRAM_1 TEXT, SARADAP_MAJR_CODE_1 TEXT, SARADAP_APST_CODE TEXT,
            SARADAP_APPL_DATE TEXT, SARADAP_ACTIVITY_DATE TEXT,
            PRIMARY KEY (SARADAP_PIDM, SARADAP_TERM_CODE_ENTRY, SARADAP_APPL_NO)
        );
        INSERT INTO SARADAP VALUES (101, '202530', 1, 'FTFT', 'CAMP_01', 'UG', 'BS-ENG', 'CSCI', 'D', '2024-11-01', '2025-02-01T00:00:00');
        """
    )
    con.commit()
    con.close()


def _seed_peoplesoft_sqlite(db_path: Path) -> None:
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE PS_PERSON_NAME (
            EMPLID TEXT, NAME_TYPE TEXT, EFFDT TEXT, FIRST_NAME TEXT, LAST_NAME TEXT,
            MIDDLE_NAME TEXT, PREF_FIRST_NAME TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, NAME_TYPE, EFFDT)
        );
        INSERT INTO PS_PERSON_NAME VALUES ('1001', 'PRI', '2025-01-01', 'Alan', 'Turing', NULL, NULL, '2025-08-01T08:00:00');
        INSERT INTO PS_PERSON_NAME VALUES ('1002', 'PRI', '2025-01-01', 'Katherine', 'Johnson', NULL, NULL, '2025-08-01T08:00:00');

        CREATE TABLE PS_PERSONAL_DATA (
            EMPLID TEXT PRIMARY KEY, BIRTHDATE TEXT, SEX TEXT, MAR_STATUS TEXT,
            FERPA TEXT, CITIZENSHIP_STATUS TEXT, LASTUPDDTTM TEXT
        );
        INSERT INTO PS_PERSONAL_DATA VALUES ('1001', '2006-01-10', 'M', 'S', 'N', 'US', '2025-08-01T08:00:00');
        """
    )
    con.commit()
    con.close()


def _seed_jenzabar_sqlite(db_path: Path) -> None:
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE NAME_MASTER (
            ID_NUM INTEGER PRIMARY KEY, LAST_NAME TEXT, FIRST_NAME TEXT,
            MIDDLE_NAME TEXT, PREFERRED_NAME TEXT, USER_NAME TEXT,
            JOB_NAME TEXT, USER_DTTM TEXT
        );
        INSERT INTO NAME_MASTER VALUES (2001, 'Curie', 'Marie', NULL, NULL, 'JENZ', 'SYNC', '2025-08-01T08:00:00');
        INSERT INTO NAME_MASTER VALUES (2002, 'Noether', 'Emmy', NULL, NULL, 'JENZ', 'SYNC', '2025-08-01T08:00:00');
        """
    )
    con.commit()
    con.close()


def test_incremental_sql_database_extracts_only_changed_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))

    # 1. Banner (ACTIVITY_DATE watermark + merge on natural keys + SSN excluded)
    banner_sqlite = tmp_path / "banner.sqlite"
    banner_duckdb = tmp_path / "banner_lakehouse.duckdb"
    _seed_banner_sqlite(banner_sqlite)
    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{banner_sqlite}")
    cfg_banner = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=banner_duckdb,
    )
    res1 = route_bronze_ingestion(cfg_banner)
    assert "spriden" in res1.tables_loaded
    assert "rprawrd" in res1.tables_loaded

    # Update 102 and insert 103 with newer watermark; leave 101 unchanged
    scon = sqlite3.connect(banner_sqlite)
    scon.execute(
        "UPDATE SPRIDEN SET SPRIDEN_FIRST_NAME='Grace-Updated', SPRIDEN_ACTIVITY_DATE='2025-09-15T12:00:00' "
        "WHERE SPRIDEN_PIDM=102;"
    )
    scon.execute(
        "INSERT INTO SPRIDEN VALUES (103, 'U000103', 'Liskov', 'Barbara', NULL, NULL, 'P', 'BAN', "
        "'2025-09-15T12:00:00', 'BANNER', '777-77-7777');"
    )
    scon.commit()
    scon.close()

    run_sql_sis_connector(cfg_banner)
    dcon = duckdb.connect(str(banner_duckdb), read_only=True)
    try:
        cols = {c[1].lower() for c in dcon.execute("PRAGMA table_info('raw_banner.spriden');").fetchall()}
        assert "spriden_ssn" not in cols
        rows = dcon.execute(
            "SELECT spriden_pidm, spriden_first_name FROM raw_banner.spriden ORDER BY spriden_pidm;"
        ).fetchall()
        assert rows == [(101, "Ada"), (102, "Grace-Updated"), (103, "Barbara")]
    finally:
        dcon.close()

    # 2. PeopleSoft (LASTUPDDTTM watermark) & Jenzabar (USER_DTTM watermark)
    for erp, seed_fn, tbl, pk_col, upd_sql, ins_sql in [
        (
            "peoplesoft",
            _seed_peoplesoft_sqlite,
            "ps_person_name",
            "emplid",
            "UPDATE PS_PERSON_NAME SET FIRST_NAME='Kat', LASTUPDDTTM='2025-09-15T12:00:00' WHERE EMPLID='1002';",
            "INSERT INTO PS_PERSON_NAME VALUES ('1003', 'PRI', '2025-09-15', 'Annie', 'Easley', NULL, NULL, '2025-09-15T12:00:00');",
        ),
        (
            "jenzabar",
            _seed_jenzabar_sqlite,
            "name_master",
            "id_num",
            "UPDATE NAME_MASTER SET FIRST_NAME='Emmy-Updated', USER_DTTM='2025-09-15T12:00:00' WHERE ID_NUM=2002;",
            "INSERT INTO NAME_MASTER VALUES (2003, 'Hamilton', 'Margaret', NULL, NULL, 'JENZ', 'SYNC', '2025-09-15T12:00:00');",
        ),
    ]:
        src_db = tmp_path / f"{erp}.sqlite"
        out_duck = tmp_path / f"{erp}.duckdb"
        seed_fn(src_db)
        monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{src_db}")
        cfg = ConnectorConfig(
            source_mode="campus",
            source_erp=erp,  # type: ignore[arg-type]
            ingestion_target="lakehouse",
            ingestion_tier=1,
            duckdb_path=out_duck,
        )
        route_bronze_ingestion(cfg)

        conn = sqlite3.connect(src_db)
        conn.execute(upd_sql)
        conn.execute(ins_sql)
        conn.commit()
        conn.close()

        route_bronze_ingestion(cfg)
        con = duckdb.connect(str(out_duck), read_only=True)
        try:
            cnt = con.execute(f"SELECT COUNT(*), COUNT(DISTINCT {pk_col}) FROM raw_{erp}.{tbl};").fetchone()
            assert cnt == (3, 3)
        finally:
            con.close()


def test_banner_dbt_adapters_build_through_staging_with_zero_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prove dlt Banner extraction + Banner dbt SQL adapters execute end-to-end through staging & calendar."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    banner_sqlite = tmp_path / "banner_dbt.sqlite"
    banner_duckdb = tmp_path / "banner_dbt.duckdb"
    _seed_banner_sqlite(banner_sqlite)
    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{banner_sqlite}")

    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=banner_duckdb,
    )
    route_bronze_ingestion(cfg)

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: campus_test
  outputs:
    campus_test:
      type: duckdb
      path: "{banner_duckdb}"
      threads: 2
""",
        encoding="utf-8",
    )

    dbt_bin = shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt"
    dbt_vars = json.dumps({"source_mode": "campus", "source_erp": "banner", "ingestion_tier": 3})
    assert (
        subprocess.run(
            [dbt_bin, "seed", "--profiles-dir", str(profiles_dir), "--select", "seed_term_calendar_overrides", "--vars", dbt_vars],
            cwd=str(DBT_DIR),
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    proc = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "+stg_sis__students",
            "+stg_sis__careers",
            "+stg_sis__term_records",
            "+stg_sis__program_plan_stack",
            "+stg_sis__enrollments",
            "+stg_sis__completions",
            "+stg_sis__admissions",
            "+stg_sis__financial_aid",
            "+dim_academic_calendar",
            "--vars",
            dbt_vars,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"dbt run failed:\n{proc.stdout}\n{proc.stderr}"

    con = duckdb.connect(str(banner_duckdb), read_only=True)
    try:
        students = con.execute(
            "SELECT person_id, university_id, ipeds_race_ethnicity_code FROM main_silver_staging.stg_sis__students ORDER BY person_id;"
        ).fetchall()
        assert students == [(101, "U000101", 7), (102, "U000102", 7)]
        enr_cnt = con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__enrollments;").fetchone()[0]
        assert enr_cnt == 2
        cal_cnt = con.execute("SELECT COUNT(*) FROM main_gold.dim_academic_calendar;").fetchone()[0]
        assert cal_cnt > 100
    finally:
        con.close()


def test_peak_blackout_window_and_pacing_defers_erp_queries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tz = ZoneInfo("America/New_York")
    # Monday 09:30 AM inside Mon-Fri 08:00-11:30 blackout
    mon_morning = datetime(2026, 12, 14, 9, 30, tzinfo=tz)
    in_blk, win = is_in_peak_blackout_window(
        now=mon_morning,
        windows_spec="Mon-Fri 08:00-11:30,13:00-16:30",
        tz_name="America/New_York",
    )
    assert in_blk is True
    assert win == "Mon-Fri 08:00-11:30"

    # Monday 02:15 AM overnight batch is outside blackout
    mon_overnight = datetime(2026, 12, 14, 2, 15, tzinfo=tz)
    in_blk_night, _ = is_in_peak_blackout_window(
        now=mon_overnight,
        windows_spec="Mon-Fri 08:00-11:30,13:00-16:30",
        tz_name="America/New_York",
    )
    assert in_blk_night is False

    # Saturday morning is outside Mon-Fri blackout
    sat_morning = datetime(2026, 12, 19, 9, 30, tzinfo=tz)
    assert is_in_peak_blackout_window(
        now=sat_morning,
        windows_spec="Mon-Fri 08:00-11:30",
        tz_name="America/New_York",
    ) == (False, None)

    monkeypatch.delenv("CAMPUS_SQL_WORKERS", raising=False)
    monkeypatch.delenv("CAMPUS_SQL_CHUNK_SIZE", raising=False)
    monkeypatch.delenv("CAMPUS_SQL_ALLOW_BLACKOUT", raising=False)
    assert get_source_pacing_config() == (1, 10000, False)

    # During blackout, run_sql_sis_connector must defer without creating an engine or touching source DB
    monkeypatch.setenv("EDUOSS_PEAK_BLACKOUT_WINDOWS", "Mon-Fri 08:00-11:30")
    monkeypatch.setattr(
        "ingestion.connectors.sql_sis.create_engine",
        lambda *a, **kw: pytest.fail("Should not open source DB connection during blackout window"),
    )
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="postgres_ods",
        ingestion_tier=1,
        duckdb_path=tmp_path / "unused.duckdb",
    )
    res = run_sql_sis_connector(cfg, now=mon_morning)
    assert res["skipped"] is True
    assert res["reason"] == "peak_blackout_window"


def test_incremental_ods_sync_tracks_dlt_load_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    duckdb_file = tmp_path / "inc_ods.duckdb"
    executed_queries: list[tuple[str, object]] = []
    current_batch: list[tuple[object, ...]] = [("101", "100.1", "row-1")]

    class FakeOdsCursor:
        description: ClassVar[list[tuple[str]]] = [
            ("person_id",),
            ("_dlt_load_id",),
            ("_dlt_id",),
        ]

        def __init__(self) -> None:
            self._mode = "rows"
            self._done = False

        def execute(self, query: object, params: object = None) -> None:
            q_str = str(query)
            executed_queries.append((q_str, params))
            if "information_schema.columns" in q_str:
                self._mode = "cols"
            else:
                self._mode = "rows"
            self._done = False

        def fetchall(self) -> list[tuple[object, ...]]:
            if self._mode == "cols":
                return [("person_id",), ("_dlt_load_id",), ("_dlt_id",)]
            return list(current_batch)

        def fetchmany(self, size: int) -> list[tuple[object, ...]]:
            if self._done:
                return []
            self._done = True
            return list(current_batch)

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class FakeOdsConn:
        def set_session(self, **kwargs: object) -> None:
            assert kwargs.get("readonly") is True

        def cursor(self) -> FakeOdsCursor:
            return FakeOdsCursor()

        def close(self) -> None:
            return None

    monkeypatch.setattr("ingestion.connectors.router.psycopg2.connect", lambda **kw: FakeOdsConn())

    # Initial sync (full load of 100.1)
    sync_postgres_ods_to_duckdb("raw_banner", duckdb_file, tables=["spriden"])

    # Second sync must pass WHERE "_dlt_load_id" > '100.1' and merge 200.2
    executed_queries.clear()
    current_batch[:] = [("102", "200.2", "row-2")]
    sync_postgres_ods_to_duckdb("raw_banner", duckdb_file, tables=["spriden"])

    assert any(params == ("100.1",) for _, params in executed_queries), (
        f"Expected incremental _dlt_load_id filter ('100.1',); saw {executed_queries}"
    )

    con = duckdb.connect(str(duckdb_file), read_only=True)
    try:
        rows = con.execute(
            "SELECT person_id, _ods_source_load_id FROM raw_banner.spriden ORDER BY person_id;"
        ).fetchall()
        assert rows == [("101", "100.1"), ("102", "200.2")]
    finally:
        con.close()


def test_init_postgres_ods_ddl_defines_it_ir_separation_and_audit() -> None:
    ddl = (REPO_ROOT / "01-oltp-olap-and-dba/sql/init_postgres_ods.sql").read_text(encoding="utf-8")
    for token in (
        "central_it_dba",
        "role_ir_ods_owner",
        "role_ods_reader",
        "NOBYPASSRLS",
        "ods_audit.change_history",
        "ods_audit.sync_watermarks",
        "ods_audit.record_row_change()",
        "SET search_path = ods_audit, pg_temp",
        "REVOKE ALL ON FUNCTION ods_audit.record_row_change() FROM PUBLIC",
        "ods_audit.attach_audit_trigger",
        "ods_audit.ensure_load_id_index",
        "REVOKE ALL ON SCHEMA ods_audit FROM PUBLIC",
        "GRANT USAGE ON SCHEMA ods_conformed TO role_ods_reader",
    ):
        assert token in ddl, f"Missing expected ODS governance DDL token: {token}"


def test_reconcile_soft_deletes_bumps_dlt_load_id_for_incremental_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src_db = tmp_path / "banner_soft_del.sqlite"
    _seed_banner_sqlite(src_db)
    # Remove PIDM 102 from source to simulate upstream hard delete
    scon = sqlite3.connect(src_db)
    scon.execute("DELETE FROM SPRIDEN WHERE SPRIDEN_PIDM = 102;")
    scon.commit()
    scon.close()

    executed_updates: list[tuple[str, object]] = []

    class FakePgCursor:
        def __init__(self) -> None:
            self._q = ""

        def execute(self, query: object, params: object = None) -> None:
            self._q = str(query)
            if "UPDATE" in self._q:
                executed_updates.append((self._q, params))

        def fetchall(self) -> list[tuple[object, ...]]:
            if "information_schema.columns" in self._q:
                return [("spriden_pidm",), ("_ods_is_deleted",), ("_ods_deleted_at",), ("_dlt_load_id",)]
            return [(101,), (102,)]

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    class FakePgConn:
        def cursor(self) -> FakePgCursor:
            return FakePgCursor()

        def commit(self) -> None:
            return None

        def close(self) -> None:
            return None

    monkeypatch.setattr("ingestion.connectors.sql_sis.psycopg2.connect", lambda **kw: FakePgConn())
    missing = reconcile_soft_deletes_pk_diff(
        f"sqlite:///{src_db}",
        "raw_banner",
        "spriden",
        pk_cols=("SPRIDEN_PIDM",),
        source_table="SPRIDEN",
    )
    assert missing == [(102,)]
    assert len(executed_updates) == 1
    upd_sql, upd_params = executed_updates[0]
    assert "_ods_is_deleted = TRUE" in upd_sql
    assert '"_dlt_load_id" = %s' in upd_sql
    assert isinstance(upd_params, tuple) and upd_params[1] == 102


def test_intraday_schedule_uses_lightweight_bi_refresh_job() -> None:
    from orchestration.definitions import (
        defs,
        intraday_bi_refresh_job,
        intraday_census_tier1_delta_schedule,
    )

    assert intraday_census_tier1_delta_schedule.job == intraday_bi_refresh_job
    selected = {k.to_user_string() for k in intraday_bi_refresh_job.selection.resolve(defs.resolve_asset_graph())}
    assert "sis_and_external_bronze" in selected
    assert "bi_duckdb_snapshot" in selected
    assert "phase6_statutory_and_sem_exports" not in selected
    assert "openmetadata_governance_sync" not in selected


def test_institutional_calendar_quarter_and_trimester_systems(tmp_path: Path) -> None:
    """Prove dim_academic_calendar, fct_institutional_planning_events, and dim_institutional_calendar support QUARTER and TRIMESTER systems + custom FY start."""
    q_duckdb = tmp_path / "quarter_cal.duckdb"
    con = duckdb.connect(str(q_duckdb))
    con.execute("CREATE SCHEMA raw_sis")
    con.execute(
        """
        CREATE TABLE raw_sis.ref_terms (
            term_code VARCHAR,
            term_desc VARCHAR,
            term_season_code VARCHAR,
            academic_year SMALLINT,
            academic_year_label VARCHAR,
            aid_year SMALLINT,
            aid_year_label VARCHAR,
            term_seq INTEGER,
            major_term_seq INTEGER,
            is_summer_term BOOLEAN
        )
        """
    )
    con.execute(
        """
        INSERT INTO raw_sis.ref_terms VALUES
            ('20254', 'Fall Quarter 2025', '4', 2025, '2025-2026', 2025, '2025-2026', 1, 1, FALSE),
            ('20261', 'Winter Quarter 2026', '1', 2025, '2025-2026', 2025, '2025-2026', 2, 2, FALSE),
            ('20262', 'Spring Quarter 2026', '2', 2025, '2025-2026', 2025, '2025-2026', 3, 3, FALSE),
            ('20263', 'Summer Quarter 2026', '3', 2025, '2025-2026', 2025, '2025-2026', 4, 3, TRUE)
        """
    )
    con.execute(
        """
        CREATE TABLE raw_sis.ref_term_calendar (
            term_code VARCHAR,
            career_code VARCHAR,
            coverage_start_date DATE,
            coverage_end_date DATE,
            start_date DATE,
            add_drop_deadline DATE,
            census_date DATE,
            midterm_date DATE,
            withdrawal_deadline DATE,
            end_date DATE
        )
        """
    )
    con.execute(
        """
        INSERT INTO raw_sis.ref_term_calendar VALUES
            ('20254', 'UG', DATE '2025-09-15', DATE '2025-12-20', DATE '2025-09-22', DATE '2025-09-29', DATE '2025-10-06', DATE '2025-11-03', DATE '2025-11-17', DATE '2025-12-12'),
            ('20261', 'UG', DATE '2025-12-21', DATE '2026-03-29', DATE '2026-01-05', DATE '2026-01-12', DATE '2026-01-19', DATE '2026-02-09', DATE '2026-02-23', DATE '2026-03-20'),
            ('20262', 'UG', DATE '2026-03-30', DATE '2026-06-21', DATE '2026-04-06', DATE '2026-04-13', DATE '2026-04-20', DATE '2026-05-11', DATE '2026-05-25', DATE '2026-06-15'),
            ('20263', 'UG', DATE '2026-06-22', DATE '2026-09-13', DATE '2026-06-29', DATE '2026-07-06', DATE '2026-07-13', DATE '2026-08-03', DATE '2026-08-17', DATE '2026-09-04')
        """
    )
    con.close()

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: q_test
  outputs:
    q_test:
      type: duckdb
      path: "{q_duckdb}"
      threads: 2
""",
        encoding="utf-8",
    )

    dbt_bin = shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt"
    q_vars = json.dumps({"calendar_system": "QUARTER", "fiscal_year_start_month": 9})
    assert (
        subprocess.run(
            [dbt_bin, "seed", "--profiles-dir", str(profiles_dir), "--select", "seed_institutional_planning_events", "--vars", q_vars],
            cwd=str(DBT_DIR),
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    proc = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "dim_academic_calendar",
            "fct_institutional_planning_events",
            "dim_institutional_calendar",
            "--vars",
            q_vars,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Quarter dbt run failed:\n{proc.stdout}\n{proc.stderr}"

    chk = duckdb.connect(str(q_duckdb), read_only=True)
    try:
        seasons = {
            r[0]: (r[1], r[2])
            for r in chk.execute(
                "SELECT DISTINCT term_code, term_season_name, calendar_system FROM main_gold.dim_academic_calendar"
            ).fetchall()
        }
        assert seasons == {
            "20254": ("FALL", "QUARTER"),
            "20261": ("WINTER", "QUARTER"),
            "20262": ("SPRING", "QUARTER"),
            "20263": ("SUMMER", "QUARTER"),
        }
        # September start FY -> 2025-09-22 is FY26-Q1
        fy_sep = chk.execute(
            "SELECT fiscal_year, fiscal_quarter_label FROM main_gold.dim_institutional_calendar WHERE calendar_date = DATE '2025-09-22'"
        ).fetchone()
        assert fy_sep == (2026, "FY26-Q1")
        # Quarter-specific Winter rules materialized using semantic WINTER anchor
        winter_events = {
            r[0]
            for r in chk.execute(
                "SELECT DISTINCT event_id FROM main_gold.fct_institutional_planning_events WHERE event_id IN ('BRK_WINTER_RECESS', 'STAT_SLDS_WINTER', 'BRK_SPRING_BREAK')"
            ).fetchall()
        }
        assert winter_events == {"BRK_WINTER_RECESS", "STAT_SLDS_WINTER", "BRK_SPRING_BREAK"}
    finally:
        chk.close()

    # Re-run as TRIMESTER and confirm QUARTER-only rules drop while SPRING/FALL still resolve
    t_vars = json.dumps({"calendar_system": "TRIMESTER"})
    proc_t = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "dim_academic_calendar",
            "fct_institutional_planning_events",
            "dim_institutional_calendar",
            "--vars",
            t_vars,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_t.returncode == 0
    chk2 = duckdb.connect(str(q_duckdb), read_only=True)
    try:
        ev_ids = {
            r[0]
            for r in chk2.execute(
                "SELECT DISTINCT event_id FROM main_gold.fct_institutional_planning_events WHERE event_id IN ('BRK_WINTER_RECESS', 'STAT_SLDS_WINTER', 'BRK_SPRING_BREAK')"
            ).fetchall()
        }
        assert ev_ids == {"BRK_SPRING_BREAK"}
        cal_sys = chk2.execute("SELECT DISTINCT calendar_system FROM main_gold.dim_institutional_calendar").fetchall()
        assert cal_sys == [("TRIMESTER",)]
    finally:
        chk2.close()



def test_banner_tbbdetc_ssrmeet_and_slbrdef_adapters(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Banner 9 TBBDETC C/P sign split, SSRMEET weekday flags, and SLBRDEF effective dating."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    banner_sqlite = tmp_path / "banner_ext.sqlite"
    banner_duckdb = tmp_path / "banner_ext.duckdb"
    _seed_banner_sqlite(banner_sqlite)

    con_sq = sqlite3.connect(banner_sqlite)
    con_sq.executescript(
        """
        CREATE TABLE TBBDETC (
            TBBDETC_DETAIL_CODE TEXT PRIMARY KEY, TBBDETC_DESC TEXT, TBBDETC_TYPE_IND TEXT,
            TBBDETC_DCAT_CODE TEXT, TBBDETC_TIV_IND TEXT, TBBDETC_ACTIVITY_DATE TEXT
        );
        INSERT INTO TBBDETC VALUES ('TUIT', 'Tuition Charge', 'C', 'TUI', 'Y', '2025-08-01T00:00:00');
        INSERT INTO TBBDETC VALUES ('CASH', 'Student Cash Payment', 'P', 'PAY', 'N', '2025-08-01T00:00:00');

        CREATE TABLE TBRACCD (
            TBRACCD_PIDM INTEGER, TBRACCD_TRAN_NUMBER INTEGER, TBRACCD_TERM_CODE TEXT,
            TBRACCD_DETAIL_CODE TEXT, TBRACCD_AMOUNT REAL, TBRACCD_EFFECTIVE_DATE TEXT,
            TBRACCD_ACTIVITY_DATE TEXT, PRIMARY KEY (TBRACCD_PIDM, TBRACCD_TRAN_NUMBER)
        );
        INSERT INTO TBRACCD VALUES (101, 1, '202530', 'TUIT', 5700.0, '2025-08-15', '2025-08-15T00:00:00');
        INSERT INTO TBRACCD VALUES (101, 2, '202530', 'CASH', 5700.0, '2025-08-20', '2025-08-20T00:00:00');

        CREATE TABLE SLBBLDG (
            SLBBLDG_BLDG_CODE TEXT PRIMARY KEY, SLBBLDG_CAMP_CODE TEXT,
            SLBBLDG_DESC TEXT, SLBBLDG_ACTIVITY_DATE TEXT
        );
        INSERT INTO SLBBLDG VALUES ('ENGH', 'CAMP_01', 'Engineering Hall', '2025-01-01T00:00:00');

        CREATE TABLE SLBRDEF (
            SLBRDEF_BLDG_CODE TEXT, SLBRDEF_ROOM_NUMBER TEXT, SLBRDEF_TERM_CODE_EFF TEXT,
            SLBRDEF_ROOM_TYPE TEXT, SLBRDEF_CAPACITY INTEGER, SLBRDEF_AREA INTEGER,
            SLBRDEF_ACTIVITY_DATE TEXT,
            PRIMARY KEY (SLBRDEF_BLDG_CODE, SLBRDEF_ROOM_NUMBER, SLBRDEF_TERM_CODE_EFF)
        );
        INSERT INTO SLBRDEF VALUES ('ENGH', '101', '202030', 'LECTURE', 40, 800, '2020-01-01T00:00:00');
        INSERT INTO SLBRDEF VALUES ('ENGH', '101', '202530', 'LECTURE', 55, 1100, '2025-01-01T00:00:00');

        CREATE TABLE SSRMEET (
            SSRMEET_TERM_CODE TEXT, SSRMEET_CRN TEXT, SSRMEET_CATAGORY TEXT,
            SSRMEET_BLDG_CODE TEXT, SSRMEET_ROOM_CODE TEXT, SSRMEET_MTYP_CODE TEXT,
            SSRMEET_MON_DAY TEXT, SSRMEET_TUE_DAY TEXT, SSRMEET_WED_DAY TEXT,
            SSRMEET_THU_DAY TEXT, SSRMEET_FRI_DAY TEXT, SSRMEET_BEGIN_TIME TEXT,
            SSRMEET_END_TIME TEXT, SSRMEET_HRS_WEEK REAL, SSRMEET_ACTIVITY_DATE TEXT,
            PRIMARY KEY (SSRMEET_TERM_CODE, SSRMEET_CRN, SSRMEET_CATAGORY)
        );
        INSERT INTO SSRMEET VALUES ('202530', '10001', '01', 'ENGH', '101', 'CLAS', NULL, 'T', NULL, 'R', NULL, '10:00:00', '11:15:00', 2.5, '2025-08-01T00:00:00');
        """
    )
    con_sq.commit()
    con_sq.close()

    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{banner_sqlite}")
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=banner_duckdb,
    )
    route_bronze_ingestion(cfg)

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: banner_ext
  outputs:
    banner_ext:
      type: duckdb
      path: "{banner_duckdb}"
      threads: 2
""",
        encoding="utf-8",
    )
    dbt_bin = shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt"
    dbt_vars = json.dumps({"source_mode": "campus", "source_erp": "banner", "ingestion_tier": 3})
    seed_proc = subprocess.run(
        [dbt_bin, "seed", "--profiles-dir", str(profiles_dir), "--select", "seed_charge_codes", "--vars", dbt_vars],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert seed_proc.returncode == 0, f"dbt seed failed:\n{seed_proc.stdout}\n{seed_proc.stderr}"
    proc = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "+stg_sis__student_charges",
            "+stg_sis__student_payments",
            "+stg_space__section_meetings",
            "--vars",
            dbt_vars,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"dbt run failed:\n{proc.stdout}\n{proc.stderr}"

    con = duckdb.connect(str(banner_duckdb), read_only=True)
    try:
        charges = con.execute(
            "SELECT charge_code, net_billed_amount FROM main_silver_staging.stg_sis__student_charges;"
        ).fetchall()
        payments = con.execute(
            "SELECT payment_source_code, amount_usd FROM main_silver_staging.stg_sis__student_payments;"
        ).fetchall()
        meetings = con.execute(
            "SELECT days_pattern, seat_capacity FROM main_silver_staging.stg_space__section_meetings;"
        ).fetchall()
        assert charges == [("TUIT", 5700.0)]
        assert payments == [("CASH", 5700.0)]
        assert meetings == [("TR", 55)]
    finally:
        con.close()


def test_peoplesoft_dbt_adapters_build_through_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PeopleSoft CS 9.2 SQLite -> dlt -> dbt adapters compile and build through staging."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    ps_sqlite = tmp_path / "peoplesoft.sqlite"
    ps_duckdb = tmp_path / "peoplesoft.duckdb"
    con_sq = sqlite3.connect(ps_sqlite)
    con_sq.executescript(
        """
        CREATE TABLE PS_PERSON_NAME (
            EMPLID TEXT, NAME_TYPE TEXT, EFFDT TEXT, FIRST_NAME TEXT, LAST_NAME TEXT,
            MIDDLE_NAME TEXT, PREF_FIRST_NAME TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, NAME_TYPE, EFFDT)
        );
        INSERT INTO PS_PERSON_NAME VALUES ('000101', 'PRI', '2025-01-01', 'Ada', 'Lovelace', 'A', 'Ada', '2025-08-01T00:00:00');

        CREATE TABLE PS_PERSONAL_DATA (
            EMPLID TEXT PRIMARY KEY, BIRTHDATE TEXT, SEX TEXT, MAR_STATUS TEXT,
            FERPA TEXT, CITIZENSHIP_STATUS TEXT, LASTUPDDTTM TEXT
        );
        INSERT INTO PS_PERSONAL_DATA VALUES ('000101', '2004-06-15', 'F', 'S', 'N', 'USA', '2025-08-01T00:00:00');

        CREATE TABLE PS_ETHNICITY_DTL (
            EMPLID TEXT, SETID TEXT, ETHNIC_GRP_CD TEXT, HISP_LATINO TEXT,
            PRIMARY_INDICATOR TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, SETID, ETHNIC_GRP_CD)
        );
        INSERT INTO PS_ETHNICITY_DTL VALUES ('000101', 'USA', 'WHITE', 'N', 'Y', '2025-08-01T00:00:00');

        CREATE TABLE PS_ACAD_PROG (
            EMPLID TEXT, ACAD_CAREER TEXT, STDNT_CAR_NBR INTEGER, EFFDT TEXT, EFFSEQ INTEGER,
            ACAD_PROG TEXT, PROG_STATUS TEXT, PROG_ACTION TEXT, PROG_REASON TEXT,
            ADMIT_TERM TEXT, CAMPUS TEXT, STRM TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, ACAD_CAREER, STDNT_CAR_NBR, EFFDT, EFFSEQ)
        );
        INSERT INTO PS_ACAD_PROG VALUES ('000101', 'UGRD', 0, '2025-08-01', 0, 'BS-ENG', 'AC', 'MATR', 'NEW', '20253', 'CAMP_01', '20253', '2025-08-01T00:00:00');

        CREATE TABLE PS_ACAD_PLAN (
            EMPLID TEXT, ACAD_CAREER TEXT, STDNT_CAR_NBR INTEGER, EFFDT TEXT, EFFSEQ INTEGER,
            ACAD_PLAN TEXT, PLAN_SEQUENCE INTEGER, ACAD_SUB_PLAN TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, ACAD_CAREER, STDNT_CAR_NBR, EFFDT, EFFSEQ, ACAD_PLAN)
        );
        INSERT INTO PS_ACAD_PLAN VALUES ('000101', 'UGRD', 0, '2025-08-01', 0, 'CSCI', 1, '', '2025-08-01T00:00:00');

        CREATE TABLE PS_STDNT_CAR_TERM (
            EMPLID TEXT, ACAD_CAREER TEXT, STRM TEXT, CAMPUS TEXT, ADMIT_TYPE TEXT,
            ACAD_LEVEL_BOT TEXT, STDNT_CAR_NBR INTEGER, ACAD_STANDING TEXT, ACADEMIC_LOAD TEXT,
            UNT_TAKEN_PRGRSS REAL, UNT_PASSD_PRGRSS REAL, CUR_GPA REAL, CUM_GPA REAL,
            TOT_CUMULATIVE REAL, WITHDRAW_CODE TEXT, WITHDRAW_DATE TEXT, WITHDRAW_REASON TEXT,
            LAST_DATE_ATTENDED TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, ACAD_CAREER, STRM)
        );
        INSERT INTO PS_STDNT_CAR_TERM VALUES ('000101', 'UGRD', '20253', 'CAMP_01', 'FTFT', '10', 0, 'GOOD', 'F', 15.0, 15.0, 3.8, 3.8, 15.0, 'NWD', NULL, NULL, NULL, '2025-08-25T00:00:00');

        CREATE TABLE PS_CRSE_CATALOG (
            CRSE_ID TEXT, EFFDT TEXT, EFF_STATUS TEXT, SUBJECT TEXT, CATALOG_NBR TEXT,
            DESCR TEXT, ACAD_GROUP TEXT, ACAD_ORG TEXT, UNITS_MINIMUM REAL, CIP_CODE TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (CRSE_ID, EFFDT)
        );
        INSERT INTO PS_CRSE_CATALOG VALUES ('C101', '2020-01-01', 'A', 'CSCI', '101', 'Intro CS', 'ENG', 'CS', 3.0, '11.0701', '2025-08-01T00:00:00');

        CREATE TABLE PS_CLASS_TBL (
            CRSE_ID TEXT, CRSE_OFFER_NBR INTEGER, STRM TEXT, SESSION_CODE TEXT, CLASS_SECTION TEXT,
            CLASS_NBR INTEGER, SUBJECT TEXT, CATALOG_NBR TEXT, CAMPUS TEXT, INSTRUCTION_MODE TEXT,
            SSR_COMPONENT TEXT, CLASS_STAT TEXT, ENRL_CAP INTEGER, ENRL_TOT INTEGER,
            COMBINED_SECTION TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (CRSE_ID, CRSE_OFFER_NBR, STRM, SESSION_CODE, CLASS_SECTION)
        );
        INSERT INTO PS_CLASS_TBL VALUES ('C101', 1, '20253', '1', '001', 10001, 'CSCI', '101', 'CAMP_01', 'P', 'LEC', 'A', 40, 25, 'CMB01', '2025-08-01T00:00:00');

        CREATE TABLE PS_STDNT_ENRL (
            EMPLID TEXT, ACAD_CAREER TEXT, STRM TEXT, CLASS_NBR INTEGER, STDNT_ENRL_STATUS TEXT,
            ENRL_STATUS_REASON TEXT, UNT_BILLING REAL, UNT_EARNED REAL, GRADING_BASIS_ENRL TEXT,
            CRSE_GRADE_INPUT TEXT, CRSE_GRADE_OFF TEXT, REPEAT_CODE TEXT, ENRL_ADD_DT TEXT,
            ENRL_DROP_DT TEXT, LAST_DATE_ATTENDED TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (EMPLID, ACAD_CAREER, STRM, CLASS_NBR)
        );
        INSERT INTO PS_STDNT_ENRL VALUES ('000101', 'UGRD', '20253', 10001, 'E', 'ENRL', 3.0, 3.0, 'STD', 'A', 'A', 'N', '2025-08-20', NULL, NULL, '2025-08-20T00:00:00');

        CREATE TABLE PS_TERM_TBL (
            INSTITUTION TEXT, ACAD_CAREER TEXT, STRM TEXT, DESCR TEXT,
            TERM_BEGIN_DT TEXT, TERM_END_DT TEXT, CENSUS_DT TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (INSTITUTION, ACAD_CAREER, STRM)
        );
        INSERT INTO PS_TERM_TBL VALUES ('INST1', 'UGRD', '20253', 'Fall 2025', '2025-08-25', '2025-12-15', '2025-09-05', '2025-08-01T00:00:00');

        CREATE TABLE PS_GRADE_TBL (
            GRADING_SCHEME TEXT, GRADING_BASIS TEXT, CRSE_GRADE_INPUT TEXT,
            DESCR TEXT, GRADE_POINTS REAL, EARN_CREDIT TEXT, INCLUDE_IN_GPA TEXT,
            PRIMARY KEY (GRADING_SCHEME, GRADING_BASIS, CRSE_GRADE_INPUT)
        );
        INSERT INTO PS_GRADE_TBL VALUES ('UGRD', 'GRD', 'A', 'Excellent', 4.0, 'Y', 'Y');

        CREATE TABLE PS_ITEM_TYPE_TBL (
            SETID TEXT, ITEM_TYPE TEXT, EFFDT TEXT, DESCR TEXT, ITEM_TYPE_CD TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (SETID, ITEM_TYPE, EFFDT)
        );
        INSERT INTO PS_ITEM_TYPE_TBL VALUES ('USA', 'TUIT01', '2025-01-01', 'UG Tuition', 'C', '2025-08-01T00:00:00');

        CREATE TABLE PS_ITEM_SF (
            EMPLID TEXT, ITEM_NBR TEXT, ACAD_CAREER TEXT, STRM TEXT,
            ITEM_TYPE TEXT, ITEM_AMT REAL, ITEM_EFFECTIVE_DT TEXT,
            PRIMARY KEY (EMPLID, ITEM_NBR)
        );
        INSERT INTO PS_ITEM_SF VALUES ('000101', '1', 'UGRD', '20253', 'TUIT01', 5900.0, '2025-08-15');

        CREATE TABLE PS_PAYMENT_TBL (
            EMPLID TEXT, PAYMENT_ID_NBR INTEGER, STRM TEXT,
            PAYMENT_AMT REAL, PAYMENT_METHOD TEXT, PAYMENT_DT TEXT,
            PRIMARY KEY (EMPLID, PAYMENT_ID_NBR)
        );
        INSERT INTO PS_PAYMENT_TBL VALUES ('000101', 1, '20253', 5900.0, 'ACH', '2025-08-20');

        CREATE TABLE PS_FACILITY_TBL (
            SETID TEXT, FACILITY_ID TEXT, EFFDT TEXT, DESCR TEXT, BLDG_CD TEXT,
            ROOM TEXT, ROOM_CAPACITY INTEGER, FACILITY_TYPE TEXT, LASTUPDDTTM TEXT,
            PRIMARY KEY (SETID, FACILITY_ID, EFFDT)
        );
        INSERT INTO PS_FACILITY_TBL VALUES ('USA', 'ENG101', '2025-01-01', 'Eng 101', 'ENGH', '101', 45, 'CLASS', '2025-01-01T00:00:00');

        CREATE TABLE PS_CLASS_MTG_PAT (
            CRSE_ID TEXT, STRM TEXT, CLASS_SECTION TEXT, CLASS_MTG_NBR INTEGER,
            FACILITY_ID TEXT, STND_MTG_PAT TEXT, MEETING_TIME_START TEXT, MEETING_TIME_END TEXT,
            PRIMARY KEY (CRSE_ID, STRM, CLASS_SECTION, CLASS_MTG_NBR)
        );
        INSERT INTO PS_CLASS_MTG_PAT VALUES ('C101', '20253', '001', 1, 'ENG101', 'MWF', '09:00', '09:50');
        """
    )
    con_sq.commit()
    con_sq.close()

    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{ps_sqlite}")
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="peoplesoft",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=ps_duckdb,
    )
    route_bronze_ingestion(cfg)

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: ps_test
  outputs:
    ps_test:
      type: duckdb
      path: "{ps_duckdb}"
      threads: 2
""",
        encoding="utf-8",
    )
    dbt_bin = shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt"
    dbt_vars = json.dumps({"source_mode": "campus", "source_erp": "peoplesoft", "ingestion_tier": 3})
    assert (
        subprocess.run(
            [dbt_bin, "seed", "--profiles-dir", str(profiles_dir), "--select", "seed_charge_codes", "seed_term_calendar_overrides", "--vars", dbt_vars],
            cwd=str(DBT_DIR),
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    proc = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "+stg_sis__students",
            "+stg_sis__enrollments",
            "+stg_sis__student_charges",
            "+stg_sis__student_payments",
            "+stg_space__section_meetings",
            "--vars",
            dbt_vars,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"PeopleSoft dbt run failed:\n{proc.stdout}\n{proc.stderr}"

    con = duckdb.connect(str(ps_duckdb), read_only=True)
    try:
        assert con.execute("SELECT university_id, sex_code FROM main_silver_staging.stg_sis__students;").fetchall() == [("000101", "F")]
        assert con.execute("SELECT subject_code, final_grade FROM main_silver_staging.stg_sis__enrollments;").fetchall() == [("CSCI", "A")]
        assert con.execute("SELECT charge_code, net_billed_amount FROM main_silver_staging.stg_sis__student_charges;").fetchall() == [("TUIT01", 5900.0)]
        assert con.execute("SELECT payment_source_code, amount_usd FROM main_silver_staging.stg_sis__student_payments;").fetchall() == [("ACH", 5900.0)]
        assert con.execute("SELECT days_pattern, seat_capacity FROM main_silver_staging.stg_space__section_meetings;").fetchall() == [("MWF", 45)]
    finally:
        con.close()


def test_jenzabar_dbt_adapters_build_through_staging(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify Jenzabar One SQLite -> dlt -> dbt adapters compile and build through staging."""
    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    jz_sqlite = tmp_path / "jenzabar.sqlite"
    jz_duckdb = tmp_path / "jenzabar.duckdb"
    con_sq = sqlite3.connect(jz_sqlite)
    con_sq.executescript(
        """
        CREATE TABLE NAME_MASTER (
            ID_NUM INTEGER PRIMARY KEY, FIRST_NAME TEXT, LAST_NAME TEXT, MIDDLE_NAME TEXT,
            PREFERRED_NAME TEXT, USER_NAME TEXT, JOB_NAME TEXT, USER_DTTM TEXT
        );
        INSERT INTO NAME_MASTER VALUES (201, 'Grace', 'Hopper', 'B', 'Grace', 'JZN_ADMIN', 'IMPORT', '2025-08-01T00:00:00');

        CREATE TABLE BIOGRAPH_MASTER (
            ID_NUM INTEGER PRIMARY KEY, BIRTH_DTE TEXT, GENDER TEXT, CITIZEN_OF TEXT,
            VISA_TYPE TEXT, FIRST_GENERATION TEXT, VETERAN_STATUS TEXT, HIGH_SCHOOL_CDE TEXT, USER_DTTM TEXT
        );
        INSERT INTO BIOGRAPH_MASTER VALUES (201, '2003-12-09', 'F', 'USA', NULL, 'N', 'N', '110001', '2025-08-01T00:00:00');

        CREATE TABLE ETHNIC_RACE_REPORT (
            ID_NUM INTEGER PRIMARY KEY, HISPANIC_LATINO TEXT, AM_INDIAN_ALASKAN TEXT,
            ASIAN TEXT, BLACK_AFRICAN_AMER TEXT, HAWAIIAN_PAC_ISL TEXT, WHITE TEXT, USER_DTTM TEXT
        );
        INSERT INTO ETHNIC_RACE_REPORT VALUES (201, 'N', 'N', 'N', 'N', 'N', 'Y', '2025-08-01T00:00:00');

        CREATE TABLE STUDENT_MASTER (
            ID_NUM INTEGER PRIMARY KEY, CUR_STUD_DIV TEXT, ENTRANCE_YR TEXT, ENTRANCE_TRM TEXT,
            LOC_CDE TEXT, MOST_RECNT_YR_ENR TEXT, MOST_RECNT_TRM_ENR TEXT,
            RESIDENCY_CDE TEXT, USER_DTTM TEXT
        );
        INSERT INTO STUDENT_MASTER VALUES (201, 'UG', '2025', '3', 'CAMP_01', '2025', '3', 'IN', '2025-08-01T00:00:00');

        CREATE TABLE STUDENT_DIV_MAST (
            ID_NUM INTEGER, DIV_CDE TEXT, ENTRY_DTE TEXT, CAREER_GPA REAL,
            CAREER_HRS_EARNED REAL, EXIT_REASON TEXT, USER_DTTM TEXT,
            PRIMARY KEY (ID_NUM, DIV_CDE)
        );
        INSERT INTO STUDENT_DIV_MAST VALUES (201, 'UG', '2025-08-25', 3.9, 15.0, NULL, '2025-08-01T00:00:00');

        CREATE TABLE STUD_TERM_SUM_DIV (
            ID_NUM INTEGER, YR_CDE TEXT, TRM_CDE TEXT, DIV_CDE TEXT, CLASS_CDE TEXT,
            HRS_ATTEMPTED REAL, HRS_EARNED REAL, TERM_GPA REAL, CAREER_GPA REAL,
            ACADEMIC_PROBATION TEXT, PT_FT_STS TEXT, TRANSACTION_STS TEXT, WITHDRAWAL_DTE TEXT, USER_DTTM TEXT,
            PRIMARY KEY (ID_NUM, YR_CDE, TRM_CDE, DIV_CDE)
        );
        INSERT INTO STUD_TERM_SUM_DIV VALUES (201, '2025', '3', 'UG', 'FR', 15.0, 15.0, 3.9, 3.9, 'N', 'F', 'A', NULL, '2025-08-25T00:00:00');

        CREATE TABLE DEGREE_HISTORY (
            ID_NUM INTEGER, SEQ_NUM_2 INTEGER, DIV_CDE TEXT, DEGREE_CDE TEXT, MAJOR_1 TEXT,
            CONCENTRATION_1 TEXT, ENTRY_DTE TEXT, DTE_DEGR_CONFERRED TEXT, CUR_DEGREE TEXT,
            GRAD_YR TEXT, GRAD_TRM TEXT, HONORS_CDE TEXT, USER_DTTM TEXT,
            PRIMARY KEY (ID_NUM, SEQ_NUM_2)
        );
        INSERT INTO DEGREE_HISTORY VALUES (201, 1, 'UG', 'BS-ENG', 'CSCI', '', '2025-08-25', NULL, 'Y', NULL, NULL, NULL, '2025-08-01T00:00:00');

        CREATE TABLE CATALOG_MASTER (
            CRS_CDE TEXT PRIMARY KEY, CRS_TITLE TEXT, DIV_CDE TEXT, SCHOOL_CDE TEXT,
            CREDIT_HRS REAL, CIP_CDE TEXT, CRS_STATUS TEXT, USER_DTTM TEXT
        );
        INSERT INTO CATALOG_MASTER VALUES ('CSCI 101 01', 'Intro CS', 'UG', 'ENG', 3.0, '11.0701', 'A', '2025-08-01T00:00:00');

        CREATE TABLE SECTION_MASTER (
            YR_CDE TEXT, TRM_CDE TEXT, CRS_CDE TEXT, LOC_CDE TEXT, INSTRUCTION_METHOD TEXT,
            COURSE_CAPACITY INTEGER, CRS_ENROLLMENT INTEGER, SECTION_STS TEXT, USER_DTTM TEXT,
            PRIMARY KEY (YR_CDE, TRM_CDE, CRS_CDE)
        );
        INSERT INTO SECTION_MASTER VALUES ('2025', '3', 'CSCI 101 01', 'CAMP_01', 'INP', 35, 20, 'O', '2025-08-01T00:00:00');

        CREATE TABLE STUDENT_CRS_HIST (
            ID_NUM INTEGER, YR_CDE TEXT, TRM_CDE TEXT, CRS_CDE TEXT, STUD_DIV TEXT,
            TRANSACTION_STS TEXT, CREDIT_HRS REAL, GRADE_SCALE_CDE TEXT, MIDTERM_GRA_CDE TEXT,
            GRADE_CDE TEXT, REPEAT_FLAG TEXT, ADD_DTE TEXT, DROP_DTE TEXT, USER_DTTM TEXT,
            PRIMARY KEY (ID_NUM, YR_CDE, TRM_CDE, CRS_CDE)
        );
        INSERT INTO STUDENT_CRS_HIST VALUES (201, '2025', '3', 'CSCI 101 01', 'UG', 'C', 3.0, 'UG', 'A', 'A', 'N', '2025-08-20', NULL, '2025-08-20T00:00:00');

        CREATE TABLE YEAR_TERM_TABLE (
            YR_CDE TEXT, TRM_CDE TEXT, TRM_DESC TEXT, TRM_BEGIN_DTE TEXT,
            TRM_END_DTE TEXT, CENSUS_DTE TEXT, USER_DTTM TEXT,
            PRIMARY KEY (YR_CDE, TRM_CDE)
        );
        INSERT INTO YEAR_TERM_TABLE VALUES ('2025', '3', 'Fall 2025', '2025-08-25', '2025-12-15', '2025-09-05', '2025-08-01T00:00:00');

        CREATE TABLE GRADE_SCALE_DEF (
            GRADE_SCALE_CDE TEXT, CREDIT_TYPE_CDE TEXT, GRADE_CDE TEXT,
            QUALITY_PNTS REAL, GPA_IND TEXT, EARN_CRED_IND TEXT,
            PRIMARY KEY (GRADE_SCALE_CDE, CREDIT_TYPE_CDE, GRADE_CDE)
        );
        INSERT INTO GRADE_SCALE_DEF VALUES ('UG', 'CR', 'A', 4.0, 'Y', 'Y');

        CREATE TABLE TRANS_HIST (
            ID_NUM INTEGER, APPID INTEGER, YR_CDE TEXT, TRM_CDE TEXT,
            CHG_FEE_CDE TEXT, TRANS_AMT REAL, TRANS_DTE TEXT, TRANS_DESC TEXT, USER_DTTM TEXT,
            PRIMARY KEY (ID_NUM, APPID)
        );
        INSERT INTO TRANS_HIST VALUES (201, 1, '2025', '3', 'TUIT', 5500.0, '2025-08-15', 'Tuition', '2025-08-15T00:00:00');

        CREATE TABLE ROOM_MASTER (
            BLDG_CDE TEXT, ROOM_CDE TEXT, ROOM_TYPE TEXT, ROOM_CAPACITY INTEGER, USER_DTTM TEXT,
            PRIMARY KEY (BLDG_CDE, ROOM_CDE)
        );
        INSERT INTO ROOM_MASTER VALUES ('ENGH', '101', 'LEC', 50, '2025-01-01T00:00:00');

        CREATE TABLE SECTION_SCHEDULES (
            YR_CDE TEXT, TRM_CDE TEXT, CRS_CDE TEXT, SEQ_NUM_2 INTEGER,
            BLDG_CDE TEXT, ROOM_CDE TEXT, BEGIN_TIM TEXT, END_TIM TEXT, USER_DTTM TEXT,
            PRIMARY KEY (YR_CDE, TRM_CDE, CRS_CDE, SEQ_NUM_2)
        );
        INSERT INTO SECTION_SCHEDULES VALUES ('2025', '3', 'CSCI 101 01', 1, 'ENGH', '101', '10:00', '10:50', '2025-08-01T00:00:00');
        """
    )
    con_sq.commit()
    con_sq.close()

    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{jz_sqlite}")
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="jenzabar",
        ingestion_target="lakehouse",
        ingestion_tier=3,
        duckdb_path=jz_duckdb,
    )
    route_bronze_ingestion(cfg)

    profiles_dir = tmp_path / "dbt_profiles"
    profiles_dir.mkdir(parents=True, exist_ok=True)
    (profiles_dir / "profiles.yml").write_text(
        f"""university_analytics:
  target: jz_test
  outputs:
    jz_test:
      type: duckdb
      path: "{jz_duckdb}"
      threads: 2
""",
        encoding="utf-8",
    )
    dbt_bin = shutil.which("dbt", path=str(Path(sys.executable).parent)) or "dbt"
    dbt_vars = json.dumps({"source_mode": "campus", "source_erp": "jenzabar", "ingestion_tier": 3})
    assert (
        subprocess.run(
            [dbt_bin, "seed", "--profiles-dir", str(profiles_dir), "--select", "seed_charge_codes", "seed_term_calendar_overrides", "--vars", dbt_vars],
            cwd=str(DBT_DIR),
            capture_output=True,
            text=True,
            check=False,
        ).returncode
        == 0
    )
    proc = subprocess.run(
        [
            dbt_bin,
            "run",
            "--profiles-dir",
            str(profiles_dir),
            "--select",
            "+stg_sis__students",
            "+stg_sis__enrollments",
            "+stg_sis__student_charges",
            "+stg_space__section_meetings",
            "--vars",
            dbt_vars,
        ],
        cwd=str(DBT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Jenzabar dbt run failed:\n{proc.stdout}\n{proc.stderr}"

    con = duckdb.connect(str(jz_duckdb), read_only=True)
    try:
        assert con.execute("SELECT university_id, sex_code FROM main_silver_staging.stg_sis__students;").fetchall() == [("201", "F")]
        assert con.execute("SELECT final_grade FROM main_silver_staging.stg_sis__enrollments;").fetchall() == [("A",)]
        assert con.execute("SELECT COUNT(*) FROM main_silver_staging.stg_sis__student_charges;").fetchone()[0] == 0
        assert con.execute("SELECT seat_capacity FROM main_silver_staging.stg_space__section_meetings;").fetchall() == [(50,)]
    finally:
        con.close()


def test_bronze_schema_contract_gate_and_dlt_type_freeze(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify pre-dbt Bronze contract gate fails fast on missing columns and dlt freezes data types."""
    from ingestion.bronze_contract_gate import (
        BronzeSchemaContractError,
        validate_bronze_schema_contract,
    )

    monkeypatch.setenv("DLT_DATA_DIR", str(tmp_path / "dlt_home"))
    banner_sqlite = tmp_path / "banner_gate.sqlite"
    banner_duckdb = tmp_path / "banner_gate.duckdb"
    _seed_banner_sqlite(banner_sqlite)

    monkeypatch.setenv("CAMPUS_SQL_URI", f"sqlite:///{banner_sqlite}")
    cfg = ConnectorConfig(
        source_mode="campus",
        source_erp="banner",
        ingestion_target="lakehouse",
        ingestion_tier=1,
        duckdb_path=banner_duckdb,
    )
    route_bronze_ingestion(cfg)

    ok_report = validate_bronze_schema_contract(cfg, fail_on_error=True)
    assert ok_report.passed is True
    assert ok_report.checked_tables > 0

    # Drop a required column in raw_banner.sgbstdn and confirm fast actionable failure
    con = duckdb.connect(str(banner_duckdb))
    try:
        con.execute("ALTER TABLE raw_banner.sgbstdn DROP COLUMN sgbstdn_camp_code;")
    finally:
        con.close()

    with pytest.raises(BronzeSchemaContractError, match="sgbstdn_camp_code"):
        validate_bronze_schema_contract(cfg, fail_on_error=True)

    # Confirm dlt data_type_freeze blocks incompatible column type drift
    import dlt
    from dlt.pipeline.exceptions import PipelineStepFailed

    p = dlt.pipeline(
        pipeline_name="test_contract_freeze",
        destination=dlt.destinations.duckdb(str(tmp_path / "freeze.duckdb")),
        dataset_name="raw_test",
    )

    @dlt.resource(name="typed_items")
    def good_rows() -> object:
        yield {"id": 1, "credits": 15}

    p.run(good_rows(), schema_contract={"tables": "evolve", "columns": "evolve", "data_type": "freeze"})

    @dlt.resource(name="typed_items")
    def bad_rows() -> object:
        yield {"id": 2, "credits": "invalid_non_int"}

    with pytest.raises(PipelineStepFailed):
        p.run(bad_rows(), schema_contract={"tables": "evolve", "columns": "evolve", "data_type": "freeze"})
