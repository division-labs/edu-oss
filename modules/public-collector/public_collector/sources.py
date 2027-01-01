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
        """Fetch live public federal data using strictly allowlisted parameters.

        Args:
            cfg: Runtime configuration for the public collector.
            fetcher: HTTP GET JSON callable.
            poster: HTTP POST JSON callable.

        Returns:
            Mapping of output table names to lists of row dictionaries.
        """

    def collect(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> tuple[dict[str, list[dict[str, Any]]], str, str | None]:
        """Collect tables honoring ``cfg.mode`` with fallback to cached snapshots.

        Args:
            cfg: Runtime configuration controlling ``cached`` vs ``live`` mode.
            fetcher: HTTP GET JSON callable.
            poster: HTTP POST JSON callable.

        Returns:
            Tuple ``(tables_by_name, mode_used, warning_message)``.
        """
        if cfg.mode == "live":
            try:
                # Attempt live collection and fall back to cached data if empty.
                live_data = self.live_tables(cfg, fetcher=fetcher, poster=poster)
                # Return live tables only when every expected table is non-empty.
                if live_data and all(len(rows) > 0 for rows in live_data.values()):
                    return live_data, "live", None
                # Warn and fall back to cached tables when live API returned empty rows.
                warning = f"{self.spec(cfg).source_id}: live API returned empty payload, fell back to cached vintage."
                return self.cached_tables(cfg), "cached", warning
            except (RuntimeError, requests.RequestException, ValueError, KeyError, OSError) as exc:
                # Degrade gracefully to pinned cached fixtures on network or API error.
                warning = f"{self.spec(cfg).source_id}: live fetch unavailable ({exc}), fell back to cached vintage."
                return self.cached_tables(cfg), "cached", warning
        # Return deterministic cached snapshot when collector mode is cached.
        return self.cached_tables(cfg), "cached", None


class CensusAcsSource(PublicEnrichmentSource):
    """U.S. Census Bureau ACS 5-Year ZCTA and County socio-economic indicators."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for Census ACS 5-year estimates.

        Args:
            cfg: Runtime collector configuration containing ``acs_year``.

        Returns:
            ``PublicSourceSpec`` for the Census ACS 5-year endpoint.
        """
        # Pin ACS 5-year API endpoint and vintage tag to cfg.acs_year.
        return PublicSourceSpec(
            source_id="census_acs5",
            title="U.S. Census Bureau ACS 5-Year County & ZCTA Demographics",
            # Identify Census Bureau provider and parameterized ACS5 URL.
            provider="U.S. Census Bureau",
            endpoint_url=f"https://api.census.gov/data/{cfg.acs_year}/acs/acs5",
            vintage=f"ACS5-{cfg.acs_year}",
            tables=("acs_geo_demographics",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached Census ACS 5-year county demographic rows.

        Args:
            cfg: Runtime collector configuration used to stamp vintage metadata.

        Returns:
            Dictionary mapping ``"acs_geo_demographics"`` to cached rows.
        """
        vintage = self.spec(cfg).vintage
        # Map pinned baseline county fixtures onto the canonical ACS schema.
        return {
            "acs_geo_demographics": [
                # Build one typed county demographic dictionary per cached baseline row.
                {
                    "county_fips": row["county_fips"],
                    "zcta": row["zcta"],
                    # Include postal prefix, county name, and state code.
                    "postal_prefix": row["postal_prefix"],
                    "county_name": row["county_name"],
                    "state_code": row["state_code"],
                    # Cast economic and attainment metrics to explicit numeric types.
                    "median_household_income": int(row["median_household_income"]),
                    "pct_bachelors_plus": float(row["pct_bachelors_plus"]),
                    "gini_index": float(row["gini_index"]),
                    # Include broadband, poverty, and youth-cliff indicators.
                    "pct_broadband_access": float(row["pct_broadband_access"]),
                    "pct_poverty": float(row["pct_poverty"]),
                    "youth_pop_10_19": int(row["youth_pop_10_19"]),
                    # Include 10-year youth change, some-college adult metrics, and vintage.
                    "youth_cliff_pct_change_10yr": float(row["youth_cliff_pct_change_10yr"]),
                    "adult_scnc_pop_25_plus": int(row["adult_scnc_pop_25_plus"]),
                    # Compute adult some-college percentage and stamp data vintage.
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
        """Fetch live county-level ACS 5-year estimates from api.census.gov.

        Args:
            cfg: Runtime collector configuration with ``state_fips`` and API key.
            fetcher: HTTP GET JSON callable.
            poster: Unused HTTP POST callable.

        Returns:
            Dictionary containing the ``acs_geo_demographics`` table rows.
        """
        del poster
        spec = self.spec(cfg)
        # Format comma-separated 2-digit state FIPS filter for Census county query.
        state_clause = ",".join(s.zfill(2) for s in cfg.state_fips) if cfg.state_fips else "39"
        # Request only aggregate county socioeconomic variables allowed by policy.
        params: dict[str, str] = {
            "get": "NAME,B19013_001E,B19083_001E,B15003_001E,B15003_019E,B15003_020E,B15003_022E,B15003_023E,B15003_024E,B15003_025E,B28002_001E,B28002_004E,B17001_001E,B17001_002E,B01001_005E,B01001_006E,B01001_007E,B01001_029E,B01001_030E,B01001_031E",
            "for": "county:*",
            "in": f"state:{state_clause}",
        }
        # Attach optional Census API key when configured.
        if cfg.census_api_key:
            params["key"] = cfg.census_api_key
        # Fetch ACS matrix where row 0 contains column headers and rows 1..N are counties.
        raw = fetch_with_retry(
            spec.endpoint_url,
            # Pass allowlisted ACS variable list and county/state geography filters.
            params,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        # Return empty table when ACS response has no county rows.
        if not isinstance(raw, list) or len(raw) < 2:
            return {"acs_geo_demographics": []}
        # Build header index map and lookup table of cached baseline defaults.
        headers = [str(h) for h in raw[0]]
        idx = {h: i for i, h in enumerate(headers)}
        cached_by_fips = {r["county_fips"]: r for r in CACHED_GEO_BASE}
        # Accumulate normalized county demographic rows across ACS results.
        out: list[dict[str, Any]] = []
        for entry in raw[1:]:
            # Derive 5-digit county FIPS and retrieve cached fallback attributes.
            st_fips = str(entry[idx["state"]]).zfill(2)
            cnty_fips = str(entry[idx["county"]]).zfill(3)
            fips = f"{st_fips}{cnty_fips}"
            base = cached_by_fips.get(fips, {})
            # Aggregate educational attainment (some college vs. bachelor's or higher).
            edu_tot = max(int(entry[idx["B15003_001E"]] or 0), 1)
            edu_scnc = sum(
                # Sum B15003_019E and B15003_020E some-college categories.
                max(int(entry[idx[k]] or 0), 0)
                for k in ("B15003_019E", "B15003_020E")
                if k in idx
            )
            # Sum bachelor's, master's, professional, and doctorate counts.
            edu_ba = sum(
                max(int(entry[idx[k]] or 0), 0)
                for k in ("B15003_022E", "B15003_023E", "B15003_024E", "B15003_025E")
            )
            # Compute broadband subscription and poverty shares with zero-division guards.
            bb_tot = max(int(entry[idx["B28002_001E"]] or 0), 1)
            bb_yes = max(int(entry[idx["B28002_004E"]] or 0), 0)
            # Extract total poverty universe and population below poverty threshold.
            pov_tot = max(int(entry[idx["B17001_001E"]] or 0), 1)
            pov_yes = max(int(entry[idx["B17001_002E"]] or 0), 0)
            # Sum male and female youth cohorts aged 10-19 for enrollment pipeline context.
            youth = sum(
                max(int(entry[idx[k]] or 0), 0)
                for k in ("B01001_005E", "B01001_006E", "B01001_007E", "B01001_029E", "B01001_030E", "B01001_031E")
            )
            # Parse median household income and Gini inequality index.
            income_raw = int(entry[idx["B19013_001E"]] or 0)
            gini_raw = float(entry[idx["B19083_001E"]] or 0.0)
            # Append normalized county demographic record.
            out.append(
                {
                    "county_fips": fips,
                    "zcta": str(base.get("zcta", "")),
                    "postal_prefix": str(base.get("postal_prefix", "")),
                    # Parse county display name and postal state abbreviation.
                    "county_name": str(entry[idx["NAME"]]).split(",")[0].strip(),
                    "state_code": STATE_FIPS_TO_POSTAL.get(st_fips, str(base.get("state_code", st_fips))),
                    "median_household_income": income_raw if income_raw > 0 else int(base.get("median_household_income", 0)),
                    # Compute percentage metrics rounded to two decimals.
                    "pct_bachelors_plus": round((edu_ba / edu_tot) * 100.0, 2),
                    "gini_index": round(gini_raw, 3) if gini_raw > 0 else float(base.get("gini_index", 0.45)),
                    "pct_broadband_access": round((bb_yes / bb_tot) * 100.0, 2),
                    # Record poverty rate, youth population, and 10-year change overlay.
                    "pct_poverty": round((pov_yes / pov_tot) * 100.0, 2),
                    "youth_pop_10_19": youth,
                    "youth_cliff_pct_change_10yr": float(base.get("youth_cliff_pct_change_10yr", 0.0)),
                    # Record adult some-college-no-credential count, share, and vintage.
                    "adult_scnc_pop_25_plus": edu_scnc if edu_scnc > 0 else int(base.get("adult_scnc_pop_25_plus", 0)),
                    "pct_adult_scnc": round((edu_scnc / edu_tot) * 100.0, 2) if edu_scnc > 0 else float(base.get("pct_adult_scnc", 0.0)),
                    "data_vintage": spec.vintage,
                }
            )
        return {"acs_geo_demographics": out}


class GeoSpatialCatchmentSource(PublicEnrichmentSource):
    """TIGER/Line centroids, USDA ERS RUCA rurality, CDC SVI, campus distance, and Deck.gl GeoJSON."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for TIGERweb, USDA RUCA, and CDC SVI.

        Args:
            cfg: Runtime collector configuration.

        Returns:
            ``PublicSourceSpec`` for TIGERweb spatial centroids.
        """
        # Configure TIGERweb State_County REST layer endpoint and vintage.
        return PublicSourceSpec(
            source_id="geo_spatial_ruca_svi",
            title="TIGER/Line ZCTA & County Centroids + USDA RUCA + CDC SVI",
            # Identify Census TIGER / USDA / CDC providers and REST URL.
            provider="U.S. Census TIGER / USDA ERS / CDC ATSDR",
            endpoint_url="https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/State_County/MapServer/1/query",
            vintage="TIGER-2023-RUCA-SVI-2022",
            tables=("geo_catchment_spatial",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached geospatial catchment rows with campus distances.

        Args:
            cfg: Runtime collector configuration containing campus coordinates.

        Returns:
            Dictionary mapping ``"geo_catchment_spatial"`` to cached spatial rows.
        """
        vintage = self.spec(cfg).vintage
        rows: list[dict[str, Any]] = []
        for row in CACHED_GEO_BASE:
            # Compute haversine distance and Deck.gl GeoJSON point per county.
            lat, lon = float(row["lat"]), float(row["lon"])
            ruca = int(row["ruca_code"])
            # Build geospatial row dictionary for the cached county centroid.
            rows.append(
                {
                    "county_fips": row["county_fips"],
                    "zcta": row["zcta"],
                    # Store postal prefix, state abbreviation, and centroid coordinates.
                    "postal_prefix": row["postal_prefix"],
                    "state_code": row["state_code"],
                    "centroid_lat": lat,
                    "centroid_lon": lon,
                    # Store RUCA code, SVI percentile, and haversine miles to campus.
                    "ruca_code": ruca,
                    "svi_percentile": float(row["svi_percentile"]),
                    "miles_to_campus": haversine_miles(cfg.campus_lat, cfg.campus_lon, lat, lon),
                    # Flag rural counties (RUCA >= 4), broadband deserts, and GeoJSON point.
                    "is_rural": ruca >= 4,
                    "is_broadband_desert": float(row["pct_broadband_access"]) < 80.0,
                    # Serialize Deck.gl GeoJSON Point and stamp pinned vintage.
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
        """Fetch live county centroids from TIGERweb and overlay RUCA/SVI CSVs.

        Args:
            cfg: Runtime collector configuration with ``state_fips`` and CSV paths.
            fetcher: HTTP GET JSON callable.
            poster: Unused HTTP POST callable.

        Returns:
            Dictionary containing the ``geo_catchment_spatial`` table rows.
        """
        del poster
        spec = self.spec(cfg)
        # Query TIGERweb ArcGIS REST endpoint filtered by configured state FIPS codes.
        fips_list = [s.zfill(2) for s in cfg.state_fips] if cfg.state_fips else ["39"]
        where_clause = "STATE IN (" + ",".join(f"'{s}'" for s in fips_list) + ")"
        raw = fetch_with_retry(
            spec.endpoint_url,
            # Pass SQL-like STATE filter and request centroid attributes only.
            {
                "where": where_clause,
                # Request GEOID, state FIPS, county name, and internal point coordinates.
                "outFields": "GEOID,STATE,BASENAME,INTPTLAT,INTPTLON",
                "returnGeometry": "false",
                "f": "json",
            },
            # Enforce collector timeout and exponential-backoff retry limits.
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        # Return empty table cleanly when TIGERweb yields no GeoJSON features.
        features = raw.get("features", []) if isinstance(raw, dict) else []
        if not features:
            return {"geo_catchment_spatial": []}

        # Load optional local USDA RUCA and CDC SVI CSV overlays indexed by county FIPS.
        ruca_idx = load_csv_index(cfg.ruca_csv_path, ("county_fips", "fips", "stcnty"))
        svi_idx = load_csv_index(cfg.svi_csv_path, ("fips", "county_fips", "stcnty"))
        # Index cached county baselines by 5-digit FIPS for missing overlay fields.
        cached_by_fips = {r["county_fips"]: r for r in CACHED_GEO_BASE}
        rows: list[dict[str, Any]] = []
        for feat in features:
            # Extract 5-digit county GEOID and skip malformed feature records.
            attrs = feat.get("attributes") or {}
            fips = str(attrs.get("GEOID") or "").strip().zfill(5)
            st_fips = str(attrs.get("STATE") or fips[:2]).strip().zfill(2)
            # Ignore feature entries without a valid 5-character county GEOID.
            if not fips or len(fips) != 5:
                continue
            # Parse internal centroid coordinates and match RUCA/SVI overlays.
            lat = float(attrs.get("INTPTLAT") or 0.0)
            lon = float(attrs.get("INTPTLON") or 0.0)
            # Look up cached baseline plus optional RUCA and SVI overlay rows.
            base = cached_by_fips.get(fips, {})
            ruca_row = ruca_idx.get(fips, {})
            svi_row = svi_idx.get(fips, {})
            # Resolve RUCA urban/rural code and CDC SVI percentile with cached fallback.
            ruca_raw = ruca_row.get("ruca_code") or ruca_row.get("ruca1") or ruca_row.get("primary_ruca")
            ruca = int(float(ruca_raw)) if ruca_raw else (int(base["ruca_code"]) if "ruca_code" in base else None)
            # Resolve SVI percentile from overlay CSV or cached baseline.
            svi_raw = svi_row.get("rpl_themes") or svi_row.get("svi_percentile")
            svi = round(float(svi_raw), 4) if svi_raw else (float(base["svi_percentile"]) if "svi_percentile" in base else None)
            # Append spatial catchment row with campus distance and GeoJSON Point.
            rows.append(
                {
                    "county_fips": fips,
                    "zcta": str(base.get("zcta", "")),
                    "postal_prefix": str(base.get("postal_prefix", "")),
                    # Map state FIPS to 2-letter postal code and round centroid lat/lon.
                    "state_code": STATE_FIPS_TO_POSTAL.get(st_fips, st_fips),
                    "centroid_lat": round(lat, 6),
                    "centroid_lon": round(lon, 6),
                    # Attach RUCA rurality, SVI percentile, and haversine campus distance.
                    "ruca_code": ruca,
                    "svi_percentile": svi,
                    "miles_to_campus": haversine_miles(cfg.campus_lat, cfg.campus_lon, lat, lon),
                    # Derive rurality, broadband-desert flag, and Deck.gl GeoJSON point.
                    "is_rural": bool(ruca >= 4) if ruca is not None else False,
                    "is_broadband_desert": bool(float(base["pct_broadband_access"]) < 80.0) if "pct_broadband_access" in base else False,
                    # Serialize Deck.gl GeoJSON point and stamp source vintage.
                    "geojson_point": json.dumps({"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]}, separators=(",", ":")),
                    "data_vintage": spec.vintage,
                }
            )
        return {"geo_catchment_spatial": rows}


class ScorecardIpedsSource(PublicEnrichmentSource):
    """College Scorecard and Urban Institute Education Data Portal peer and program earnings benchmarks."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for College Scorecard IPEDS benchmarks.

        Args:
            cfg: Runtime collector configuration.

        Returns:
            ``PublicSourceSpec`` for the College Scorecard API endpoint.
        """
        # Reference College Scorecard v1 schools API endpoint and pinned vintage.
        return PublicSourceSpec(
            source_id="scorecard_ipeds",
            title="College Scorecard & Urban Institute IPEDS Peer / Program Outcomes",
            # Identify Department of Education / Urban Institute data provider.
            provider="U.S. Department of Education / Urban Institute",
            endpoint_url="https://api.data.gov/ed/collegescorecard/v1/schools.json",
            vintage="Scorecard-2024",
            tables=("scorecard_ipeds_peers", "scorecard_program_outcomes"),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached peer institution and program outcome rows.

        Args:
            cfg: Runtime collector configuration used to stamp vintage metadata.

        Returns:
            Dictionary containing cached peer institution and CIP outcome tables.
        """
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
        """Fetch live College Scorecard peer institution and CIP program outcomes.

        Args:
            cfg: Runtime collector configuration with UNITIDs, state FIPS, and API key.
            fetcher: HTTP GET JSON callable.
            poster: Unused HTTP POST callable.

        Returns:
            Dictionary containing ``scorecard_ipeds_peers`` and
            ``scorecard_program_outcomes`` tables.
        """
        del poster
        spec = self.spec(cfg)
        # Collect explicit home and peer UNITIDs when configured.
        unitids: list[str] = []
        if cfg.home_unitid:
            unitids.append(cfg.home_unitid.strip())
        # Append configured peer UNITIDs alongside home institution UNITID.
        if cfg.peer_unitids:
            unitids.extend(u.strip() for u in cfg.peer_unitids if u.strip())
        # Select strictly public institution-level outcomes and 4-digit CIP metrics.
        params: dict[str, str] = {
            "fields": (
                "id,ope6_id,school.name,school.state,school.carnegie_basic,school.ownership,"
                "latest.student.retention_rate.four_year.full_time,"
                "latest.completion.completion_rate_4yr_150nt,"
                # Include Pell grant share, median completer debt, and 10-year median earnings.
                "latest.aid.pell_grant_rate,"
                "latest.aid.median_debt.completers.overall,"
                "latest.earnings.10_yrs_after_entry.median,"
                # Include net price, in-state tuition, and 4-digit CIP program metrics.
                "latest.cost.avg_net_price.public,"
                "latest.cost.tuition.in_state,"
                "latest.programs.cip_4_digit"
            ),
            "per_page": "25",
        }
        # Filter by explicit UNITIDs, or fall back to public 4-year institutions by state.
        if unitids:
            params["id"] = ",".join(dict.fromkeys(unitids))
        else:
            # Resolve 2-letter postal codes from configured state FIPS filters.
            st_codes = [STATE_FIPS_TO_POSTAL[s.zfill(2)] for s in cfg.state_fips if s.zfill(2) in STATE_FIPS_TO_POSTAL]
            if st_codes:
                params["school.state"] = ",".join(st_codes)
                # Restrict state query to public 4-year institutions.
                params["school.ownership"] = "1"
                params["school.degrees_awarded.predominant"] = "3"
            else:
                params["id"] = ",".join(r["unitid"] for r in CACHED_PEER_INSTITUTIONS if r["is_carnegie_peer"])
        # Attach optional data.gov API key when configured.
        if cfg.scorecard_api_key:
            params["api_key"] = cfg.scorecard_api_key
        # Query Scorecard API with retry and return empty tables if results are absent.
        raw = fetch_with_retry(
            spec.endpoint_url,
            # Pass allowlisted Scorecard fields, filters, and timeout settings.
            params,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        # Extract results list and return empty tables if Scorecard returned nothing.
        results = raw.get("results", []) if isinstance(raw, dict) else []
        if not results:
            return {"scorecard_ipeds_peers": [], "scorecard_program_outcomes": []}

        # Parse institutional peer metrics and nested CIP-level program outcomes.
        peers_out: list[dict[str, Any]] = []
        programs_out: list[dict[str, Any]] = []
        home_id = cfg.home_unitid.strip()
        for item in results:
            # Skip malformed school entries lacking a Scorecard UNITID.
            uid = str(item.get("id") or "").strip()
            if not uid:
                continue
            # Map IPEDS numeric ownership code to readable institutional control label.
            ownership = int(item.get("school.ownership") or 1)
            ctrl = {1: "Public", 2: "Private Nonprofit", 3: "Private For-Profit"}.get(ownership, "Public")
            # Append institution-level Scorecard peer record.
            peers_out.append(
                {
                    "unitid": uid,
                    "opeid": str(item.get("ope6_id") or ""),
                    # Record institution identity, state, Carnegie class, and control type.
                    "institution_name": str(item.get("school.name") or ""),
                    "state_code": str(item.get("school.state") or ""),
                    "carnegie_class": f"Carnegie-{item.get('school.carnegie_basic') or 'R2'}",
                    "control_type": ctrl,
                    # Extract retention, 6-year graduation, Pell share, and median debt.
                    "retention_rate_ft": float(item.get("latest.student.retention_rate.four_year.full_time") or 0.0),
                    "grad_rate_6yr": float(item.get("latest.completion.completion_rate_4yr_150nt") or 0.0),
                    "pell_share": float(item.get("latest.aid.pell_grant_rate") or 0.0),
                    "median_debt": int(item.get("latest.aid.median_debt.completers.overall") or 0),
                    # Extract 10-year earnings, net price, in-state tuition, and peer flag.
                    "median_earnings_10yr": int(item.get("latest.earnings.10_yrs_after_entry.median") or 0),
                    "avg_net_price": int(item.get("latest.cost.avg_net_price.public") or 0),
                    "in_state_tuition": int(item.get("latest.cost.tuition.in_state") or 0),
                    # Mark peer institutions distinct from the configured home UNITID.
                    "is_carnegie_peer": uid != home_id,
                    "data_vintage": spec.vintage,
                }
            )
            # Expand nested 4-digit CIP program earnings, debt, and completions rows.
            cip_list = item.get("latest.programs.cip_4_digit") or []
            if isinstance(cip_list, list):
                for prog in cip_list:
                    # Guard against non-dict items in Scorecard's nested CIP list.
                    if not isinstance(prog, dict):
                        continue
                    # Normalize 4-digit CIP code to 6-digit dotted format (`XX.XX00`).
                    code_raw = str(prog.get("code") or "").strip()
                    if not code_raw:
                        continue
                    # Format 4-digit raw codes as XX.XX00 for canonical CIP joins.
                    cip6 = f"{code_raw[:2]}.{code_raw[2:4]}00" if len(code_raw) == 4 and "." not in code_raw else code_raw
                    # Extract credential level, 4-year median earnings, and median debt.
                    cred = prog.get("credential")
                    cred_lvl = int(nested_get(cred, "level") or 3)
                    cred_desc = str(nested_get(cred, "title") or "Degree")
                    # Prefer pooled highest 4-year median earnings before standard 4-year key.
                    earn_4yr = nested_get(prog, "earnings", "highest", "4_yr", "overall_median_earnings")
                    # Fall back to standard 4-year earnings key when highest is omitted.
                    if earn_4yr is None:
                        earn_4yr = nested_get(prog, "earnings", "4_yr", "overall_median_earnings")
                    # Prefer Stafford/Grad PLUS median debt before Parent PLUS fallback.
                    med_debt = nested_get(prog, "debt", "staff_grad_plus", "all", "eval_inst", "median")
                    if med_debt is None:
                        med_debt = nested_get(prog, "debt", "parent_plus", "all", "eval_inst", "median")
                    # Skip privacy-suppressed program records lacking earnings, debt, and awards.
                    completions = int(nested_get(prog, "counts", "ipeds_awards2") or 0)
                    if earn_4yr is None and med_debt is None and completions == 0:
                        continue
                    # Append normalized program-level earnings, debt, and completions record.
                    programs_out.append(
                        {
                            "unitid": uid,
                            "cip_code_6": cip6,
                            # Record credential metadata, earnings, debt, completions, and vintage.
                            "credential_level": cred_lvl,
                            "credential_desc": cred_desc,
                            "median_earnings_4yr": int(earn_4yr or 0),
                            # Record median debt, IPEDS award count, and data vintage.
                            "median_debt": int(med_debt or 0),
                            "completions_count": completions,
                            "data_vintage": spec.vintage,
                        }
                    )
        # Fall back to cached program outcomes if Scorecard suppressed all CIP cells.
        if not programs_out:
            programs_out = [{**r, "data_vintage": spec.vintage} for r in CACHED_PROGRAM_OUTCOMES]
        # Return both institutional peer benchmarks and CIP program outcomes.
        return {
            "scorecard_ipeds_peers": peers_out,
            "scorecard_program_outcomes": programs_out,
        }


class BlsOewsCpiSource(PublicEnrichmentSource):
    """BLS OEWS regional wages/demand mapped via NCES CIP-to-SOC crosswalk plus CPI-U deflators."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for BLS OEWS and CPI-U series.

        Args:
            cfg: Runtime collector configuration.

        Returns:
            ``PublicSourceSpec`` for the BLS Public API v2 endpoint.
        """
        # Configure BLS Public API v2 timeseries POST endpoint and vintage.
        return PublicSourceSpec(
            source_id="bls_oews_cpi",
            title="BLS OEWS CIP-to-SOC Regional Labor Demand & CPI-U Deflators",
            # Identify BLS/NCES provider and v2 timeseries endpoint URL.
            provider="U.S. Bureau of Labor Statistics / NCES",
            endpoint_url="https://api.bls.gov/publicAPI/v2/timeseries/data/",
            vintage="BLS-OEWS-2024-CPIU-2025",
            tables=("bls_oews_labor", "bls_cpi_u_deflators"),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached BLS OEWS regional labor and CPI-U deflator rows.

        Args:
            cfg: Runtime collector configuration used to stamp vintage metadata.

        Returns:
            Dictionary containing cached ``bls_oews_labor`` and
            ``bls_cpi_u_deflators`` tables.
        """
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
        """Batch-query live BLS API v2 for CPI-U deflators and statewide OEWS wages.

        Args:
            cfg: Runtime collector configuration with ``state_fips`` and ``bls_api_key``.
            fetcher: Unused HTTP GET callable.
            poster: HTTP POST JSON callable for BLS v2 timeseries queries.

        Returns:
            Dictionary containing ``bls_oews_labor`` and ``bls_cpi_u_deflators`` tables.
        """
        del fetcher
        spec = self.spec(cfg)
        state_fips = cfg.state_fips[0].zfill(2) if cfg.state_fips else "39"
        # Build statewide OEWS series IDs for employment and 25th/50th/75th wages.
        unique_socs = sorted({r["soc_code"] for r in CACHED_BLS_OEWS})
        series_map: dict[str, tuple[str, str]] = {}
        all_series: list[str] = ["CUUR0000SA0", "CIU2016100000000I"]
        for soc in unique_socs:
            # Normalize SOC code by stripping hyphens before building OEWS series IDs.
            soc6 = soc.replace("-", "").strip()
            for dtype, field_name in (
                # Request total employment (01) and p25/median/p75 annual wages (12/13/14).
                ("01", "regional_employment"),
                ("12", "p25_annual_wage"),
                # Map BLS OEWS datatype 13/14 to median and 75th percentile wages.
                ("13", "median_annual_wage"),
                ("14", "p75_annual_wage"),
            ):
                # Construct 25-character OEWS series ID and register field mapping.
                sid = f"OEUS{state_fips}000000000000{soc6}{dtype}"
                series_map[sid] = (soc, field_name)
                all_series.append(sid)

        # BLS v2 permits 50 series per POST with a registration key, or 25 unauthenticated.
        batch_size = 50 if cfg.bls_api_key else 25
        annual_cpi: dict[int, list[float]] = {}
        annual_eci: dict[int, list[float]] = {}
        # Collect statewide OEWS employment and wage quantiles by SOC code.
        oews_by_soc: dict[str, dict[str, int]] = {}
        for i in range(0, len(all_series), batch_size):
            # Submit one batch of BLS series IDs for 2018-2025.
            batch = all_series[i : i + batch_size]
            payload: dict[str, Any] = {"seriesid": batch, "startyear": "2018", "endyear": "2025"}
            if cfg.bls_api_key:
                # Attach BLS registration key to raise daily quota and batch size.
                payload["registrationkey"] = cfg.bls_api_key
            # Execute validated BLS v2 POST request with retry handling.
            raw = post_with_retry(
                spec.endpoint_url,
                # Pass batch seriesid payload and retry settings.
                payload,
                timeout=cfg.timeout_seconds,
                max_retries=cfg.max_retries,
                poster=poster,
            )
            # Extract Results.series array and classify CPI-U, ECI, and OEWS observations.
            series_list = (((raw or {}).get("Results") or {}).get("series") or []) if isinstance(raw, dict) else []
            for s in series_list:
                # Extract series ID and observation list from BLS response element.
                sid = str(s.get("seriesID") or "")
                obs_list = s.get("data") or []
                if sid == "CUUR0000SA0":
                    # Collect monthly CPI-U observations grouped by calendar year.
                    for obs in obs_list:
                        yr = int(obs.get("year") or 0)
                        val_raw = str(obs.get("value") or "").strip()
                        # Ignore sentinel "-" values and pre-2018 historical points.
                        if yr >= 2018 and val_raw not in {"", "-"}:
                            annual_cpi.setdefault(yr, []).append(float(val_raw))
                elif sid == "CIU2016100000000I":
                    # Collect quarterly Higher-Ed ECI observations grouped by year.
                    for obs in obs_list:
                        yr = int(obs.get("year") or 0)
                        val_raw = str(obs.get("value") or "").strip()
                        # Ignore sentinel "-" values and pre-2018 historical points.
                        if yr >= 2018 and val_raw not in {"", "-"}:
                            annual_eci.setdefault(yr, []).append(float(val_raw))
                elif sid in series_map and obs_list:
                    # Capture latest non-missing annual OEWS employment or wage figure.
                    soc_code, fld = series_map[sid]
                    latest = next((o for o in obs_list if str(o.get("value") or "").strip() not in {"", "-"}), None)
                    # Store rounded integer wage or employment figure by SOC code.
                    if latest is not None:
                        oews_by_soc.setdefault(soc_code, {})[fld] = round(float(latest["value"]))

        # Abort live result if CPI-U failed to return any valid observations.
        if not annual_cpi:
            return {"bls_oews_labor": [], "bls_cpi_u_deflators": []}

        # Compute annual CPI-U averages, deflator relative to latest year, and ECI YoY pct.
        base_yr = max(annual_cpi)
        base_avg = sum(annual_cpi[base_yr]) / len(annual_cpi[base_yr])
        cached_eci_by_yr = {r["calendar_year"]: r for r in CACHED_CPI_U}
        # Average quarterly Higher-Ed ECI observations per calendar year.
        eci_avg_by_yr = {yr: round(sum(v) / len(v), 2) for yr, v in annual_eci.items() if v}
        cpi_rows: list[dict[str, Any]] = []
        for yr, vals in sorted(annual_cpi.items()):
            # Compute Higher-Ed ECI index and year-over-year percentage change.
            eci_val = eci_avg_by_yr.get(yr, float(cached_eci_by_yr.get(yr, {}).get("higher_ed_eci_index", 0.0)))
            prev_eci = eci_avg_by_yr.get(yr - 1)
            # Compute ECI YoY growth when prior year exists; else fall back to cached value.
            eci_yoy = (
                round(((eci_val - prev_eci) / prev_eci) * 100.0, 2)
                if prev_eci and prev_eci > 0
                else float(cached_eci_by_yr.get(yr, {}).get("higher_ed_eci_yoy_pct", 0.0))
            )
            # Emit normalized annual CPI-U and Higher-Ed ECI deflator row.
            cpi_rows.append(
                {
                    "calendar_year": yr,
                    "cpi_u_annual_avg": round(sum(vals) / len(vals), 3),
                    "cpi_deflator": round(base_avg / (sum(vals) / len(vals)), 4),
                    # Attach Higher-Ed Employment Cost Index level, YoY pct, and vintage.
                    "higher_ed_eci_index": eci_val,
                    "higher_ed_eci_yoy_pct": eci_yoy,
                    "data_vintage": spec.vintage,
                }
            )
        # Overlay live OEWS employment/wage updates onto the CIP-to-SOC crosswalk.
        oews_rows = [
            {**base, **oews_by_soc.get(base["soc_code"], {}), "data_vintage": spec.vintage}
            for base in CACHED_BLS_OEWS
        ]
        return {"bls_oews_labor": oews_rows, "bls_cpi_u_deflators": cpi_rows}


class NcesCcdFeederSource(PublicEnrichmentSource):
    """NCES Common Core of Data feeder high-school enrollments, graduation estimates, Title I, and FRL."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for Urban Institute NCES CCD directory.

        Args:
            cfg: Runtime collector configuration containing ``ccd_year``.

        Returns:
            ``PublicSourceSpec`` for the NCES CCD directory endpoint.
        """
        # Pin Urban Institute CCD directory API URL to cfg.ccd_year.
        return PublicSourceSpec(
            source_id="nces_ccd_feeders",
            title="NCES Common Core of Data (CCD) Feeder High Schools",
            # Identify NCES / Urban Institute provider and directory endpoint URL.
            provider="NCES / Urban Institute Education Data Portal",
            endpoint_url=f"https://educationdata.urban.org/api/v1/schools/ccd/directory/{cfg.ccd_year}/",
            vintage=f"CCD-{cfg.ccd_year}",
            tables=("nces_ccd_feeder_schools",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached NCES CCD feeder high-school rows."""
        vintage = self.spec(cfg).vintage
        return {"nces_ccd_feeder_schools": [{**r, "data_vintage": vintage} for r in CACHED_CCD_FEEDERS]}

    def live_tables(
        self,
        cfg: PublicCollectorConfig,
        *,
        fetcher: FetchJsonFn = default_fetch_json,
        poster: PostJsonFn = default_post_json,
    ) -> dict[str, list[dict[str, Any]]]:
        """Paginate live Urban Institute CCD high schools for configured states.

        Args:
            cfg: Runtime collector configuration with ``state_fips`` and CEEB CSV path.
            fetcher: HTTP GET JSON callable.
            poster: Unused HTTP POST callable.

        Returns:
            Dictionary containing the ``nces_ccd_feeder_schools`` table rows.
        """
        del poster
        spec = self.spec(cfg)
        # Load optional CEEB-to-NCES crosswalk overlay and deduplication tracking.
        ceeb_idx = load_csv_index(cfg.ceeb_nces_csv_path, ("nces_school_id", "ncessch"))
        cached_ceeb_by_nces = {r["nces_school_id"]: r["high_school_ceeb"] for r in CACHED_CCD_FEEDERS}
        # Normalize configured state FIPS list and prepare row accumulator.
        state_list = [s.zfill(2) for s in cfg.state_fips] if cfg.state_fips else ["39"]
        rows: list[dict[str, Any]] = []
        seen_ceeb: set[str] = set()

        for st_fips in state_list:
            # Resolve 2-letter postal state code and paginate up to max_ccd_pages.
            st_postal = STATE_FIPS_TO_POSTAL.get(st_fips, st_fips)
            for page in range(1, cfg.max_ccd_pages + 1):
                # Query secondary schools (school_level=3) page by page per state.
                raw = fetch_with_retry(
                    spec.endpoint_url,
                    # Filter by numeric state FIPS, high-school level, and page index.
                    {"fips": str(int(st_fips)), "school_level": "3", "page": str(page)},
                    timeout=cfg.timeout_seconds,
                    max_retries=cfg.max_retries,
                    fetcher=fetcher,
                )
                # Stop paging this state when Urban Institute returns an empty page.
                results = raw.get("results", []) if isinstance(raw, dict) else []
                if not results:
                    break
                for item in results:
                    # Skip schools lacking a valid NCES identifier.
                    nces_id = str(item.get("ncessch") or "").strip()
                    if not nces_id:
                        continue
                    # Resolve CEEB code from overlay, cached crosswalk, or NCES fallback.
                    ceeb_row = ceeb_idx.get(nces_id, {})
                    ceeb = (
                        # Prefer campus CEEB crosswalk before falling back to NCES suffix.
                        ceeb_row.get("high_school_ceeb")
                        or ceeb_row.get("ceeb")
                        or cached_ceeb_by_nces.get(nces_id)
                        or f"NCES-{nces_id[-6:]}"
                    )
                    # Disambiguate colliding fallback CEEB keys using full NCES ID.
                    if ceeb in seen_ceeb:
                        ceeb = f"NCES-{nces_id}"
                    seen_ceeb.add(ceeb)
                    # Compute FRL share with non-negative bounds and zero-division guard.
                    enr = max(int(item.get("enrollment") or 0), 0)
                    frl_cnt = item.get("free_or_reduced_price_lunch")
                    pct_frl = (
                        # Divide FRL student count by total enrollment when valid.
                        round((float(frl_cnt) / max(enr, 1)) * 100.0, 2)
                        if isinstance(frl_cnt, (int, float)) and frl_cnt >= 0 and enr > 0
                        else 0.0
                    )
                    # Zero-pad 5-digit county FIPS code when numeric.
                    cnty_raw = str(item.get("county_code") or "").strip()
                    cnty_fips = cnty_raw.zfill(5) if cnty_raw.isdigit() else ""
                    # NCES Title I statuses 1..5 denote eligible/participating schools.
                    title_i_val = item.get("title_i_status")
                    is_title_i = bool(isinstance(title_i_val, int) and title_i_val in {1, 2, 3, 4, 5})
                    # Append normalized feeder high-school record.
                    rows.append(
                        {
                            "high_school_ceeb": ceeb,
                            "nces_school_id": nces_id,
                            # Record school identity, state, and normalized county FIPS.
                            "school_name": str(item.get("school_name") or "").strip(),
                            "state_code": st_postal,
                            "county_fips": cnty_fips,
                            # Estimate graduating seniors as ~24% of grades 9-12 enrollment.
                            "enrollment_g9_g12": enr,
                            "graduating_seniors_est": max(round(enr * 0.24), 0),
                            # Record Title I eligibility, FRL percentage, and vintage.
                            "is_title_i": is_title_i,
                            "pct_frl": pct_frl,
                            "data_vintage": spec.vintage,
                        }
                    )
                # Stop paginating this state once Urban Institute returns no next cursor.
                if not raw.get("next"):
                    break
        return {"nces_ccd_feeder_schools": rows}


class StateHigherEdBenchmarksSource(PublicEnrichmentSource):
    """State-level FVT/GE HS-grad earnings (ACS B20004_003E), HHS 150% FPL, Max Pell, and WICHE cliff."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for state-level FVT/GE and WICHE benchmarks.

        Args:
            cfg: Runtime collector configuration containing ``acs_year``.

        Returns:
            ``PublicSourceSpec`` for state higher-ed benchmark tables.
        """
        # Anchor ACS endpoint to cfg.acs_year and combine with 2025 HHS thresholds.
        return PublicSourceSpec(
            source_id="state_higher_ed_benchmarks",
            title="State FVT/GE HS-Grad Earnings, HHS Poverty, Max Pell & WICHE Projections",
            # Identify Census ACS / HHS / FSA / WICHE sources and ACS endpoint URL.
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
        """Merge HHS poverty threshold, Max Pell, and WICHE projections into one row.

        Args:
            st_fips: Two-digit state FIPS code.
            st_code: Two-letter postal state abbreviation.
            hs_earnings: Median earnings for state high-school graduates.
            wiche_row: Optional WICHE projection CSV row for this state.
            cached_row: Pinned cached baseline dictionary for fallback fields.
            vintage: Data vintage label stamped on the output row.

        Returns:
            Normalized state higher-ed statutory benchmark dictionary.
        """
        # Look up state-specific HHS poverty level (AK/HI differ from contiguous 48).
        fpl = HHS_FPL_SINGLE_2025.get(st_code, HHS_FPL_SINGLE_2025["DEFAULT"])
        w_base = int(float(wiche_row["hs_grads_base_yr"])) if wiche_row.get("hs_grads_base_yr") else int(cached_row.get("wiche_hs_grads_base_yr", 0))
        w_proj = int(float(wiche_row["hs_grads_proj_10yr"])) if wiche_row.get("hs_grads_proj_10yr") else int(cached_row.get("wiche_hs_grads_proj_10yr", 0))
        # Compute 10-year WICHE high-school graduate percentage change when available.
        w_pct = (
            round(((w_proj - w_base) / w_base) * 100.0, 2)
            if w_base > 0 and w_proj > 0
            else float(cached_row.get("wiche_hs_grads_pct_change_10yr", 0.0))
        )
        # Return normalized state higher-ed statutory benchmark row.
        return {
            "state_fips": st_fips,
            "state_code": st_code,
            "hs_grad_median_earnings": hs_earnings,
            # Compute FVT discretionary earnings threshold as 150% of single FPL.
            "hhs_fpl_single_usd": fpl,
            "fvt_discretionary_threshold_usd": round(fpl * 1.5),
            "federal_max_pell_award_usd": FEDERAL_MAX_PELL_2025,
            # Attach WICHE base/projected graduate counts, pct change, and vintage.
            "wiche_hs_grads_base_yr": w_base,
            "wiche_hs_grads_proj_10yr": w_proj,
            "wiche_hs_grads_pct_change_10yr": w_pct,
            "data_vintage": vintage,
        }

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached state-level higher-ed benchmark rows.

        Args:
            cfg: Runtime collector configuration with optional ``wiche_csv_path``.

        Returns:
            Dictionary containing cached ``state_higher_ed_benchmarks`` rows.
        """
        vintage = self.spec(cfg).vintage
        # Overlay optional campus-supplied WICHE CSV projections onto cached baselines.
        wiche_idx = load_csv_index(cfg.wiche_csv_path, ("state_code", "state", "state_fips"))
        return {
            "state_higher_ed_benchmarks": [
                # Build row per cached state with optional WICHE overlay match.
                self._build_state_row(
                    r["state_fips"],
                    r["state_code"],
                    int(r["hs_grad_median_earnings"]),
                    # Match WICHE overlay by state postal code or 2-digit state FIPS.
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
        """Fetch live state HS-grad median earnings (ACS B20004_003E) and merge thresholds.

        Args:
            cfg: Runtime collector configuration with ``state_fips`` and WICHE CSV path.
            fetcher: HTTP GET JSON callable.
            poster: Unused HTTP POST callable.

        Returns:
            Dictionary containing the ``state_higher_ed_benchmarks`` table rows.
        """
        del poster
        spec = self.spec(cfg)
        # Build state FIPS filter (or wildcard "*") and request ACS variable B20004_003E.
        state_clause = ",".join(s.zfill(2) for s in cfg.state_fips) if cfg.state_fips else "*"
        params: dict[str, str] = {"get": "NAME,B20004_003E", "for": f"state:{state_clause}"}
        # Attach optional Census API key when configured.
        if cfg.census_api_key:
            params["key"] = cfg.census_api_key
        # Query Census ACS API with retry handling.
        raw = fetch_with_retry(
            spec.endpoint_url,
            # Pass state filter and B20004_003E variable query params.
            params,
            timeout=cfg.timeout_seconds,
            max_retries=cfg.max_retries,
            fetcher=fetcher,
        )
        # Return empty table if ACS response contains no data rows.
        if not isinstance(raw, list) or len(raw) < 2:
            return {"state_higher_ed_benchmarks": []}
        headers = [str(h) for h in raw[0]]
        idx = {h: i for i, h in enumerate(headers)}
        # Index cached state defaults and optional WICHE graduate projections.
        cached_by_fips = {r["state_fips"]: r for r in CACHED_STATE_BENCHMARKS}
        wiche_idx = load_csv_index(cfg.wiche_csv_path, ("state_code", "state", "state_fips"))
        rows: list[dict[str, Any]] = []
        for entry in raw[1:]:
            # Parse state FIPS, postal code, and HS-graduate earnings with fallback.
            st_fips = str(entry[idx["state"]]).zfill(2)
            st_code = STATE_FIPS_TO_POSTAL.get(st_fips, st_fips)
            hs_earn = int(entry[idx["B20004_003E"]] or 0)
            cached_row = cached_by_fips.get(st_fips, {})
            # Build combined state benchmark record including HHS FPL and WICHE data.
            wiche_row = wiche_idx.get(st_code, wiche_idx.get(st_fips, {}))
            rows.append(
                # Fall back to cached HS-grad earnings or $35k default when Census omits value.
                self._build_state_row(
                    st_fips,
                    st_code,
                    hs_earn if hs_earn > 0 else int(cached_row.get("hs_grad_median_earnings", 35000)),
                    # Pass matched WICHE overlay, cached fallback row, and data vintage.
                    wiche_row,
                    cached_row,
                    spec.vintage,
                )
            )
        return {"state_higher_ed_benchmarks": rows}


class CensusBatchGeocoderSource(PublicEnrichmentSource):
    """Deduplicated ``address_hash`` -> Census Tract / Lat / Lon cache via official Census Batch Geocoder."""

    def spec(self, cfg: PublicCollectorConfig) -> PublicSourceSpec:
        """Return source specification for Census Batch Geocoder cache.

        Args:
            cfg: Runtime collector configuration.

        Returns:
            ``PublicSourceSpec`` for the Census Batch Geocoder endpoint.
        """
        # Reference official Census geographies/addressbatch endpoint.
        return PublicSourceSpec(
            source_id="census_batch_geocoder",
            title="Official U.S. Census Batch Geocoder (De-Identified address_hash Cache)",
            # Identify Census Bureau provider and batch geocoder endpoint URL.
            provider="U.S. Census Bureau",
            endpoint_url=CENSUS_BATCH_GEOCODER_URL,
            vintage="CensusGeocoder-Current",
            tables=("census_geocoded_addresses",),
        )

    def cached_tables(self, cfg: PublicCollectorConfig) -> dict[str, list[dict[str, Any]]]:
        """Return pinned cached de-identified geocoded address rows.

        Args:
            cfg: Runtime collector configuration containing campus coordinates.

        Returns:
            Dictionary containing cached ``census_geocoded_addresses`` rows.
        """
        vintage = self.spec(cfg).vintage
        rows: list[dict[str, Any]] = []
        for row in CACHED_GEO_BASE:
            # Derive deterministic address_hash from synthetic county/state/ZIP tuple.
            lat, lon = float(row["lat"]), float(row["lon"])
            addr_hash = normalize_address_hash(
                # Pass empty street with synthetic county/state/postal components.
                "",
                row["county_fips"],
                row["state_code"],
                row["postal_prefix"],
            )
            # Assign synthetic 6-digit Census tract for cached baseline rows.
            tract = "000100"
            # Emit synthetic EXACT_STREET geocoded cache entry with campus distance.
            rows.append(
                {
                    "address_hash": addr_hash,
                    "match_status": "Match",
                    "match_type": "Exact",
                    # Record exact precision, fallback ZIP, and matched coordinates.
                    "geocode_precision": "EXACT_STREET",
                    "postal_code_5": str(row["zcta"]),
                    "matched_lat": lat,
                    "matched_lon": lon,
                    # Record FIPS codes, synthetic tract, and 11-digit GEOID tract.
                    "state_fips": row["county_fips"][:2],
                    "county_fips": row["county_fips"],
                    "census_tract": tract,
                    "census_block_group": "1",
                    # Assemble 11-digit GEOID tract from 5-digit county and 6-digit tract.
                    "geoid_tract_11": f"{row['county_fips']}{tract}",
                    # Record campus haversine distance, GeoJSON point, and vintage.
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
        """Batch-geocode de-identified addresses from ``cfg.geocode_input_csv_path``.

        Args:
            cfg: Runtime collector configuration with optional ``geocode_input_csv_path``.
            fetcher: Unused HTTP GET callable.
            poster: Unused HTTP POST callable.

        Returns:
            Dictionary containing ``census_geocoded_addresses`` rows.
        """
        del fetcher, poster
        # Fall back to cached synthetic cache when no geocoder CSV input is provided.
        records = load_deidentified_address_csv(cfg.geocode_input_csv_path)
        if not records:
            return self.cached_tables(cfg)
        # Execute de-identified Census batch geocoding and return keyed rows.
        rows = geocode_address_batches(
            records,
            # Pass campus origin coordinates and HTTP timeout per batch.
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
