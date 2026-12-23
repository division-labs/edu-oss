"""Incremental dlt sql_database connectors for Banner, PeopleSoft, and Jenzabar (Issue #9 / M0.2.3-02).

Extracts configured campus SIS vendor tables verbatim into Bronze (`raw_banner.*`,
`raw_peoplesoft.*`, `raw_jenzabar.*`) using explicit `table_names`, `included_columns`,
natural `primary_key` merge dispositions, and ERP-native watermarks (`ACTIVITY_DATE`,
`LASTUPDDTTM` / `EFFDT`, `USER_DTTM`). Supports Oracle (`oracledb`), SQL Server
(`pymssql`), PostgreSQL (`psycopg2`), and SQLite (`sqlite`, for CI dry-run verification).

References:
  - ROADMAP.md (M0.2.3-02): Two-layer Anti-Corruption Layer & incremental SQL connectors
  - dlt sql_database verified source (`dlt.sources.sql_database.sql_table`)
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time as time_mod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import quote_plus
from zoneinfo import ZoneInfo

import dlt
import psycopg2
from dlt.sources.sql_database import sql_table
from psycopg2 import sql
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import NullPool

from ingestion.connectors.router import (
    ConnectorConfig,
    make_duckdb_destination,
    register_campus_connector,
    resolve_dlt_schema_contract,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SqlErpName = Literal["banner", "peoplesoft", "jenzabar"]
SqlDialect = Literal["oracle", "mssql", "postgres", "sqlite"]


@dataclass(frozen=True)
class SqlTableSpec:
    """Explicit table extraction contract for a campus ERP vendor table."""

    table_name: str
    tier: Literal[1, 2, 3]
    primary_key: tuple[str, ...]
    included_columns: tuple[str, ...]
    watermark_column: str | None = None
    initial_watermark: str | None = None


# Ellucian Banner (Oracle) — incremental watermark: ACTIVITY_DATE
BANNER_TABLE_SPECS: tuple[SqlTableSpec, ...] = (
    SqlTableSpec(
        table_name="SPRIDEN",
        tier=1,
        primary_key=("SPRIDEN_PIDM",),
        included_columns=(
            "SPRIDEN_PIDM",
            "SPRIDEN_ID",
            "SPRIDEN_LAST_NAME",
            "SPRIDEN_FIRST_NAME",
            "SPRIDEN_MI",
            "SPRIDEN_CHANGE_IND",
            "SPRIDEN_ENTITY_IND",
            "SPRIDEN_USER",
            "SPRIDEN_ACTIVITY_DATE",
            "SPRIDEN_DATA_ORIGIN",
        ),
        watermark_column="SPRIDEN_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SPBPERS",
        tier=1,
        primary_key=("SPBPERS_PIDM",),
        included_columns=(
            "SPBPERS_PIDM",
            "SPBPERS_BIRTH_DATE",
            "SPBPERS_SEX",
            "SPBPERS_ETHN_CDE",
            "SPBPERS_CONFID_IND",
            "SPBPERS_PREF_FIRST_NAME",
            "SPBPERS_CITZ_CODE",
            "SPBPERS_VETC_FILE_NUMBER",
            "SPBPERS_ACTIVITY_DATE",
        ),
        watermark_column="SPBPERS_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="GORPRAC",
        tier=1,
        primary_key=("GORPRAC_PIDM", "GORPRAC_RACE_CDE"),
        included_columns=("GORPRAC_PIDM", "GORPRAC_RACE_CDE", "GORPRAC_ACTIVITY_DATE"),
        watermark_column="GORPRAC_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SGBSTDN",
        tier=1,
        primary_key=("SGBSTDN_PIDM", "SGBSTDN_TERM_CODE_EFF"),
        included_columns=(
            "SGBSTDN_PIDM",
            "SGBSTDN_TERM_CODE_EFF",
            "SGBSTDN_STST_CODE",
            "SGBSTDN_LEVL_CODE",
            "SGBSTDN_STYP_CODE",
            "SGBSTDN_TERM_CODE_ADMIT",
            "SGBSTDN_ADMT_CODE",
            "SGBSTDN_CAMP_CODE",
            "SGBSTDN_RESD_CODE",
            "SGBSTDN_ASTD_CODE",
            "SGBSTDN_FULL_PART_IND",
            "SGBSTDN_PROGRAM_1",
            "SGBSTDN_MAJR_CODE_1",
            "SGBSTDN_MAJR_CODE_CONC_1",
            "SGBSTDN_ACTIVITY_DATE",
            "SGBSTDN_USER_ID",
        ),
        watermark_column="SGBSTDN_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SORLCUR",
        tier=1,
        primary_key=("SORLCUR_PIDM", "SORLCUR_SEQNO"),
        included_columns=(
            "SORLCUR_PIDM",
            "SORLCUR_SEQNO",
            "SORLCUR_LMOD_CODE",
            "SORLCUR_TERM_CODE",
            "SORLCUR_PRIORITY_NO",
            "SORLCUR_LEVL_CODE",
            "SORLCUR_CAMP_CODE",
            "SORLCUR_PROGRAM",
            "SORLCUR_CACT_CODE",
            "SORLCUR_CURRENT_CDE",
            "SORLCUR_ACTIVITY_DATE",
            "SORLCUR_USER_ID",
        ),
        watermark_column="SORLCUR_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SORLFOS",
        tier=1,
        primary_key=("SORLFOS_PIDM", "SORLFOS_LCUR_SEQNO", "SORLFOS_SEQNO"),
        included_columns=(
            "SORLFOS_PIDM",
            "SORLFOS_LCUR_SEQNO",
            "SORLFOS_SEQNO",
            "SORLFOS_CSTS_CODE",
            "SORLFOS_CACT_CODE",
            "SORLFOS_TERM_CODE",
            "SORLFOS_MAJR_CODE",
            "SORLFOS_LFST_CODE",
            "SORLFOS_PRIORITY_NO",
            "SORLFOS_ACTIVITY_DATE",
            "SORLFOS_USER_ID",
        ),
        watermark_column="SORLFOS_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SCBCRSE",
        tier=1,
        primary_key=("SCBCRSE_SUBJ_CODE", "SCBCRSE_CRSE_NUMB", "SCBCRSE_EFF_TERM"),
        included_columns=(
            "SCBCRSE_SUBJ_CODE",
            "SCBCRSE_CRSE_NUMB",
            "SCBCRSE_EFF_TERM",
            "SCBCRSE_COLL_CODE",
            "SCBCRSE_DEPT_CODE",
            "SCBCRSE_TITLE",
            "SCBCRSE_CREDIT_HR_LOW",
            "SCBCRSE_CSTA_CODE",
            "SCBCRSE_CIPC_CODE",
            "SCBCRSE_ACTIVITY_DATE",
        ),
        watermark_column="SCBCRSE_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SSBSECT",
        tier=1,
        primary_key=("SSBSECT_TERM_CODE", "SSBSECT_CRN"),
        included_columns=(
            "SSBSECT_TERM_CODE",
            "SSBSECT_CRN",
            "SSBSECT_SUBJ_CODE",
            "SSBSECT_CRSE_NUMB",
            "SSBSECT_CAMP_CODE",
            "SSBSECT_INSM_CODE",
            "SSBSECT_SCHD_CODE",
            "SSBSECT_PTRM_CODE",
            "SSBSECT_SSTS_CODE",
            "SSBSECT_MAX_ENRL",
            "SSBSECT_ENRL",
            "SSBSECT_ACTIVITY_DATE",
        ),
        watermark_column="SSBSECT_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SFRSTCR",
        tier=1,
        primary_key=("SFRSTCR_PIDM", "SFRSTCR_TERM_CODE", "SFRSTCR_CRN"),
        included_columns=(
            "SFRSTCR_PIDM",
            "SFRSTCR_TERM_CODE",
            "SFRSTCR_CRN",
            "SFRSTCR_LEVL_CODE",
            "SFRSTCR_RSTS_CODE",
            "SFRSTCR_RSTS_DATE",
            "SFRSTCR_BILL_HR",
            "SFRSTCR_CREDIT_HR",
            "SFRSTCR_GMOD_CODE",
            "SFRSTCR_GRDE_CODE_MID",
            "SFRSTCR_GRDE_CODE",
            "SFRSTCR_ADD_DATE",
            "SFRSTCR_ACTIVITY_DATE",
            "SFRSTCR_USER",
        ),
        watermark_column="SFRSTCR_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="STVTERM",
        tier=1,
        primary_key=("STVTERM_CODE",),
        included_columns=(
            "STVTERM_CODE",
            "STVTERM_DESC",
            "STVTERM_START_DATE",
            "STVTERM_END_DATE",
            "STVTERM_ACYR_CODE",
            "STVTERM_TRMT_CODE",
            "STVTERM_ACTIVITY_DATE",
        ),
        watermark_column="STVTERM_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="STVRSTS",
        tier=1,
        primary_key=("STVRSTS_CODE",),
        included_columns=(
            "STVRSTS_CODE",
            "STVRSTS_DESC",
            "STVRSTS_INCL_SECT_ENRL",
            "STVRSTS_WITHDRAW_IND",
            "STVRSTS_ACTIVITY_DATE",
        ),
        watermark_column="STVRSTS_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="STVESTS",
        tier=1,
        primary_key=("STVESTS_CODE",),
        included_columns=(
            "STVESTS_CODE",
            "STVESTS_DESC",
            "STVESTS_WD_IND",
            "STVESTS_ACTIVITY_DATE",
        ),
        watermark_column="STVESTS_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SHRGRDE",
        tier=1,
        primary_key=("SHRGRDE_CODE", "SHRGRDE_LEVL_CODE"),
        included_columns=(
            "SHRGRDE_CODE",
            "SHRGRDE_LEVL_CODE",
            "SHRGRDE_QUALITY_POINTS",
            "SHRGRDE_GPA_IND",
            "SHRGRDE_PASSED_IND",
            "SHRGRDE_COMPLETED_IND",
            "SHRGRDE_ACTIVITY_DATE",
        ),
        watermark_column="SHRGRDE_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SHRDGMR",
        tier=2,
        primary_key=("SHRDGMR_PIDM", "SHRDGMR_SEQ_NO"),
        included_columns=(
            "SHRDGMR_PIDM",
            "SHRDGMR_SEQ_NO",
            "SHRDGMR_LEVL_CODE",
            "SHRDGMR_TERM_CODE_GRAD",
            "SHRDGMR_CAMP_CODE",
            "SHRDGMR_PROGRAM",
            "SHRDGMR_MAJR_CODE_1",
            "SHRDGMR_MAJR_CODE_CONC_1",
            "SHRDGMR_DEGS_CODE",
            "SHRDGMR_GRAD_DATE",
            "SHRDGMR_HONR_CODE",
            "SHRDGMR_ACTIVITY_DATE",
        ),
        watermark_column="SHRDGMR_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="RPRAWRD",
        tier=3,
        primary_key=("RPRAWRD_PIDM", "RPRAWRD_AIDY_CODE", "RPRAWRD_FUND_CODE"),
        included_columns=(
            "RPRAWRD_PIDM",
            "RPRAWRD_AIDY_CODE",
            "RPRAWRD_FUND_CODE",
            "RPRAWRD_AWST_CODE",
            "RPRAWRD_OFFER_AMT",
            "RPRAWRD_ACCEPT_AMT",
            "RPRAWRD_PAID_AMT",
            "RPRAWRD_OFFER_DATE",
            "RPRAWRD_PAID_DATE",
            "RPRAWRD_ACTIVITY_DATE",
        ),
        watermark_column="RPRAWRD_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="RFRBASE",
        tier=3,
        primary_key=("RFRBASE_FUND_CODE",),
        included_columns=(
            "RFRBASE_FUND_CODE",
            "RFRBASE_FUND_TITLE",
            "RFRBASE_FTYP_CODE",
            "RFRBASE_FSRC_CODE",
            "RFRBASE_FED_FUND_ID",
            "RFRBASE_ACTIVITY_DATE",
        ),
        watermark_column="RFRBASE_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SARADAP",
        tier=3,
        primary_key=("SARADAP_PIDM", "SARADAP_TERM_CODE_ENTRY", "SARADAP_APPL_NO"),
        included_columns=(
            "SARADAP_PIDM",
            "SARADAP_TERM_CODE_ENTRY",
            "SARADAP_APPL_NO",
            "SARADAP_ADMT_CODE",
            "SARADAP_CAMP_CODE",
            "SARADAP_LEVL_CODE",
            "SARADAP_PROGRAM_1",
            "SARADAP_MAJR_CODE_1",
            "SARADAP_APST_CODE",
            "SARADAP_APPL_DATE",
            "SARADAP_ACTIVITY_DATE",
        ),
        watermark_column="SARADAP_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SIBINST",
        tier=2,
        primary_key=("SIBINST_PIDM", "SIBINST_TERM_CODE_EFF"),
        included_columns=(
            "SIBINST_PIDM",
            "SIBINST_TERM_CODE_EFF",
            "SIBINST_FCNT_CODE",
            "SIBINST_FCST_CODE",
            "SIBINST_ACTIVITY_DATE",
        ),
        watermark_column="SIBINST_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SIRASGN",
        tier=2,
        primary_key=("SIRASGN_TERM_CODE", "SIRASGN_CRN", "SIRASGN_PIDM"),
        included_columns=(
            "SIRASGN_TERM_CODE",
            "SIRASGN_CRN",
            "SIRASGN_PIDM",
            "SIRASGN_PRIMARY_IND",
            "SIRASGN_PERCENT_RESPONSE",
            "SIRASGN_WORKLOAD_INCR",
            "SIRASGN_ACTIVITY_DATE",
        ),
        watermark_column="SIRASGN_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SHRTRCE",
        tier=2,
        primary_key=("SHRTRCE_PIDM", "SHRTRCE_TRIT_SEQ_NO", "SHRTRCE_SEQ_NO"),
        included_columns=(
            "SHRTRCE_PIDM",
            "SHRTRCE_TRIT_SEQ_NO",
            "SHRTRCE_SEQ_NO",
            "SHRTRCE_TERM_CODE_EFF",
            "SHRTRCE_LEVL_CODE",
            "SHRTRCE_SUBJ_CODE",
            "SHRTRCE_CRSE_NUMB",
            "SHRTRCE_CREDIT_HOURS",
            "SHRTRCE_GRDE_CODE",
            "SHRTRCE_ACTIVITY_DATE",
        ),
        watermark_column="SHRTRCE_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SGRCHRT",
        tier=2,
        primary_key=("SGRCHRT_PIDM", "SGRCHRT_TERM_CODE_EFF", "SGRCHRT_CHRT_CODE"),
        included_columns=(
            "SGRCHRT_PIDM",
            "SGRCHRT_TERM_CODE_EFF",
            "SGRCHRT_CHRT_CODE",
            "SGRCHRT_ACTIVE_IND",
            "SGRCHRT_ACTIVITY_DATE",
        ),
        watermark_column="SGRCHRT_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SPRHOLD",
        tier=2,
        primary_key=("SPRHOLD_PIDM", "SPRHOLD_HLDD_CODE", "SPRHOLD_FROM_DATE"),
        included_columns=(
            "SPRHOLD_PIDM",
            "SPRHOLD_HLDD_CODE",
            "SPRHOLD_FROM_DATE",
            "SPRHOLD_TO_DATE",
            "SPRHOLD_AMOUNT_OWED",
            "SPRHOLD_RELEASE_IND",
            "SPRHOLD_ACTIVITY_DATE",
        ),
        watermark_column="SPRHOLD_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SGRADVR",
        tier=2,
        primary_key=("SGRADVR_PIDM", "SGRADVR_TERM_CODE_EFF", "SGRADVR_ADVR_PIDM"),
        included_columns=(
            "SGRADVR_PIDM",
            "SGRADVR_TERM_CODE_EFF",
            "SGRADVR_ADVR_PIDM",
            "SGRADVR_ADVR_CODE",
            "SGRADVR_PRIM_IND",
            "SGRADVR_ACTIVITY_DATE",
        ),
        watermark_column="SGRADVR_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SORTEST",
        tier=3,
        primary_key=("SORTEST_PIDM", "SORTEST_TESC_CODE", "SORTEST_TEST_DATE"),
        included_columns=(
            "SORTEST_PIDM",
            "SORTEST_TESC_CODE",
            "SORTEST_TEST_DATE",
            "SORTEST_TEST_SCORE",
            "SORTEST_TEIN_CODE",
            "SORTEST_ACTIVITY_DATE",
        ),
        watermark_column="SORTEST_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SORHSCH",
        tier=3,
        primary_key=("SORHSCH_PIDM", "SORHSCH_SBGI_CODE"),
        included_columns=(
            "SORHSCH_PIDM",
            "SORHSCH_SBGI_CODE",
            "SORHSCH_GRADUATION_DATE",
            "SORHSCH_GPA",
            "SORHSCH_CLASS_RANK",
            "SORHSCH_CLASS_SIZE",
            "SORHSCH_ACTIVITY_DATE",
        ),
        watermark_column="SORHSCH_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="TBBDETC",
        tier=3,
        primary_key=("TBBDETC_DETAIL_CODE",),
        included_columns=(
            "TBBDETC_DETAIL_CODE",
            "TBBDETC_DESC",
            "TBBDETC_TYPE_IND",
            "TBBDETC_DCAT_CODE",
            "TBBDETC_TIV_IND",
            "TBBDETC_ACTIVITY_DATE",
        ),
        watermark_column="TBBDETC_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="TBRACCD",
        tier=3,
        primary_key=("TBRACCD_PIDM", "TBRACCD_TRAN_NUMBER"),
        included_columns=(
            "TBRACCD_PIDM",
            "TBRACCD_TRAN_NUMBER",
            "TBRACCD_TERM_CODE",
            "TBRACCD_DETAIL_CODE",
            "TBRACCD_AMOUNT",
            "TBRACCD_EFFECTIVE_DATE",
            "TBRACCD_ACTIVITY_DATE",
        ),
        watermark_column="TBRACCD_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="FGBTRNH",
        tier=3,
        primary_key=("FGBTRNH_DOC_CODE", "FGBTRNH_SEQ_NUM"),
        included_columns=(
            "FGBTRNH_DOC_CODE",
            "FGBTRNH_SEQ_NUM",
            "FGBTRNH_FSYR_CODE",
            "FGBTRNH_FUND_CODE",
            "FGBTRNH_ACCT_CODE",
            "FGBTRNH_TRANS_AMT",
            "FGBTRNH_TRANS_DATE",
            "FGBTRNH_ACTIVITY_DATE",
        ),
        watermark_column="FGBTRNH_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SLBBLDG",
        tier=3,
        primary_key=("SLBBLDG_BLDG_CODE",),
        included_columns=("SLBBLDG_BLDG_CODE", "SLBBLDG_CAMP_CODE", "SLBBLDG_DESC", "SLBBLDG_ACTIVITY_DATE"),
        watermark_column="SLBBLDG_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SLBRDEF",
        tier=3,
        primary_key=("SLBRDEF_BLDG_CODE", "SLBRDEF_ROOM_NUMBER", "SLBRDEF_TERM_CODE_EFF"),
        included_columns=(
            "SLBRDEF_BLDG_CODE",
            "SLBRDEF_ROOM_NUMBER",
            "SLBRDEF_TERM_CODE_EFF",
            "SLBRDEF_ROOM_TYPE",
            "SLBRDEF_CAPACITY",
            "SLBRDEF_AREA",
            "SLBRDEF_ACTIVITY_DATE",
        ),
        watermark_column="SLBRDEF_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SSRMEET",
        tier=3,
        primary_key=("SSRMEET_TERM_CODE", "SSRMEET_CRN", "SSRMEET_CATAGORY"),
        included_columns=(
            "SSRMEET_TERM_CODE",
            "SSRMEET_CRN",
            "SSRMEET_CATAGORY",
            "SSRMEET_BLDG_CODE",
            "SSRMEET_ROOM_CODE",
            "SSRMEET_MTYP_CODE",
            "SSRMEET_MON_DAY",
            "SSRMEET_TUE_DAY",
            "SSRMEET_WED_DAY",
            "SSRMEET_THU_DAY",
            "SSRMEET_FRI_DAY",
            "SSRMEET_BEGIN_TIME",
            "SSRMEET_END_TIME",
            "SSRMEET_HRS_WEEK",
            "SSRMEET_ACTIVITY_DATE",
        ),
        watermark_column="SSRMEET_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SLRRASG",
        tier=3,
        primary_key=("SLRRASG_PIDM", "SLRRASG_TERM_CODE", "SLRRASG_BLDG_CODE"),
        included_columns=(
            "SLRRASG_PIDM",
            "SLRRASG_TERM_CODE",
            "SLRRASG_BLDG_CODE",
            "SLRRASG_ASCD_CODE",
            "SLRRASG_BEGIN_DATE",
            "SLRRASG_END_DATE",
            "SLRRASG_ACTIVITY_DATE",
        ),
        watermark_column="SLRRASG_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="SLRMASG",
        tier=3,
        primary_key=("SLRMASG_PIDM", "SLRMASG_TERM_CODE", "SLRMASG_MRCD_CODE"),
        included_columns=(
            "SLRMASG_PIDM",
            "SLRMASG_TERM_CODE",
            "SLRMASG_MRCD_CODE",
            "SLRMASG_MSCD_CODE",
            "SLRMASG_ACTIVITY_DATE",
        ),
        watermark_column="SLRMASG_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="APBCONS",
        tier=3,
        primary_key=("APBCONS_PIDM",),
        included_columns=(
            "APBCONS_PIDM",
            "APBCONS_PREF_CLAS",
            "APBCONS_COLL_CODE_PREF",
            "APBCONS_ACTIVITY_DATE",
        ),
        watermark_column="APBCONS_ACTIVITY_DATE",
    ),
    SqlTableSpec(
        table_name="AGBGIFT",
        tier=3,
        primary_key=("AGBGIFT_PIDM", "AGBGIFT_GIFT_NO"),
        included_columns=(
            "AGBGIFT_PIDM",
            "AGBGIFT_GIFT_NO",
            "AGBGIFT_FISC_CODE",
            "AGBGIFT_GIFT_DATE",
            "AGBGIFT_GIFT_CODE",
            "AGBGIFT_AMT_TOT",
            "AGBGIFT_ACTIVITY_DATE",
        ),
        watermark_column="AGBGIFT_ACTIVITY_DATE",
    ),
)

# Oracle PeopleSoft Campus Solutions — incremental watermarks: LASTUPDDTTM / EFFDT
PEOPLESOFT_TABLE_SPECS: tuple[SqlTableSpec, ...] = (
    SqlTableSpec(
        table_name="PS_PERSON_NAME",
        tier=1,
        primary_key=("EMPLID", "NAME_TYPE", "EFFDT"),
        included_columns=(
            "EMPLID",
            "NAME_TYPE",
            "EFFDT",
            "FIRST_NAME",
            "LAST_NAME",
            "MIDDLE_NAME",
            "PREF_FIRST_NAME",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_PERSONAL_DATA",
        tier=1,
        primary_key=("EMPLID",),
        included_columns=(
            "EMPLID",
            "BIRTHDATE",
            "SEX",
            "MAR_STATUS",
            "FERPA",
            "CITIZENSHIP_STATUS",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_ETHNICITY_DTL",
        tier=1,
        primary_key=("EMPLID", "SETID", "ETHNIC_GRP_CD"),
        included_columns=(
            "EMPLID",
            "SETID",
            "ETHNIC_GRP_CD",
            "HISP_LATINO",
            "PRIMARY_INDICATOR",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_ACAD_PROG",
        tier=1,
        primary_key=("EMPLID", "ACAD_CAREER", "STDNT_CAR_NBR", "EFFDT", "EFFSEQ"),
        included_columns=(
            "EMPLID",
            "ACAD_CAREER",
            "STDNT_CAR_NBR",
            "EFFDT",
            "EFFSEQ",
            "ACAD_PROG",
            "PROG_STATUS",
            "PROG_ACTION",
            "PROG_REASON",
            "ADMIT_TERM",
            "CAMPUS",
            "STRM",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_ACAD_PLAN",
        tier=1,
        primary_key=("EMPLID", "ACAD_CAREER", "STDNT_CAR_NBR", "EFFDT", "EFFSEQ", "ACAD_PLAN"),
        included_columns=(
            "EMPLID",
            "ACAD_CAREER",
            "STDNT_CAR_NBR",
            "EFFDT",
            "EFFSEQ",
            "ACAD_PLAN",
            "PLAN_SEQUENCE",
            "ACAD_SUB_PLAN",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_STDNT_CAR_TERM",
        tier=1,
        primary_key=("EMPLID", "ACAD_CAREER", "STRM"),
        included_columns=(
            "EMPLID",
            "ACAD_CAREER",
            "STRM",
            "CAMPUS",
            "ADMIT_TYPE",
            "ACAD_LEVEL_BOT",
            "STDNT_CAR_NBR",
            "ACAD_STANDING",
            "ACADEMIC_LOAD",
            "UNT_TAKEN_PRGRSS",
            "UNT_PASSD_PRGRSS",
            "CUR_GPA",
            "CUM_GPA",
            "TOT_CUMULATIVE",
            "WITHDRAW_CODE",
            "WITHDRAW_DATE",
            "WITHDRAW_REASON",
            "LAST_DATE_ATTENDED",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_CRSE_CATALOG",
        tier=1,
        primary_key=("CRSE_ID", "EFFDT"),
        included_columns=(
            "CRSE_ID",
            "EFFDT",
            "EFF_STATUS",
            "SUBJECT",
            "CATALOG_NBR",
            "DESCR",
            "ACAD_GROUP",
            "ACAD_ORG",
            "UNITS_MINIMUM",
            "CIP_CODE",
            "LASTUPDDTTM",
        ),
        watermark_column="EFFDT",
    ),
    SqlTableSpec(
        table_name="PS_CLASS_TBL",
        tier=1,
        primary_key=("CRSE_ID", "CRSE_OFFER_NBR", "STRM", "SESSION_CODE", "CLASS_SECTION"),
        included_columns=(
            "CRSE_ID",
            "CRSE_OFFER_NBR",
            "STRM",
            "SESSION_CODE",
            "CLASS_SECTION",
            "CLASS_NBR",
            "SUBJECT",
            "CATALOG_NBR",
            "CAMPUS",
            "INSTRUCTION_MODE",
            "SSR_COMPONENT",
            "CLASS_STAT",
            "ENRL_CAP",
            "ENRL_TOT",
            "COMBINED_SECTION",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_STDNT_ENRL",
        tier=1,
        primary_key=("EMPLID", "ACAD_CAREER", "STRM", "CLASS_NBR"),
        included_columns=(
            "EMPLID",
            "ACAD_CAREER",
            "STRM",
            "CLASS_NBR",
            "STDNT_ENRL_STATUS",
            "ENRL_STATUS_REASON",
            "UNT_BILLING",
            "UNT_EARNED",
            "GRADING_BASIS_ENRL",
            "CRSE_GRADE_INPUT",
            "CRSE_GRADE_OFF",
            "REPEAT_CODE",
            "ENRL_ADD_DT",
            "ENRL_DROP_DT",
            "LAST_DATE_ATTENDED",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_TERM_TBL",
        tier=1,
        primary_key=("INSTITUTION", "ACAD_CAREER", "STRM"),
        included_columns=(
            "INSTITUTION",
            "ACAD_CAREER",
            "STRM",
            "DESCR",
            "TERM_BEGIN_DT",
            "TERM_END_DT",
            "CENSUS_DT",
            "ACAD_YEAR",
        ),
        watermark_column=None,
    ),
    SqlTableSpec(
        table_name="PS_GRADE_TBL",
        tier=1,
        primary_key=("SETID", "GRADING_SCHEME", "GRADING_BASIS", "CRSE_GRADE_INPUT"),
        included_columns=(
            "SETID",
            "GRADING_SCHEME",
            "GRADING_BASIS",
            "CRSE_GRADE_INPUT",
            "GRADE_POINTS",
            "INCLUDE_IN_GPA",
            "EARN_CREDIT",
        ),
        watermark_column=None,
    ),
    SqlTableSpec(
        table_name="PS_ACAD_DEGR",
        tier=2,
        primary_key=("EMPLID", "STDNT_DEGR"),
        included_columns=(
            "EMPLID",
            "STDNT_DEGR",
            "ACAD_CAREER",
            "DEGREE",
            "COMPLETION_TERM",
            "DEGR_CONFER_DT",
            "HONORS_PREFIX",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_STDNT_AWARDS",
        tier=3,
        primary_key=("EMPLID", "INSTITUTION", "AID_YEAR", "ITEM_TYPE", "ACAD_CAREER"),
        included_columns=(
            "EMPLID",
            "INSTITUTION",
            "AID_YEAR",
            "ITEM_TYPE",
            "ACAD_CAREER",
            "AWARD_STATUS",
            "OFFER_AMOUNT",
            "ACCEPT_AMOUNT",
            "DISBURSED_AMOUNT",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_ITEM_TYPE_FA",
        tier=3,
        primary_key=("SETID", "ITEM_TYPE", "AID_YEAR", "EFFDT"),
        included_columns=(
            "SETID",
            "ITEM_TYPE",
            "AID_YEAR",
            "EFFDT",
            "DESCR",
            "FA_SOURCE",
            "FIN_AID_TYPE",
            "FEDERAL_ID",
            "NEED_BASED",
            "TITLE_IV",
        ),
        watermark_column="EFFDT",
    ),
    SqlTableSpec(
        table_name="PS_ADM_APPL_DATA",
        tier=3,
        primary_key=("EMPLID", "ACAD_CAREER", "STDNT_CAR_NBR", "ADM_APPL_NBR"),
        included_columns=(
            "EMPLID",
            "ACAD_CAREER",
            "STDNT_CAR_NBR",
            "ADM_APPL_NBR",
            "ADMIT_TERM",
            "ADMIT_TYPE",
            "CAMPUS",
            "APPL_FEE_DT",
            "ADM_APPL_DT",
            "LASTUPDDTTM",
        ),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_INSTR_ASSIGN",
        tier=2,
        primary_key=("CRSE_ID", "STRM", "CLASS_SECTION", "EMPLID"),
        included_columns=("CRSE_ID", "STRM", "CLASS_SECTION", "EMPLID", "INSTR_ROLE", "INSTR_LOAD_FACTOR", "LASTUPDDTTM"),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_JOB",
        tier=2,
        primary_key=("EMPLID", "EMPL_RCD", "EFFDT", "EFFSEQ"),
        included_columns=("EMPLID", "EMPL_RCD", "EFFDT", "EFFSEQ", "DEPTID", "JOBCODE", "FTE", "ANNUAL_RT", "LASTUPDDTTM"),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_TRNS_CRSE_SCH",
        tier=2,
        primary_key=("EMPLID", "ACAD_CAREER", "ARTICULATION_TERM", "MODEL_NBR"),
        included_columns=("EMPLID", "ACAD_CAREER", "ARTICULATION_TERM", "MODEL_NBR", "EXT_ORG_ID", "UNT_TRNSFR", "CRSE_GRADE_OFF", "LASTUPDDTTM"),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_STDNT_COHORT",
        tier=2,
        primary_key=("EMPLID", "INSTITUTION", "COHORT_CODE", "STRM"),
        included_columns=("EMPLID", "INSTITUTION", "COHORT_CODE", "STRM", "EFF_STATUS", "LASTUPDDTTM"),
        watermark_column="LASTUPDDTTM",
    ),
    SqlTableSpec(
        table_name="PS_SRVC_IND_DATA",
        tier=2,
        primary_key=("EMPLID", "SRVC_IND_CD", "SRVC_IND_DTTM"),
        included_columns=("EMPLID", "SRVC_IND_CD", "SRVC_IND_DTTM", "SRVC_IND_REASON", "AMOUNT", "SRVC_IND_ACT_TERM"),
        watermark_column="SRVC_IND_DTTM",
    ),
    SqlTableSpec(
        table_name="PS_STDNT_ADVR_HIST",
        tier=2,
        primary_key=("EMPLID", "ACAD_CAREER", "EFFDT", "ADVISOR_ID"),
        included_columns=("EMPLID", "ACAD_CAREER", "EFFDT", "ADVISOR_ID", "ADVISOR_ROLE", "STRM"),
        watermark_column="EFFDT",
    ),
    SqlTableSpec(
        table_name="PS_STDNT_TEST_COMP",
        tier=3,
        primary_key=("EMPLID", "TEST_ID", "TEST_COMPONENT", "TEST_DT"),
        included_columns=("EMPLID", "TEST_ID", "TEST_COMPONENT", "TEST_DT", "SCORE", "DATA_SRC"),
        watermark_column="TEST_DT",
    ),
    SqlTableSpec(
        table_name="PS_EXT_ACAD_DATA",
        tier=3,
        primary_key=("EMPLID", "EXT_ORG_ID", "EXT_DATA_NBR"),
        included_columns=("EMPLID", "EXT_ORG_ID", "EXT_DATA_NBR", "EXT_ACAD_LEVEL", "EXT_GPA", "CLASS_RANK", "CLASS_SIZE"),
        watermark_column=None,
    ),
    SqlTableSpec(
        table_name="PS_ITEM_TYPE_TBL",
        tier=3,
        primary_key=("SETID", "ITEM_TYPE", "EFFDT"),
        included_columns=("SETID", "ITEM_TYPE", "EFFDT", "ITEM_TYPE_CD", "DESCR"),
        watermark_column="EFFDT",
    ),
    SqlTableSpec(
        table_name="PS_ITEM_SF",
        tier=3,
        primary_key=("EMPLID", "ITEM_NBR"),
        included_columns=("EMPLID", "ITEM_NBR", "ACAD_CAREER", "STRM", "ITEM_TYPE", "ITEM_AMT", "ITEM_EFFECTIVE_DT"),
        watermark_column="ITEM_EFFECTIVE_DT",
    ),
    SqlTableSpec(
        table_name="PS_PAYMENT_TBL",
        tier=3,
        primary_key=("EMPLID", "PAYMENT_ID_NBR"),
        included_columns=("EMPLID", "PAYMENT_ID_NBR", "STRM", "PAYMENT_AMT", "PAYMENT_METHOD", "PAYMENT_DT"),
        watermark_column="PAYMENT_DT",
    ),
    SqlTableSpec(
        table_name="PS_FACILITY_TBL",
        tier=3,
        primary_key=("SETID", "FACILITY_ID", "EFFDT"),
        included_columns=("SETID", "FACILITY_ID", "EFFDT", "BLDG_CD", "ROOM", "FACILITY_TYPE", "ROOM_CAPACITY"),
        watermark_column="EFFDT",
    ),
    SqlTableSpec(
        table_name="PS_CLASS_MTG_PAT",
        tier=3,
        primary_key=("CRSE_ID", "STRM", "CLASS_SECTION", "CLASS_MTG_NBR"),
        included_columns=(
            "CRSE_ID",
            "STRM",
            "CLASS_SECTION",
            "CLASS_MTG_NBR",
            "FACILITY_ID",
            "STND_MTG_PAT",
            "MEETING_TIME_START",
            "MEETING_TIME_END",
        ),
        watermark_column=None,
    ),
)

# Jenzabar One / EX (SQL Server) — incremental watermark: USER_DTTM
JENZABAR_TABLE_SPECS: tuple[SqlTableSpec, ...] = (
    SqlTableSpec(
        table_name="NAME_MASTER",
        tier=1,
        primary_key=("ID_NUM",),
        included_columns=(
            "ID_NUM",
            "LAST_NAME",
            "FIRST_NAME",
            "MIDDLE_NAME",
            "PREFERRED_NAME",
            "USER_NAME",
            "JOB_NAME",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="BIOGRAPH_MASTER",
        tier=1,
        primary_key=("ID_NUM",),
        included_columns=(
            "ID_NUM",
            "BIRTH_DTE",
            "GENDER",
            "CITIZEN_OF",
            "VISA_TYPE",
            "FIRST_GENERATION",
            "VETERAN_STATUS",
            "HIGH_SCHOOL_CDE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="ETHNIC_RACE_REPORT",
        tier=1,
        primary_key=("ID_NUM",),
        included_columns=(
            "ID_NUM",
            "HISPANIC_LATINO",
            "AM_INDIAN_ALASKAN",
            "ASIAN",
            "BLACK_AFRICAN_AMER",
            "HAWAIIAN_PAC_ISL",
            "WHITE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="STUDENT_MASTER",
        tier=1,
        primary_key=("ID_NUM",),
        included_columns=(
            "ID_NUM",
            "CUR_STUD_DIV",
            "ENTRANCE_YR",
            "ENTRANCE_TRM",
            "MOST_RECNT_YR_ENR",
            "MOST_RECNT_TRM_ENR",
            "RESIDENCY_CDE",
            "LOC_CDE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="STUDENT_DIV_MAST",
        tier=1,
        primary_key=("ID_NUM", "DIV_CDE"),
        included_columns=(
            "ID_NUM",
            "DIV_CDE",
            "ENTRY_DTE",
            "CAREER_GPA",
            "CAREER_HRS_EARNED",
            "EXIT_REASON",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="STUD_TERM_SUM_DIV",
        tier=1,
        primary_key=("ID_NUM", "YR_CDE", "TRM_CDE", "DIV_CDE"),
        included_columns=(
            "ID_NUM",
            "YR_CDE",
            "TRM_CDE",
            "DIV_CDE",
            "CLASS_CDE",
            "HRS_ATTEMPTED",
            "HRS_EARNED",
            "TERM_GPA",
            "CAREER_GPA",
            "ACADEMIC_PROBATION",
            "PT_FT_STS",
            "TRANSACTION_STS",
            "WITHDRAWAL_DTE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="DEGREE_HISTORY",
        tier=1,
        primary_key=("ID_NUM", "SEQ_NUM_2"),
        included_columns=(
            "ID_NUM",
            "SEQ_NUM_2",
            "DIV_CDE",
            "DEGREE_CDE",
            "MAJOR_1",
            "CONCENTRATION_1",
            "ENTRY_DTE",
            "DTE_DEGR_CONFERRED",
            "CUR_DEGREE",
            "GRAD_YR",
            "GRAD_TRM",
            "HONORS_CDE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="CATALOG_MASTER",
        tier=1,
        primary_key=("CRS_CDE",),
        included_columns=(
            "CRS_CDE",
            "CRS_TITLE",
            "DIV_CDE",
            "SCHOOL_CDE",
            "CREDIT_HRS",
            "CIP_CDE",
            "CRS_STATUS",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="SECTION_MASTER",
        tier=1,
        primary_key=("YR_CDE", "TRM_CDE", "CRS_CDE"),
        included_columns=(
            "YR_CDE",
            "TRM_CDE",
            "CRS_CDE",
            "LOC_CDE",
            "INSTRUCTION_METHOD",
            "COURSE_CAPACITY",
            "CRS_ENROLLMENT",
            "SECTION_STS",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="STUDENT_CRS_HIST",
        tier=1,
        primary_key=("ID_NUM", "YR_CDE", "TRM_CDE", "CRS_CDE"),
        included_columns=(
            "ID_NUM",
            "YR_CDE",
            "TRM_CDE",
            "CRS_CDE",
            "STUD_DIV",
            "TRANSACTION_STS",
            "CREDIT_HRS",
            "GRADE_SCALE_CDE",
            "MIDTERM_GRA_CDE",
            "GRADE_CDE",
            "REPEAT_FLAG",
            "ADD_DTE",
            "DROP_DTE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="YEAR_TERM_TABLE",
        tier=1,
        primary_key=("YR_CDE", "TRM_CDE"),
        included_columns=(
            "YR_CDE",
            "TRM_CDE",
            "TRM_DESC",
            "TRM_BEGIN_DTE",
            "TRM_END_DTE",
            "CENSUS_DTE",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="GRADE_SCALE_DEF",
        tier=1,
        primary_key=("GRADE_SCALE_CDE", "CREDIT_TYPE_CDE", "GRADE_CDE"),
        included_columns=(
            "GRADE_SCALE_CDE",
            "CREDIT_TYPE_CDE",
            "GRADE_CDE",
            "QUALITY_PNTS",
            "GPA_IND",
            "EARN_CRED_IND",
        ),
        watermark_column=None,
    ),
    SqlTableSpec(
        table_name="PF_AWARD_MAST",
        tier=3,
        primary_key=("ID_NUM", "AWARD_YR", "FUND_CDE"),
        included_columns=(
            "ID_NUM",
            "AWARD_YR",
            "FUND_CDE",
            "AWARD_STATUS",
            "OFFER_AMT",
            "ACCEPT_AMT",
            "DISB_AMT",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="PF_FUND_DEF",
        tier=3,
        primary_key=("FUND_CDE",),
        included_columns=(
            "FUND_CDE",
            "FUND_DESC",
            "FUND_TYPE",
            "FUND_SOURCE",
            "TITLE_IV_FLAG",
            "NEED_BASED_FLAG",
            "PELL_FLAG",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="CANDIDATE",
        tier=3,
        primary_key=("ID_NUM",),
        included_columns=(
            "ID_NUM",
            "DIV_CDE",
            "ENTRANCE_YR",
            "ENTRANCE_TRM",
            "STAGE_CDE",
            "ADMIT_TYPE",
            "INTENDED_MAJOR",
            "APPLICATION_DTE",
            "HS_GPA",
            "USER_DTTM",
        ),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="FACULTY_LOAD_TABLE",
        tier=2,
        primary_key=("ID_NUM", "YR_CDE", "TRM_CDE", "CRS_CDE"),
        included_columns=("ID_NUM", "YR_CDE", "TRM_CDE", "CRS_CDE", "LOAD_PCT", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="TRANS_HIST",
        tier=2,
        primary_key=("ID_NUM", "APPID"),
        included_columns=("ID_NUM", "APPID", "YR_CDE", "TRM_CDE", "CRS_CDE", "CREDIT_HRS", "GRADE_CDE", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="HOLD_TRAN",
        tier=2,
        primary_key=("ID_NUM", "HOLD_CDE", "HOLD_DTE"),
        included_columns=("ID_NUM", "HOLD_CDE", "HOLD_DTE", "HOLD_RELEASE_DTE", "HOLD_AMT", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="ADVISOR_STUD_TABLE",
        tier=2,
        primary_key=("ID_NUM", "ADVISOR_ID", "ADV_REQ_CDE"),
        included_columns=("ID_NUM", "ADVISOR_ID", "ADV_REQ_CDE", "PRIMARY_ADV", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="TEST_SCORES",
        tier=3,
        primary_key=("ID_NUM", "TST_CDE", "TST_DTE"),
        included_columns=("ID_NUM", "TST_CDE", "TST_DTE", "TST_SCORE", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="ROOM_MASTER",
        tier=3,
        primary_key=("BLDG_CDE", "ROOM_CDE"),
        included_columns=("BLDG_CDE", "ROOM_CDE", "ROOM_TYPE", "ROOM_CAPACITY", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
    SqlTableSpec(
        table_name="SECTION_SCHEDULES",
        tier=3,
        primary_key=("YR_CDE", "TRM_CDE", "CRS_CDE", "SEQ_NUM_2"),
        included_columns=("YR_CDE", "TRM_CDE", "CRS_CDE", "SEQ_NUM_2", "BLDG_CDE", "ROOM_CDE", "BEGIN_TIM", "END_TIM", "USER_DTTM"),
        watermark_column="USER_DTTM",
    ),
)

ERP_TABLE_CATALOGS: dict[SqlErpName, tuple[SqlTableSpec, ...]] = {
    "banner": BANNER_TABLE_SPECS,
    "peoplesoft": PEOPLESOFT_TABLE_SPECS,
    "jenzabar": JENZABAR_TABLE_SPECS,
}

DEFAULT_DIALECT_BY_ERP: dict[SqlErpName, SqlDialect] = {
    "banner": "oracle",
    "peoplesoft": "oracle",
    "jenzabar": "mssql",
}

_DAY_INDEX: dict[str, int] = {
    "MON": 0,
    "TUE": 1,
    "WED": 2,
    "THU": 3,
    "FRI": 4,
    "SAT": 5,
    "SUN": 6,
}


def _parse_hhmm(raw: str) -> time:
    """Parse an ``HH:MM`` 24-hour clock string into a ``datetime.time`` instance.

    Args:
        raw: Clock string such as ``"08:00"`` or ``"16:30"``.

    Returns:
        Naive ``datetime.time`` object representing hour and minute.
    """
    hh, mm = raw.strip().split(":", 1)
    return time(hour=int(hh), minute=int(mm))


def is_in_peak_blackout_window(
    now: datetime | None = None,
    windows_spec: str | None = None,
    tz_name: str | None = None,
) -> tuple[bool, str | None]:
    """Return ``(True, window_str)`` when current local time falls inside a peak blackout window.

    Accepts comma-separated entries like ``"08:00-11:30,13:00-16:30"`` or
    weekday-scoped entries like ``"Mon-Fri 08:00-11:30"`` (supports overnight
    wrap-around windows where ``start > end``).

    Args:
        now: Optional timestamp override used by unit tests.
        windows_spec: Optional blackout specification string overriding
            ``EDUOSS_PEAK_BLACKOUT_WINDOWS``.
        tz_name: Optional IANA timezone string overriding ``EDUOSS_TIMEZONE``.

    Returns:
        Tuple ``(in_blackout, matching_window_entry)``.

    Raises:
        ValueError: If any entry in ``windows_spec`` does not match the
            ``[Day[-Day] ]HH:MM-HH:MM`` grammar.
    """
    # Read `EDUOSS_PEAK_BLACKOUT_WINDOWS` when caller did not inject a test override.
    spec = (
        # Fallback to environment variable when `windows_spec` argument is None.
        os.getenv("EDUOSS_PEAK_BLACKOUT_WINDOWS", "")
        if windows_spec is None
        else windows_spec
    ).strip()
    # Skip timezone parsing entirely when no blackout schedule is configured.
    if not spec:
        return False, None

    # Resolve campus local timezone via stdlib `zoneinfo.ZoneInfo` so DST shifts apply accurately.
    zone = ZoneInfo(tz_name or os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York")
    # Convert `now` into campus local timezone (or attach zone if naive).
    cur = now.astimezone(zone) if now is not None and now.tzinfo is not None else (
        # Attach campus timezone to naive `now`, or sample current local wall clock.
        now.replace(tzinfo=zone) if now is not None else datetime.now(zone)
    )
    # Truncate seconds/microseconds for deterministic minute-boundary comparisons.
    cur_t = cur.time().replace(second=0, microsecond=0)
    cur_day = cur.weekday()

    # Evaluate each comma-separated blackout rule in order until one matches.
    for raw_entry in spec.split(","):
        # Trim surrounding whitespace and ignore trailing/empty comma items.
        entry = raw_entry.strip()
        if not entry:
            continue
        # Parse optional weekday prefix (`Mon` or `Mon-Fri`) plus `HH:MM-HH:MM` span.
        m = re.match(
            r"^(?:(?P<days>[A-Za-z]{3}(?:-[A-Za-z]{3})?)\s+)?(?P<start>\d{1,2}:\d{2})-(?P<end>\d{1,2}:\d{2})$",
            entry,
        )
        # Reject malformed time ranges early so invalid env config never fails silently.
        if not m:
            raise ValueError(
                f"Invalid EDUOSS_PEAK_BLACKOUT_WINDOWS entry {entry!r}; "
                "expected 'HH:MM-HH:MM' or 'Mon-Fri HH:MM-HH:MM'."
            )
        # Apply optional weekday range filter (`Mon` or `Mon-Fri`) before comparing times.
        days_part = m.group("days")
        if days_part:
            # Handle both normal weekday spans (`Mon-Fri`) and wrap-around spans (`Fri-Mon`).
            if "-" in days_part:
                # Split `Start-End` day tokens and resolve 0..6 weekday integers.
                d_start, d_end = days_part.upper().split("-", 1)
                s_idx, e_idx = _DAY_INDEX[d_start], _DAY_INDEX[d_end]
                # Compare weekday integer indices cleanly even across Sunday->Monday wrap.
                in_day = (s_idx <= cur_day <= e_idx) if s_idx <= e_idx else (cur_day >= s_idx or cur_day <= e_idx)
            # Single-day rule (e.g. `Mon`) checks exact weekday equality.
            else:
                in_day = cur_day == _DAY_INDEX[days_part.upper()]
            # Skip blackout window when today's weekday is outside the day filter.
            if not in_day:
                continue

        # Parse HH:MM window bounds once weekday filter passes.
        t_start = _parse_hhmm(m.group("start"))
        t_end = _parse_hhmm(m.group("end"))
        # Support both same-day windows (`start <= end`) and overnight windows (`start > end`).
        if t_start <= t_end:
            # Match half-open `[start, end)` so back-to-back windows do not overlap at boundary.
            if t_start <= cur_t < t_end:
                # Current time falls inside overnight wrap-around blackout span.
                return True, entry
        # Overnight wrap-around (e.g., `22:00-02:00`) matches before midnight OR before end.
        elif cur_t >= t_start or cur_t < t_end:
            return True, entry
    return False, None


def get_source_pacing_config() -> tuple[int, int, bool]:
    """Return ``(workers, chunk_size, allow_blackout)`` protecting live ERP systems.

    Returns:
        Tuple ``(workers, chunk_size, allow_blackout)`` clamped to safe minimums
        (``workers >= 1``, ``chunk_size >= 500``).
    """
    workers = max(1, int(os.getenv("CAMPUS_SQL_WORKERS", "1").strip() or "1"))
    chunk_size = max(500, int(os.getenv("CAMPUS_SQL_CHUNK_SIZE", "10000").strip() or "10000"))
    allow_blackout = os.getenv("CAMPUS_SQL_ALLOW_BLACKOUT", "false").strip().lower() == "true"
    return workers, chunk_size, allow_blackout


def get_table_specs_for_erp(
    source_erp: SqlErpName,
    ingestion_tier: int = 3,
    configured_tables: Sequence[str] | None = None,
) -> list[SqlTableSpec]:
    """Return active ``SqlTableSpec`` entries filtered by ``ingestion_tier`` and allowlist.

    Args:
        source_erp: SQL-backed ERP identifier (``"banner"``, ``"peoplesoft"``, or
            ``"jenzabar"``).
        ingestion_tier: Progressive onboarding tier (``1`` core, ``2`` mid, ``3`` full).
        configured_tables: Optional explicit uppercase/lowercase table allowlist.

    Returns:
        Filtered list of ``SqlTableSpec`` objects ordered per ``ERP_TABLE_CATALOGS``.
    """
    catalog = ERP_TABLE_CATALOGS[source_erp]
    # Normalize optional table filter to uppercase to match Oracle/Banner/Jenzabar catalogs.
    allowed_names = (
        {t.strip().upper() for t in configured_tables if t.strip()}
        if configured_tables
        else None
    )
    # Include only tables unlocked at or below the configured progressive tier.
    specs = [spec for spec in catalog if spec.tier <= ingestion_tier]
    if allowed_names is not None:
        specs = [spec for spec in specs if spec.table_name.upper() in allowed_names]
    return specs


def build_sql_erp_connection_uri(source_erp: SqlErpName) -> str:
    """Resolve SQLAlchemy connection URI for ``source_erp`` from env / ``_FILE`` secrets.

    Args:
        source_erp: SQL-backed ERP identifier selecting the default SQLAlchemy dialect.

    Returns:
        SQLAlchemy connection URI string (Oracle, MSSQL, PostgreSQL, or SQLite).

    Raises:
        RuntimeError: If both ``CAMPUS_SQL_URI`` and ``CAMPUS_SQL_HOST`` are missing.
        ValueError: If ``CAMPUS_SQL_DIALECT`` is unsupported.
    """
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_secret

    # Prefer an explicit full SQLAlchemy URI (`CAMPUS_SQL_URI[_FILE]`) when supplied.
    explicit_uri = get_secret("CAMPUS_SQL_URI", "")
    if explicit_uri:
        return explicit_uri

    # Require `CAMPUS_SQL_HOST` when constructing driver-specific connection URIs.
    host = os.getenv("CAMPUS_SQL_HOST", "").strip()
    if not host:
        # Surface actionable error listing all supported env / `_FILE` secret keys.
        raise RuntimeError(
            f"Missing campus SQL connection config for SOURCE_ERP={source_erp!r}: "
            "set CAMPUS_SQL_URI (or CAMPUS_SQL_HOST, CAMPUS_SQL_DB, CAMPUS_SQL_USER, "
            "CAMPUS_SQL_PASSWORD / CAMPUS_SQL_PASSWORD_FILE)."
        )

    # Default dialect per ERP (Banner->oracle, PeopleSoft->oracle, Jenzabar->mssql).
    dialect = os.getenv("CAMPUS_SQL_DIALECT", DEFAULT_DIALECT_BY_ERP[source_erp]).strip().lower()
    # URL-encode credentials so special characters never break SQLAlchemy DSN parsing.
    user = quote_plus(os.getenv("CAMPUS_SQL_USER", "eduoss_ro").strip())
    password = quote_plus(get_secret("CAMPUS_SQL_PASSWORD", ""))
    db_name = os.getenv("CAMPUS_SQL_DB", "").strip()

    # Construct driver-specific SQLAlchemy URI (`oracledb`, `pymssql`, `psycopg2`, or `sqlite`).
    if dialect == "oracle":
        # Oracle Banner/PeopleSoft uses `oracledb` with `service_name` query param.
        port = int(os.getenv("CAMPUS_SQL_PORT", "1521"))
        service = quote_plus(os.getenv("CAMPUS_ORACLE_SERVICE", db_name or "ORCL"))
        return f"oracle+oracledb://{user}:{password}@{host}:{port}/?service_name={service}"
    if dialect == "mssql":
        # Jenzabar / SQL Server uses `pymssql` on default TCP port 1433.
        port = int(os.getenv("CAMPUS_SQL_PORT", "1433"))
        return f"mssql+pymssql://{user}:{password}@{host}:{port}/{db_name}"
    if dialect == "postgres":
        # PostgreSQL SIS sources use `psycopg2` on default TCP port 5432.
        port = int(os.getenv("CAMPUS_SQL_PORT", "5432"))
        return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db_name}"
    if dialect == "sqlite":
        # Local file path for SQLite fixture/CI dry-run tests.
        return f"sqlite:///{host}"
    raise ValueError(f"Unsupported CAMPUS_SQL_DIALECT={dialect!r}.")


def _resolve_case_insensitive_columns(
    actual_columns: Sequence[str],
    requested: Sequence[str],
) -> list[str]:
    """Match requested column allowlists against live DB column casing.

    Args:
        actual_columns: Column names returned by SQLAlchemy ``inspector.get_columns``.
        requested: Expected column names from ``SqlTableSpec``.

    Returns:
        Ordered list of actual database column names matching ``requested``.
    """
    # Map UPPERCASE -> exact DB column casing so Oracle UPPER and Postgres lower both match.
    by_upper = {col.upper(): col for col in actual_columns}
    return [by_upper[col.upper()] for col in requested if col.upper() in by_upper]


def _resolve_postgres_ods_dlt_credentials() -> str:
    """Build a ``postgresql://`` DSN for ``dlt.destinations.postgres`` pointing at ODS.

    Returns:
        SQLAlchemy/dlt PostgreSQL connection URI with ``sslmode`` preserved.
    """
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs, get_secret

    # Inherit base SIS Postgres connection kwargs and layer `ODS_POSTGRES_*` overrides.
    kw = get_pg_connect_kwargs()
    host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
    port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
    db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
    # URL-encode user and password before assembling URI string.
    user = quote_plus(os.getenv("ODS_POSTGRES_USER", "").strip() or str(kw["user"]))
    pw = quote_plus(get_secret("ODS_POSTGRES_PASSWORD", "") or str(kw["password"]))
    sslmode = str(kw.get("sslmode", "prefer"))
    return f"postgresql://{user}:{pw}@{host}:{port}/{db}?sslmode={sslmode}"


def run_sql_sis_connector(
    config: ConnectorConfig,
    connection_uri: str | None = None,
    source_schema: str | None = None,
    now: datetime | None = None,
) -> dict[str, object]:
    """Execute incremental ``dlt.sources.sql_database`` extraction for SIS ERPs.

    Protects production Server 1 ERP databases (Banner Oracle, PeopleSoft,
    Jenzabar) by honoring ``EDUOSS_PEAK_BLACKOUT_WINDOWS``, restricting columns to
    tier allowlists (never extracting SSN), using case-insensitive column
    matching, and defaulting to sequential extraction (``CAMPUS_SQL_WORKERS=1``).

    Args:
        config: Active ``ConnectorConfig`` specifying ERP, target, and tier.
        connection_uri: Optional SQLAlchemy URI override (defaults to
            ``build_sql_erp_connection_uri(erp)``).
        source_schema: Optional vendor schema override (defaults to
            ``CAMPUS_SQL_SCHEMA``).
        now: Optional timestamp override for blackout-window evaluation in tests.

    Returns:
        Summary dictionary with loaded table names, target dataset, pacing
        parameters, and ``dlt`` load-package count (or ``skipped=True`` when
        deferred during a peak blackout window).

    Raises:
        ValueError: If ``config.source_erp`` is not a SQL-backed ERP.
        RuntimeError: If no matching vendor tables exist in ``source_schema``.
    """
    # Verify selected ERP is supported by SQL connector and load pacing parameters.
    if config.source_erp not in ERP_TABLE_CATALOGS:
        raise ValueError(f"SOURCE_ERP={config.source_erp!r} is not a sql_database ERP.")
    erp = cast("SqlErpName", config.source_erp)

    workers, chunk_size, allow_blackout = get_source_pacing_config()
    # Evaluate peak registration/census blackout windows before opening ERP engine.
    in_blackout, active_window = is_in_peak_blackout_window(now=now)
    # Defer non-emergency daytime extraction during registration/census peaks.
    if in_blackout and not allow_blackout:
        # Return extraction telemetry including pacing config and load package count.
        return {
            "skipped": True,
            "reason": "peak_blackout_window",
            # Return active window + empty tables list so router skips ODS sync.
            "window": active_window,
            "tables": [],
            "ods_synced": True,
        }

    # Resolve target connection URI, source schema, and optional table filter.
    uri = connection_uri or build_sql_erp_connection_uri(erp)
    schema = source_schema if source_schema is not None else (os.getenv("CAMPUS_SQL_SCHEMA", "").strip() or None)
    # Parse optional comma-separated `CAMPUS_SQL_TABLES` allowlist.
    raw_tables_env = os.getenv("CAMPUS_SQL_TABLES", "").strip()
    configured_tables = [t.strip() for t in raw_tables_env.split(",") if t.strip()] or None
    specs = get_table_specs_for_erp(erp, config.ingestion_tier, configured_tables)

    # Build SQLAlchemy Engine (`NullPool` for SQLite test fixtures, bounded pool for ERPs).
    if uri.startswith("sqlite:"):
        # SQLite test fixtures require NullPool + check_same_thread=False for dlt.
        engine = create_engine(uri, poolclass=NullPool, connect_args={"check_same_thread": False})
    else:
        # Cap connection pool size conservatively under workers=1 to avoid exhausting
        # DBA-assigned read-only ERP session limits.
        pool_sz = max(5, workers + 2) if workers == 1 else max(25, len(specs) + 8)
        engine = create_engine(uri, pool_size=pool_sz, max_overflow=10)
    try:
        # Reflect live database tables/columns once via SQLAlchemy `inspect(engine)`.
        inspector = inspect(engine)
        available_tables = {t.upper(): t for t in inspector.get_table_names(schema=schema)}

        # Build per-table `sql_table` dlt resources for every present catalog table.
        resources = []
        extracted_tables: list[str] = []
        for spec in specs:
            actual_table = available_tables.get(spec.table_name.upper())
            # Skip tables absent in this ERP deployment/tier rather than crashing whole batch.
            if actual_table is None:
                continue
            # Inspect live columns and intersect case-insensitively with `SqlTableSpec` allowlist.
            col_meta = inspector.get_columns(actual_table, schema=schema)
            actual_col_names = [str(c["name"]) for c in col_meta]
            # Preserve exact source casing (e.g. Oracle UPPER vs Postgres lower).
            inc_cols = _resolve_case_insensitive_columns(actual_col_names, spec.included_columns)
            pk_cols = _resolve_case_insensitive_columns(actual_col_names, spec.primary_key)
            # Skip table if none of its allowed columns exist in the inspected database.
            if not inc_cols:
                continue

            # Resolve optional incremental watermark column using case-insensitive match.
            watermark_col: str | None = None
            if spec.watermark_column:
                matches = _resolve_case_insensitive_columns(actual_col_names, (spec.watermark_column,))
                # Store matched DB column casing for `dlt.sources.incremental`.
                if matches:
                    watermark_col = matches[0]

            # Bind dlt incremental cursor state when a watermark column exists so
            # subsequent runs emit `WHERE watermark >= last_value`.
            incremental = (
                dlt.sources.incremental(watermark_col, initial_value=spec.initial_watermark)
                if watermark_col
                else None
            )
            # Use `merge` when both PK and watermark exist; otherwise full-refresh `replace`.
            disposition = "merge" if pk_cols and incremental is not None else "replace"
            res = (
                sql_table(
                    # Target live SQLAlchemy engine, table name, and optional schema.
                    credentials=engine,
                    table=actual_table,
                    schema=schema,
                    # Apply incremental watermark state and server-side fetch chunk size.
                    incremental=incremental,
                    chunk_size=chunk_size,
                    # Restrict extracted columns and assign PK/merge disposition hints.
                    included_columns=inc_cols,
                    write_disposition=disposition,
                    primary_key=pk_cols,
                )
                # Fall back to keyless `sql_table` extraction when vendor table has no PK metadata.
                if pk_cols
                else sql_table(
                    credentials=engine,
                    table=actual_table,
                    # Bind vendor schema, watermark cursor, and server-side fetch chunk size.
                    schema=schema,
                    incremental=incremental,
                    chunk_size=chunk_size,
                    # Preserve column projection and write disposition without merge keys.
                    included_columns=inc_cols,
                    write_disposition=disposition,
                )
            )
            # Track resource and lowercase table name for downstream ODS index creation.
            resources.append(res)
            extracted_tables.append(actual_table.lower())

        # Fail fast if zero configured vendor tables matched `source_schema`.
        if not resources:
            raise RuntimeError(
                f"No matching {erp} vendor tables found in schema={schema!r} for tier={config.ingestion_tier}."
            )

        dataset = config.raw_schema
        # Route extracted data to Server 1 Postgres ODS or directly to Server 2 DuckDB.
        if config.ingestion_target == "postgres_ods":
            destination = dlt.destinations.postgres(_resolve_postgres_ods_dlt_credentials())
        else:
            destination = make_duckdb_destination(config.duckdb_path)

        # Initialize dlt pipeline with explicit ERP + destination namespace.
        from ingestion.connectors.router import reconcile_pending_dlt_packages

        pipeline = dlt.pipeline(
            pipeline_name=f"campus_sql_{erp}_{config.ingestion_target}",
            destination=destination,
            # Land into `raw_<erp>` (e.g., `raw_banner`, `raw_peoplesoft`, `raw_jenzabar`).
            dataset_name=dataset,
        )
        reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
        schema_contract = resolve_dlt_schema_contract()
        # Keep sequential extraction (max_parallel_items=1, workers=1) by default to protect source ERPs
        pipeline.extract(
            resources,
            max_parallel_items=1 if workers == 1 else workers,
            # Honor configured worker count (default 1) and active schema contract.
            workers=workers,
            schema_contract=schema_contract,
        )
        # Normalize staged records into load packages and commit to destination.
        pipeline.normalize()
        load_info = pipeline.load()
        if config.ingestion_target == "postgres_ods":
            # Add B-tree indexes on `_dlt_load_id` so ODS -> DuckDB watermark scans stay O(log N).
            _ensure_postgres_ods_load_id_indexes(dataset, extracted_tables)
        return {
            # Loaded table list, target dataset, destination mode, and sync state.
            "tables": extracted_tables,
            "dataset": dataset,
            "destination": config.ingestion_target,
            "ods_synced": False,
            # Report effective pacing settings (`workers`, `chunk_size`) for audit logs.
            "workers": workers,
            "chunk_size": chunk_size,
            "load_packages": len(load_info.loads_ids),
        }
    finally:
        # Always dispose SQLAlchemy engine pool so ERP DB sessions close immediately.
        engine.dispose()


def reconcile_soft_deletes_pk_diff(
    source_uri: str,
    ods_schema: str,
    table_name: str,
    pk_cols: Sequence[str],
    source_table: str | None = None,
    source_schema: str | None = None,
) -> list[tuple[object, ...]]:
    """Detect physical ERP deletions by diffing lightweight source vs. ODS PK sets.

    Incremental watermark syncs catch inserts and updates, not hard deletes.
    This helper fetches only primary-key tuples from the source ERP and marks
    missing rows in Postgres ODS as ``_ods_is_deleted = TRUE``, bumping
    ``_dlt_load_id`` so downstream DuckDB incremental sync picks up deletions.

    Args:
        source_uri: SQLAlchemy URI for the read-only source ERP database.
        ods_schema: Target Server 1 PostgreSQL ODS schema (e.g. ``"raw_banner"``).
        table_name: Lowercase ODS table name.
        pk_cols: Ordered composite primary-key column names.
        source_table: Optional uppercase vendor table name override.
        source_schema: Optional source database schema name.

    Returns:
        Sorted list of primary-key tuples present in ODS but absent from source.
    """
    src_tbl = source_table or table_name.upper()
    # Select SQLAlchemy pool settings matching SQLite test fixtures vs live ERP DBs.
    if source_uri.startswith("sqlite:"):
        engine = create_engine(source_uri, poolclass=NullPool, connect_args={"check_same_thread": False})
    # Omit schema qualifier when ERP driver connects directly to default schema.
    else:
        engine = create_engine(source_uri, pool_size=2, max_overflow=2)

    pg_conn = psycopg2.connect(**_resolve_postgres_ods_psycopg_kwargs())
    try:
        # Step 1: Fetch only primary-key columns from the source ERP to minimize I/O.
        with engine.connect() as sconn:
            # Quote composite primary-key columns and include optional source schema prefix.
            if source_schema:
                pk_expr = ", ".join(f'"{c}"' for c in pk_cols)
                src_ref = f'"{source_schema}"."{src_tbl}"'
            else:
                # Connect to default schema directly when `source_schema` is empty.
                pk_expr = ", ".join(f'"{c}"' for c in pk_cols)
                src_ref = f'"{src_tbl}"'
            # Materialize lightweight set of active source primary-key tuples.
            src_pks = {tuple(row) for row in sconn.execute(text(f"SELECT {pk_expr} FROM {src_ref}"))}

        # Normalize ODS target table and PK names to lowercase for PostgreSQL catalog lookup.
        ods_tbl = table_name.lower()
        ods_pk_cols = [c.lower() for c in pk_cols]
        with pg_conn.cursor() as cur:
            # Step 2: Fetch existing ODS primary keys using identifier-safe `psycopg2.sql`.
            select_ods = sql.SQL("SELECT {} FROM {}.{}").format(
                # Safely quote each composite PK column, schema, and table identifier.
                sql.SQL(", ").join(sql.Identifier(c) for c in ods_pk_cols),
                sql.Identifier(ods_schema),
                sql.Identifier(ods_tbl),
            )
            # Execute PK scan and load existing ODS keys into a Python set.
            cur.execute(select_ods)
            ods_pks = {tuple(row) for row in cur.fetchall()}

            # Step 3: Set-diff ODS minus source to find physically deleted keys.
            missing = sorted(ods_pks - src_pks, key=str)
            if missing:
                # Inspect ODS columns so we only update `_ods_is_deleted` / `_dlt_load_id` if present.
                cur.execute(
                    """
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s;
                    """,
                    # Filter catalog rows to target ODS schema and lowercase table name.
                    (ods_schema, ods_tbl),
                )
                existing_cols = {str(r[0]).lower() for r in cur.fetchall()}
                # Only tombstone rows if the ODS table has soft-delete tracking columns.
                if "_ods_is_deleted" in existing_cols:
                    # Build parameterized composite-PK WHERE predicate for row tombstones.
                    where_clause = sql.SQL(" AND ").join(
                        sql.SQL("{} = %s").format(sql.Identifier(c)) for c in ods_pk_cols
                    )
                    # Bump `_dlt_load_id` when present so DuckDB incremental sync picks up tombstones.
                    if "_dlt_load_id" in existing_cols:
                        # Generate monotonic microsecond-precision epoch load ID string.
                        new_load_id = f"{time_mod.time():.6f}"
                        # Tables without `_dlt_load_id` still receive soft-delete timestamps.
                        upd = sql.SQL(
                            'UPDATE {}.{} SET _ods_is_deleted = TRUE, _ods_deleted_at = NOW(), "_dlt_load_id" = %s WHERE {}'
                        ).format(sql.Identifier(ods_schema), sql.Identifier(ods_tbl), where_clause)
                        # Mark each deleted primary key with the bumped load ID.
                        for pk_val in missing:
                            cur.execute(upd, (new_load_id, *pk_val))
                    else:
                        # Build tombstone SQL without `_dlt_load_id` when table lacks load metadata.
                        upd = sql.SQL(
                            "UPDATE {}.{} SET _ods_is_deleted = TRUE, _ods_deleted_at = NOW() WHERE {}"
                        ).format(sql.Identifier(ods_schema), sql.Identifier(ods_tbl), where_clause)
                        # Apply tombstone timestamp update per missing primary key.
                        for pk_val in missing:
                            cur.execute(upd, pk_val)
            # Commit all tombstone updates atomically before returning deleted PK tuples.
            pg_conn.commit()
            return missing
    finally:
        # Close both Postgres ODS and source ERP engines cleanly.
        pg_conn.close()
        engine.dispose()


def _ensure_postgres_ods_load_id_indexes(ods_schema: str, tables: Sequence[str]) -> None:
    """Create B-tree indexes on ``_dlt_load_id`` in Postgres ODS for fast incremental sync.

    Args:
        ods_schema: PostgreSQL ODS schema name (e.g., ``"raw_banner"``).
        tables: Extracted ODS table names to inspect and index.
    """
    if not tables:
        return
    logger = logging.getLogger(__name__)
    # Connect to PostgreSQL ODS; skip gracefully if unreachable.
    try:
        pg_conn = psycopg2.connect(**_resolve_postgres_ods_psycopg_kwargs())
    except psycopg2.Error as exc:
        logger.warning("Skipping ODS _dlt_load_id indexing: PostgreSQL connect failed (%s).", exc)
        return
    # Inspect each extracted ODS table and create B-tree index on `_dlt_load_id` when present.
    try:
        with pg_conn.cursor() as cur:
            for tbl in tables:
                # Verify `_dlt_load_id` exists before issuing `CREATE INDEX` on `tbl`.
                cur.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s AND column_name = '_dlt_load_id';
                    """,
                    (ods_schema, tbl),
                )
                # Create the index only when dlt populated `_dlt_load_id` on this ODS table.
                if cur.fetchone():
                    # PostgreSQL caps identifier length at 63 bytes; truncate index name safely.
                    idx_name = f"ix_{tbl}_dlt_load_id"[:63]
                    # Create non-blocking `IF NOT EXISTS` B-tree index on quoted `"_dlt_load_id"`.
                    cur.execute(
                        sql.SQL('CREATE INDEX IF NOT EXISTS {} ON {}.{} ("_dlt_load_id");').format(
                            # Pass identifier-quoted index, ODS schema, and ODS table names.
                            sql.Identifier(idx_name),
                            sql.Identifier(ods_schema),
                            sql.Identifier(tbl),
                        )
                    )
        # Commit all newly created `_dlt_load_id` B-tree indexes atomically.
        pg_conn.commit()
    except psycopg2.Error as exc:
        logger.warning("Rolling back ODS _dlt_load_id indexing after error (%s).", exc)
        # Roll back partial index DDL without failing the already-committed dlt load.
        pg_conn.rollback()
    finally:
        pg_conn.close()


def _resolve_postgres_ods_psycopg_kwargs() -> dict[str, Any]:
    """Build ``psycopg2.connect`` kwargs for Postgres ODS with ``ODS_POSTGRES_*`` overrides.

    Returns:
        Dictionary suitable for ``psycopg2.connect(**kwargs)``.
    """
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs, get_secret

    # Inherit base PostgreSQL kwargs and override `host` when `ODS_POSTGRES_HOST` is set.
    kw: dict[str, Any] = dict(get_pg_connect_kwargs())
    if os.getenv("ODS_POSTGRES_HOST", "").strip():
        kw["host"] = os.getenv("ODS_POSTGRES_HOST", "").strip()
    # Allow overriding ODS TCP port independently from SIS OLTP.
    if os.getenv("ODS_POSTGRES_PORT", "").strip():
        kw["port"] = int(os.getenv("ODS_POSTGRES_PORT", "").strip())
    # Allow overriding target database name independently from SIS OLTP.
    if os.getenv("ODS_POSTGRES_DB", "").strip():
        kw["dbname"] = os.getenv("ODS_POSTGRES_DB", "").strip()
    # Override user and password from `_FILE` secret or env var when configured.
    if os.getenv("ODS_POSTGRES_USER", "").strip():
        kw["user"] = os.getenv("ODS_POSTGRES_USER", "").strip()
    # Resolve optional ODS password override from Docker secret `_FILE` or env var.
    ods_pw = get_secret("ODS_POSTGRES_PASSWORD", "")
    if ods_pw:
        kw["password"] = ods_pw
    return kw


def register_sql_sis_connectors() -> None:
    """Register Banner, PeopleSoft, and Jenzabar SQL extractors on the campus router."""
    for erp in ("banner", "peoplesoft", "jenzabar"):
        register_campus_connector(erp, run_sql_sis_connector)
