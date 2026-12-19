"""FastAPI backend for the Spatial Noise Mapping & Intervention Assessment web app."""

from __future__ import annotations

import json
import math
import re
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

import geopandas as gpd
import pandas as pd
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from shapely.geometry import Polygon

from main import PipelineOutputs, run_pipeline
from src.intervention_engine import DEFAULT_THRESHOLDS
from src.noise_processor import SUPPORTED_POINT_EXTENSIONS, SUPPORTED_ZONE_EXTENSIONS, NoiseValidationError
from src.osm_data_fetcher import fetch_and_model_region
from src.qgis_mapper import ACOUSTIC_BANDS, is_pyqgis_available

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = PROJECT_ROOT / "web"
WEB_RUNS_ROOT = PROJECT_ROOT / "outputs" / "web_runs"

ALLOWED_ARTIFACT_NAMES = {
    "noise_map.png",
    "noise_map.pdf",
    "noise_assessment.gpkg",
    "noise_assessment.qgz",
    "noise_surface.tif",
    "intervention_assessment.json",
    "intervention_report.md",
}

SAFE_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{4,64}$")


class InlineNoisePoint(BaseModel):
    """Single noise measurement submitted from the web map builder or inline table."""

    sensor_id: str | None = None
    latitude: float
    longitude: float
    dba: float
    period: str = "Day"
    land_use: str = "Residential"
    source_type: str = "Arterial Road Traffic"
    timestamp: str = ""


class InlineZonePolygon(BaseModel):
    """Custom polygon zone drawn in the web UI ([lon, lat] vertex ring)."""

    zone_id: str | None = None
    zone_name: str = "Custom Study Zone"
    land_use: str = "Residential"
    population_density: float | None = None
    sensitive_receptors: int | None = None
    coordinates: list[list[float]] = Field(min_length=3)


class InlineAnalyzeRequest(BaseModel):
    """Zero-file analysis payload: accepts map-placed points/zones OR raw CSV/GeoJSON text."""

    points: list[InlineNoisePoint] = Field(default_factory=list)
    csv_text: str = ""
    zones: list[InlineZonePolygon] = Field(default_factory=list)
    zones_geojson: str = ""
    input_crs: str = ""
    period_filter: str = ""
    on_invalid: Literal["raise", "drop"] = "drop"
    grid_resolution_m: float = 25.0
    thresholds_json: str = ""
    export_pdf: bool = False
    backend: Literal["auto", "pyqgis", "fallback"] = "auto"


class AnalyzeRegionRequest(BaseModel):
    """Map-selected study area and acoustic modeling options."""

    center_lat: float | None = Field(default=None, ge=-90.0, le=90.0)
    center_lon: float | None = Field(default=None, ge=-180.0, le=180.0)
    radius_m: float = Field(default=1000.0, ge=100.0, le=5000.0)
    polygon_coordinates: list[list[float]] = Field(default_factory=list, max_length=100)
    period: Literal["Day", "Evening", "Night"] = "Day"
    traffic_density: Literal["Low", "Moderate", "Heavy"] = "Moderate"
    grid_resolution_m: float = 25.0
    thresholds_json: str = ""
    export_pdf: bool = False
    backend: Literal["auto", "pyqgis", "fallback"] = "auto"


def _load_gpkg_layer_wgs84(gpkg_path: Path, layer_name: str) -> dict[str, Any]:
    """Read a layer from GeoPackage, reproject to EPSG:4326, and return GeoJSON dict."""
    try:
        available = set(gpd.list_layers(gpkg_path)["name"].tolist())
    except Exception:
        return {"type": "FeatureCollection", "features": []}

    if layer_name not in available:
        return {"type": "FeatureCollection", "features": []}

    gdf = gpd.read_file(gpkg_path, layer=layer_name)
    if gdf.empty:
        return {"type": "FeatureCollection", "features": []}

    gdf_wgs84 = gdf.to_crs("EPSG:4326")
    return json.loads(gdf_wgs84.to_json())


def _parse_custom_thresholds(thresholds_json: str | None, run_dir: Path) -> Path | None:
    """Validate optional custom thresholds JSON string and write to run_dir."""
    if not thresholds_json or not thresholds_json.strip():
        return None
    try:
        parsed = json.loads(thresholds_json)
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail=f"Invalid custom thresholds JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise HTTPException(status_code=400, detail="Custom thresholds must be a JSON object mapping land-use to periods.")

    for lu, periods in parsed.items():
        if not isinstance(periods, dict):
            raise HTTPException(status_code=400, detail=f"Threshold entry for '{lu}' must be an object.")
        for per, val in periods.items():
            try:
                num = float(val)
            except (TypeError, ValueError) as exc:
                raise HTTPException(status_code=400, detail=f"Threshold '{lu}.{per}' must be numeric.") from exc
            if not (0.0 <= num <= 140.0):
                raise HTTPException(status_code=400, detail=f"Threshold '{lu}.{per}' must be between 0 and 140 dBA.")

    cfg_path = run_dir / "custom_thresholds.json"
    cfg_path.write_text(json.dumps(parsed, indent=2), encoding="utf-8")
    return cfg_path


def _serialize_pipeline_response(run_id: str, outputs: PipelineOutputs) -> dict[str, Any]:
    """Build the unified JSON response payload consumed by the web frontend."""
    gpkg_path = outputs.map_artifacts.gpkg_path
    assessment = outputs.assessment

    artifacts: dict[str, str] = {}
    candidate_paths = [
        outputs.map_artifacts.map_png_path,
        outputs.map_artifacts.map_pdf_path,
        outputs.map_artifacts.gpkg_path,
        outputs.map_artifacts.qgz_path,
        outputs.map_artifacts.raster_tif_path,
        outputs.json_report_path,
        outputs.markdown_report_path,
    ]
    for path in candidate_paths:
        if path is not None and path.exists():
            artifacts[path.name] = f"/api/runs/{run_id}/artifacts/{path.name}"

    warnings = list(outputs.processed_data.points_validation.warnings)
    if outputs.processed_data.zones_validation:
        warnings.extend(outputs.processed_data.zones_validation.warnings)

    report_markdown = outputs.markdown_report_path.read_text(encoding="utf-8")

    payload = {
        "run_id": run_id,
        "summary": {
            "generated_at_utc": assessment.generated_at_utc,
            "backend_used": outputs.map_artifacts.backend_used,
            "metric_crs": assessment.metric_crs,
            "total_observations": assessment.total_observations,
            "total_exceeding_observations": assessment.total_exceeding_observations,
            "dropped_rows": outputs.processed_data.points_validation.dropped_rows,
            "overall_leq_dba": assessment.overall_leq_dba,
            "thresholds_used": assessment.thresholds_used,
            "warnings": warnings,
        },
        "zone_assessments": [asdict(z) for z in assessment.zone_assessments],
        "top_point_hotspots": [
            {
                "sensor_id": str(row["sensor_id"]),
                "zone_id": str(row["zone_id"]),
                "zone_name": str(row["zone_name"]),
                "land_use": str(row["land_use"]),
                "period": str(row["period"]),
                "measured_dba": float(row["dba"]),
                "threshold_dba": float(row["threshold_dba"]),
                "exceedance_dba": float(row["exceedance_dba"]),
                "source_type": str(row["source_type"]),
                "latitude": float(row["latitude"]),
                "longitude": float(row["longitude"]),
            }
            for _, row in assessment.hotspots_metric.head(20).iterrows()
        ],
        "layers_geojson": {
            "contours": _load_gpkg_layer_wgs84(gpkg_path, "noise_contours"),
            "zones": _load_gpkg_layer_wgs84(gpkg_path, "zones"),
            "points": _load_gpkg_layer_wgs84(gpkg_path, "noise_points"),
            "hotspots": _load_gpkg_layer_wgs84(gpkg_path, "hotspots"),
        },
        "artifacts": artifacts,
        "report_markdown": report_markdown,
    }
    _save_run_snapshot(run_id, payload)
    return payload


def _save_run_snapshot(run_id: str, payload: dict[str, Any]) -> None:
    """Persist run payload for mobile run-history browsing and reload."""
    snapshot_path = WEB_RUNS_ROOT / run_id / "run_snapshot.json"
    snapshot_path.parent.mkdir(parents=True, exist_ok=True)
    snapshot_path.write_text(json.dumps(payload), encoding="utf-8")


def _save_upload(upload: UploadFile, target_dir: Path, allowed_extensions: set[str], label: str) -> Path:
    """Validate extension and save an uploaded file safely inside target_dir."""
    raw_name = Path(upload.filename or "").name
    ext = Path(raw_name).suffix.lower()
    if ext not in allowed_extensions:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported {label} file extension '{ext}'. Allowed: {sorted(allowed_extensions)}",
        )

    safe_stem = re.sub(r"[^a-zA-Z0-9._-]", "_", Path(raw_name).stem)[:60] or label
    dest = target_dir / f"{safe_stem}{ext}"
    content = upload.file.read()
    if not content:
        raise HTTPException(status_code=400, detail=f"Uploaded {label} file '{raw_name}' is empty.")
    dest.write_bytes(content)
    return dest


def create_app() -> FastAPI:
    """Construct and configure the FastAPI application."""
    app = FastAPI(
        title="Spatial Noise Mapper & Intervention Studio",
        description="Web GIS interface for spatial acoustic mapping, QGIS export, and urban noise abatement planning.",
        version="1.0.0",
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )

    WEB_DIR.mkdir(parents=True, exist_ok=True)
    WEB_RUNS_ROOT.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_path = WEB_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend index.html not found.")
        return HTMLResponse(index_path.read_text(encoding="utf-8"))

    @app.get("/mobile", response_class=HTMLResponse)
    def serve_mobile() -> HTMLResponse:
        mobile_path = WEB_DIR / "mobile.html"
        if not mobile_path.exists():
            raise HTTPException(status_code=404, detail="Mobile PWA mobile.html not found.")
        return HTMLResponse(mobile_path.read_text(encoding="utf-8"))

    @app.get("/manifest.webmanifest")
    def serve_manifest() -> FileResponse:
        manifest_path = WEB_DIR / "manifest.webmanifest"
        if not manifest_path.exists():
            raise HTTPException(status_code=404, detail="Manifest not found.")
        return FileResponse(manifest_path, media_type="application/manifest+json")

    @app.get("/sw.js")
    def serve_service_worker() -> FileResponse:
        sw_path = WEB_DIR / "sw.js"
        if not sw_path.exists():
            raise HTTPException(status_code=404, detail="Service worker not found.")
        return FileResponse(sw_path, media_type="application/javascript")

    @app.get("/api/runs")
    def list_runs(limit: int = 20) -> dict[str, Any]:
        """List recent analysis runs for mobile history browsing."""
        items: list[dict[str, Any]] = []
        if WEB_RUNS_ROOT.exists():
            candidates = sorted(
                WEB_RUNS_ROOT.glob("*/run_snapshot.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for snap_path in candidates[: max(1, min(50, limit))]:
                try:
                    snap = json.loads(snap_path.read_text(encoding="utf-8"))
                    s = snap.get("summary", {})
                    zones = snap.get("zone_assessments", [])
                    top_z = zones[0] if zones else {}
                    items.append({
                        "run_id": snap.get("run_id", snap_path.parent.name),
                        "generated_at_utc": s.get("generated_at_utc", ""),
                        "overall_leq_dba": s.get("overall_leq_dba"),
                        "total_observations": s.get("total_observations", 0),
                        "total_exceeding_observations": s.get("total_exceeding_observations", 0),
                        "zones_count": len(zones),
                        "top_zone_name": top_z.get("zone_name", ""),
                        "top_priority_tier": top_z.get("priority_tier", ""),
                        "region": snap.get("region"),
                    })
                except Exception:
                    continue
        return {"runs": items}

    @app.get("/api/runs/{run_id}")
    def get_run_snapshot(run_id: str) -> dict[str, Any]:
        """Fetch a previously saved run payload by run_id."""
        if not SAFE_RUN_ID_RE.match(run_id):
            raise HTTPException(status_code=404, detail="Run not found.")
        snap_path = (WEB_RUNS_ROOT / run_id / "run_snapshot.json").resolve()
        if WEB_RUNS_ROOT.resolve() not in snap_path.parents or not snap_path.exists():
            raise HTTPException(status_code=404, detail="Run snapshot not found.")
        return json.loads(snap_path.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "pyqgis_available": is_pyqgis_available(),
            "default_thresholds": DEFAULT_THRESHOLDS,
            "acoustic_bands": [
                {"min": b[0], "max": b[1], "label": b[2], "color": b[3]}
                for b in ACOUSTIC_BANDS
            ],
        }

    @app.post("/api/run-demo")
    def run_demo_endpoint(
        period_filter: str = Form(default=""),
        grid_resolution_m: float = Form(default=25.0),
        thresholds_json: str = Form(default=""),
        export_pdf: bool = Form(default=False),
        backend: Literal["auto", "pyqgis", "fallback"] = Form(default="auto"),
    ) -> dict[str, Any]:
        run_id = f"demo-{uuid.uuid4().hex[:10]}"
        run_dir = WEB_RUNS_ROOT / run_id
        data_dir = run_dir / "data"
        out_dir = run_dir / "outputs"
        run_dir.mkdir(parents=True, exist_ok=True)

        thresholds_path = _parse_custom_thresholds(thresholds_json, run_dir)
        period_val = period_filter.strip() or None
        res_clamped = float(max(10.0, min(100.0, grid_resolution_m)))

        try:
            outputs = run_pipeline(
                demo=True,
                period_filter=period_val,
                thresholds_path=thresholds_path,
                data_dir=data_dir,
                output_dir=out_dir,
                backend=backend,
                grid_resolution_m=res_clamped,
                export_pdf=export_pdf,
            )
        except (NoiseValidationError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return _serialize_pipeline_response(run_id, outputs)

    @app.post("/api/analyze")
    def analyze_uploaded_endpoint(
        points_file: UploadFile = File(...),
        zones_file: UploadFile | None = File(default=None),
        points_layer: str = Form(default=""),
        zones_layer: str = Form(default=""),
        input_crs: str = Form(default=""),
        period_filter: str = Form(default=""),
        on_invalid: Literal["raise", "drop"] = Form(default="drop"),
        grid_resolution_m: float = Form(default=25.0),
        thresholds_json: str = Form(default=""),
        export_pdf: bool = Form(default=False),
        backend: Literal["auto", "pyqgis", "fallback"] = Form(default="auto"),
    ) -> dict[str, Any]:
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        run_dir = WEB_RUNS_ROOT / run_id
        upload_dir = run_dir / "uploads"
        out_dir = run_dir / "outputs"
        upload_dir.mkdir(parents=True, exist_ok=True)

        pts_path = _save_upload(points_file, upload_dir, SUPPORTED_POINT_EXTENSIONS, "points")
        zns_path: Path | None = None
        if zones_file is not None and (zones_file.filename or "").strip():
            zns_path = _save_upload(zones_file, upload_dir, SUPPORTED_ZONE_EXTENSIONS, "zones")

        thresholds_path = _parse_custom_thresholds(thresholds_json, run_dir)
        res_clamped = float(max(10.0, min(100.0, grid_resolution_m)))

        try:
            outputs = run_pipeline(
                demo=False,
                points_path=pts_path,
                zones_path=zns_path,
                points_layer=points_layer.strip() or None,
                zones_layer=zones_layer.strip() or None,
                input_crs=input_crs.strip() or None,
                on_invalid=on_invalid,
                period_filter=period_filter.strip() or None,
                thresholds_path=thresholds_path,
                output_dir=out_dir,
                backend=backend,
                grid_resolution_m=res_clamped,
                export_pdf=export_pdf,
            )
        except (NoiseValidationError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return _serialize_pipeline_response(run_id, outputs)

    @app.post("/api/analyze-inline")
    def analyze_inline_endpoint(req: InlineAnalyzeRequest) -> dict[str, Any]:
        run_id = f"inline-{uuid.uuid4().hex[:10]}"
        run_dir = WEB_RUNS_ROOT / run_id
        input_dir = run_dir / "inline_input"
        out_dir = run_dir / "outputs"
        input_dir.mkdir(parents=True, exist_ok=True)

        pts_path = input_dir / "inline_points.csv"
        if req.csv_text and req.csv_text.strip():
            pts_path.write_text(req.csv_text.strip() + "\n", encoding="utf-8")
        elif req.points:
            rows = []
            for idx, pt in enumerate(req.points, start=1):
                rows.append({
                    "sensor_id": pt.sensor_id or f"MAP-{idx:03d}",
                    "latitude": pt.latitude,
                    "longitude": pt.longitude,
                    "dBA": pt.dba,
                    "timestamp": pt.timestamp,
                    "period": pt.period,
                    "land_use": pt.land_use,
                    "source_type": pt.source_type,
                })
            pd.DataFrame(rows).to_csv(pts_path, index=False)
        else:
            raise HTTPException(
                status_code=400,
                detail="Add at least one sensor point on the map or paste CSV rows before analyzing.",
            )

        zns_path: Path | None = None
        if req.zones_geojson and req.zones_geojson.strip():
            zns_path = input_dir / "inline_zones.geojson"
            zns_path.write_text(req.zones_geojson.strip(), encoding="utf-8")
        elif req.zones:
            zone_records = []
            zone_geoms = []
            for idx, z in enumerate(req.zones, start=1):
                ring = [list(c[:2]) for c in z.coordinates]
                if ring[0] != ring[-1]:
                    ring.append(ring[0])
                poly = Polygon(ring)
                if not poly.is_valid:
                    poly = poly.buffer(0)
                if poly.is_empty:
                    raise HTTPException(status_code=400, detail=f"Custom zone '{z.zone_name}' has an invalid polygon.")
                rec: dict[str, Any] = {
                    "zone_id": z.zone_id or f"CZ-{idx:02d}",
                    "zone_name": z.zone_name,
                    "land_use": z.land_use,
                }
                if z.population_density is not None:
                    rec["population_density"] = z.population_density
                if z.sensitive_receptors is not None:
                    rec["sensitive_receptors"] = z.sensitive_receptors
                zone_records.append(rec)
                zone_geoms.append(poly)

            zones_gdf = gpd.GeoDataFrame(zone_records, geometry=zone_geoms, crs="EPSG:4326")
            zns_path = input_dir / "inline_zones.geojson"
            zones_gdf.to_file(zns_path, driver="GeoJSON")

        thresholds_path = _parse_custom_thresholds(req.thresholds_json, run_dir)
        res_clamped = float(max(10.0, min(100.0, req.grid_resolution_m)))

        try:
            outputs = run_pipeline(
                demo=False,
                points_path=pts_path,
                zones_path=zns_path,
                input_crs=req.input_crs.strip() or None,
                on_invalid=req.on_invalid,
                period_filter=req.period_filter.strip() or None,
                thresholds_path=thresholds_path,
                output_dir=out_dir,
                backend=req.backend,
                grid_resolution_m=res_clamped,
                export_pdf=req.export_pdf,
            )
        except (NoiseValidationError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return _serialize_pipeline_response(run_id, outputs)

    @app.post("/api/analyze-region")
    def analyze_region_endpoint(req: AnalyzeRegionRequest) -> dict[str, Any]:
        has_center = req.center_lat is not None and req.center_lon is not None
        has_partial_center = (req.center_lat is None) != (req.center_lon is None)
        has_polygon = len(req.polygon_coordinates) >= 3
        if has_partial_center or has_center == has_polygon:
            raise HTTPException(
                status_code=400,
                detail="Provide either center_lat/center_lon with radius_m or polygon_coordinates.",
            )
        if any(
            len(coord) != 2
            or not all(math.isfinite(value) for value in coord)
            or not -180.0 <= coord[0] <= 180.0
            or not -90.0 <= coord[1] <= 90.0
            for coord in req.polygon_coordinates
        ):
            raise HTTPException(status_code=400, detail="Polygon coordinates must be finite [longitude, latitude] pairs.")

        run_id = f"region-{uuid.uuid4().hex[:10]}"
        run_dir = WEB_RUNS_ROOT / run_id
        data_dir = run_dir / "data"
        out_dir = run_dir / "outputs"
        cache_dir = WEB_RUNS_ROOT / "osm_cache"
        run_dir.mkdir(parents=True, exist_ok=True)

        try:
            fetched = fetch_and_model_region(
                output_dir=data_dir,
                cache_dir=cache_dir,
                center_lat=req.center_lat,
                center_lon=req.center_lon,
                radius_m=req.radius_m,
                polygon_coords=req.polygon_coordinates or None,
                period=req.period,
                traffic_density=req.traffic_density,
            )
            thresholds_path = _parse_custom_thresholds(req.thresholds_json, run_dir)
            outputs = run_pipeline(
                points_path=fetched.points_csv_path,
                zones_path=fetched.zones_geojson_path,
                period_filter=req.period,
                thresholds_path=thresholds_path,
                output_dir=out_dir,
                backend=req.backend,
                grid_resolution_m=float(max(10.0, min(100.0, req.grid_resolution_m))),
                export_pdf=req.export_pdf,
            )
        except (NoiseValidationError, FileNotFoundError, ValueError, RuntimeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        response = _serialize_pipeline_response(run_id, outputs)
        response["region"] = {
            "data_source": fetched.data_source,
            "roads_count": fetched.roads_count,
            "railways_count": fetched.railways_count,
            "zones_count": fetched.zones_count,
            "points_count": fetched.points_count,
            "period": req.period,
            "traffic_density": req.traffic_density,
        }
        response["summary"]["warnings"].extend(fetched.warnings)
        _save_run_snapshot(run_id, response)
        return response

    @app.get("/api/runs/{run_id}/artifacts/{filename}")
    def download_artifact(run_id: str, filename: str) -> FileResponse:
        if not SAFE_RUN_ID_RE.match(run_id) or filename not in ALLOWED_ARTIFACT_NAMES:
            raise HTTPException(status_code=404, detail="Artifact not found.")

        artifact_path = (WEB_RUNS_ROOT / run_id / "outputs" / filename).resolve()
        expected_root = WEB_RUNS_ROOT.resolve()
        if expected_root not in artifact_path.parents or not artifact_path.exists():
            raise HTTPException(status_code=404, detail="Artifact file does not exist.")

        media_types = {
            ".png": "image/png",
            ".pdf": "application/pdf",
            ".json": "application/json",
            ".md": "text/markdown",
            ".gpkg": "application/geopackage+sqlite3",
            ".qgz": "application/octet-stream",
            ".tif": "image/tiff",
        }
        return FileResponse(
            path=artifact_path,
            media_type=media_types.get(artifact_path.suffix.lower(), "application/octet-stream"),
            filename=filename if artifact_path.suffix.lower() not in {".png"} else None,
        )

    return app
