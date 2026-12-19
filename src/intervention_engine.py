"""Acoustic exceedance evaluation and urban noise intervention engine.

Evaluates zone-level and point-level dBA measurements against configurable
land-use and time-of-day thresholds, scores priority using exceedance severity,
affected area/population proxy, and feasibility, and outputs structured JSON,
Markdown, and console reports.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import geopandas as gpd
import numpy as np
import pandas as pd

from src.noise_processor import ProcessedNoiseData, compute_leq

# Default WHO / urban environmental noise limits (dBA L_eq) by land use & period.
DEFAULT_THRESHOLDS: dict[str, dict[str, float]] = {
    "Quiet/Sensitive": {"Day": 50.0, "Evening": 45.0, "Night": 40.0},
    "Residential": {"Day": 55.0, "Evening": 50.0, "Night": 45.0},
    "Commercial": {"Day": 65.0, "Evening": 60.0, "Night": 55.0},
    "Industrial": {"Day": 70.0, "Evening": 65.0, "Night": 60.0},
}

LAND_USE_SENSITIVITY_WEIGHT: dict[str, float] = {
    "Quiet/Sensitive": 1.35,
    "Residential": 1.15,
    "Commercial": 0.95,
    "Industrial": 0.80,
}


@dataclass
class InterventionAction:
    """A concrete noise mitigation or monitoring recommendation."""

    action: str
    category: str
    expected_reduction_dba: str
    implementation_complexity: str
    timeframe: str
    feasibility_score: float


@dataclass
class ZoneAssessment:
    """Structured noise assessment and action plan for a single zone or hotspot cluster."""

    zone_id: str
    zone_name: str
    land_use: str
    observation_count: int
    exceeding_observations: int
    measured_leq_dba: float
    measured_max_dba: float
    measured_p90_dba: float
    applicable_threshold_dba: float
    worst_period: str
    exceedance_margin_dba: float
    status: str
    affected_area_km2: float
    affected_population_proxy: int
    sensitive_receptors: int
    primary_noise_driver: str
    priority_tier: str
    priority_score: float
    overall_complexity: str
    recommended_interventions: list[InterventionAction] = field(default_factory=list)
    period_breakdown: dict[str, dict[str, float]] = field(default_factory=dict)


@dataclass
class InterventionAssessmentResult:
    """Full assessment output across all zones and point hotspots."""

    generated_at_utc: str
    metric_crs: str
    thresholds_used: dict[str, dict[str, float]]
    total_observations: int
    total_exceeding_observations: int
    overall_leq_dba: float
    zone_assessments: list[ZoneAssessment]
    points_scored: gpd.GeoDataFrame
    hotspots_metric: gpd.GeoDataFrame
    zones_scored_metric: gpd.GeoDataFrame | None


def load_thresholds(thresholds_path: str | Path | None = None) -> dict[str, dict[str, float]]:
    """Load custom JSON threshold overrides merged onto DEFAULT_THRESHOLDS."""
    merged = {k: dict(v) for k, v in DEFAULT_THRESHOLDS.items()}
    if thresholds_path is None:
        return merged

    path = Path(thresholds_path)
    if not path.exists():
        raise FileNotFoundError(f"Thresholds config file not found: {path}")

    with path.open("r", encoding="utf-8") as fh:
        custom = json.load(fh)

    for land_use, periods in custom.items():
        if isinstance(periods, dict):
            base = merged.setdefault(land_use, {"Day": 55.0, "Evening": 50.0, "Night": 45.0})
            for period, val in periods.items():
                base[period] = float(val)
    return merged


def get_threshold(
    land_use: str,
    period: str,
    thresholds: dict[str, dict[str, float]],
) -> float:
    """Resolve the dBA threshold for a land-use category and time period."""
    lu_limits = thresholds.get(land_use) or thresholds.get("Residential", {"Day": 55.0, "Evening": 50.0, "Night": 45.0})
    return float(lu_limits.get(period, lu_limits.get("Day", 55.0)))


def _build_interventions(
    land_use: str,
    primary_driver: str,
    worst_period: str,
    exceedance_margin: float,
) -> tuple[list[InterventionAction], str]:
    """Select domain-specific interventions and aggregate complexity."""
    if exceedance_margin <= 0.0:
        return (
            [
                InterventionAction(
                    action="Maintain baseline acoustic monitoring and periodic spot audits",
                    category="Monitoring & Governance",
                    expected_reduction_dba="0-1 dBA (preventive)",
                    implementation_complexity="Low",
                    timeframe="Ongoing",
                    feasibility_score=0.95,
                )
            ],
            "Low",
        )

    driver_lower = primary_driver.lower()
    actions: list[InterventionAction] = []

    if any(k in driver_lower for k in ("freight", "heavy", "truck", "rail", "bus", "transit")):
        actions.append(
            InterventionAction(
                action="Restrict heavy-vehicle through-traffic and enforce night freight curfews/rerouting",
                category="Traffic & Freight Management",
                expected_reduction_dba="4-7 dBA",
                implementation_complexity="Medium",
                timeframe="Immediate (0-3 mo)",
                feasibility_score=0.80,
            )
        )
    if any(k in driver_lower for k in ("traffic", "road", "arterial", "spillover")):
        actions.append(
            InterventionAction(
                action="Implement traffic calming (30-40 km/h speed limits) and low-noise porous asphalt resurfacing",
                category="Traffic Calming & Road Engineering",
                expected_reduction_dba="3-5 dBA",
                implementation_complexity="Medium",
                timeframe="Medium-term (3-12 mo)",
                feasibility_score=0.72,
            )
        )
    if land_use == "Quiet/Sensitive" or exceedance_margin >= 8.0:
        actions.append(
            InterventionAction(
                action="Install modular acoustic barriers paired with multi-tier vegetative noise buffers along perimeter",
                category="Physical Barriers & Green Buffers",
                expected_reduction_dba="5-9 dBA",
                implementation_complexity="High",
                timeframe="Long-term (12+ mo)",
                feasibility_score=0.58,
            )
        )
    if worst_period in {"Evening", "Night"} or any(
        k in driver_lower for k in ("delivery", "nightlife", "crowd", "construction", "loading")
    ):
        actions.append(
            InterventionAction(
                action="Enforce strict quiet-hours ordinances (22:00-07:00) on deliveries, construction, and nightlife",
                category="Quiet-Hours Enforcement",
                expected_reduction_dba="3-6 dBA",
                implementation_complexity="Low",
                timeframe="Immediate (0-3 mo)",
                feasibility_score=0.88,
            )
        )
    if any(k in driver_lower for k in ("hvac", "mechanical", "industrial", "machinery")):
        actions.append(
            InterventionAction(
                action="Mandate acoustic louver enclosures, silencers, and vibration isolation mounts on HVAC/machinery",
                category="Source Engineering Control",
                expected_reduction_dba="4-8 dBA",
                implementation_complexity="Medium",
                timeframe="Medium-term (3-12 mo)",
                feasibility_score=0.75,
            )
        )
    if land_use in {"Quiet/Sensitive", "Residential"} and exceedance_margin >= 6.0:
        actions.append(
            InterventionAction(
                action="Prioritize acoustic facade retrofits (double-glazed windows) for schools, clinics, and front-row homes",
                category="Receptor Shielding",
                expected_reduction_dba="6-10 dBA (indoor)",
                implementation_complexity="High",
                timeframe="Long-term (12+ mo)",
                feasibility_score=0.55,
            )
        )

    # Always pair mitigation with verification sensor coverage for exceeding zones.
    actions.append(
        InterventionAction(
            action="Expand continuous IoT Class-1/2 acoustic sensor coverage to track post-intervention compliance",
            category="Sensor & Monitoring Expansion",
            expected_reduction_dba="Verification & early warning",
            implementation_complexity="Low",
            timeframe="Immediate (0-3 mo)",
            feasibility_score=0.92,
        )
    )

    complexities = {a.implementation_complexity for a in actions}
    if "High" in complexities:
        overall_complexity = "High"
    elif "Medium" in complexities:
        overall_complexity = "Medium"
    else:
        overall_complexity = "Low"

    return actions, overall_complexity


def _classify_priority(
    exceedance_margin: float,
    land_use: str,
    affected_pop: int,
    sensitive_receptors: int,
    mean_feasibility: float,
) -> tuple[str, float]:
    """Compute a 0-100 composite priority score and tier label."""
    if exceedance_margin <= 0.0:
        return "Compliant / Low", round(max(5.0, 20.0 + exceedance_margin), 1)

    sensitivity = LAND_USE_SENSITIVITY_WEIGHT.get(land_use, 1.0)
    severity_component = min(55.0, exceedance_margin * 3.2 * sensitivity)
    pop_component = min(25.0, (affected_pop / 400.0) + sensitive_receptors * 2.5)
    feasibility_component = min(20.0, mean_feasibility * 20.0)
    score = round(min(100.0, severity_component + pop_component + feasibility_component), 1)

    if exceedance_margin >= 10.0 or (land_use == "Quiet/Sensitive" and exceedance_margin >= 6.0) or score >= 75.0:
        tier = "Critical"
    elif exceedance_margin >= 5.0 or score >= 55.0:
        tier = "High"
    else:
        tier = "Medium"
    return tier, score


def assess_interventions(
    data: ProcessedNoiseData,
    *,
    thresholds_path: str | Path | None = None,
) -> InterventionAssessmentResult:
    """Run zone-level and point-level exceedance analysis and generate recommendations."""
    thresholds = load_thresholds(thresholds_path)

    pts = data.points_metric.copy()
    pts["threshold_dba"] = [
        get_threshold(lu, per, thresholds)
        for lu, per in zip(pts["land_use"], pts["period"])
    ]
    pts["exceedance_dba"] = (pts["dba"] - pts["threshold_dba"]).round(2)
    pts["is_exceeding"] = pts["exceedance_dba"] > 0.0

    # Prepare zone metadata lookup if zone polygons were supplied.
    zone_meta: dict[str, dict[str, Any]] = {}
    if data.zones_metric is not None:
        for _, zrow in data.zones_metric.iterrows():
            zone_meta[str(zrow["zone_id"])] = {
                "zone_name": str(zrow["zone_name"]),
                "land_use": str(zrow["land_use"]),
                "area_km2": float(zrow.get("area_km2", 0.5)),
                "population_density": float(zrow.get("population_density", 3000.0)),
                "sensitive_receptors": int(zrow.get("sensitive_receptors", 0)),
            }

    assessments: list[ZoneAssessment] = []
    for zone_id, grp in pts.groupby("zone_id", sort=True):
        zid = str(zone_id)
        meta = zone_meta.get(zid)
        zone_name = meta["zone_name"] if meta else str(grp["zone_name"].iloc[0])
        land_use = meta["land_use"] if meta else str(grp["land_use"].iloc[0])

        # Compute period-specific L_eq and find the worst exceedance period.
        period_breakdown: dict[str, dict[str, float]] = {}
        worst_period = "Day"
        worst_margin = -999.0
        worst_threshold = get_threshold(land_use, "Day", thresholds)

        for per, pgrp in grp.groupby("period"):
            p_leq = round(compute_leq(pgrp["dba"]), 2)
            p_thresh = get_threshold(land_use, str(per), thresholds)
            p_margin = round(p_leq - p_thresh, 2)
            period_breakdown[str(per)] = {
                "count": int(len(pgrp)),
                "leq_dba": p_leq,
                "threshold_dba": p_thresh,
                "margin_dba": p_margin,
            }
            if p_margin > worst_margin:
                worst_margin = p_margin
                worst_period = str(per)
                worst_threshold = p_thresh

        overall_zone_leq = round(compute_leq(grp["dba"]), 2)
        max_dba = round(float(grp["dba"].max()), 2)
        p90_dba = round(float(np.percentile(grp["dba"], 90)), 2)
        exceeding_count = int(grp["is_exceeding"].sum())
        exceed_ratio = exceeding_count / max(1, len(grp))

        if meta:
            area_km2 = round(meta["area_km2"], 3)
            pop_proxy = int(round(area_km2 * meta["population_density"] * max(0.25, exceed_ratio))) if worst_margin > 0 else 0
            receptors = meta["sensitive_receptors"]
        else:
            # Approximate affected corridor area from buffered point footprint when no zone polygons exist.
            hull_area_m2 = grp.geometry.buffer(150.0).union_all().area
            area_km2 = round(hull_area_m2 / 1_000_000.0, 3)
            pop_proxy = int(round(area_km2 * 3000.0 * max(0.25, exceed_ratio))) if worst_margin > 0 else 0
            receptors = 1 if land_use == "Quiet/Sensitive" else 0

        exceeding_subset = grp.loc[grp["is_exceeding"]]
        driver_source = exceeding_subset["source_type"] if not exceeding_subset.empty else grp["source_type"]
        primary_driver = str(driver_source.mode().iloc[0]) if not driver_source.empty else "Mixed Urban"

        if worst_margin >= 5.0:
            status = "Non-Compliant (Severe)"
        elif worst_margin > 0.0:
            status = "Exceeding Limit"
        else:
            status = "Compliant"

        actions, overall_complexity = _build_interventions(
            land_use=land_use,
            primary_driver=primary_driver,
            worst_period=worst_period,
            exceedance_margin=worst_margin,
        )
        mean_feasibility = float(np.mean([a.feasibility_score for a in actions]))
        priority_tier, priority_score = _classify_priority(
            exceedance_margin=worst_margin,
            land_use=land_use,
            affected_pop=pop_proxy,
            sensitive_receptors=receptors,
            mean_feasibility=mean_feasibility,
        )

        assessments.append(
            ZoneAssessment(
                zone_id=zid,
                zone_name=zone_name,
                land_use=land_use,
                observation_count=int(len(grp)),
                exceeding_observations=exceeding_count,
                measured_leq_dba=overall_zone_leq,
                measured_max_dba=max_dba,
                measured_p90_dba=p90_dba,
                applicable_threshold_dba=worst_threshold,
                worst_period=worst_period,
                exceedance_margin_dba=worst_margin,
                status=status,
                affected_area_km2=area_km2,
                affected_population_proxy=pop_proxy,
                sensitive_receptors=receptors,
                primary_noise_driver=primary_driver,
                priority_tier=priority_tier,
                priority_score=priority_score,
                overall_complexity=overall_complexity,
                recommended_interventions=actions,
                period_breakdown=period_breakdown,
            )
        )

    assessments.sort(key=lambda z: z.priority_score, reverse=True)

    # Annotate point hotspots for spatial export and map rendering.
    zone_action_lookup = {
        a.zone_id: (a.priority_tier, a.recommended_interventions[0].action if a.recommended_interventions else "")
        for a in assessments
    }
    pts["zone_priority"] = pts["zone_id"].map(lambda zid: zone_action_lookup.get(str(zid), ("Medium", ""))[0])
    pts["top_recommendation"] = pts["zone_id"].map(lambda zid: zone_action_lookup.get(str(zid), ("Medium", ""))[1])
    hotspots = pts.loc[pts["is_exceeding"]].sort_values("exceedance_dba", ascending=False).copy()

    zones_scored_metric: gpd.GeoDataFrame | None = None
    if data.zones_metric is not None:
        assess_df = pd.DataFrame([
            {
                "zone_id": a.zone_id,
                "measured_leq_dba": a.measured_leq_dba,
                "threshold_dba": a.applicable_threshold_dba,
                "exceedance_margin_dba": a.exceedance_margin_dba,
                "status": a.status,
                "priority_tier": a.priority_tier,
                "priority_score": a.priority_score,
                "primary_driver": a.primary_noise_driver,
            }
            for a in assessments
        ])
        zones_scored_metric = data.zones_metric.merge(assess_df, on="zone_id", how="left")

    return InterventionAssessmentResult(
        generated_at_utc=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        metric_crs=data.metric_crs,
        thresholds_used=thresholds,
        total_observations=int(len(pts)),
        total_exceeding_observations=int(pts["is_exceeding"].sum()),
        overall_leq_dba=round(compute_leq(pts["dba"]), 2),
        zone_assessments=assessments,
        points_scored=pts,
        hotspots_metric=hotspots,
        zones_scored_metric=zones_scored_metric,
    )


def export_assessment_reports(
    result: InterventionAssessmentResult,
    output_dir: str | Path = "outputs",
) -> tuple[Path, Path, str]:
    """Write machine-readable JSON, human-readable Markdown, and return console summary."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    json_path = out_path / "intervention_assessment.json"
    md_path = out_path / "intervention_report.md"

    payload = {
        "metadata": {
            "generated_at_utc": result.generated_at_utc,
            "metric_crs": result.metric_crs,
            "total_observations": result.total_observations,
            "total_exceeding_observations": result.total_exceeding_observations,
            "overall_leq_dba": result.overall_leq_dba,
            "thresholds_dba": result.thresholds_used,
        },
        "zone_assessments": [asdict(z) for z in result.zone_assessments],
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
            for _, row in result.hotspots_metric.head(10).iterrows()
        ],
    }

    with json_path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)

    # Build Markdown report.
    md_lines = [
        "# Spatial Noise & Intervention Assessment Report",
        "",
        f"- **Generated (UTC):** {result.generated_at_utc}",
        f"- **Metric CRS:** `{result.metric_crs}`",
        f"- **Total Monitoring Observations:** {result.total_observations}",
        f"- **Exceeding Observations:** {result.total_exceeding_observations} "
        f"({100.0 * result.total_exceeding_observations / max(1, result.total_observations):.1f}%)",
        f"- **Study-Wide Energy Average ($L_{{eq}}$):** {result.overall_leq_dba:.1f} dBA",
        "",
        "## Zone & Hotspot Summary",
        "",
        "| Priority | Zone | Land Use | $L_{eq}$ (dBA) | Worst Period | Limit (dBA) | Margin (dBA) | Est. Pop. Affected | Primary Driver | Complexity |",
        "|---|---|---|---:|---|---:|---:|---:|---|---|",
    ]

    for z in result.zone_assessments:
        sign = "+" if z.exceedance_margin_dba > 0 else ""
        md_lines.append(
            f"| **{z.priority_tier}** ({z.priority_score}) | {z.zone_name} (`{z.zone_id}`) | {z.land_use} | "
            f"{z.measured_leq_dba:.1f} | {z.worst_period} | {z.applicable_threshold_dba:.1f} | "
            f"{sign}{z.exceedance_margin_dba:.1f} | {z.affected_population_proxy:,} | "
            f"{z.primary_noise_driver} | {z.overall_complexity} |"
        )

    md_lines.extend(["", "## Detailed Zone Intervention Plans", ""])
    for z in result.zone_assessments:
        sign = "+" if z.exceedance_margin_dba > 0 else ""
        md_lines.extend([
            f"### {z.zone_name} (`{z.zone_id}`) — {z.priority_tier}",
            f"- **Status:** {z.status} | **Measured $L_{{eq}}$:** {z.measured_leq_dba:.1f} dBA "
            f"(Max: {z.measured_max_dba:.1f} dBA, P90: {z.measured_p90_dba:.1f} dBA)",
            f"- **Worst Exceedance:** {z.worst_period} period ({sign}{z.exceedance_margin_dba:.1f} dBA vs. "
            f"{z.applicable_threshold_dba:.1f} dBA limit)",
            f"- **Exposure Proxy:** {z.affected_area_km2:.2f} km² | ~{z.affected_population_proxy:,} residents | "
            f"{z.sensitive_receptors} sensitive receptor(s)",
            f"- **Primary Driver:** {z.primary_noise_driver}",
            "- **Recommended Interventions:**",
        ])
        for act in z.recommended_interventions:
            md_lines.append(
                f"  - **[{act.category}]** {act.action} "
                f"*(Expected: {act.expected_reduction_dba}; Complexity: {act.implementation_complexity}; "
                f"Timeframe: {act.timeframe})*"
            )
        md_lines.append("")

    if not result.hotspots_metric.empty:
        md_lines.extend([
            "## Top Point Hotspots",
            "",
            "| Sensor | Zone | Period | Measured (dBA) | Limit (dBA) | Exceedance | Likely Driver |",
            "|---|---|---|---:|---:|---:|---|",
        ])
        for _, row in result.hotspots_metric.head(10).iterrows():
            md_lines.append(
                f"| `{row['sensor_id']}` | {row['zone_name']} | {row['period']} | "
                f"{row['dba']:.1f} | {row['threshold_dba']:.1f} | +{row['exceedance_dba']:.1f} dBA | {row['source_type']} |"
            )

    md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # Build concise console summary.
    console_lines = [
        "=" * 78,
        "SPATIAL NOISE INTERVENTION ASSESSMENT SUMMARY",
        "=" * 78,
        f"Observations: {result.total_observations} | Exceeding: {result.total_exceeding_observations} | "
        f"Overall L_eq: {result.overall_leq_dba:.1f} dBA | CRS: {result.metric_crs}",
        "-" * 78,
    ]
    for z in result.zone_assessments:
        sign = "+" if z.exceedance_margin_dba > 0 else ""
        top_action = z.recommended_interventions[0].action if z.recommended_interventions else "Monitor"
        console_lines.append(
            f"[{z.priority_tier:<15}] {z.zone_name} ({z.land_use}) | "
            f"L_eq={z.measured_leq_dba:.1f} dBA | {z.worst_period} margin={sign}{z.exceedance_margin_dba:.1f} dBA | "
            f"Driver={z.primary_noise_driver}"
        )
        console_lines.append(f"   -> Top Action ({z.overall_complexity} complexity): {top_action}")
    console_lines.append("=" * 78)

    return json_path, md_path, "\n".join(console_lines)
