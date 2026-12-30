"""Declarative L1_Public enrichment sources (ACS 5-yr, Spatial/RUCA/SVI, Scorecard/IPEDS, BLS OEWS/CPI, NCES CCD)."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

import requests

from public_collector.contracts import PublicCollectorConfig, PublicSourceSpec
from public_collector.fixtures import (
    CACHED_BLS_OEWS,
    CACHED_CCD_FEEDERS,
    CACHED_CPI_U,
    CACHED_GEO_BASE,
    CACHED_PEER_INSTITUTIONS,
    CACHED_PROGRAM_OUTCOMES,
    CACHED_STATE_BENCHMARKS,
    FEDERAL_MAX_PELL_2025,
    HHS_FPL_SINGLE_2025,
)
from public_collector.geocoder import (
    CENSUS_BATCH_GEOCODER_URL,
    geocode_address_batches,
    load_deidentified_address_csv,
    normalize_address_hash,
)
from public_collector.http_client import (
    STATE_FIPS_TO_POSTAL,
    FetchJsonFn,
    PostJsonFn,
    default_fetch_json,
    default_post_json,
    fetch_with_retry,
    haversine_miles,
    load_csv_index,
    nested_get,
    post_with_retry,
)


class PublicEnrichmentSource(ABC):
    """Abstract base class for every declarative L1_Public enrichment source."""

    @abstractmethod
    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source metadata, endpoint URL, vintage, and output table names."""

    @abstractmethod
    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return deterministic vintage-pinned cached snapshot tables for air-gapped and demo deployments."""

    @abstractmethod
    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        """Fetch live public federal data using strictly allowlisted geography/institution/CIP parameters."""

    def collect(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> tuple[dict[str, list[dict[str, Any]]], str, str | None]:
        """Collect tables honoring ``cfg.mode`` with graceful fallback to cached snapshots on live failure."""
        if cfg.mode == "live":
            try:
                live_data = self.live_tables(cfg, fetcher=fetcher, poster=poster)
                if live_data and all(len(rows) > 0 for rows in live_data.values()):
                    return live_data, "live", None
                warning = f"{self.spec(cfg).source_id}: live API returned empty payload, fell back to cached vintage."
                return self.cached_tables(cfg), "cached", warning
            except (RuntimeError, requests.RequestException, ValueError, KeyError, OSError) as exc:
                warning = f"{self.spec(cfg).source_id}: live fetch unavailable ({exc}), fell back to cached vintage."
                return self.cached_tables(cfg), "cached", warning
        return self.cached_tables(cfg), "cached", None


class CensusAcsSource(PublicEnrichmentSource):
    """U.S. Census Bureau ACS 5-Year ZCTA and County socio-economic indicators."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="census_acs5",
            title="U.S. Census Bureau ACS 5-Year County & ZCTA Demographics",
            provider="U.S. Census Bureau",
            endpoint_url=f"https://api.census.gov/data/{cfg.acs_year}/acs/acs5",
            vintage=f"ACS5-{cfg.acs_year}",
            tables=("acs_geo_demographics",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        return {
            "acs_geo_demographics": [
                {
                    "county_fips": row["county_fips"],
                    "zcta": row["zcta"],
                    "postal_prefix": row["postal_prefix"],
                    "county_name": row["county_name"],
                    "state_code": row["state_code"],
                    "median_household_income": int(row["median_household_income"]),
                    "pct_bachelors_plus": float(row["pct_bachelors_plus"]),
                    "gini_index": float(row["gini_index"]),
                    "pct_broadband_access": float(row["pct_broadband_access"]),
                    "pct_poverty": float(row["pct_poverty"]),
                    "youth_pop_10_19": int(row["youth_pop_10_19"]),
                    "youth_cliff_pct_change_10yr": float(row["youth_cliff_pct_change_10yr"]),
                    "adult_scnc_pop_25_plus": int(row["adult_scnc_pop_25_plus"]),
                    "pct_adult_scnc": float(row["pct_adult_scnc"]),
                    "data_vintage": vintage,
                }
                for row in CACHED_GEO_BASE
            ]
        }

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        del poster
        spec = self.spec(cfg)
        state_clause = ",".join(s.zfill(2) for s in cfg.state_fips) if cfg.state_fips else "39"
        params: dict[str, str] = {
            "get": "NAME,B19013_001E,B19083_001E,B15003_001E,B15003_019E,B15003_020E,B15003_022E,B15003_023E,B15003_024E,B15003_025E,B28002_001E,B28002_004E,B17001_001E,B17001_002E,B01001_005E,B01001_006E,B01001_007E,B01001_029E,B01001_030E,B01001_031E",
            "for": "county:*",
            "in": f"state:{state_clause}",
        }
        if cfg.census_api_key:
            params["key"] = cfg.census_api_key
        raw = fetch_with_retry(
            spec.endpoint_url,
            params,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        if not isinstance(raw, list) or len(raw) < 2:
            return {"acs_geo_demographics": []}
        headers = [str(h) for h in raw[0]]
        idx = {h: i for i, h in enumerate(headers)}
        cached_by_fips = {r["county_fips"]: r for r in CACHED_GEO_BASE}
        out: list[dict[str, Any]] = []
        for entry in raw[1:]:
            st_fips = str(entry[idx["state"]]).zfill(2)
            cnty_fips = str(entry[idx["county"]]).zfill(3)
            fips = f"{st_fips}{cnty_fips}"
            base = cached_by_fips.get(fips, {})
            edu_tot = max(int(entry[idx["B15003_001E"]] or 0), 1)
            edu_scnc = sum(
                max(int(entry[idx[k]] or 0), 0)
                for k in ("B15003_019E", "B15003_020E")
                if k in idx
            )
            edu_ba = sum(
                max(int(entry[idx[k]] or 0), 0)
                for k in ("B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E")
            )
            bb_tot = max(int(entry[idx["B28002_001E"]] or 0), 1)
            bb_yes = max(int(entry[idx["B28002_004E"]] or 0), 0)
            pov_tot = max(int(entry[idx["B17001_001E"]] or 0), 1)
            pov_yes = max(int(entry[idx["B17001_002E"]] or 0), 0)
            youth = sum(
                max(int(entry[idx[k]] or 0), 0)
                for k in ("B01001_005E", "B01001_006E", "B01001_007E", "B01001_029E", "B01001_030E", "B01001_031E")
            )
            income_raw = int(entry[idx["B19013_001E"]] or 0)
            gini_raw = float(entry[idx["B19083_001E"]] or 0.0)
            out.append(
                {
                    "county_fips": fips,
                    "zcta": str(base.get("zcta", "")),
                    "postal_prefix": str(base.get("postal_prefix", "")),
                    "county_name": str(entry[idx["NAME"]]).split(",")[0].strip(),
                    "state_code": STATE_FIPS_TO_POSTAL.get(st_fips, str(base.get("state_code", st_fips))),
                    "median_household_income": income_raw if income_raw > 0 else int(base.get("median_household_income", 0)),
                    "pct_bachelors_plus": round((edu_ba / edu_tot) * 100.0, 2),
                    "gini_index": round(gini_raw, 3) if gini_raw > 0 else float(base.get("gini_index", 0.45)),
                    "pct_broadband_access": round((bb_yes / bb_tot) * 100.0, 2),
                    "pct_poverty": round((pov_yes / pov_tot) * 100.0, 2),
                    "youth_pop_10_19": youth,
                    "youth_cliff_pct_change_10yr": float(base.get("youth_cliff_pct_change_10yr", 0.0)),
                    "adult_scnc_pop_25_plus": edu_scnc if edu_scnc > 0 else int(base.get("adult_scnc_pop_25_plus", 0)),
                    "pct_adult_scnc": round((edu_scnc / edu_tot) * 100.0, 2) if edu_scnc > 0 else float(base.get("pct_adult_scnc", 0.0)),
                    "data_vintage": spec.vintage,
                }
            )
        return {"acs_geo_demographics": out}


class GeoSpatialCatchmentSource(PublicEnrichmentSource):
    """TIGER/Line centroids, USDA ERS RUCA rurality, CDC SVI, campus distance, and Deck.gl GeoJSON."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="geo_spatial_ruca_svi",
            title="TIGER/Line ZCTA & County Centroids + USDA RUCA + CDC SVI",
            provider="U.S. Census TIGER / USDA ERS / CDC ATSDR",
            endpoint_url="https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query",
            vintage="TIGER-2023-RUCA-SVI-2022",
            tables=("geo_catchment_spatial",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        rows: list[dict[str, Any]] = []
        for row in CACHED_GEO_BASE:
            lat, lon = float(row["lat"]), float(row["lon"])
            ruca = int(row["ruca_code"])
            rows.append(
                {
                    "county_fips": row["county_fips"],
                    "zcta": row["zcta"],
                    "postal_prefix": row["postal_prefix"],
                    "state_code": row["state_code"],
                    "centroid_lat": lat,
                    "centroid_lon": lon,
                    "ruca_code": ruca,
                    "svi_percentile": float(row["svi_percentile"]),
                    "miles_to_campus": haversine_miles(cfg.campus_lat, cfg.campus_lon, lat, lon),
                    "is_rural": ruca >= 4,
                    "is_broadband_desert": float(row["pct_broadband_access"]) < 80.0,
                    "geojson_point": json.dumps({"type": "Point", "coordinates": [lon, lat]}, separators=(",", ":")),
                    "data_vintage": vintage,
                }
            )
        return {"geo_catchment_spatial": rows}

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        """Fetch live county centroids from U.S. Census TIGERweb and overlay optional USDA RUCA / CDC SVI CSVs."""
        del poster
        spec = self.spec(cfg)
        fips_list = [s.zfill(2) for s in cfg.state_fips] if cfg.state_fips else ["39"]
        where_clause = "STATE IN (" + ",".join(f"'{s}'" for s in fips_list) + ")"
        raw = fetch_with_retry(
            spec.endpoint_url,
            {
                "where": where_clause,
                "outFields": "GEOID,STATE,BASENAME,INTPTLAT,INTPTLON",
                "returnGeometry": "false",
                "f": "json",
            },
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        features = raw.get("features", []) if isinstance(raw, dict) else []
        if not features:
            return {"geo_catchment_spatial": []}

        ruca_idx = load_csv_index(cfg.ruca_csv_path, ("county_fips", "fips", "stcnty"))
        svi_idx = load_csv_index(cfg.svi_csv_path, ("fips", "county_fips", "stcnty"))
        cached_by_fips = {r["county_fips"]: r for r in CACHED_GEO_BASE}
        rows: list[dict[str, Any]] = []
        for feat in features:
            attrs = feat.get("attributes") or {}
            fips = str(attrs.get("GEOID") or "").strip().zfill(5)
            st_fips = str(attrs.get("STATE") or fips[:2]).strip().zfill(2)
            if not fips or len(fips) != 5:
                continue
            lat = float(attrs.get("INTPTLAT") or 0.0)
            lon = float(attrs.get("INTPTLON") or 0.0)
            base = cached_by_fips.get(fips, {})
            ruca_row = ruca_idx.get(fips, {})
            svi_row = svi_idx.get(fips, {})
            ruca_raw = ruca_row.get("ruca_code") or ruca_row.get("ruca1") or ruca_row.get("primary_ruca")
            ruca = int(float(ruca_raw)) if ruca_raw else (int(base["ruca_code"]) if "ruca_code" in base else None)
            svi_raw = svi_row.get("rpl_themes") or svi_row.get("svi_percentile")
            svi = round(float(svi_raw), 4) if svi_raw else (float(base["svi_percentile"]) if "svi_percentile" in base else None)
            rows.append(
                {
                    "county_fips": fips,
                    "zcta": str(base.get("zcta", "")),
                    "postal_prefix": str(base.get("postal_prefix", "")),
                    "state_code": STATE_FIPS_TO_POSTAL.get(st_fips, st_fips),
                    "centroid_lat": round(lat, 6),
                    "centroid_lon": round(lon, 6),
                    "ruca_code": ruca,
                    "svi_percentile": svi,
                    "miles_to_campus": haversine_miles(cfg.campus_lat, cfg.campus_lon, lat, lon),
                    "is_rural": bool(ruca >= 4) if ruca is not None else False,
                    "is_broadband_desert": bool(float(base["pct_broadband_access"]) < 80.0) if "pct_broadband_access" in base else False,
                    "geojson_point": json.dumps({"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]}, separators=(",", ":")),
                    "data_vintage": spec.vintage,
                }
            )
        return {"geo_catchment_spatial": rows}


class ScorecardIpedsSource(PublicEnrichmentSource):
    """College Scorecard and Urban Institute Education Data Portal peer and program earnings benchmarks."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="scorecard_ipeds",
            title="College Scorecard & Urban Institute IPEDS Peer / Program Outcomes",
            provider="U.S. Department of Education / Urban Institute",
            endpoint_url="https://api.data.gov/ed/collegescorecard/v1/schools.json",
            vintage="Scorecard-2024",
            tables=("scorecard_ipeds_peers", "scorecard_program_outcomes"),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        return {
            "scorecard_ipeds_peers": [{**r, "data_vintage": vintage} for r in CACHED_PEER_INSTITUTIONS],
            "scorecard_program_outcomes": [{**r, "data_vintage": vintage} for r in CACHED_PROGRAM_OUTCOMES],
        }

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        del poster
        spec = self.spec(cfg)
        unitids: list[str] = []
        if cfg.home_unitid:
            unitids.append(cfg.home_unitid.strip())
        if cfg.peer_unitids:
            unitids.extend(u.strip() for u in cfg.peer_unitids if u.strip())
        params: dict[str, str] = {
            "fields": (
                "id,ope6_id,school.name,school.state,school.carnegie_basic,school.ownership,"
                "latest.student.retention_rate.four_year.full_time,"
                "latest.completion.completion_rate_4yr_150nt,"
                "latest.aid.pell_grant_rate,"
                "latest.aid.median_debt.completers.overall,"
                "latest.earnings.10_yrs_after_entry.median,"
                "latest.cost.avg_net_price.public,"
                "latest.cost.tuition.in_state,"
                "latest.programs.cip_4_digit"
            ),
            "per_page": "25",
        }
        if unitids:
            params["id"] = ",".join(dict.fromkeys(unitids))
        else:
            st_codes = [STATE_FIPS_TO_POSTAL[s.zfill(2)] for s in cfg.state_fips if s.zfill(2) in STATE_FIPS_TO_POSTAL]
            if st_codes:
                params["school.state"] = ",".join(st_codes)
                params["school.ownership"] = "1"
                params["school.degrees_awarded.predominant"] = "3"
            else:
                params["id"] = ",".join(r["unitid"] for r in CACHED_PEER_INSTITUTIONS if r["is_carnegie_peer"])
        if cfg.scorecard_api_key:
            params["api_key"] = cfg.scorecard_api_key
        raw = fetch_with_retry(
            spec.endpoint_url,
            params,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        results = raw.get("results", []) if isinstance(raw, dict) else []
        if not results:
            return {"scorecard_ipeds_peers": [], "scorecard_program_outcomes": []}

        peers_out: list[dict[str, Any]] = []
        programs_out: list[dict[str, Any]] = []
        home_id = cfg.home_unitid.strip()
        for item in results:
            uid = str(item.get("id") or "").strip()
            if not uid:
                continue
            ownership = int(item.get("school.ownership") or 1)
            ctrl = {1: "Public", 2: "Private Nonprofit", 3: "Private For-Profit"}.get(ownership, "Public")
            peers_out.append(
                {
                    "unitid": uid,
                    "opeid": str(item.get("ope6_id") or ""),
                    "institution_name": str(item.get("school.name") or ""),
                    "state_code": str(item.get("school.state") or ""),
                    "carnegie_class": f"Carnegie-{item.get('school.carnegie_basic') or 'R2'}",
                    "control_type": ctrl,
                    "retention_rate_ft": float(item.get("latest.student.retention_rate.four_year.full_time") or 0.0),
                    "grad_rate_6yr": float(item.get("latest.completion.completion_rate_4yr_150nt") or 0.0),
                    "pell_share": float(item.get("latest.aid.pell_grant_rate") or 0.0),
                    "median_debt": int(item.get("latest.aid.median_debt.completers.overall") or 0),
                    "median_earnings_10yr": int(item.get("latest.earnings.10_yrs_after_entry.median") or 0),
                    "avg_net_price": int(item.get("latest.cost.avg_net_price.public") or 0),
                    "in_state_tuition": int(item.get("latest.cost.tuition.in_state") or 0),
                    "is_carnegie_peer": uid != home_id,
                    "data_vintage": spec.vintage,
                }
            )
            cip_list = item.get("latest.programs.cip_4_digit") or []
            if isinstance(cip_list, list):
                for prog in cip_list:
                    if not isinstance(prog, dict):
                        continue
                    code_raw = str(prog.get("code") or "").strip()
                    if not code_raw:
                        continue
                    cip6 = f"{code_raw[:2]}.{code_raw[2:4]}00" if len(code_raw) == 4 and "." not in code_raw else code_raw
                    cred = prog.get("credential")
                    cred_lvl = int(nested_get(cred, "level") or 3)
                    cred_desc = str(nested_get(cred, "title") or "Degree")
                    earn_4yr = nested_get(prog, "earnings", "highest", "4_yr", "overall_median_earnings")
                    if earn_4yr is None:
                        earn_4yr = nested_get(prog, "earnings", "4_yr", "overall_median_earnings")
                    med_debt = nested_get(prog, "debt", "staff_grad_plus", "all", "eval_inst", "median")
                    if med_debt is None:
                        med_debt = nested_get(prog, "debt", "parent_plus", "all", "eval_inst", "median")
                    completions = int(nested_get(prog, "counts", "ipeds_awards2") or 0)
                    if earn_4yr is None and med_debt is None and completions == 0:
                        continue
                    programs_out.append(
                        {
                            "unitid": uid,
                            "cip_code_6": cip6,
                            "credential_level": cred_lvl,
                            "credential_desc": cred_desc,
                            "median_earnings_4yr": int(earn_4yr or 0),
                            "median_debt": int(med_debt or 0),
                            "completions_count": completions,
                            "data_vintage": spec.vintage,
                        }
                    )
        if not programs_out:
            programs_out = [{**r, "data_vintage": spec.vintage} for r in CACHED_PROGRAM_OUTCOMES]
        return {
            "scorecard_ipeds_peers": peers_out,
            "scorecard_program_outcomes": programs_out,
        }


class BlsOewsCpiSource(PublicEnrichmentSource):
    """BLS OEWS regional wages/demand mapped via NCES CIP-to-SOC crosswalk plus CPI-U deflators."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="bls_oews_cpi",
            title="BLS OEWS CIP-to-SOC Regional Labor Demand & CPI-U Deflators",
            provider="U.S. Bureau of Labor Statistics / NCES",
            endpoint_url="https://api.bls.gov/publicAPI/v2/timeseries/data/",
            vintage="BLS-OEWS-2024-CPIU-2025",
            tables=("bls_oews_labor", "bls_cpi_u_deflators"),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        return {
            "bls_oews_labor": [{**r, "data_vintage": vintage} for r in CACHED_BLS_OEWS],
            "bls_cpi_u_deflators": [{**r, "data_vintage": vintage} for r in CACHED_CPI_U],
        }

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        """Batch-query live BLS Public API v2 for CPI-U deflators and statewide OEWS employment and wages."""
        del fetcher
        spec = self.spec(cfg)
        state_fips = cfg.state_fips[0].zfill(2) if cfg.state_fips else "39"
        unique_socs = sorted({r["soc_code"] for r in CACHED_BLS_OEWS})
        series_map: dict[str, tuple[str, str]] = {}
        all_series: list[str] = ["CUUR0000SA0", "CIU2016100000000I"]
        for soc in unique_socs:
            soc6 = soc.replace("-", "").strip()
            for dtype, field_name in (
                ("01", "regional_employment"),
                ("12", "p25_annual_wage"),
                ("13", "median_annual_wage"),
                ("14", "p75_annual_wage"),
            ):
                sid = f"OEUS{state_fips}000000000000{soc6}{dtype}"
                series_map[sid] = (soc, field_name)
                all_series.append(sid)

        batch_size = 50 if cfg.bls_api_key else 25
        annual_cpi: dict[int, list[float]] = {}
        annual_eci: dict[int, list[float]] = {}
        oews_by_soc: dict[str, dict[str, int]] = {}
        for i in range(0, len(all_series), batch_size):
            batch = all_series[i : i + batch_size]
            payload: dict[str, Any] = {"seriesid": batch, "startyear": "2018", "endyear": "2025"}
            if cfg.bls_api_key:
                payload["registrationkey"] = cfg.bls_api_key
            raw = post_with_retry(
                spec.endpoint_url,
                payload,
                timeout=cfg.timeout_seconds,
                max_retries=cfg.max_retries,
                poster=poster,
            )
            series_list = (((raw or {}).get("Results") or {}).get("series") or []) if isinstance(raw, dict) else []
            for s in series_list:
                sid = str(s.get("seriesID") or "")
                obs_list = s.get("data") or []
                if sid == "CUUR0000SA0":
                    for obs in obs_list:
                        yr = int(obs.get("year") or 0)
                        val_raw = str(obs.get("value") or "").strip()
                        if yr >= 2018 and val_raw not in {"", "-"}:
                            annual_cpi.setdefault(yr, []).append(float(val_raw))
                elif sid == "CIU2016100000000I":
                    for obs in obs_list:
                        yr = int(obs.get("year") or 0)
                        val_raw = str(obs.get("value") or "").strip()
                        if yr >= 2018 and val_raw not in {"", "-"}:
                            annual_eci.setdefault(yr, []).append(float(val_raw))
                elif sid in series_map and obs_list:
                    soc_code, fld = series_map[sid]
                    latest = next((o for o in obs_list if str(o.get("value") or "").strip() not in {"", "-"}), None)
                    if latest is not None:
                        oews_by_soc.setdefault(soc_code, {})[fld] = round(float(latest["value"]))

        if not annual_cpi:
            return {"bls_oews_labor": [], "bls_cpi_u_deflators": []}

        base_yr = max(annual_cpi)
        base_avg = sum(annual_cpi[base_yr]) / len(annual_cpi[base_yr])
        cached_eci_by_yr = {r["calendar_year"]: r for r in CACHED_CPI_U}
        eci_avg_by_yr = {yr: round(sum(v) / len(v), 2) for yr, v in annual_eci.items() if v}
        cpi_rows: list[dict[str, Any]] = []
        for yr, vals in sorted(annual_cpi.items()):
            eci_val = eci_avg_by_yr.get(yr, float(cached_eci_by_yr.get(yr, {}).get("higher_ed_eci_index", 0.0)))
            prev_eci = eci_avg_by_yr.get(yr - 1)
            eci_yoy = (
                round(((eci_val - prev_eci) / prev_eci) * 100.0, 2)
                if prev_eci and prev_eci > 0
                else float(cached_eci_by_yr.get(yr, {}).get("higher_ed_eci_yoy_pct", 0.0))
            )
            cpi_rows.append(
                {
                    "calendar_year": yr,
                    "cpi_u_annual_avg": round(sum(vals) / len(vals), 3),
                    "deflator_to_2025": round(base_avg / (sum(vals) / len(vals)), 4),
                    "higher_ed_eci_index": eci_val,
                    "higher_ed_eci_yoy_pct": eci_yoy,
                    "data_vintage": spec.vintage,
                }
            )
        oews_rows = [
            {**base, **oews_by_soc.get(base["soc_code"], {}), "data_vintage": spec.vintage}
            for base in CACHED_BLS_OEWS
        ]
        return {"bls_oews_labor": oews_rows, "bls_cpi_u_deflators": cpi_rows}


class NcesCcdFeederSource(PublicEnrichmentSource):
    """NCES Common Core of Data feeder high-school enrollments, graduation estimates, Title I, and FRL."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="nces_ccd_feeders",
            title="NCES Common Core of Data (CCD) Feeder High Schools",
            provider="NCES / Urban Institute Education Data Portal",
            endpoint_url=f"https://educationdata.urban.org/api/v1/schools/ccd/directory/{cfg.ccd_year}/",
            vintage=f"CCD-{cfg.ccd_year}",
            tables=("nces_ccd_feeder_schools",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        return {"nces_ccd_feeder_schools": [{**r, "data_vintage": vintage} for r in CACHED_CCD_FEEDERS]}

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        """Paginate live Urban Institute CCD high schools for all configured state_fips with optional CEEB crosswalk."""
        del poster
        spec = self.spec(cfg)
        ceeb_idx = load_csv_index(cfg.ceeb_nces_csv_path, ("nces_school_id", "ncessch"))
        cached_ceeb_by_nces = {r["nces_school_id"]: r["high_school_ceeb"] for r in CACHED_CCD_FEEDERS}
        state_list = [s.zfill(2) for s in cfg.state_fips] if cfg.state_fips else ["39"]
        rows: list[dict[str, Any]] = []
        seen_ceeb: set[str] = set()

        for st_fips in state_list:
            st_postal = STATE_FIPS_TO_POSTAL.get(st_fips, st_fips)
            for page in range(1, cfg.max_ccd_pages + 1):
                raw = fetch_with_retry(
                    spec.endpoint_url,
                    {"fips": str(int(st_fips)), "school_level": "3", "page": str(page)},
                    timeout=cfg.timeout_seconds,
                    max_retries=cfg.max_retries,
                    fetcher=fetcher,
                )
                results = raw.get("results", []) if isinstance(raw, dict) else []
                if not results:
                    break
                for item in results:
                    nces_id = str(item.get("ncessch") or "").strip()
                    if not nces_id:
                        continue
                    ceeb_row = ceeb_idx.get(nces_id, {})
                    ceeb = (
                        ceeb_row.get("high_school_ceeb")
                        or ceeb_row.get("ceeb")
                        or cached_ceeb_by_nces.get(nces_id)
                        or f"NCES-{nces_id[-6:]}"
                    )
                    if ceeb in seen_ceeb:
                        ceeb = f"NCES-{nces_id}"
                    seen_ceeb.add(ceeb)
                    enr = max(int(item.get("enrollment") or 0), 0)
                    frl_cnt = item.get("free_or_reduced_price_lunch")
                    pct_frl = (
                        round((float(frl_cnt) / max(enr, 1)) * 100.0, 2)
                        if isinstance(frl_cnt, (int, float)) and frl_cnt >= 0 and enr > 0
                        else 0.0
                    )
                    cnty_raw = str(item.get("county_code") or "").strip()
                    cnty_fips = cnty_raw.zfill(5) if cnty_raw.isdigit() else ""
                    title_i_val = item.get("title_i_status")
                    is_title_i = bool(isinstance(title_i_val, int) and title_i_val in {1, 2, 3, 4, 5})
                    rows.append(
                        {
                            "high_school_ceeb": ceeb,
                            "nces_school_id": nces_id,
                            "school_name": str(item.get("school_name") or "").strip(),
                            "state_code": st_postal,
                            "county_fips": cnty_fips,
                            "enrollment_g9_g12": enr,
                            "graduating_seniors_est": max(round(enr * 0.24), 0),
                            "is_title_i": is_title_i,
                            "pct_frl": pct_frl,
                            "data_vintage": spec.vintage,
                        }
                    )
                if not raw.get("next"):
                    break
        return {"nces_ccd_feeder_schools": rows}


class StateHigherEdBenchmarksSource(PublicEnrichmentSource):
    """State-level FVT/GE HS-grad earnings (ACS B20004_003E), HHS 150% FPL, Max Pell, and WICHE cliff."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="state_higher_ed_benchmarks",
            title="State FVT/GE HS-Grad Earnings, HHS Poverty, Max Pell & WICHE Projections",
            provider="U.S. Census ACS / HHS / FSA / WICHE",
            endpoint_url=f"https://api.census.gov/data/{cfg.acs_year}/acs/acs5",
            vintage=f"FVT-GE-ACS{cfg.acs_year}-HHS2025",
            tables=("state_higher_ed_benchmarks",),
        )

    @staticmethod
    def _build_state_row(
        st_fips: str,
        st_code: str,
        hs_earnings: int,
        wiche_row: dict[str, str],
        cached_row: dict[str, Any],
        vintage: str,
    ) -> dict[str, Any]:
        fpl = HHS_FPL_SINGLE_2025.get(st_code, HHS_FPL_SINGLE_2025["DEFAULT"])
        w_base = int(float(wiche_row["hs_grads_base_yr"])) if wiche_row.get("hs_grads_base_yr") else int(cached_row.get("wiche_hs_grads_base_yr", 0))
        w_proj = int(float(wiche_row["hs_grads_proj_10yr"])) if wiche_row.get("hs_grads_proj_10yr") else int(cached_row.get("wiche_hs_grads_proj_10yr", 0))
        w_pct = (
            round(((w_proj - w_base) / w_base) * 100.0, 2)
            if w_base > 0 and w_proj > 0
            else float(cached_row.get("wiche_hs_grads_pct_change_10yr", 0.0))
        )
        return {
            "state_fips": st_fips,
            "state_code": st_code,
            "hs_grad_median_earnings": hs_earnings,
            "hhs_fpl_single_usd": fpl,
            "fvt_discretionary_threshold_usd": round(fpl * 1.5),
            "federal_max_pell_award_usd": FEDERAL_MAX_PELL_2025,
            "wiche_hs_grads_base_yr": w_base,
            "wiche_hs_grads_proj_10yr": w_proj,
            "wiche_hs_grads_pct_change_10yr": w_pct,
            "data_vintage": vintage,
        }

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        wiche_idx = load_csv_index(cfg.wiche_csv_path, ("state_code", "state", "state_fips"))
        return {
            "state_higher_ed_benchmarks": [
                self._build_state_row(
                    r["state_fips"],
                    r["state_code"],
                    int(r["hs_grad_median_earnings"]),
                    wiche_idx.get(r["state_code"], wiche_idx.get(r["state_fips"], {})),
                    r,
                    vintage,
                )
                for r in CACHED_STATE_BENCHMARKS
            ]
        }

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        del poster
        spec = self.spec(cfg)
        state_clause = ",".join(s.zfill(2) for s in cfg.state_fips) if cfg.state_fips else "*"
        params: dict[str, str] = {"get": "NAME,B20004_003E", "for": f"state:{state_clause}"}
        if cfg.census_api_key:
            params["key"] = cfg.census_api_key
        raw = fetch_with_retry(
            spec.endpoint_url,
            params,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        if not isinstance(raw, list) or len(raw) < 2:
            return {"state_higher_ed_benchmarks": []}
        headers = [str(h) for h in raw[0]]
        idx = {h: i for i, h in enumerate(headers)}
        cached_by_fips = {r["state_fips"]: r for r in CACHED_STATE_BENCHMARKS}
        wiche_idx = load_csv_index(cfg.wiche_csv_path, ("state_code", "state", "state_fips"))
        rows: list[dict[str, Any]] = []
        for entry in raw[1:]:
            st_fips = str(entry[idx["state"]]).zfill(2)
            st_code = STATE_FIPS_TO_POSTAL.get(st_fips, st_fips)
            hs_earn = int(entry[idx["B20004_003E"]] or 0)
            cached_row = cached_by_fips.get(st_fips, {})
            wiche_row = wiche_idx.get(st_code, wiche_idx.get(st_fips, {}))
            rows.append(
                self._build_state_row(
                    st_fips,
                    st_code,
                    hs_earn if hs_earn > 0 else int(cached_row.get("hs_grad_median_earnings", 35000)),
                    wiche_row,
                    cached_row,
                    spec.vintage,
                )
            )
        return {"state_higher_ed_benchmarks": rows}


class CensusBatchGeocoderSource(PublicEnrichmentSource):
    """Deduplicated ``address_hash`` -> Census Tract / Lat / Lon cache via official Census Batch Geocoder."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        return PublicSourceSpec(
            source_id="census_batch_geocoder",
            title="Official U.S. Census Batch Geocoder (De-Identified address_hash Cache)",
            provider="U.S. Census Bureau",
            endpoint_url=CENSUS_BATCH_GEOCODER_URL,
            vintage="CensusGeocoder-Current",
            tables=("census_geocoded_addresses",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        vintage = self.spec(cfg).vintage
        rows: list[dict[str, Any]] = []
        for row in CACHED_GEO_BASE:
            lat, lon = float(row["lat"]), float(row["lon"])
            addr_hash = normalize_address_hash(
                "",
                row["county_fips"],
                row["state_code"],
                row["postal_prefix"],
            )
            tract = "000100"
            rows.append(
                {
                    "address_hash": addr_hash,
                    "match_status": "Match",
                    "match_type": "Exact",
                    "geocode_precision": "EXACT_STREET",
                    "postal_code_5": str(row["zcta"]),
                    "matched_lat": lat,
                    "matched_lon": lon,
                    "state_fips": row["county_fips"][:2],
                    "county_fips": row["county_fips"],
                    "census_tract": tract,
                    "census_block_group": "1",
                    "geoid_tract_11": f"{row['county_fips']}{tract}",
                    "miles_to_campus": haversine_miles(cfg.campus_lat, cfg.campus_lon, lat, lon),
                    "geojson_point": json.dumps({"type": "Point", "coordinates": [lon, lat]}, separators=(",", ":")),
                    "geocoded_vintage": vintage,
                }
            )
        return {"census_geocoded_addresses": rows}

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        del fetcher, poster
        records = load_deidentified_address_csv(cfg.geocode_input_csv_path)
        if not records:
            return self.cached_tables(cfg)
        rows = geocode_address_batches(
            records,
            campus_lat=cfg.campus_lat,
            campus_lon=cfg.campus_lon,
            timeout=cfg.timeout_seconds,
        )
        return {"census_geocoded_addresses": rows}


ALL_PUBLIC_SOURCES: tuple[PublicEnrichmentSource, ...] = (
    CensusAcsSource(),
    GeoSpatialCatchmentSource(),
    ScorecardIpedsSource(),
    BlsOewsCpiSource(),
    NcesCcdFeederSource(),
    StateHigherEdBenchmarksSource(),
    CensusBatchGeocoderSource(),
)
