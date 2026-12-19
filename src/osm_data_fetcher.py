"""OpenStreetMap Overpass spatial data fetcher & urban acoustic estimation model.

Queries real-world road networks, railways, transit hubs, and land-use /
sensitive receptor polygons inside a user-selected map circle or polygon,
caches Overpass responses locally, falls back gracefully when offline or
rate-limited, and estimates baseline/peak dBA levels using road-class emission
baselines, geometric distance-attenuation decay, time-of-day shifts, and
traffic-density adjustments.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import geopandas as gpd
import httpx
import numpy as np
import pandas as pd
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box

from src.noise_processor import estimate_metric_crs

logger = logging.getLogger(__name__)

OVERPASS_ENDPOINTS = (
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
)

# Reference sound pressure levels (dBA) at d0 = 15 m under Moderate Daytime traffic.
ROAD_EMISSION_DBA: dict[str, tuple[float, str]] = {
    "motorway": (76.5, "Highway / Motorway Traffic"),
    "motorway_link": (73.5, "Highway Ramp Traffic"),
    "trunk": (74.5, "Trunk Arterial Traffic"),
    "trunk_link": (71.5, "Trunk Connector Traffic"),
    "primary": (71.0, "Primary Arterial Traffic"),
    "primary_link": (68.5, "Primary Arterial Traffic"),
    "secondary": (66.5, "Collector Road Traffic"),
    "secondary_link": (64.5, "Collector Road Traffic"),
    "tertiary": (61.5, "Local Connector Traffic"),
    "residential": (54.5, "Local Street Traffic"),
}

RAIL_EMISSION_DBA: dict[str, tuple[float, str]] = {
    "rail": (74.0, "Heavy Freight / Rail"),
    "light_rail": (69.0, "Light Rail / Transit"),
    "tram": (66.5, "Streetcar / Tram"),
}

PERIOD_ADJUSTMENT_DBA: dict[str, float] = {
    "Day": 0.0,
    "Evening": -3.5,
    "Night": -7.5,
}

TRAFFIC_ADJUSTMENT_DBA: dict[str, float] = {
    "Low": -4.0,
    "Moderate": 0.0,
    "Heavy": 4.5,
}

AMBIENT_FLOOR_DBA: dict[str, float] = {
    "Day": 43.0,
    "Evening": 40.0,
    "Night": 36.5,
}

SENSITIVE_AMENITIES = {"hospital", "clinic", "school", "college", "university", "kindergarten"}
QUIET_LEISURE = {"park", "garden", "nature_reserve", "playground"}
QUIET_LANDUSE = {"meadow", "forest", "grass", "recreation_ground", "village_green"}


@dataclass
class OsmFetchResult:
    """Outputs of fetching & modeling OSM noise sources and zones."""

    points_csv_path: Path
    zones_geojson_path: Path
    data_source: Literal["overpass_live", "overpass_cache", "synthetic_fallback"]
    roads_count: int
    railways_count: int
    zones_count: int
    points_count: int
    warnings: list[str]


def _classify_osm_zone(tags: dict[str, Any]) -> tuple[str, str, float, int] | None:
    """Map OSM tags to (land_use, default_name, pop_density_per_km2, sensitive_receptors)."""
    amenity = str(tags.get("amenity", "")).lower()
    leisure = str(tags.get("leisure", "")).lower()
    landuse = str(tags.get("landuse", "")).lower()
    shop = str(tags.get("shop", "")).lower()

    if amenity in SENSITIVE_AMENITIES:
        label = str(tags.get("name") or f"{amenity.title()} Precinct")
        return ("Quiet/Sensitive", label, 3200.0, 3)
    if leisure in QUIET_LEISURE or landuse in QUIET_LANDUSE:
        label = str(tags.get("name") or f"{(leisure or landuse).replace('_', ' ').title()} Sanctuary")
        return ("Quiet/Sensitive", label, 800.0, 1)
    if landuse in {"commercial", "retail"} or shop in {"mall", "supermarket", "department_store"}:
        label = str(tags.get("name") or "Commercial & Retail District")
        return ("Commercial", label, 5200.0, 1)
    if landuse in {"industrial", "construction", "quarry", "depot"}:
        label = str(tags.get("name") or "Industrial & Freight Zone")
        return ("Industrial", label, 950.0, 0)
    if landuse in {"residential"}:
        label = str(tags.get("name") or "Residential Neighborhood")
        return ("Residential", label, 6400.0, 1)
    return None


def _build_study_geometry_wgs84(
    center_lat: float | None,
    center_lon: float | None,
    radius_m: float,
    polygon_coords: list[list[float]] | None,
) -> tuple[Polygon, float, float, float]:
    """Construct WGS84 study polygon plus (center_lat, center_lon, approx_radius_m)."""
    if polygon_coords and len(polygon_coords) >= 3:
        if len(polygon_coords) > 100 or any(
            len(coord) != 2
            or not all(math.isfinite(value) for value in coord)
            or not -180.0 <= coord[0] <= 180.0
            or not -90.0 <= coord[1] <= 90.0
            for coord in polygon_coords
        ):
            raise ValueError("Study polygon must contain at most 100 finite [longitude, latitude] coordinates.")
        ring = [list(c[:2]) for c in polygon_coords]
        if ring[0] != ring[-1]:
            ring.append(ring[0])
        poly = Polygon(ring)
        if not poly.is_valid:
            poly = poly.buffer(0)
        if poly.is_empty:
            raise ValueError("Selected region polygon is empty or invalid.")
        centroid = poly.centroid
        clat, clon = float(centroid.y), float(centroid.x)
        # Approximate equivalent radius in meters for grid sizing/fallback.
        lat_m = 111_320.0
        lon_m = 111_320.0 * max(0.2, math.cos(math.radians(clat)))
        minx, miny, maxx, maxy = poly.bounds
        approx_r = max(250.0, 0.5 * math.hypot((maxx - minx) * lon_m, (maxy - miny) * lat_m))
        if approx_r > 5000.0:
            raise ValueError("Selected polygon is too large; draw a region with an equivalent radius of 5 km or less.")
        return poly, clat, clon, approx_r

    if center_lat is None or center_lon is None:
        raise ValueError("Provide either center_lat/center_lon with radius_m or polygon_coordinates.")
    if not math.isfinite(center_lat) or not math.isfinite(center_lon) or not math.isfinite(radius_m):
        raise ValueError("Study center and radius must be finite numbers.")
    if not -90.0 <= center_lat <= 90.0 or not -180.0 <= center_lon <= 180.0:
        raise ValueError("Study center coordinates are outside valid latitude/longitude bounds.")
    if not 100.0 <= radius_m <= 5000.0:
        raise ValueError("Study radius must be between 100 m and 5,000 m.")

    # Build geodesic-approximated circle in WGS84 via local metric buffer.
    pt_gdf = gpd.GeoDataFrame(geometry=[Point(center_lon, center_lat)], crs="EPSG:4326")
    metric_crs = estimate_metric_crs(pt_gdf)
    circle_metric = pt_gdf.to_crs(metric_crs).geometry.iloc[0].buffer(radius_m, quad_segs=32)
    circle_wgs84 = gpd.GeoSeries([circle_metric], crs=metric_crs).to_crs("EPSG:4326").iloc[0]
    return circle_wgs84, float(center_lat), float(center_lon), float(radius_m)


def _build_overpass_query(
    study_poly_wgs84: Polygon,
    center_lat: float,
    center_lon: float,
    radius_m: float,
    is_polygon: bool,
) -> str:
    """Build an Overpass QL query covering roads, railways, landuse, and sensitive amenities."""
    if is_polygon:
        coords = list(study_poly_wgs84.exterior.coords)
        # Downsample very dense polygon boundaries for query safety.
        if len(coords) > 40:
            step = max(1, len(coords) // 40)
            coords = coords[::step]
        poly_str = " ".join(f"{lat:.6f} {lon:.6f}" for lon, lat in coords)
        area_filter = f'(poly:"{poly_str}")'
    else:
        r_int = int(round(radius_m))
        area_filter = f"(around:{r_int},{center_lat:.6f},{center_lon:.6f})"

    return f"""
[out:json][timeout:8];
(
  way["highway"~"^(motorway|motorway_link|trunk|trunk_link|primary|primary_link|secondary|secondary_link|tertiary|residential)$"]{area_filter};
  way["railway"~"^(rail|light_rail|tram)$"]{area_filter};
  way["landuse"~"^(residential|commercial|retail|industrial|meadow|forest|recreation_ground|grass|village_green)$"]{area_filter};
  way["leisure"~"^(park|garden|nature_reserve|playground)$"]{area_filter};
  way["amenity"~"^(hospital|clinic|school|college|university|kindergarten)$"]{area_filter};
  node["amenity"~"^(hospital|clinic|school|college|university|bus_station)$"]{area_filter};
  node["railway"~"^(station|halt)$"]{area_filter};
  node["shop"~"^(mall|supermarket)$"]{area_filter};
);
out body;
>;
out skel qt;
""".strip()


def _fetch_overpass_with_cache(
    query: str,
    cache_key: str,
    cache_dir: Path,
) -> tuple[dict[str, Any] | None, Literal["overpass_live", "overpass_cache", "synthetic_fallback"], list[str]]:
    """Query Overpass API with local file caching and resilient fallback."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_file = cache_dir / f"osm_{cache_key}.json"
    warnings: list[str] = []

    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and "elements" in cached:
                return cached, "overpass_cache", warnings
        except Exception:
            pass

    headers = {"User-Agent": "SpatialNoiseMapper/1.0 (urban-acoustics-app)"}
    for endpoint in OVERPASS_ENDPOINTS:
        try:
            with httpx.Client(timeout=8.0, headers=headers) as client:
                resp = client.post(endpoint, data={"data": query})
            if resp.status_code == 200:
                payload = resp.json()
                if isinstance(payload, dict) and "elements" in payload:
                    cache_file.write_text(json.dumps(payload), encoding="utf-8")
                    return payload, "overpass_live", warnings
            warnings.append(f"Overpass endpoint {endpoint} returned HTTP {resp.status_code}.")
        except Exception as exc:
            warnings.append(f"Overpass query failed on {endpoint}: {exc}")

    return None, "synthetic_fallback", warnings


def _reconstruct_osm_features(
    osm_json: dict[str, Any],
    study_poly_wgs84: Polygon,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse Overpass elements into road/railways, polygon zones, and POI sources."""
    elements = osm_json.get("elements", [])
    nodes_by_id: dict[int, tuple[float, float]] = {}
    poi_nodes: list[dict[str, Any]] = []
    ways: list[dict[str, Any]] = []

    for el in elements:
        etype = el.get("type")
        if etype == "node" and "lat" in el and "lon" in el:
            nodes_by_id[int(el["id"])] = (float(el["lon"]), float(el["lat"]))
            if el.get("tags"):
                poi_nodes.append(el)
        elif etype == "way" and el.get("nodes"):
            ways.append(el)

    line_sources: list[dict[str, Any]] = []
    zone_polys: list[dict[str, Any]] = []

    for way in ways:
        tags = way.get("tags") or {}
        coords = [nodes_by_id[nid] for nid in way["nodes"] if nid in nodes_by_id]
        if len(coords) < 2:
            continue

        highway = str(tags.get("highway", "")).lower()
        railway = str(tags.get("railway", "")).lower()

        if highway in ROAD_EMISSION_DBA or railway in RAIL_EMISSION_DBA:
            line = LineString(coords)
            clipped = line.intersection(study_poly_wgs84)
            if not clipped.is_empty:
                if highway in ROAD_EMISSION_DBA:
                    base_dba, src_label = ROAD_EMISSION_DBA[highway]
                    road_name = str(tags.get("name", "")).strip()
                    label = f"{src_label} ({road_name})" if road_name else src_label
                    line_sources.append({
                        "geometry": clipped,
                        "base_dba": base_dba,
                        "source_type": src_label,
                        "detail": label,
                        "kind": "road",
                        "weight": 2 if highway in {"motorway", "trunk", "primary"} else 1,
                    })
                elif railway in RAIL_EMISSION_DBA:
                    base_dba, src_label = RAIL_EMISSION_DBA[railway]
                    line_sources.append({
                        "geometry": clipped,
                        "base_dba": base_dba,
                        "source_type": src_label,
                        "detail": src_label,
                        "kind": "rail",
                        "weight": 2,
                    })

        # Also check if way is a closed landuse / amenity polygon.
        if len(coords) >= 4 and (coords[0] == coords[-1] or way["nodes"][0] == way["nodes"][-1]):
            classified = _classify_osm_zone(tags)
            if classified:
                ring = coords if coords[0] == coords[-1] else coords + [coords[0]]
                poly = Polygon(ring)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if not poly.is_empty:
                    clipped_poly = poly.intersection(study_poly_wgs84)
                    if not clipped_poly.is_empty and clipped_poly.area > 1e-9:
                        lu, name, pop_dens, receptors = classified
                        zone_polys.append({
                            "zone_name": name[:64],
                            "land_use": lu,
                            "population_density": pop_dens,
                            "sensitive_receptors": receptors,
                            "geometry": clipped_poly,
                        })

    # Extract point POIs (hospitals, schools, transit stations, malls) inside study polygon.
    for node in poi_nodes:
        tags = node.get("tags") or {}
        pt = Point(float(node["lon"]), float(node["lat"]))
        if not study_poly_wgs84.contains(pt):
            continue

        amenity = str(tags.get("amenity", "")).lower()
        railway = str(tags.get("railway", "")).lower()
        if amenity == "bus_station" or railway in {"station", "halt"}:
            line_sources.append({
                "geometry": pt,
                "base_dba": 69.0,
                "source_type": "Transit & Bus Hub",
                "detail": str(tags.get("name") or "Transit Hub"),
                "kind": "transit",
                "weight": 2,
            })

        classified = _classify_osm_zone(tags)
        if classified:
            lu, name, pop_dens, receptors = classified
            # Create a ~110m local precinct polygon around point POIs (hospitals, schools, malls).
            zone_polys.append({
                "zone_name": name[:64],
                "land_use": lu,
                "population_density": pop_dens,
                "sensitive_receptors": receptors,
                "geometry": pt.buffer(0.0010).intersection(study_poly_wgs84),
            })

    return line_sources, zone_polys, poi_nodes


def _synthesize_local_fallback_features(
    study_poly_wgs84: Polygon,
    center_lat: float,
    center_lon: float,
    radius_m: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Generate realistic local roads and zones around (center_lat, center_lon) if offline."""
    minx, miny, maxx, maxy = study_poly_wgs84.bounds
    cx, cy = center_lon, center_lat
    dx = maxx - minx
    dy = maxy - miny

    arterial = LineString([(minx, cy - 0.08 * dy), (cx, cy + 0.05 * dy), (maxx, cy + 0.12 * dy)])
    cross_road = LineString([(cx - 0.12 * dx, miny), (cx + 0.04 * dx, cy), (cx + 0.10 * dx, maxy)])
    local_loop = LineString([
        (minx + 0.2 * dx, miny + 0.25 * dy),
        (maxx - 0.2 * dx, miny + 0.25 * dy),
        (maxx - 0.2 * dx, maxy - 0.25 * dy),
        (minx + 0.2 * dx, maxy - 0.25 * dy),
    ])

    sources = [
        {"geometry": arterial.intersection(study_poly_wgs84), "base_dba": 71.0, "source_type": "Primary Arterial Traffic", "kind": "road", "weight": 2},
        {"geometry": cross_road.intersection(study_poly_wgs84), "base_dba": 66.5, "source_type": "Collector Road Traffic", "kind": "road", "weight": 2},
        {"geometry": local_loop.intersection(study_poly_wgs84), "base_dba": 55.5, "source_type": "Local Street Traffic", "kind": "road", "weight": 1},
    ]

    zones = [
        {
            "zone_name": "North-West Sensitive Precinct",
            "land_use": "Quiet/Sensitive",
            "population_density": 3100.0,
            "sensitive_receptors": 3,
            "geometry": box(minx, cy, cx, maxy).intersection(study_poly_wgs84),
        },
        {
            "zone_name": "North-East Residential Sector",
            "land_use": "Residential",
            "population_density": 6500.0,
            "sensitive_receptors": 1,
            "geometry": box(cx, cy, maxx, maxy).intersection(study_poly_wgs84),
        },
        {
            "zone_name": "Central-South Commercial Corridor",
            "land_use": "Commercial",
            "population_density": 4900.0,
            "sensitive_receptors": 1,
            "geometry": box(cx, miny, maxx, cy).intersection(study_poly_wgs84),
        },
        {
            "zone_name": "South-West Greenbelt & Housing",
            "land_use": "Residential",
            "population_density": 4200.0,
            "sensitive_receptors": 1,
            "geometry": box(minx, miny, cx, cy).intersection(study_poly_wgs84),
        },
    ]
    zones = [z for z in zones if not z["geometry"].is_empty]
    return sources, zones


def _ensure_non_empty_zones(
    zone_polys: list[dict[str, Any]],
    study_poly_wgs84: Polygon,
) -> gpd.GeoDataFrame:
    """Normalize, deduplicate, and guarantee meaningful zone polygons for the study region."""
    if not zone_polys:
        minx, miny, maxx, maxy = study_poly_wgs84.bounds
        cx, cy = 0.5 * (minx + maxx), 0.5 * (miny + maxy)
        zone_polys = [
            {
                "zone_name": "North-West Study Sector",
                "land_use": "Residential",
                "population_density": 5500.0,
                "sensitive_receptors": 1,
                "geometry": box(minx, cy, cx, maxy).intersection(study_poly_wgs84),
            },
            {
                "zone_name": "North-East Study Sector",
                "land_use": "Commercial",
                "population_density": 4800.0,
                "sensitive_receptors": 1,
                "geometry": box(cx, cy, maxx, maxy).intersection(study_poly_wgs84),
            },
            {
                "zone_name": "South-West Study Sector",
                "land_use": "Quiet/Sensitive",
                "population_density": 2200.0,
                "sensitive_receptors": 2,
                "geometry": box(minx, miny, cx, cy).intersection(study_poly_wgs84),
            },
            {
                "zone_name": "South-East Study Sector",
                "land_use": "Residential",
                "population_density": 5800.0,
                "sensitive_receptors": 1,
                "geometry": box(cx, miny, maxx, cy).intersection(study_poly_wgs84),
            },
        ]

    # Sort so smaller, high-priority sensitive precincts appear above huge background areas, cap at 20.
    priority_rank = {"Quiet/Sensitive": 0, "Commercial": 1, "Residential": 2, "Industrial": 3}
    cleaned = [z for z in zone_polys if not z["geometry"].is_empty]
    cleaned.sort(key=lambda z: (priority_rank.get(z["land_use"], 4), -z["geometry"].area))
    cleaned = cleaned[:20]

    for idx, z in enumerate(cleaned, start=1):
        z["zone_id"] = f"OSM-Z{idx:02d}"

    return gpd.GeoDataFrame(
        [
            {k: v for k, v in z.items() if k != "geometry"}
            for z in cleaned
        ],
        geometry=[z["geometry"] for z in cleaned],
        crs="EPSG:4326",
    )


def _sample_points_on_geometry(geom: Any, step_m: float, max_pts: int) -> list[Point]:
    """Sample evenly spaced points along a LineString or MultiLineString in metric CRS."""
    lines = list(geom.geoms) if hasattr(geom, "geoms") else [geom]
    pts: list[Point] = []
    for line in lines:
        if line.geom_type != "LineString" or line.length <= 1.0:
            continue
        count = max(1, min(max_pts, int(line.length / step_m) + 1))
        for i in range(count):
            frac = (i + 0.5) / count
            pts.append(line.interpolate(frac, normalized=True))
    return pts


def fetch_and_model_region(
    *,
    output_dir: Path,
    cache_dir: Path,
    center_lat: float | None = None,
    center_lon: float | None = None,
    radius_m: float = 1000.0,
    polygon_coords: list[list[float]] | None = None,
    period: str = "Day",
    traffic_density: Literal["Low", "Moderate", "Heavy"] = "Moderate",
) -> OsmFetchResult:
    """Fetch OSM roads/zones for a clicked region and model acoustic point readings."""
    output_dir.mkdir(parents=True, exist_ok=True)
    is_polygon = bool(polygon_coords and len(polygon_coords) >= 3)
    study_poly_wgs84, clat, clon, approx_radius_m = _build_study_geometry_wgs84(
        center_lat=center_lat,
        center_lon=center_lon,
        radius_m=radius_m,
        polygon_coords=polygon_coords,
    )

    norm_period = period if period in PERIOD_ADJUSTMENT_DBA else "Day"
    period_delta = PERIOD_ADJUSTMENT_DBA[norm_period]
    traffic_delta = TRAFFIC_ADJUSTMENT_DBA.get(traffic_density, 0.0)
    ambient_floor = AMBIENT_FLOOR_DBA[norm_period]

    key_payload = (
        f"poly:{json.dumps(polygon_coords)}"
        if is_polygon
        else f"circle:{clat:.6f},{clon:.6f},{int(round(approx_radius_m))}"
    )
    cache_key = hashlib.sha256(key_payload.encode("utf-8")).hexdigest()[:16]
    query = _build_overpass_query(study_poly_wgs84, clat, clon, approx_radius_m, is_polygon)

    osm_json, data_source, warnings = _fetch_overpass_with_cache(query, cache_key, cache_dir)

    line_sources: list[dict[str, Any]] = []
    zone_polys: list[dict[str, Any]] = []

    if osm_json is not None:
        line_sources, zone_polys, _ = _reconstruct_osm_features(osm_json, study_poly_wgs84)
        if not line_sources and not zone_polys:
            warnings.append(
                "OpenStreetMap returned no mapped roads or land-use features inside this region; "
                "augmented with local synthetic street geometry."
            )
            line_sources, zone_polys = _synthesize_local_fallback_features(
                study_poly_wgs84, clat, clon, approx_radius_m
            )
            data_source = "synthetic_fallback"
    else:
        warnings.append(
            "OpenStreetMap Overpass API was unreachable or rate-limited; "
            "generated local synthetic street and zone geometry around the clicked location."
        )
        line_sources, zone_polys = _synthesize_local_fallback_features(
            study_poly_wgs84, clat, clon, approx_radius_m
        )

    zones_wgs84 = _ensure_non_empty_zones(zone_polys, study_poly_wgs84)
    metric_crs = estimate_metric_crs(zones_wgs84)
    study_metric = gpd.GeoSeries([study_poly_wgs84], crs="EPSG:4326").to_crs(metric_crs).iloc[0]

    # Project acoustic sources to metric CRS for exact distance-decay calculation.
    sources_metric: list[dict[str, Any]] = []
    if line_sources:
        src_gdf = gpd.GeoDataFrame(
            [{k: v for k, v in s.items() if k != "geometry"} for s in line_sources],
            geometry=[s["geometry"] for s in line_sources],
            crs="EPSG:4326",
        ).to_crs(metric_crs)
        for _, row in src_gdf.iterrows():
            if row.geometry is not None and not row.geometry.is_empty:
                sources_metric.append({
                    "geometry": row.geometry,
                    "base_dba": float(row["base_dba"]),
                    "source_type": str(row["source_type"]),
                    "kind": str(row["kind"]),
                    "weight": int(row["weight"]),
                })

    # Generate candidate monitoring points: along major/minor roads + interior grid across study area.
    sample_pts_metric: list[Point] = []
    step_m = max(120.0, approx_radius_m / 4.5)
    major_sources = [s for s in sources_metric if s["weight"] >= 2]
    minor_sources = [s for s in sources_metric if s["weight"] < 2]

    for s in major_sources[:25]:
        if s["geometry"].geom_type == "Point":
            sample_pts_metric.append(s["geometry"])
        else:
            sample_pts_metric.extend(_sample_points_on_geometry(s["geometry"], step_m=step_m, max_pts=4))

    for s in minor_sources[:20]:
        if s["geometry"].geom_type != "Point":
            sample_pts_metric.extend(_sample_points_on_geometry(s["geometry"], step_m=step_m * 1.4, max_pts=2))

    # Add uniform interior receptor grid so quiet parks/interiors & edges are evenly represented.
    minx, miny, maxx, maxy = study_metric.bounds
    nx, ny = 7, 7
    for gx in np.linspace(minx + 0.08 * (maxx - minx), maxx - 0.08 * (maxx - minx), nx):
        for gy in np.linspace(miny + 0.08 * (maxy - miny), maxy - 0.08 * (maxy - miny), ny):
            cand = Point(float(gx), float(gy))
            if study_metric.contains(cand):
                sample_pts_metric.append(cand)

    # Deduplicate points within 45 m to keep sensor distribution clean and fast.
    deduped_pts: list[Point] = []
    for cand in sample_pts_metric:
        if all(cand.distance(existing) >= 45.0 for existing in deduped_pts):
            deduped_pts.append(cand)
        if len(deduped_pts) >= 95:
            break

    if not deduped_pts:
        deduped_pts = [study_metric.centroid]

    # Evaluate logarithmic acoustic summation + geometric distance decay at every point.
    pts_wgs84_geom = gpd.GeoSeries(deduped_pts, crs=metric_crs).to_crs("EPSG:4326")
    rng = np.random.default_rng(int(cache_key, 16) % (2**31))

    point_rows: list[dict[str, Any]] = []
    for idx, (pt_m, pt_ll) in enumerate(zip(deduped_pts, pts_wgs84_geom), start=1):
        energy_sum = math.pow(10.0, ambient_floor / 10.0)
        dominant_source = "Ambient / Urban Background"
        max_contrib_dba = ambient_floor

        for src in sources_metric:
            dist = max(10.0, float(pt_m.distance(src["geometry"])))
            if dist > 850.0:
                continue
            # Line-source cylindrical spreading (~12.5*log10(d/15)) + air/ground excess attenuation.
            attenuation = 12.5 * math.log10(dist / 15.0) + 0.008 * max(0.0, dist - 15.0)
            contrib_dba = src["base_dba"] + period_delta + traffic_delta - attenuation
            if contrib_dba > 25.0:
                energy_sum += math.pow(10.0, contrib_dba / 10.0)
                if contrib_dba > max_contrib_dba:
                    max_contrib_dba = contrib_dba
                    dominant_source = src["source_type"]

        modeled_dba = float(np.clip(10.0 * math.log10(energy_sum) + rng.normal(0.0, 0.8), 35.0, 92.0))
        point_rows.append({
            "sensor_id": f"OSM-{idx:03d}",
            "latitude": round(float(pt_ll.y), 6),
            "longitude": round(float(pt_ll.x), 6),
            "dBA": round(modeled_dba, 1),
            "period": norm_period,
            "source_type": dominant_source,
        })

    points_csv_path = output_dir / "osm_points.csv"
    zones_geojson_path = output_dir / "osm_zones.geojson"

    pd.DataFrame(point_rows).to_csv(points_csv_path, index=False)
    zones_wgs84.to_file(zones_geojson_path, driver="GeoJSON")

    roads_cnt = sum(1 for s in line_sources if s["kind"] == "road")
    rails_cnt = sum(1 for s in line_sources if s["kind"] == "rail")

    return OsmFetchResult(
        points_csv_path=points_csv_path,
        zones_geojson_path=zones_geojson_path,
        data_source=data_source,
        roads_count=roads_cnt,
        railways_count=rails_cnt,
        zones_count=len(zones_wgs84),
        points_count=len(point_rows),
        warnings=warnings,
    )
