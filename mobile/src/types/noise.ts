/** Shared TypeScript contracts matching src/web_api.py responses. */

export type TimePeriod = "Day" | "Evening" | "Night";
export type TrafficDensity = "Low" | "Moderate" | "Heavy";
export type LandUseCategory =
  | "Quiet/Sensitive"
  | "Residential"
  | "Commercial"
  | "Industrial";

export interface InterventionAction {
  action: string;
  category: string;
  expected_reduction_dba: string;
  implementation_complexity: string;
  timeframe: string;
  feasibility_score: number;
}

export interface ZoneAssessment {
  zone_id: string;
  zone_name: string;
  land_use: string;
  observation_count: number;
  exceeding_observations: number;
  measured_leq_dba: number;
  measured_max_dba: number;
  measured_p90_dba: number;
  applicable_threshold_dba: number;
  worst_period: string;
  exceedance_margin_dba: number;
  status: string;
  affected_area_km2: number;
  affected_population_proxy: number;
  sensitive_receptors: number;
  primary_noise_driver: string;
  priority_tier: string;
  priority_score: number;
  overall_complexity: string;
  recommended_interventions: InterventionAction[];
}

export interface HotspotPoint {
  sensor_id: string;
  zone_id: string;
  zone_name: string;
  land_use: string;
  period: string;
  measured_dba: number;
  threshold_dba: number;
  exceedance_dba: number;
  source_type: string;
  latitude: number;
  longitude: number;
}

export interface GeoJsonFeature {
  type: "Feature";
  properties: Record<string, unknown>;
  geometry: {
    type: string;
    coordinates: unknown;
  };
}

export interface GeoJsonCollection {
  type: "FeatureCollection";
  features: GeoJsonFeature[];
}

export interface RegionSummary {
  data_source: "overpass_live" | "overpass_cache" | "synthetic_fallback";
  roads_count: number;
  railways_count: number;
  zones_count: number;
  points_count: number;
  period: TimePeriod;
  traffic_density: TrafficDensity;
}

export interface RunResponse {
  run_id: string;
  summary: {
    generated_at_utc: string;
    backend_used: string;
    metric_crs: string;
    total_observations: number;
    total_exceeding_observations: number;
    dropped_rows: number;
    overall_leq_dba: number;
    warnings: string[];
  };
  zone_assessments: ZoneAssessment[];
  top_point_hotspots: HotspotPoint[];
  layers_geojson: {
    contours: GeoJsonCollection;
    zones: GeoJsonCollection;
    points: GeoJsonCollection;
    hotspots: GeoJsonCollection;
  };
  artifacts: Record<string, string>;
  report_markdown: string;
  region?: RegionSummary;
}

export interface RunHistoryItem {
  run_id: string;
  generated_at_utc: string;
  overall_leq_dba: number | null;
  total_observations: number;
  total_exceeding_observations: number;
  zones_count: number;
  top_zone_name: string;
  top_priority_tier: string;
  region?: RegionSummary | null;
}

export interface CapturedReading {
  sensor_id: string;
  latitude: number;
  longitude: number;
  dba: number;
  period: TimePeriod;
  land_use: LandUseCategory;
  source_type: string;
  timestamp: string;
}
