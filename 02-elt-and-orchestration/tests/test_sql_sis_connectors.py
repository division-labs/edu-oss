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
