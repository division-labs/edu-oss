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
    hh, mm = raw.strip().split(":", 1)
    return time(hour=int(hh), minute=int(mm))


def is_in_peak_blackout_window(
    now: datetime | None = None,
    windows_spec: str | None = None,
    tz_name: str | None = None,
) -> tuple[bool, str | None]:
    r"""Return `(True, window_str)` when current local time falls inside a peak blackout window.

    Accepts comma-separated entries like `"08:00-11:30,13:00-16:30"` or weekday-scoped
    entries like `"Mon-Fri 08:00-11:30"`.
    """
    spec = (
        os.getenv("EDUOSS_PEAK_BLACKOUT_WINDOWS", "")
        if windows_spec is None
        else windows_spec
    ).strip()
    if not spec:
        return False, None

    zone = ZoneInfo(tz_name or os.getenv("EDUOSS_TIMEZONE", "America/New_York").strip() or "America/New_York")
    cur = now.astimezone(zone) if now is not None and now.tzinfo is not None else (
        now.replace(tzinfo=zone) if now is not None else datetime.now(zone)
    )
    cur_t = cur.time().replace(second=0, microsecond=0)
    cur_day = cur.weekday()

    for raw_entry in spec.split(","):
        entry = raw_entry.strip()
        if not entry:
            continue
        m = re.match(
            r"^(?:(?P<days>[A-Za-z]{3}(?:-[A-Za-z]{3})?)\s+)?(?P<start>\d{1,2}:\d{2})-(?P<end>\d{1,2}:\d{2})$",
            entry,
        )
        if not m:
            raise ValueError(
                f"Invalid EDUOSS_PEAK_BLACKOUT_WINDOWS entry {entry!r}; "
                "expected 'HH:MM-HH:MM' or 'Mon-Fri HH:MM-HH:MM'."
            )
        days_part = m.group("days")
        if days_part:
            if "-" in days_part:
                d_start, d_end = days_part.upper().split("-", 1)
                s_idx, e_idx = _DAY_INDEX[d_start], _DAY_INDEX[d_end]
                in_day = (s_idx <= cur_day <= e_idx) if s_idx <= e_idx else (cur_day >= s_idx or cur_day <= e_idx)
            else:
                in_day = cur_day == _DAY_INDEX[days_part.upper()]
            if not in_day:
                continue

        t_start = _parse_hhmm(m.group("start"))
        t_end = _parse_hhmm(m.group("end"))
        if t_start <= t_end:
            if t_start <= cur_t < t_end:
                return True, entry
        elif cur_t >= t_start or cur_t < t_end:
            return True, entry
    return False, None


def get_source_pacing_config() -> tuple[int, int, bool]:
    """Return `(workers, chunk_size, allow_blackout)` protecting live ERP systems."""
    workers = max(1, int(os.getenv("CAMPUS_SQL_WORKERS", "1").strip() or "1"))
    chunk_size = max(500, int(os.getenv("CAMPUS_SQL_CHUNK_SIZE", "10000").strip() or "10000"))
    allow_blackout = os.getenv("CAMPUS_SQL_ALLOW_BLACKOUT", "false").strip().lower() == "true"
    return workers, chunk_size, allow_blackout


def get_table_specs_for_erp(
    source_erp: SqlErpName,
    ingestion_tier: int = 3,
    configured_tables: Sequence[str] | None = None,
) -> list[SqlTableSpec]:
    """Return active `SqlTableSpec` entries filtered by `ingestion_tier` and optional table list."""
    catalog = ERP_TABLE_CATALOGS[source_erp]
    allowed_names = (
        {t.strip().upper() for t in configured_tables if t.strip()}
        if configured_tables
        else None
    )
    specs = [spec for spec in catalog if spec.tier <= ingestion_tier]
    if allowed_names is not None:
        specs = [spec for spec in specs if spec.table_name.upper() in allowed_names]
    return specs


def build_sql_erp_connection_uri(source_erp: SqlErpName) -> str:
    """Resolve SQLAlchemy connection URI for `source_erp` from env / `_FILE` secrets."""
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_secret

    explicit_uri = get_secret("CAMPUS_SQL_URI", "")
    if explicit_uri:
        return explicit_uri

    host = os.getenv("CAMPUS_SQL_HOST", "").strip()
    if not host:
        raise RuntimeError(
            f"Missing campus SQL connection config for SOURCE_ERP={source_erp!r}: "
            "set CAMPUS_SQL_URI (or CAMPUS_SQL_HOST, CAMPUS_SQL_DB, CAMPUS_SQL_USER, "
            "CAMPUS_SQL_PASSWORD / CAMPUS_SQL_PASSWORD_FILE)."
        )

    dialect = os.getenv("CAMPUS_SQL_DIALECT", DEFAULT_DIALECT_BY_ERP[source_erp]).strip().lower()
    user = quote_plus(os.getenv("CAMPUS_SQL_USER", "eduoss_ro").strip())
    password = quote_plus(get_secret("CAMPUS_SQL_PASSWORD", ""))
    db_name = os.getenv("CAMPUS_SQL_DB", "").strip()

    if dialect == "oracle":
        port = int(os.getenv("CAMPUS_SQL_PORT", "1521"))
        service = quote_plus(os.getenv("CAMPUS_ORACLE_SERVICE", db_name or "ORCL"))
        return f"oracle+oracledb://{user}:{password}@{host}:{port}/?service_name={service}"
    if dialect == "mssql":
        port = int(os.getenv("CAMPUS_SQL_PORT", "1433"))
        return f"mssql+pymssql://{user}:{password}@{host}:{port}/{db_name}"
    if dialect == "postgres":
        port = int(os.getenv("CAMPUS_SQL_PORT", "5432"))
        return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{db_name}"
    if dialect == "sqlite":
        return f"sqlite:///{host}"
    raise ValueError(f"Unsupported CAMPUS_SQL_DIALECT={dialect!r}.")


def _resolve_case_insensitive_columns(
    actual_columns: Sequence[str],
    requested: Sequence[str],
) -> list[str]:
    by_upper = {col.upper(): col for col in actual_columns}
    return [by_upper[col.upper()] for col in requested if col.upper() in by_upper]


def _resolve_postgres_ods_dlt_credentials() -> str:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs, get_secret

    kw = get_pg_connect_kwargs()
    host = os.getenv("ODS_POSTGRES_HOST", "").strip() or str(kw["host"])
    port = int(os.getenv("ODS_POSTGRES_PORT", "").strip() or str(kw["port"]))
    db = os.getenv("ODS_POSTGRES_DB", "").strip() or str(kw["dbname"])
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
    """Execute incremental `dlt.sources.sql_database` extraction for Banner/PeopleSoft/Jenzabar."""
    if config.source_erp not in ERP_TABLE_CATALOGS:
        raise ValueError(f"SOURCE_ERP={config.source_erp!r} is not a sql_database ERP.")
    erp = cast("SqlErpName", config.source_erp)

    workers, chunk_size, allow_blackout = get_source_pacing_config()
    in_blackout, active_window = is_in_peak_blackout_window(now=now)
    if in_blackout and not allow_blackout:
        return {
            "skipped": True,
            "reason": "peak_blackout_window",
            "window": active_window,
            "tables": [],
            "ods_synced": True,
        }

    uri = connection_uri or build_sql_erp_connection_uri(erp)
    schema = source_schema if source_schema is not None else (os.getenv("CAMPUS_SQL_SCHEMA", "").strip() or None)
    raw_tables_env = os.getenv("CAMPUS_SQL_TABLES", "").strip()
    configured_tables = [t.strip() for t in raw_tables_env.split(",") if t.strip()] or None
    specs = get_table_specs_for_erp(erp, config.ingestion_tier, configured_tables)

    if uri.startswith("sqlite:"):
        engine = create_engine(uri, poolclass=NullPool, connect_args={"check_same_thread": False})
    else:
        pool_sz = max(5, workers + 2) if workers == 1 else max(25, len(specs) + 8)
        engine = create_engine(uri, pool_size=pool_sz, max_overflow=10)
    try:
        inspector = inspect(engine)
        available_tables = {t.upper(): t for t in inspector.get_table_names(schema=schema)}

        resources = []
        extracted_tables: list[str] = []
        for spec in specs:
            actual_table = available_tables.get(spec.table_name.upper())
            if actual_table is None:
                continue
            col_meta = inspector.get_columns(actual_table, schema=schema)
            actual_col_names = [str(c["name"]) for c in col_meta]
            inc_cols = _resolve_case_insensitive_columns(actual_col_names, spec.included_columns)
            pk_cols = _resolve_case_insensitive_columns(actual_col_names, spec.primary_key)
            if not inc_cols:
                continue

            watermark_col: str | None = None
            if spec.watermark_column:
                matches = _resolve_case_insensitive_columns(actual_col_names, (spec.watermark_column,))
                if matches:
                    watermark_col = matches[0]

            incremental = (
                dlt.sources.incremental(watermark_col, initial_value=spec.initial_watermark)
                if watermark_col
                else None
            )
            disposition = "merge" if pk_cols and incremental is not None else "replace"
            res = (
                sql_table(
                    credentials=engine,
                    table=actual_table,
                    schema=schema,
                    incremental=incremental,
                    chunk_size=chunk_size,
                    included_columns=inc_cols,
                    write_disposition=disposition,
                    primary_key=pk_cols,
                )
                if pk_cols
                else sql_table(
                    credentials=engine,
                    table=actual_table,
                    schema=schema,
                    incremental=incremental,
                    chunk_size=chunk_size,
                    included_columns=inc_cols,
                    write_disposition=disposition,
                )
            )
            resources.append(res)
            extracted_tables.append(actual_table.lower())

        if not resources:
            raise RuntimeError(
                f"No matching {erp} vendor tables found in schema={schema!r} for tier={config.ingestion_tier}."
            )

        dataset = config.raw_schema
        if config.ingestion_target == "postgres_ods":
            destination = dlt.destinations.postgres(_resolve_postgres_ods_dlt_credentials())
        else:
            destination = make_duckdb_destination(config.duckdb_path)

        from ingestion.connectors.router import reconcile_pending_dlt_packages

        pipeline = dlt.pipeline(
            pipeline_name=f"campus_sql_{erp}_{config.ingestion_target}",
            destination=destination,
            dataset_name=dataset,
        )
        reconcile_pending_dlt_packages(pipeline, write_disposition="merge")
        schema_contract = resolve_dlt_schema_contract()
        # Keep sequential extraction (max_parallel_items=1, workers=1) by default to protect source ERPs
        pipeline.extract(
            resources,
            max_parallel_items=1 if workers == 1 else workers,
            workers=workers,
            schema_contract=schema_contract,
        )
        pipeline.normalize()
        load_info = pipeline.load()
        if config.ingestion_target == "postgres_ods":
            _ensure_postgres_ods_load_id_indexes(dataset, extracted_tables)
        return {
            "tables": extracted_tables,
            "dataset": dataset,
            "destination": config.ingestion_target,
            "ods_synced": False,
            "workers": workers,
            "chunk_size": chunk_size,
            "load_packages": len(load_info.loads_ids),
        }
    finally:
        engine.dispose()


def reconcile_soft_deletes_pk_diff(
    source_uri: str,
    ods_schema: str,
    table_name: str,
    pk_cols: Sequence[str],
    source_table: str | None = None,
    source_schema: str | None = None,
) -> list[tuple[object, ...]]:
    """Compare lightweight source PKs against Postgres ODS and mark missing rows soft-deleted.

    Intended for low-frequency (weekly / pre-census) runs so incremental watermark syncs
    also detect physical source deletions without scanning wide columns.
    """
    src_tbl = source_table or table_name.upper()
    if source_uri.startswith("sqlite:"):
        engine = create_engine(source_uri, poolclass=NullPool, connect_args={"check_same_thread": False})
    else:
        engine = create_engine(source_uri, pool_size=2, max_overflow=2)

    pg_conn = psycopg2.connect(**_resolve_postgres_ods_psycopg_kwargs())
    try:
        with engine.connect() as sconn:
            if source_schema:
                pk_expr = ", ".join(f'"{c}"' for c in pk_cols)
                src_ref = f'"{source_schema}"."{src_tbl}"'
            else:
                pk_expr = ", ".join(f'"{c}"' for c in pk_cols)
                src_ref = f'"{src_tbl}"'
            src_pks = {tuple(row) for row in sconn.execute(text(f"SELECT {pk_expr} FROM {src_ref}"))}

        ods_tbl = table_name.lower()
        ods_pk_cols = [c.lower() for c in pk_cols]
        with pg_conn.cursor() as cur:
            select_ods = sql.SQL("SELECT {} FROM {}.{}").format(
                sql.SQL(", ").join(sql.Identifier(c) for c in ods_pk_cols),
                sql.Identifier(ods_schema),
                sql.Identifier(ods_tbl),
            )
            cur.execute(select_ods)
            ods_pks = {tuple(row) for row in cur.fetchall()}

            missing = sorted(ods_pks - src_pks, key=str)
            if missing:
                cur.execute(
                    """
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s;
                    """,
                    (ods_schema, ods_tbl),
                )
                existing_cols = {str(r[0]).lower() for r in cur.fetchall()}
                if "_ods_is_deleted" in existing_cols:
                    where_clause = sql.SQL(" AND ").join(
                        sql.SQL("{} = %s").format(sql.Identifier(c)) for c in ods_pk_cols
                    )
                    if "_dlt_load_id" in existing_cols:
                        new_load_id = f"{time_mod.time():.6f}"
                        upd = sql.SQL(
                            'UPDATE {}.{} SET _ods_is_deleted = TRUE, _ods_deleted_at = NOW(), "_dlt_load_id" = %s WHERE {}'
                        ).format(sql.Identifier(ods_schema), sql.Identifier(ods_tbl), where_clause)
                        for pk_val in missing:
                            cur.execute(upd, (new_load_id, *pk_val))
                    else:
                        upd = sql.SQL(
                            "UPDATE {}.{} SET _ods_is_deleted = TRUE, _ods_deleted_at = NOW() WHERE {}"
                        ).format(sql.Identifier(ods_schema), sql.Identifier(ods_tbl), where_clause)
                        for pk_val in missing:
                            cur.execute(upd, pk_val)
            pg_conn.commit()
            return missing
    finally:
        pg_conn.close()
        engine.dispose()


def _ensure_postgres_ods_load_id_indexes(ods_schema: str, tables: Sequence[str]) -> None:
    """Create B-tree indexes on `_dlt_load_id` in Postgres ODS for fast incremental sync."""
    if not tables:
        return
    logger = logging.getLogger(__name__)
    try:
        pg_conn = psycopg2.connect(**_resolve_postgres_ods_psycopg_kwargs())
    except psycopg2.Error as exc:
        logger.warning("Skipping ODS _dlt_load_id indexing: PostgreSQL connect failed (%s).", exc)
        return
    try:
        with pg_conn.cursor() as cur:
            for tbl in tables:
                cur.execute(
                    """
                    SELECT 1 FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = %s AND column_name = '_dlt_load_id';
                    """,
                    (ods_schema, tbl),
                )
                if cur.fetchone():
                    idx_name = f"ix_{tbl}_dlt_load_id"[:63]
                    cur.execute(
                        sql.SQL('CREATE INDEX IF NOT EXISTS {} ON {}.{} ("_dlt_load_id");').format(
                            sql.Identifier(idx_name),
                            sql.Identifier(ods_schema),
                            sql.Identifier(tbl),
                        )
                    )
        pg_conn.commit()
    except psycopg2.Error as exc:
        logger.warning("Rolling back ODS _dlt_load_id indexing after error (%s).", exc)
        pg_conn.rollback()
    finally:
        pg_conn.close()


def _resolve_postgres_ods_psycopg_kwargs() -> dict[str, Any]:
    scripts_dir = str(REPO_ROOT / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from runtime_secrets import get_pg_connect_kwargs, get_secret

    kw: dict[str, Any] = dict(get_pg_connect_kwargs())
    if os.getenv("ODS_POSTGRES_HOST", "").strip():
        kw["host"] = os.getenv("ODS_POSTGRES_HOST", "").strip()
    if os.getenv("ODS_POSTGRES_PORT", "").strip():
        kw["port"] = int(os.getenv("ODS_POSTGRES_PORT", "").strip())
    if os.getenv("ODS_POSTGRES_DB", "").strip():
        kw["dbname"] = os.getenv("ODS_POSTGRES_DB", "").strip()
    if os.getenv("ODS_POSTGRES_USER", "").strip():
        kw["user"] = os.getenv("ODS_POSTGRES_USER", "").strip()
    ods_pw = get_secret("ODS_POSTGRES_PASSWORD", "")
    if ods_pw:
        kw["password"] = ods_pw
    return kw


def register_sql_sis_connectors() -> None:
    """Register Banner, PeopleSoft, and Jenzabar SQL extractors on the campus router."""
    for erp in ("banner", "peoplesoft", "jenzabar"):
        register_campus_connector(erp, run_sql_sis_connector)
