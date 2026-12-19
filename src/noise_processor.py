"""Core spatial and acoustic processing module.

Supports ingesting noise point observations from CSV, GeoJSON, or GeoPackage
files and zone polygons from GeoJSON or GeoPackage files, performing defensive
validation (schema, CRS, coordinate bounds, dBA range), metric reprojection,
acoustic energy averaging (L_eq), and spatial attribution.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

import geopandas as gpd
import numpy as np
import pandas as pd
from pyproj import CRS
from shapely.geometry import Point, Polygon

logger = logging.getLogger(__name__)

# Valid physical range for environmental A-weighted sound pressure levels (dBA).
MIN_VALID_DBA: float = 0.0
MAX_VALID_DBA: float = 140.0

SUPPORTED_POINT_EXTENSIONS = {".csv", ".geojson", ".json", ".gpkg"}
SUPPORTED_ZONE_EXTENSIONS = {".geojson", ".json", ".gpkg"}

COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "dba": ("dba", "dBA", "noise_dba", "leq_dba", "decibel", "decibels", "sound_level"),
    "latitude": ("latitude", "lat", "y"),
    "longitude": ("longitude", "lon", "lng", "long", "x"),
    "timestamp": ("timestamp", "datetime", "date_time", "recorded_at", "time"),
    "period": ("period", "time_period", "day_period"),
    "land_use": ("land_use", "landuse", "zone_type", "category"),
    "source_type": ("source_type", "source", "noise_source", "driver"),
    "sensor_id": ("sensor_id", "station_id", "point_id", "id"),
}

ZONE_COLUMN_ALIASES: dict[str, tuple[str, ...]] = {
    "zone_id": ("zone_id", "id", "fid"),
    "zone_name": ("zone_name", "name", "label", "district"),
    "land_use": ("land_use", "landuse", "zone_type", "category", "zoning"),
    "population_density": ("population_density", "pop_density", "density_per_km2"),
    "sensitive_receptors": ("sensitive_receptors", "receptors", "sensitive_count"),
}


class NoiseValidationError(ValueError):
    """Raised when input spatial or acoustic data fails validation."""


@dataclass
class ValidationSummary:
    """Diagnostics captured during spatial/acoustic data ingestion."""

    source_path: str
    total_rows_read: int
    valid_rows: int
    dropped_rows: int = 0
    warnings: list[str] = field(default_factory=list)
    input_crs: str = "EPSG:4326"
    metric_crs: str = ""


@dataclass
class ProcessedNoiseData:
    """Container for validated, metric-projected acoustic and zone datasets."""

    points_metric: gpd.GeoDataFrame
    points_wgs84: gpd.GeoDataFrame
    zones_metric: gpd.GeoDataFrame | None
    zones_wgs84: gpd.GeoDataFrame | None
    metric_crs: str
    points_validation: ValidationSummary
    zones_validation: ValidationSummary | None = None


def compute_leq(dba_values: pd.Series | np.ndarray | list[float]) -> float:
    """Compute energy-equivalent continuous sound level (L_eq) in dBA.

    Uses logarithmic energy summation: L_eq = 10 * log10(mean(10^(L_i / 10))).
    """
    arr = np.asarray(dba_values, dtype=float)
    arr = arr[~np.isnan(arr)]
    if arr.size == 0:
        return float("nan")
    # Guard against overflow while preserving exact relative energy differences.
    max_val = float(np.max(arr))
    energy = np.mean(np.power(10.0, (arr - max_val) / 10.0))
    return float(max_val + 10.0 * math.log10(energy))


def _resolve_column(columns: pd.Index, canonical: str, aliases: dict[str, tuple[str, ...]]) -> str | None:
    """Return the matching column name (case-insensitive) for a canonical field."""
    lower_map = {str(col).lower(): str(col) for col in columns}
    for candidate in aliases.get(canonical, (canonical,)):
        if candidate.lower() in lower_map:
            return lower_map[candidate.lower()]
    return None


def _drop_case_collisions(df: gpd.GeoDataFrame | pd.DataFrame, canonical_cols: set[str]) -> gpd.GeoDataFrame | pd.DataFrame:
    """Drop non-canonical columns that collide case-insensitively (required for GPKG/SQLite)."""
    canonical_lower = {c.lower(): c for c in canonical_cols}
    to_drop = [
        col for col in df.columns
        if str(col).lower() in canonical_lower and str(col) != canonical_lower[str(col).lower()]
    ]
    if to_drop:
        return df.drop(columns=to_drop)
    return df


def _normalize_period(period_val: Any, timestamp_val: Any) -> str:
    """Normalize time-of-day period into 'Day', 'Evening', or 'Night'."""
    if pd.notna(period_val):
        text = str(period_val).strip().lower()
        if text in {"day", "daytime", "d"}:
            return "Day"
        if text in {"evening", "eve", "e"}:
            return "Evening"
        if text in {"night", "nighttime", "n"}:
            return "Night"

    if pd.notna(timestamp_val):
        try:
            dt = pd.to_datetime(timestamp_val)
            hour = int(dt.hour)
            if 7 <= hour < 19:
                return "Day"
            if 19 <= hour < 22:
                return "Evening"
            return "Night"
        except (ValueError, TypeError):
            pass

    return "Day"


def _normalize_land_use(value: Any) -> str:
    """Normalize land-use labels into standard categories."""
    if pd.isna(value) or not str(value).strip():
        return "Residential"
    text = str(value).strip().lower()
    if any(k in text for k in ("quiet", "sensitive", "school", "hospital", "clinic", "park")):
        return "Quiet/Sensitive"
    if any(k in text for k in ("residen", "housing", "neighborhood", "apart")):
        return "Residential"
    if any(k in text for k in ("commer", "retail", "mixed", "cbd", "office", "market")):
        return "Commercial"
    if any(k in text for k in ("indust", "factory", "freight", "warehouse", "construc")):
        return "Industrial"
    return str(value).strip().title()


def _validate_and_normalize_crs(gdf: gpd.GeoDataFrame, source_path: Path, default_crs: str | None) -> tuple[gpd.GeoDataFrame, str, list[str]]:
    """Ensure a GeoDataFrame has a valid CRS, raising NoiseValidationError if invalid."""
    warnings: list[str] = []
    if gdf.crs is None:
        if default_crs is not None:
            warnings.append(f"{source_path.name} lacked an explicit CRS; assumed {default_crs}.")
            gdf = gdf.set_crs(default_crs)
        else:
            raise NoiseValidationError(
                f"Input spatial file '{source_path}' has no defined Coordinate Reference System (CRS)."
            )

    try:
        parsed = CRS.from_user_input(gdf.crs)
    except Exception as exc:
        raise NoiseValidationError(f"Invalid CRS on '{source_path}': {exc}") from exc

    return gdf, parsed.to_string(), warnings


def estimate_metric_crs(gdf_wgs84: gpd.GeoDataFrame) -> str:
    """Estimate an appropriate projected metric CRS (UTM) from dataset bounds."""
    if gdf_wgs84.empty:
        return "EPSG:3857"
    try:
        utm_crs = gdf_wgs84.estimate_utm_crs()
        if utm_crs is not None:
            return utm_crs.to_string()
    except Exception as exc:
        logger.warning("UTM CRS estimation failed (%s); falling back to EPSG:3857.", exc)
    return "EPSG:3857"


def load_noise_points(
    path: str | Path,
    *,
    layer: str | None = None,
    input_crs: str | None = None,
    on_invalid: Literal["raise", "drop"] = "raise",
    period_filter: str | None = None,
) -> tuple[gpd.GeoDataFrame, ValidationSummary]:
    """Load and validate spatial noise measurement points from CSV, GeoJSON, or GPKG.

    Args:
        path: Path to `.csv`, `.geojson`/`.json`, or `.gpkg` file.
        layer: Optional layer name when reading a multi-layer GeoPackage.
        input_crs: CRS override or default for CSV files (defaults to `EPSG:4326`).
        on_invalid: `'raise'` to raise `NoiseValidationError` on bad rows, or `'drop'`
            to drop invalid rows and record warnings.
        period_filter: Optional filter (`Day`, `Evening`, `Night`) after normalization.

    Returns:
        Tuple of `(GeoDataFrame in EPSG:4326, ValidationSummary)`.
    """
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Noise points file not found: {file_path}")

    ext = file_path.suffix.lower()
    if ext not in SUPPORTED_POINT_EXTENSIONS:
        raise NoiseValidationError(
            f"Unsupported noise points format '{ext}'. Supported: {sorted(SUPPORTED_POINT_EXTENSIONS)}"
        )

    warnings: list[str] = []

    if ext == ".csv":
        df = pd.read_csv(file_path)
        total_rows = len(df)
        if total_rows == 0:
            raise NoiseValidationError(f"CSV file '{file_path}' contains no rows.")

        lat_col = _resolve_column(df.columns, "latitude", COLUMN_ALIASES)
        lon_col = _resolve_column(df.columns, "longitude", COLUMN_ALIASES)
        dba_col = _resolve_column(df.columns, "dba", COLUMN_ALIASES)
        if not lat_col or not lon_col or not dba_col:
            raise NoiseValidationError(
                f"CSV '{file_path}' must contain latitude, longitude, and dBA columns. "
                f"Found columns: {list(df.columns)}"
            )

        work = df.copy()
        work["latitude"] = pd.to_numeric(work[lat_col], errors="coerce")
        work["longitude"] = pd.to_numeric(work[lon_col], errors="coerce")
        work["dba"] = pd.to_numeric(work[dba_col], errors="coerce")

        invalid_mask = (
            work["latitude"].isna()
            | work["longitude"].isna()
            | work["dba"].isna()
            | (work["latitude"] < -90.0)
            | (work["latitude"] > 90.0)
            | (work["longitude"] < -180.0)
            | (work["longitude"] > 180.0)
            | (work["dba"] < MIN_VALID_DBA)
            | (work["dba"] > MAX_VALID_DBA)
        )
        if invalid_mask.any():
            bad_count = int(invalid_mask.sum())
            msg = (
                f"Found {bad_count} invalid noise point row(s) in '{file_path.name}' "
                f"(missing coords/dBA, out-of-range coordinates, or dBA outside [{MIN_VALID_DBA}, {MAX_VALID_DBA}])."
            )
            if on_invalid == "raise":
                raise NoiseValidationError(msg)
            warnings.append(msg)
            work = work.loc[~invalid_mask].copy()

        if work.empty:
            raise NoiseValidationError(f"No valid noise observations remain in '{file_path}'.")

        crs_str = input_crs or "EPSG:4326"
        try:
            CRS.from_user_input(crs_str)
        except Exception as exc:
            raise NoiseValidationError(f"Invalid input CRS '{crs_str}': {exc}") from exc

        geometry = [Point(xy) for xy in zip(work["longitude"], work["latitude"])]
        gdf = gpd.GeoDataFrame(work, geometry=geometry, crs=crs_str)
        detected_crs = crs_str
    else:
        read_kwargs: dict[str, Any] = {}
        if ext == ".gpkg" and layer:
            read_kwargs["layer"] = layer
        gdf = gpd.read_file(file_path, **read_kwargs)
        total_rows = len(gdf)
        if total_rows == 0:
            raise NoiseValidationError(f"Spatial file '{file_path}' contains no features.")

        default_crs = input_crs or ("EPSG:4326" if ext in {".geojson", ".json"} else None)
        gdf, detected_crs, crs_warnings = _validate_and_normalize_crs(gdf, file_path, default_crs)
        warnings.extend(crs_warnings)

        dba_col = _resolve_column(gdf.columns, "dba", COLUMN_ALIASES)
        if not dba_col:
            raise NoiseValidationError(
                f"Spatial file '{file_path}' must contain a dBA attribute column. "
                f"Found columns: {list(gdf.columns)}"
            )

        gdf = gdf.copy()
        gdf["dba"] = pd.to_numeric(gdf[dba_col], errors="coerce")

        # Handle non-point geometries defensively by taking representative centroids if needed.
        non_point = gdf.geometry.isna() | gdf.geometry.is_empty
        invalid_mask = (
            non_point
            | gdf["dba"].isna()
            | (gdf["dba"] < MIN_VALID_DBA)
            | (gdf["dba"] > MAX_VALID_DBA)
        )
        if invalid_mask.any():
            bad_count = int(invalid_mask.sum())
            msg = (
                f"Found {bad_count} invalid feature(s) in '{file_path.name}' "
                f"(empty geometry or dBA outside [{MIN_VALID_DBA}, {MAX_VALID_DBA}])."
            )
            if on_invalid == "raise":
                raise NoiseValidationError(msg)
            warnings.append(msg)
            gdf = gdf.loc[~invalid_mask].copy()

        if gdf.empty:
            raise NoiseValidationError(f"No valid spatial noise features remain in '{file_path}'.")

        if not all(gdf.geometry.geom_type == "Point"):
            warnings.append("Non-point geometries detected; converted to centroids for acoustic point processing.")
            gdf["geometry"] = gdf.geometry.centroid

    # Reproject to WGS84 first for standardized lat/lon columns and bounds validation.
    gdf_wgs84 = gdf.to_crs("EPSG:4326").copy()
    gdf_wgs84["longitude"] = gdf_wgs84.geometry.x
    gdf_wgs84["latitude"] = gdf_wgs84.geometry.y

    # Populate canonical metadata columns.
    ts_col = _resolve_column(gdf_wgs84.columns, "timestamp", COLUMN_ALIASES)
    per_col = _resolve_column(gdf_wgs84.columns, "period", COLUMN_ALIASES)
    lu_col = _resolve_column(gdf_wgs84.columns, "land_use", COLUMN_ALIASES)
    src_col = _resolve_column(gdf_wgs84.columns, "source_type", COLUMN_ALIASES)
    id_col = _resolve_column(gdf_wgs84.columns, "sensor_id", COLUMN_ALIASES)

    gdf_wgs84["timestamp"] = (
        gdf_wgs84[ts_col].astype(str) if ts_col else pd.Series([""] * len(gdf_wgs84), index=gdf_wgs84.index)
    )
    ts_series = gdf_wgs84[ts_col] if ts_col else pd.Series([None] * len(gdf_wgs84), index=gdf_wgs84.index)
    per_series = gdf_wgs84[per_col] if per_col else pd.Series([None] * len(gdf_wgs84), index=gdf_wgs84.index)

    gdf_wgs84["period"] = [
        _normalize_period(p, t) for p, t in zip(per_series, ts_series)
    ]
    gdf_wgs84["land_use"] = (
        gdf_wgs84[lu_col].map(_normalize_land_use)
        if lu_col
        else "Residential"
    )
    gdf_wgs84["source_type"] = (
        gdf_wgs84[src_col].fillna("Unknown").astype(str).str.strip()
        if src_col
        else "Mixed Urban"
    )
    gdf_wgs84["sensor_id"] = (
        gdf_wgs84[id_col].astype(str)
        if id_col
        else [f"PT-{i + 1:03d}" for i in range(len(gdf_wgs84))]
    )

    if period_filter:
        norm_filter = _normalize_period(period_filter, None)
        filtered = gdf_wgs84.loc[gdf_wgs84["period"] == norm_filter].copy()
        if filtered.empty:
            raise NoiseValidationError(
                f"No observations matched period='{norm_filter}' in '{file_path.name}'."
            )
        gdf_wgs84 = filtered

    gdf_wgs84 = _drop_case_collisions(
        gdf_wgs84,
        {"latitude", "longitude", "dba", "timestamp", "period", "land_use", "source_type", "sensor_id"},
    )

    summary = ValidationSummary(
        source_path=str(file_path),
        total_rows_read=total_rows,
        valid_rows=len(gdf_wgs84),
        dropped_rows=total_rows - len(gdf_wgs84),
        warnings=warnings,
        input_crs=detected_crs,
    )
    return gdf_wgs84.reset_index(drop=True), summary


def load_zones(
    path: str | Path,
    *,
    layer: str | None = None,
    input_crs: str | None = None,
) -> tuple[gpd.GeoDataFrame, ValidationSummary]:
    """Load and validate land-use / management zone polygons from GeoJSON or GPKG."""
    file_path = Path(path)
    if not file_path.exists():
        raise FileNotFoundError(f"Zones file not found: {file_path}")

    ext = file_path.suffix.lower()
    if ext not in SUPPORTED_ZONE_EXTENSIONS:
        raise NoiseValidationError(
            f"Unsupported zones format '{ext}'. Supported: {sorted(SUPPORTED_ZONE_EXTENSIONS)}"
        )

    read_kwargs: dict[str, Any] = {}
    if ext == ".gpkg" and layer:
        read_kwargs["layer"] = layer

    gdf = gpd.read_file(file_path, **read_kwargs)
    total_rows = len(gdf)
    if total_rows == 0:
        raise NoiseValidationError(f"Zones file '{file_path}' contains no polygon features.")

    default_crs = input_crs or ("EPSG:4326" if ext in {".geojson", ".json"} else None)
    gdf, detected_crs, warnings = _validate_and_normalize_crs(gdf, file_path, default_crs)

    valid_geom = (~gdf.geometry.isna()) & (~gdf.geometry.is_empty) & gdf.geometry.is_valid
    if not valid_geom.all():
        invalid_count = int((~valid_geom).sum())
        warnings.append(f"Attempted geometry repair on {invalid_count} invalid zone polygon(s).")
        gdf = gdf.copy()
        gdf.loc[~valid_geom, "geometry"] = gdf.loc[~valid_geom, "geometry"].buffer(0)
        gdf = gdf.loc[(~gdf.geometry.isna()) & (~gdf.geometry.is_empty)].copy()

    if gdf.empty:
        raise NoiseValidationError(f"No valid zone geometries remain in '{file_path}'.")

    gdf_wgs84 = gdf.to_crs("EPSG:4326").copy()

    zid_col = _resolve_column(gdf_wgs84.columns, "zone_id", ZONE_COLUMN_ALIASES)
    zname_col = _resolve_column(gdf_wgs84.columns, "zone_name", ZONE_COLUMN_ALIASES)
    lu_col = _resolve_column(gdf_wgs84.columns, "land_use", ZONE_COLUMN_ALIASES)
    pop_col = _resolve_column(gdf_wgs84.columns, "population_density", ZONE_COLUMN_ALIASES)
    rec_col = _resolve_column(gdf_wgs84.columns, "sensitive_receptors", ZONE_COLUMN_ALIASES)

    gdf_wgs84["zone_id"] = (
        gdf_wgs84[zid_col].astype(str)
        if zid_col
        else [f"Z-{i + 1:02d}" for i in range(len(gdf_wgs84))]
    )
    gdf_wgs84["zone_name"] = (
        gdf_wgs84[zname_col].astype(str)
        if zname_col
        else [f"Zone {i + 1}" for i in range(len(gdf_wgs84))]
    )
    gdf_wgs84["land_use"] = (
        gdf_wgs84[lu_col].map(_normalize_land_use)
        if lu_col
        else "Residential"
    )
    if pop_col:
        gdf_wgs84["population_density"] = pd.to_numeric(gdf_wgs84[pop_col], errors="coerce").fillna(3500.0)
    else:
        default_density = {
            "Quiet/Sensitive": 2200.0,
            "Residential": 5500.0,
            "Commercial": 4200.0,
            "Industrial": 900.0,
        }
        gdf_wgs84["population_density"] = gdf_wgs84["land_use"].map(
            lambda lu: default_density.get(lu, 3000.0)
        )

    if rec_col:
        gdf_wgs84["sensitive_receptors"] = pd.to_numeric(gdf_wgs84[rec_col], errors="coerce").fillna(0).astype(int)
    else:
        gdf_wgs84["sensitive_receptors"] = gdf_wgs84["land_use"].map(
            lambda lu: 3 if lu == "Quiet/Sensitive" else (1 if lu == "Residential" else 0)
        )

    gdf_wgs84 = _drop_case_collisions(
        gdf_wgs84,
        {"zone_id", "zone_name", "land_use", "population_density", "sensitive_receptors"},
    )

    summary = ValidationSummary(
        source_path=str(file_path),
        total_rows_read=total_rows,
        valid_rows=len(gdf_wgs84),
        dropped_rows=total_rows - len(gdf_wgs84),
        warnings=warnings,
        input_crs=detected_crs,
    )
    return gdf_wgs84.reset_index(drop=True), summary


def process_noise_data(
    points_path: str | Path,
    zones_path: str | Path | None = None,
    *,
    points_layer: str | None = None,
    zones_layer: str | None = None,
    input_crs: str | None = None,
    on_invalid: Literal["raise", "drop"] = "raise",
    period_filter: str | None = None,
) -> ProcessedNoiseData:
    """Ingest, validate, project to metric UTM, and spatially join noise data to zones."""
    points_wgs84, pts_summary = load_noise_points(
        points_path,
        layer=points_layer,
        input_crs=input_crs,
        on_invalid=on_invalid,
        period_filter=period_filter,
    )

    zones_wgs84: gpd.GeoDataFrame | None = None
    zones_summary: ValidationSummary | None = None
    if zones_path is not None:
        zones_wgs84, zones_summary = load_zones(
            zones_path,
            layer=zones_layer,
            input_crs=input_crs,
        )

    metric_crs = estimate_metric_crs(points_wgs84)
    pts_summary.metric_crs = metric_crs

    points_metric = points_wgs84.to_crs(metric_crs).copy()
    zones_metric: gpd.GeoDataFrame | None = None

    if zones_wgs84 is not None:
        assert zones_summary is not None
        zones_summary.metric_crs = metric_crs
        zones_metric = zones_wgs84.to_crs(metric_crs).copy()
        zones_metric["area_km2"] = zones_metric.geometry.area / 1_000_000.0
        zones_wgs84["area_km2"] = zones_metric["area_km2"].values

        # Spatially attribute each noise measurement point to its containing zone.
        joined = gpd.sjoin(
            points_metric,
            zones_metric[["zone_id", "zone_name", "land_use", "geometry"]],
            how="left",
            predicate="within",
        )
        # Deduplicate in case of overlapping zone boundaries by keeping the first match.
        joined = joined[~joined.index.duplicated(keep="first")].copy()
        joined["zone_id"] = joined["zone_id"].fillna("UNZONED")
        joined["zone_name"] = joined["zone_name"].fillna("Unzoned Corridor")
        joined["land_use"] = joined["land_use_right"].fillna(joined["land_use_left"])
        joined = joined.drop(
            columns=[c for c in ("index_right", "land_use_left", "land_use_right") if c in joined.columns]
        )
        points_metric = joined
        points_wgs84["zone_id"] = points_metric["zone_id"].values
        points_wgs84["zone_name"] = points_metric["zone_name"].values
        points_wgs84["land_use"] = points_metric["land_use"].values
    else:
        points_metric["zone_id"] = points_metric["land_use"].map(lambda lu: f"LU-{lu[:4].upper()}")
        points_metric["zone_name"] = points_metric["land_use"] + " Area"
        points_wgs84["zone_id"] = points_metric["zone_id"].values
        points_wgs84["zone_name"] = points_metric["zone_name"].values

    return ProcessedNoiseData(
        points_metric=points_metric,
        points_wgs84=points_wgs84,
        zones_metric=zones_metric,
        zones_wgs84=zones_wgs84,
        metric_crs=metric_crs,
        points_validation=pts_summary,
        zones_validation=zones_summary,
    )


def generate_synthetic_dataset(
    output_dir: str | Path = "data",
    seed: int = 42,
) -> tuple[Path, Path]:
    """Generate realistic synthetic urban noise points (CSV) and zone polygons (GeoJSON).

    Models a ~3.5 km x 2.8 km urban study area with five distinct management zones:
    - Quiet/Sensitive Hospital & School Precinct (with traffic spillover near arterial edge)
    - Northgate Residential District
    - Central Commercial & Transit Hub
    - Eastside Freight & Industrial Corridor
    - Riverside Greenbelt Park (Quiet/Sensitive)
    """
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)

    # Geographic origin centered on a realistic mid-latitude urban grid (Portland-like coordinates).
    lon0, lat0 = -122.685, 45.512
    dlon = 0.011  # ~850m per cell east-west
    dlat = 0.008  # ~890m per cell north-south

    zones_spec = [
        {
            "zone_id": "Z-01",
            "zone_name": "St. Jude Hospital & School Precinct",
            "land_use": "Quiet/Sensitive",
            "population_density": 3800,
            "sensitive_receptors": 5,
            "poly": Polygon([
                (lon0, lat0 + dlat),
                (lon0 + 1.3 * dlon, lat0 + dlat),
                (lon0 + 1.3 * dlon, lat0 + 2.2 * dlat),
                (lon0, lat0 + 2.2 * dlat),
            ]),
        },
        {
            "zone_id": "Z-02",
            "zone_name": "Northgate Residential District",
            "land_use": "Residential",
            "population_density": 7200,
            "sensitive_receptors": 2,
            "poly": Polygon([
                (lon0 + 1.3 * dlon, lat0 + 1.2 * dlat),
                (lon0 + 3.0 * dlon, lat0 + 1.2 * dlat),
                (lon0 + 3.0 * dlon, lat0 + 2.5 * dlat),
                (lon0 + 1.3 * dlon, lat0 + 2.5 * dlat),
            ]),
        },
        {
            "zone_id": "Z-03",
            "zone_name": "Central Commercial & Transit Hub",
            "land_use": "Commercial",
            "population_density": 5400,
            "sensitive_receptors": 1,
            "poly": Polygon([
                (lon0 + 1.1 * dlon, lat0),
                (lon0 + 2.6 * dlon, lat0),
                (lon0 + 2.6 * dlon, lat0 + 1.2 * dlat),
                (lon0 + 1.1 * dlon, lat0 + 1.2 * dlat),
            ]),
        },
        {
            "zone_id": "Z-04",
            "zone_name": "Eastside Freight & Industrial Corridor",
            "land_use": "Industrial",
            "population_density": 950,
            "sensitive_receptors": 0,
            "poly": Polygon([
                (lon0 + 2.6 * dlon, lat0),
                (lon0 + 3.8 * dlon, lat0),
                (lon0 + 3.8 * dlon, lat0 + 1.5 * dlat),
                (lon0 + 2.6 * dlon, lat0 + 1.5 * dlat),
            ]),
        },
        {
            "zone_id": "Z-05",
            "zone_name": "Riverside Greenbelt Sanctuary",
            "land_use": "Quiet/Sensitive",
            "population_density": 650,
            "sensitive_receptors": 2,
            "poly": Polygon([
                (lon0, lat0),
                (lon0 + 1.1 * dlon, lat0),
                (lon0 + 1.1 * dlon, lat0 + dlat),
                (lon0, lat0 + dlat),
            ]),
        },
    ]

    zones_gdf = gpd.GeoDataFrame(
        [
            {k: v for k, v in z.items() if k != "poly"}
            for z in zones_spec
        ],
        geometry=[z["poly"] for z in zones_spec],
        crs="EPSG:4326",
    )
    zones_file = out_path / "sample_zones.geojson"
    zones_gdf.to_file(zones_file, driver="GeoJSON")

    # Define realistic acoustic point clusters & arterial highway spine.
    rows: list[dict[str, Any]] = []
    pt_counter = 1

    # Arterial corridor running diagonally across Central Commercial & Hospital southern edge.
    arterial_lons = np.linspace(lon0 + 0.3 * dlon, lon0 + 3.6 * dlon, 18)
    arterial_lats = lat0 + 0.95 * dlat + 0.25 * dlat * np.sin(np.linspace(0, 2.2, 18))
    for i, (alon, alat) in enumerate(zip(arterial_lons, arterial_lats)):
        period = ["Day", "Evening", "Night"][i % 3]
        base = 73.5 if period == "Day" else (70.0 if period == "Evening" else 65.5)
        rows.append({
            "sensor_id": f"SEN-{pt_counter:03d}",
            "latitude": round(float(alat + rng.normal(0, 0.00035)), 6),
            "longitude": round(float(alon + rng.normal(0, 0.0004)), 6),
            "dBA": round(float(np.clip(base + rng.normal(0, 2.8), 42.0, 88.0)), 1),
            "timestamp": f"2026-12-09T{['09:15:00', '20:30:00', '23:45:00'][i % 3]}",
            "period": period,
            "source_type": "Arterial Road Traffic" if i % 4 != 0 else "Heavy Freight / Bus",
        })
        pt_counter += 1

    # Zone-specific monitoring points (mix of quiet interior + hotspots).
    zone_profiles = [
        # (zone_idx, count, base_day, base_night, sources)
        (0, 14, 54.5, 48.0, ["School Drop-off Traffic", "HVAC / Mechanical", "Arterial Spillover"]),
        (1, 18, 59.0, 52.5, ["Local Street Traffic", "Construction Activity", "Nightlife / Delivery"]),
        (2, 16, 68.0, 61.5, ["Transit & Bus Terminal", "Commercial HVAC", "Entertainment / Crowd"]),
        (3, 14, 74.0, 67.5, ["Heavy Freight / Rail", "Industrial Machinery", "Loading Dock"]),
        (4, 10, 44.0, 39.5, ["Ambient / Natural", "Park Trail"]),
    ]

    for z_idx, count, base_day, base_night, sources in zone_profiles:
        poly = zones_spec[z_idx]["poly"]
        minx, miny, maxx, maxy = poly.bounds
        generated = 0
        while generated < count:
            rx = float(rng.uniform(minx + 0.05 * (maxx - minx), maxx - 0.05 * (maxx - minx)))
            ry = float(rng.uniform(miny + 0.05 * (maxy - miny), maxy - 0.05 * (maxy - miny)))
            if not poly.contains(Point(rx, ry)):
                continue

            period = ["Day", "Day", "Evening", "Night"][generated % 4]
            base = base_day if period == "Day" else (base_day - 3.0 if period == "Evening" else base_night)

            # Inject targeted local hotspots near hospital/school southern edge & residential north arterial.
            if z_idx == 0 and ry < (miny + 0.35 * (maxy - miny)):
                base += 11.5  # Exceeds 50/40 dBA sensitive limit noticeably
            elif z_idx == 1 and generated < 5:
                base += 8.5   # Residential traffic hotspot

            ts_hour = {"Day": "14:20:00", "Evening": "20:10:00", "Night": "01:15:00"}[period]
            rows.append({
                "sensor_id": f"SEN-{pt_counter:03d}",
                "latitude": round(ry, 6),
                "longitude": round(rx, 6),
                "dBA": round(float(np.clip(base + rng.normal(0, 2.5), 35.0, 90.0)), 1),
                "timestamp": f"2026-12-09T{ts_hour}",
                "period": period,
                "source_type": sources[generated % len(sources)],
            })
            pt_counter += 1
            generated += 1

    points_df = pd.DataFrame(rows)
    points_file = out_path / "sample_noise_points.csv"
    points_df.to_csv(points_file, index=False)
    return points_file, zones_file
