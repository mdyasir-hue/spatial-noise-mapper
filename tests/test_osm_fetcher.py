"""Tests for OpenStreetMap region fetching and offline acoustic modeling."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from src.osm_data_fetcher import fetch_and_model_region


def test_fetch_and_model_region_uses_osm_roads_and_landuse(
    tmp_path: Path, monkeypatch
) -> None:
    """OSM road and residential features become period-specific modeled points and zones."""
    elements = [
        {"type": "node", "id": 1, "lat": 12.3040, "lon": 76.6540},
        {"type": "node", "id": 2, "lat": 12.3060, "lon": 76.6560},
        {"type": "node", "id": 3, "lat": 12.3020, "lon": 76.6520},
        {"type": "node", "id": 4, "lat": 12.3020, "lon": 76.6580},
        {"type": "node", "id": 5, "lat": 12.3080, "lon": 76.6580},
        {"type": "node", "id": 6, "lat": 12.3080, "lon": 76.6520},
        {
            "type": "way",
            "id": 10,
            "nodes": [1, 2],
            "tags": {"highway": "primary", "name": "Mysuru Test Road"},
        },
        {
            "type": "way",
            "id": 11,
            "nodes": [3, 4, 5, 6, 3],
            "tags": {"landuse": "residential", "name": "Test Neighborhood"},
        },
    ]
    monkeypatch.setattr(
        "src.osm_data_fetcher._fetch_overpass_with_cache",
        lambda query, cache_key, cache_dir: ({"elements": elements}, "overpass_live", []),
    )

    result = fetch_and_model_region(
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "cache",
        center_lat=12.305,
        center_lon=76.655,
        radius_m=1000,
        period="Night",
        traffic_density="Heavy",
    )

    points = pd.read_csv(result.points_csv_path)
    assert result.data_source == "overpass_live"
    assert result.roads_count == 1
    assert result.zones_count == 1
    assert result.points_count > 0
    assert set(points["period"]) == {"Night"}
    assert points["source_type"].str.contains("Primary Arterial").any()


def test_fetch_and_model_region_falls_back_when_overpass_is_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    """Network failure still produces region-local modeled points and synthetic study zones."""
    monkeypatch.setattr(
        "src.osm_data_fetcher._fetch_overpass_with_cache",
        lambda query, cache_key, cache_dir: (None, "synthetic_fallback", ["offline"]),
    )

    result = fetch_and_model_region(
        output_dir=tmp_path / "output",
        cache_dir=tmp_path / "cache",
        center_lat=-34.9285,
        center_lon=138.6007,
        radius_m=500,
        period="Evening",
        traffic_density="Low",
    )

    points = pd.read_csv(result.points_csv_path)
    assert result.data_source == "synthetic_fallback"
    assert result.zones_count >= 1
    assert result.points_count > 0
    assert set(points["period"]) == {"Evening"}
    assert result.warnings
