"""Tests for the FastAPI web application endpoints and artifact serving."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from src.noise_processor import generate_synthetic_dataset
from src.osm_data_fetcher import OsmFetchResult
from src.web_api import create_app

client = TestClient(create_app())


def test_index_and_health_endpoints() -> None:
    """Root HTML UI and /api/health respond successfully."""
    home = client.get("/")
    assert home.status_code == 200
    assert "Spatial Noise Mapper" in home.text

    health = client.get("/api/health")
    assert health.status_code == 200
    payload = health.json()
    assert payload["status"] == "ok"
    assert len(payload["acoustic_bands"]) == 8
    assert "Residential" in payload["default_thresholds"]


def test_web_run_demo_and_artifact_download() -> None:
    """POST /api/run-demo returns GeoJSON layers, zone assessments, and downloadable artifacts."""
    resp = client.post(
        "/api/run-demo",
        data={"grid_resolution_m": "45", "export_pdf": "false", "backend": "fallback"},
    )
    assert resp.status_code == 200
    data = resp.json()

    assert data["summary"]["total_observations"] == 90
    assert len(data["zone_assessments"]) == 5
    assert len(data["layers_geojson"]["contours"]["features"]) >= 1
    assert len(data["layers_geojson"]["zones"]["features"]) == 5
    assert len(data["layers_geojson"]["points"]["features"]) == 90

    png_url = data["artifacts"]["noise_map.png"]
    qgz_url = data["artifacts"]["noise_assessment.qgz"]

    png_resp = client.get(png_url)
    assert png_resp.status_code == 200
    assert png_resp.headers["content-type"].startswith("image/png")
    assert len(png_resp.content) > 10_000

    qgz_resp = client.get(qgz_url)
    assert qgz_resp.status_code == 200
    assert len(qgz_resp.content) > 500


def test_web_analyze_custom_upload_and_validation_errors(tmp_path: Path) -> None:
    """POST /api/analyze processes uploaded CSV+GeoJSON and rejects invalid uploads with HTTP 400."""
    pts_file, zones_file = generate_synthetic_dataset(output_dir=tmp_path, seed=19)

    with pts_file.open("rb") as pf, zones_file.open("rb") as zf:
        resp = client.post(
            "/api/analyze",
            files={
                "points_file": ("custom_pts.csv", pf, "text/csv"),
                "zones_file": ("custom_zones.geojson", zf, "application/geo+json"),
            },
            data={"grid_resolution_m": "50", "on_invalid": "drop", "backend": "fallback"},
        )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["summary"]["total_observations"] == 90
    assert "noise_assessment.gpkg" in payload["artifacts"]

    # Invalid extension must be rejected cleanly with HTTP 400.
    bad_resp = client.post(
        "/api/analyze",
        files={"points_file": ("bad.txt", b"hello", "text/plain")},
    )
    assert bad_resp.status_code == 400

    # Path traversal or unknown artifact must return 404.
    not_found = client.get(f"/api/runs/{payload['run_id']}/artifacts/secret.txt")
    assert not_found.status_code == 404


def test_web_analyze_inline_map_points_and_zones() -> None:
    """POST /api/analyze-inline processes map-clicked points and drawn zone polygons with zero files."""
    resp = client.post(
        "/api/analyze-inline",
        json={
            "points": [
                {
                    "latitude": 48.8566,
                    "longitude": 2.3522,
                    "dba": 71.5,
                    "period": "Night",
                    "land_use": "Quiet/Sensitive",
                    "source_type": "Arterial Road Traffic",
                },
                {
                    "latitude": 48.8575,
                    "longitude": 2.3540,
                    "dba": 64.0,
                    "period": "Day",
                    "land_use": "Quiet/Sensitive",
                    "source_type": "HVAC / Mechanical",
                },
            ],
            "zones": [
                {
                    "zone_name": "Central Hospital Precinct",
                    "land_use": "Quiet/Sensitive",
                    "coordinates": [
                        [2.350, 48.855],
                        [2.356, 48.855],
                        [2.356, 48.859],
                        [2.350, 48.859],
                    ],
                }
            ],
            "grid_resolution_m": 40.0,
            "backend": "fallback",
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["summary"]["total_observations"] == 2
    assert data["summary"]["total_exceeding_observations"] == 2
    assert data["zone_assessments"][0]["zone_name"] == "Central Hospital Precinct"
    assert data["zone_assessments"][0]["priority_tier"] == "Critical"
    assert "noise_assessment.qgz" in data["artifacts"]


def test_web_analyze_inline_pasted_csv_and_single_point() -> None:
    """POST /api/analyze-inline supports raw pasted CSV and single-point extents, rejecting empty payloads."""
    csv_resp = client.post(
        "/api/analyze-inline",
        json={
            "csv_text": "latitude,longitude,dBA,period,land_use,source_type\n35.6762,139.6503,72.0,Day,Residential,Construction Activity",
            "grid_resolution_m": 30.0,
            "backend": "fallback",
        },
    )
    assert csv_resp.status_code == 200
    payload = csv_resp.json()
    assert payload["summary"]["total_observations"] == 1
    assert len(payload["layers_geojson"]["contours"]["features"]) >= 1

    empty_resp = client.post("/api/analyze", json={}) if False else client.post("/api/analyze-inline", json={"points": [], "csv_text": ""})
    assert empty_resp.status_code == 400


def test_mobile_pwa_routes_and_manifest() -> None:
    """Mobile PWA shell, manifest, and service worker respond cleanly."""
    mob = client.get("/mobile")
    assert mob.status_code == 200
    assert "Noise Mapper Mobile" in mob.text

    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert manifest.json()["start_url"] == "/mobile"

    sw = client.get("/sw.js")
    assert sw.status_code == 200


def test_analyze_region_and_run_history(monkeypatch, tmp_path: Path) -> None:
    """POST /api/analyze-region models OSM features and persists runs to /api/runs."""
    from src import osm_data_fetcher

    sample_osm = {
        "elements": [
            {"type": "node", "id": 1, "lat": 12.2950, "lon": 76.6380},
            {"type": "node", "id": 2, "lat": 12.2965, "lon": 76.6410},
            {"type": "node", "id": 3, "lat": 12.2945, "lon": 76.6385},
            {"type": "node", "id": 4, "lat": 12.2945, "lon": 76.6400},
            {"type": "node", "id": 5, "lat": 12.2960, "lon": 76.6400},
            {"type": "node", "id": 6, "lat": 12.2960, "lon": 76.6385},
            {
                "type": "way",
                "id": 10,
                "nodes": [1, 2],
                "tags": {"highway": "primary", "name": "Sayyaji Rao Road"},
            },
            {
                "type": "way",
                "id": 11,
                "nodes": [3, 4, 5, 6, 3],
                "tags": {"amenity": "hospital", "name": "K.R. Hospital"},
            },
        ]
    }

    monkeypatch.setattr(
        osm_data_fetcher,
        "_fetch_overpass_with_cache",
        lambda q, k, c: (sample_osm, "overpass_live", []),
    )

    resp = client.post(
        "/api/analyze-region",
        json={
            "center_lat": 12.2958,
            "center_lon": 76.6394,
            "radius_m": 600,
            "period": "Night",
            "traffic_density": "Heavy",
            "grid_resolution_m": 40,
            "backend": "fallback",
        },
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["region"]["data_source"] == "overpass_live"
    assert payload["region"]["roads_count"] == 1
    assert payload["region"]["zones_count"] >= 1
    assert any(z["zone_name"] == "K.R. Hospital" for z in payload["zone_assessments"])

    run_id = payload["run_id"]
    history_resp = client.get("/api/runs?limit=10")
    assert history_resp.status_code == 200
    run_ids = [r["run_id"] for r in history_resp.json()["runs"]]
    assert run_id in run_ids

    snap_resp = client.get(f"/api/runs/{run_id}")
    assert snap_resp.status_code == 200
    assert snap_resp.json()["run_id"] == run_id

    assert client.get("/api/runs/bad_run_does_not_exist").status_code == 404


def test_web_analyze_region_generates_layers_and_downloadable_artifacts(monkeypatch) -> None:
    """Region requests feed fetched spatial data into the standard pipeline and export route."""

    def fake_fetch_and_model_region(*, output_dir: Path, **kwargs) -> OsmFetchResult:
        output_dir.mkdir(parents=True, exist_ok=True)
        points_path = output_dir / "osm_points.csv"
        points_path.write_text(
            "sensor_id,latitude,longitude,dBA,period,source_type\n"
            "P1,48.8560,2.3510,63,Day,Primary Arterial Traffic\n"
            "P2,48.8565,2.3520,68,Day,Primary Arterial Traffic\n"
            "P3,48.8570,2.3530,72,Day,Collector Road Traffic\n"
            "P4,48.8575,2.3540,66,Day,Local Street Traffic\n"
            "P5,48.8580,2.3550,70,Day,Collector Road Traffic\n",
            encoding="utf-8",
        )
        zones_path = output_dir / "osm_zones.geojson"
        zones_path.write_text(
            '{"type":"FeatureCollection","features":[{"type":"Feature","properties":'
            '{"zone_id":"OSM-Z01","zone_name":"Test District","land_use":"Residential",'
            '"population_density":6000,"sensitive_receptors":1},"geometry":{"type":"Polygon",'
            '"coordinates":[[[2.349,48.855],[2.357,48.855],[2.357,48.859],[2.349,48.859],[2.349,48.855]]]}}]}',
            encoding="utf-8",
        )
        return OsmFetchResult(
            points_csv_path=points_path,
            zones_geojson_path=zones_path,
            data_source="overpass_live",
            roads_count=12,
            railways_count=1,
            zones_count=1,
            points_count=5,
            warnings=[],
        )

    monkeypatch.setattr("src.web_api.fetch_and_model_region", fake_fetch_and_model_region)
    response = client.post(
        "/api/analyze-region",
        json={
            "center_lat": 48.8566,
            "center_lon": 2.3522,
            "radius_m": 500,
            "period": "Day",
            "traffic_density": "Moderate",
            "backend": "fallback",
            "grid_resolution_m": 50,
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["region"]["data_source"] == "overpass_live"
    assert data["region"]["roads_count"] == 12
    assert data["summary"]["total_observations"] == 5
    assert data["layers_geojson"]["zones"]["features"]
    assert data["layers_geojson"]["points"]["features"]

    expected_artifacts = {
        "noise_map.png",
        "noise_assessment.gpkg",
        "noise_assessment.qgz",
        "noise_surface.tif",
        "intervention_assessment.json",
        "intervention_report.md",
    }
    assert expected_artifacts.issubset(data["artifacts"])
    for artifact in expected_artifacts:
        download = client.get(data["artifacts"][artifact])
        assert download.status_code == 200
        assert download.content


def test_web_analyze_region_rejects_missing_or_oversized_study_area() -> None:
    """Region requests require exactly one geometry and enforce radius limits."""
    missing = client.post("/api/analyze-region", json={"backend": "fallback"})
    assert missing.status_code == 400

    oversized = client.post(
        "/api/analyze-region",
        json={"center_lat": 48.8566, "center_lon": 2.3522, "radius_m": 9000},
    )
    assert oversized.status_code == 422
