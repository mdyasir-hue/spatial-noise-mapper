/** Acoustic math helpers, band colors, and GeoJSON polygon coordinate extractors. */

export function computeLeq(values: number[]): number {
  const valid = values.filter((v) => Number.isFinite(v));
  if (valid.length === 0) return 0;
  const maxVal = Math.max(...valid);
  const meanEnergy =
    valid.reduce((acc, v) => acc + Math.pow(10, (v - maxVal) / 10), 0) /
    valid.length;
  return Number((maxVal + 10 * Math.log10(meanEnergy)).toFixed(1));
}

/**
 * Convert mobile microphone metering (dBFS, typically -160..0) to an
 * approximate environmental dBA reading with user calibration offset.
 */
export function dbfsToEstimatedDba(
  dbfs: number,
  calibrationOffsetDb: number = 0
): number {
  const clamped = Math.max(-90, Math.min(0, dbfs));
  const rawEstimate = clamped + 100 + calibrationOffsetDb;
  return Number(Math.max(30, Math.min(125, rawEstimate)).toFixed(1));
}

export function getPriorityColor(tier: string): string {
  if (tier === "Critical") return "#dc2626";
  if (tier === "High") return "#ea580c";
  if (tier === "Medium") return "#ca8a04";
  return "#16a34a";
}

export function inferCurrentPeriod(): "Day" | "Evening" | "Night" {
  const hour = new Date().getHours();
  if (hour >= 7 && hour < 19) return "Day";
  if (hour >= 19 && hour < 22) return "Evening";
  return "Night";
}

export interface LatLng {
  latitude: number;
  longitude: number;
}

/** Extract outer ring arrays from GeoJSON Polygon or MultiPolygon coordinates. */
export function extractPolygonRings(geometry: {
  type: string;
  coordinates: unknown;
}): LatLng[][] {
  if (geometry.type === "Polygon") {
    const coords = geometry.coordinates as number[][][];
    if (!coords?.[0]) return [];
    return [coords[0].map(([lon, lat]) => ({ latitude: lat, longitude: lon }))];
  }
  if (geometry.type === "MultiPolygon") {
    const polys = geometry.coordinates as number[][][][];
    return polys
      .filter((poly) => poly?.[0]?.length)
      .map((poly) => poly[0].map(([lon, lat]) => ({ latitude: lat, longitude: lon })));
  }
  return [];
}
