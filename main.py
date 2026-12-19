"""CLI entry point for the Spatial Noise Mapping & Intervention Assessment pipeline.

Examples:
    python main.py --demo
    python main.py --points data/my_sensors.csv --zones data/my_zones.geojson
    python main.py --points data/field_log.gpkg --period Night --on-invalid drop
"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from src.intervention_engine import (
    InterventionAssessmentResult,
    assess_interventions,
    export_assessment_reports,
)
from src.noise_processor import (
    ProcessedNoiseData,
    generate_synthetic_dataset,
    process_noise_data,
)
from src.qgis_mapper import NoiseMapArtifacts, generate_noise_map

logger = logging.getLogger("spatial_noise_mapper")


@dataclass
class PipelineOutputs:
    """Bundled outputs from a full end-to-end pipeline run."""

    processed_data: ProcessedNoiseData
    assessment: InterventionAssessmentResult
    map_artifacts: NoiseMapArtifacts
    json_report_path: Path
    markdown_report_path: Path
    console_summary: str


def run_pipeline(
    *,
    demo: bool = False,
    points_path: str | Path | None = None,
    zones_path: str | Path | None = None,
    points_layer: str | None = None,
    zones_layer: str | None = None,
    input_crs: str | None = None,
    on_invalid: Literal["raise", "drop"] = "raise",
    period_filter: str | None = None,
    thresholds_path: str | Path | None = None,
    data_dir: str | Path = "data",
    output_dir: str | Path = "outputs",
    backend: Literal["auto", "pyqgis", "fallback"] = "auto",
    grid_resolution_m: float = 25.0,
    export_pdf: bool = False,
) -> PipelineOutputs:
    """Execute spatial ingestion, acoustic mapping, and intervention reporting."""
    if demo:
        pts_file, zns_file = generate_synthetic_dataset(output_dir=data_dir)
        points_path = pts_file
        zones_path = zns_file
        logger.info("Generated synthetic demo datasets: %s, %s", pts_file, zns_file)
    elif points_path is None:
        raise ValueError("Either --demo or --points <path> must be provided.")

    processed = process_noise_data(
        points_path=points_path,
        zones_path=zones_path,
        points_layer=points_layer,
        zones_layer=zones_layer,
        input_crs=input_crs,
        on_invalid=on_invalid,
        period_filter=period_filter,
    )

    for warn in processed.points_validation.warnings:
        logger.warning("Points validation: %s", warn)
    if processed.zones_validation:
        for warn in processed.zones_validation.warnings:
            logger.warning("Zones validation: %s", warn)

    assessment = assess_interventions(processed, thresholds_path=thresholds_path)
    json_path, md_path, console_summary = export_assessment_reports(
        assessment,
        output_dir=output_dir,
    )

    map_artifacts = generate_noise_map(
        processed,
        assessment,
        output_dir=output_dir,
        backend=backend,
        grid_resolution_m=grid_resolution_m,
        export_pdf=export_pdf,
    )

    return PipelineOutputs(
        processed_data=processed,
        assessment=assessment,
        map_artifacts=map_artifacts,
        json_report_path=json_path,
        markdown_report_path=md_path,
        console_summary=console_summary,
    )


def build_arg_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Spatial Noise Mapping & Intervention Assessment (QGIS / Python Geospatial)"
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Generate synthetic sample data (data/sample_noise_points.csv & data/sample_zones.geojson) and run end-to-end.",
    )
    parser.add_argument(
        "--points",
        type=str,
        default=None,
        help="Path to noise points dataset (.csv, .geojson, or .gpkg).",
    )
    parser.add_argument(
        "--zones",
        type=str,
        default=None,
        help="Optional path to zone polygons dataset (.geojson or .gpkg).",
    )
    parser.add_argument("--points-layer", type=str, default=None, help="Layer name if --points is a GeoPackage.")
    parser.add_argument("--zones-layer", type=str, default=None, help="Layer name if --zones is a GeoPackage.")
    parser.add_argument("--input-crs", type=str, default=None, help="CRS override (e.g., EPSG:4326) for CSV/unprojected files.")
    parser.add_argument(
        "--on-invalid",
        choices=["raise", "drop"],
        default="raise",
        help="Behavior when invalid rows (bad coords or out-of-range dBA) are encountered.",
    )
    parser.add_argument(
        "--period",
        choices=["Day", "Evening", "Night"],
        default=None,
        help="Optional time-of-day period filter.",
    )
    parser.add_argument(
        "--thresholds",
        type=str,
        default=None,
        help="Optional JSON file overriding default dBA thresholds by land use and period.",
    )
    parser.add_argument("--data-dir", type=str, default="data", help="Directory for generated demo datasets.")
    parser.add_argument("--output-dir", type=str, default="outputs", help="Directory for map and report outputs.")
    parser.add_argument(
        "--backend",
        choices=["auto", "pyqgis", "fallback"],
        default="auto",
        help="Mapping engine: 'auto' prefers PyQGIS when available, else Python geospatial fallback.",
    )
    parser.add_argument(
        "--grid-resolution",
        type=float,
        default=25.0,
        help="IDW interpolation grid cell size in meters (default: 25.0).",
    )
    parser.add_argument("--export-pdf", action="store_true", help="Also export outputs/noise_map.pdf alongside PNG.")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging.")
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI main entry point."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    if not args.demo and not args.points:
        parser.error("Provide --demo or --points <path>.")

    outputs = run_pipeline(
        demo=args.demo,
        points_path=args.points,
        zones_path=args.zones,
        points_layer=args.points_layer,
        zones_layer=args.zones_layer,
        input_crs=args.input_crs,
        on_invalid=args.on_invalid,
        period_filter=args.period,
        thresholds_path=args.thresholds,
        data_dir=args.data_dir,
        output_dir=args.output_dir,
        backend=args.backend,
        grid_resolution_m=args.grid_resolution,
        export_pdf=args.export_pdf,
    )

    print(outputs.console_summary)
    print("\nGenerated Artifacts:")
    print(f"  - Mapping Backend : {outputs.map_artifacts.backend_used}")
    print(f"  - Styled Map PNG  : {outputs.map_artifacts.map_png_path}")
    if outputs.map_artifacts.map_pdf_path:
        print(f"  - Styled Map PDF  : {outputs.map_artifacts.map_pdf_path}")
    print(f"  - GeoPackage      : {outputs.map_artifacts.gpkg_path}")
    print(f"  - QGIS Project    : {outputs.map_artifacts.qgz_path}")
    print(f"  - IDW GeoTIFF     : {outputs.map_artifacts.raster_tif_path}")
    print(f"  - JSON Report     : {outputs.json_report_path}")
    print(f"  - Markdown Report : {outputs.markdown_report_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
