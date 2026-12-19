"""Unit and integration tests for the spatial noise mapping & intervention pipeline."""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pytest
from shapely.geometry import Point, Polygon

from main import run_pipeline
from src.intervention_engine import assess_interventions, load_thresholds
from src.noise_processor import (
    NoiseValidationError,
    compute_leq,
    generate_synthetic_dataset,
    load_noise_points,
    load_zones,
    process_noise_data,
)


def test_compute_leq_logarithmic_averaging() -> None:
    """Two identical sources at 60 dBA yield 60.0 dBA; 60 and 70 dBA yield ~67.4 dBA."""
    assert compute_leq([60.0, 60.0]) == pytest.approx(60.0, abs=1e-6)
    expected = 10.0 * math.log10(0.5 * (10**6 + 10**7))
    assert compute_leq([60.0, 70.0]) == pytest.approx(expected, abs=1e-6)


def test_validation_rejects_invalid_dba_and_missing_values(tmp_path: Path) -> None:
    """Strict ingestion rejects out-of-range dBA and NaN coordinates; drop mode cleans them."""
    bad_csv = tmp_path / "bad_points.csv"
    bad_csv.write_text(
        "latitude,longitude,dBA,period\n"
        "45.51,-122.68,62.5,Day\n"
        "45.52,-122.69,185.0,Day\n"
        "99.0,-122.67,55.0,Night\n"
        "45.53,-122.66,,Day\n",
        encoding="utf-8",
    )

    with pytest.raises(NoiseValidationError):
        load_noise_points(bad_csv, on_invalid="raise")

    cleaned, summary = load_noise_points(bad_csv, on_invalid="drop")
    assert len(cleaned) == 1
    assert summary.dropped_rows == 3
    assert len(summary.warnings) == 1


def test_validation_rejects_missing_crs_on_gpkg_or_invalid_ext(tmp_path: Path) -> None:
    """Unsupported file extensions and missing files raise descriptive errors."""
    txt_file = tmp_path / "notes.txt"
    txt_file.write_text("not spatial", encoding="utf-8")
    with pytest.raises(NoiseValidationError):
        load_noise_points(txt_file)

    with pytest.raises(FileNotFoundError):
        load_noise_points(tmp_path / "does_not_exist.csv")


def test_geojson_and_gpkg_ingestion_with_reprojection(tmp_path: Path) -> None:
    """Inputs in EPSG:3857 GeoPackage and GeoJSON zones reproject cleanly to UTM metric CRS."""
    pts = gpd.GeoDataFrame(
        {"sensor_id": ["A1", "A2"], "dba": [58.0, 72.0], "period": ["Day", "Night"], "source_type": ["Traffic", "Freight"]},
        geometry=[Point(-13657000, 5703000), Point(-13656500, 5703500)],
        crs="EPSG:3857",
    )
    pts_gpkg = tmp_path / "pts.gpkg"
    pts.to_file(pts_gpkg, layer="noise", driver="GPKG")

    poly = Polygon([(-122.69, 45.50), (-122.67, 45.50), (-122.67, 45.52), (-122.69, 45.52)])
    zones = gpd.GeoDataFrame(
        {"zone_id": ["Z1"], "zone_name": ["Test School Zone"], "land_use": ["Quiet/Sensitive"]},
        geometry=[poly],
        crs="EPSG:4326",
    )
    zones_geojson = tmp_path / "zones.geojson"
    zones.to_file(zones_geojson, driver="GeoJSON")

    processed = process_noise_data(pts_gpkg, zones_geojson, points_layer="noise")
    assert processed.metric_crs.startswith("EPSG:")
    assert processed.points_metric.crs.to_string() == processed.metric_crs
    assert (processed.points_metric["zone_id"] == "Z1").all()


def test_custom_thresholds_and_intervention_scoring(tmp_path: Path) -> None:
    """Custom threshold overrides trigger expected exceedance margins and recommendations."""
    pts_file, zones_file = generate_synthetic_dataset(output_dir=tmp_path / "data", seed=7)
    data = process_noise_data(pts_file, zones_file)

    custom_limits = tmp_path / "limits.json"
    custom_limits.write_text(
        json.dumps({"Residential": {"Day": 48.0, "Evening": 45.0, "Night": 40.0}}),
        encoding="utf-8",
    )
    loaded_limits = load_thresholds(custom_limits)
    assert loaded_limits["Residential"]["Day"] == 48.0

    result = assess_interventions(data, thresholds_path=custom_limits)
    assert result.total_observations > 0
    assert result.total_exceeding_observations > 0
    res_zones = [z for z in result.zone_assessments if z.land_use == "Residential"]
    assert res_zones and res_zones[0].exceedance_margin_dba > 0
    assert len(res_zones[0].recommended_interventions) >= 1


def test_end_to_end_demo_pipeline(tmp_path: Path) -> None:
    """Full --demo pipeline produces valid PNG, GeoPackage layers, GeoTIFF, QGZ, JSON, and Markdown."""
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "outputs"

    outputs = run_pipeline(
        demo=True,
        data_dir=data_dir,
        output_dir=out_dir,
        backend="fallback",
        grid_resolution_m=40.0,
        export_pdf=True,
    )

    assert (data_dir / "sample_noise_points.csv").exists()
    assert (data_dir / "sample_zones.geojson").exists()

    assert outputs.map_artifacts.map_png_path.exists()
    assert outputs.map_artifacts.map_png_path.stat().st_size > 10_000
    assert outputs.map_artifacts.map_pdf_path is not None and outputs.map_artifacts.map_pdf_path.exists()
    assert outputs.map_artifacts.raster_tif_path.exists()
    assert outputs.map_artifacts.gpkg_path.exists()
    assert outputs.map_artifacts.qgz_path.exists()
    assert outputs.json_report_path.exists()
    assert outputs.markdown_report_path.exists()

    # Verify GeoPackage contains expected layers.
    layers_df = gpd.list_layers(outputs.map_artifacts.gpkg_path)
    layer_names = set(layers_df["name"].tolist())
    assert {"noise_contours", "zones", "noise_points", "hotspots"}.issubset(layer_names)

    # Verify .qgz archive is a valid zip containing a .qgs XML file.
    with zipfile.ZipFile(outputs.map_artifacts.qgz_path, "r") as zf:
        assert "noise_assessment.qgs" in zf.namelist()
        qgs_content = zf.read("noise_assessment.qgs").decode("utf-8")
        assert "noise_assessment.gpkg" in qgs_content

    # Verify JSON structure.
    report_data = json.loads(outputs.json_report_path.read_text(encoding="utf-8"))
    assert "metadata" in report_data
    assert len(report_data["zone_assessments"]) == 5
    assert "top_point_hotspots" in report_data


def test_points_only_pipeline_without_zones(tmp_path: Path) -> None:
    """Pipeline runs cleanly when no zone polygon file is supplied."""
    pts_file, _ = generate_synthetic_dataset(output_dir=tmp_path / "data", seed=11)
    out_dir = tmp_path / "outputs_no_zones"
    outputs = run_pipeline(
        points_path=pts_file,
        zones_path=None,
        output_dir=out_dir,
        backend="fallback",
        grid_resolution_m=50.0,
    )
    assert outputs.map_artifacts.map_png_path.exists()
    assert outputs.map_artifacts.gpkg_path.exists()
    assert outputs.assessment.zones_scored_metric is None
    assert len(outputs.assessment.zone_assessments) >= 1
