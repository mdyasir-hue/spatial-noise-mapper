import React, { useRef, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  StyleSheet,
  Text,
  TouchableOpacity,
  View,
} from "react-native";
import MapView, {
  Circle,
  MapPressEvent,
  Marker,
  Polygon,
  Region,
} from "react-native-maps";
import * as Location from "expo-location";

import type { NoiseApiClient } from "../api/client";
import type { RunResponse, TimePeriod, TrafficDensity } from "../types/noise";
import { extractPolygonRings, getPriorityColor } from "../utils/acoustics";

interface MapScreenProps {
  apiClient: NoiseApiClient;
  currentRun: RunResponse | null;
  onRunComplete: (result: RunResponse) => void;
}

const RADII = [500, 1000, 2000];
const PERIODS: TimePeriod[] = ["Day", "Evening", "Night"];
const DENSITIES: TrafficDensity[] = ["Low", "Moderate", "Heavy"];

export const MapScreen: React.FC<MapScreenProps> = ({
  apiClient,
  currentRun,
  onRunComplete,
}) => {
  const mapRef = useRef<MapView | null>(null);
  const [selectedCenter, setSelectedCenter] = useState<{
    latitude: number;
    longitude: number;
  } | null>(null);
  const [radiusM, setRadiusM] = useState<number>(1000);
  const [period, setPeriod] = useState<TimePeriod>("Day");
  const [trafficDensity, setTrafficDensity] = useState<TrafficDensity>("Moderate");
  const [loading, setLoading] = useState<boolean>(false);

  const initialRegion: Region = {
    latitude: 12.2958,
    longitude: 76.6394,
    latitudeDelta: 0.03,
    longitudeDelta: 0.03,
  };

  async function runRegionAnalysis(lat: number, lon: number): Promise<void> {
    setSelectedCenter({ latitude: lat, longitude: lon });
    setLoading(true);
    try {
      const result = await apiClient.analyzeRegion({
        center_lat: lat,
        center_lon: lon,
        radius_m: radiusM,
        period,
        traffic_density: trafficDensity,
      });
      onRunComplete(result);
    } catch (err) {
      Alert.alert(
        "Region Analysis Failed",
        err instanceof Error ? err.message : "Could not reach backend server."
      );
    } finally {
      setLoading(false);
    }
  }

  async function handleUseGps(): Promise<void> {
    const { status } = await Location.requestForegroundPermissionsAsync();
    if (status !== "granted") {
      Alert.alert("Location Permission", "Grant location permission to analyze around your GPS position.");
      return;
    }
    const pos = await Location.getCurrentPositionAsync({
      accuracy: Location.Accuracy.Balanced,
    });
    const { latitude, longitude } = pos.coords;
    mapRef.current?.animateToRegion(
      {
        latitude,
        longitude,
        latitudeDelta: 0.02,
        longitudeDelta: 0.02,
      },
      400
    );
    await runRegionAnalysis(latitude, longitude);
  }

  async function handleRunDemo(): Promise<void> {
    setLoading(true);
    try {
      const result = await apiClient.runDemo();
      onRunComplete(result);
      const firstPt = result.layers_geojson.points.features[0]?.geometry
        .coordinates as [number, number] | undefined;
      if (firstPt) {
        mapRef.current?.animateToRegion(
          {
            latitude: firstPt[1],
            longitude: firstPt[0],
            latitudeDelta: 0.035,
            longitudeDelta: 0.035,
          },
          400
        );
      }
    } catch (err) {
      Alert.alert(
        "Demo Failed",
        err instanceof Error ? err.message : "Check server URL in Exports tab."
      );
    } finally {
      setLoading(false);
    }
  }

  function handleMapPress(ev: MapPressEvent): void {
    const { latitude, longitude } = ev.nativeEvent.coordinate;
    void runRegionAnalysis(latitude, longitude);
  }

  const contourFeatures = currentRun?.layers_geojson.contours.features ?? [];
  const zoneFeatures = currentRun?.layers_geojson.zones.features ?? [];
  const pointFeatures = currentRun?.layers_geojson.points.features ?? [];

  return (
    <View style={styles.container}>
      <View style={styles.controlBar}>
        <View style={styles.pillGroup}>
          {RADII.map((r) => (
            <TouchableOpacity
              key={r}
              style={[styles.pill, radiusM === r && styles.pillActive]}
              onPress={() => setRadiusM(r)}
            >
              <Text style={[styles.pillText, radiusM === r && styles.pillTextActive]}>
                {r >= 1000 ? `${r / 1000}km` : `${r}m`}
              </Text>
            </TouchableOpacity>
          ))}
        </View>

        <View style={styles.pillGroup}>
          {PERIODS.map((p) => (
            <TouchableOpacity
              key={p}
              style={[styles.pill, period === p && styles.pillActive]}
              onPress={() => setPeriod(p)}
            >
              <Text style={[styles.pillText, period === p && styles.pillTextActive]}>
                {p}
              </Text>
            </TouchableOpacity>
          ))}
        </View>

        <View style={styles.pillGroup}>
          {DENSITIES.map((d) => (
            <TouchableOpacity
              key={d}
              style={[styles.pill, trafficDensity === d && styles.pillActive]}
              onPress={() => setTrafficDensity(d)}
            >
              <Text style={[styles.pillText, trafficDensity === d && styles.pillTextActive]}>
                {d}
              </Text>
            </TouchableOpacity>
          ))}
        </View>
      </View>

      <View style={styles.mapWrap}>
        <MapView
          ref={mapRef}
          style={styles.map}
          initialRegion={initialRegion}
          onPress={handleMapPress}
        >
          {selectedCenter && (
            <Circle
              center={selectedCenter}
              radius={radiusM}
              strokeColor="#38bdf8"
              strokeWidth={2}
              fillColor="rgba(56, 189, 248, 0.10)"
            />
          )}

          {contourFeatures.flatMap((feat, idx) => {
            const hex = String(feat.properties.hex_color || "#fdae61");
            return extractPolygonRings(feat.geometry).map((ring, rIdx) => (
              <Polygon
                key={`c-${idx}-${rIdx}`}
                coordinates={ring}
                fillColor={`${hex}99`}
                strokeColor="#334155"
                strokeWidth={0.6}
              />
            ));
          })}

          {zoneFeatures.flatMap((feat, idx) => {
            const tier = String(feat.properties.priority_tier || "Medium");
            return extractPolygonRings(feat.geometry).map((ring, rIdx) => (
              <Polygon
                key={`z-${idx}-${rIdx}`}
                coordinates={ring}
                fillColor="rgba(15, 23, 42, 0.04)"
                strokeColor={getPriorityColor(tier)}
                strokeWidth={2}
              />
            ));
          })}

          {pointFeatures.map((feat, idx) => {
            const coords = feat.geometry.coordinates as [number, number];
            const exceeding = Boolean(feat.properties.is_exceeding);
            const dba = Number(feat.properties.dba ?? 0).toFixed(1);
            const sensorId = String(feat.properties.sensor_id || `P-${idx + 1}`);
            return (
              <Marker
                key={`p-${sensorId}-${idx}`}
                coordinate={{ latitude: coords[1], longitude: coords[0] }}
                pinColor={exceeding ? "#dc2626" : "#16a34a"}
                title={`${sensorId}: ${dba} dBA`}
                description={`${String(feat.properties.zone_name || "")} · ${String(
                  feat.properties.source_type || ""
                )}`}
              />
            );
          })}
        </MapView>

        <View style={styles.floatingActions}>
          <TouchableOpacity style={styles.fabPrimary} onPress={() => void handleUseGps()}>
            <Text style={styles.fabText}>GPS Analyze</Text>
          </TouchableOpacity>
          <TouchableOpacity style={styles.fabSecondary} onPress={() => void handleRunDemo()}>
            <Text style={styles.fabText}>Run Demo</Text>
          </TouchableOpacity>
        </View>

        {loading && (
          <View style={styles.loadingBanner}>
            <ActivityIndicator color="#38bdf8" size="small" />
            <Text style={styles.loadingText}>Modeling OSM acoustics &amp; QGIS layers...</Text>
          </View>
        )}
      </View>

      <View style={styles.bottomCard}>
        {currentRun ? (
          <>
            <View style={styles.kpiRow}>
              <View style={styles.kpiBox}>
                <Text style={styles.kpiLabel}>Study L_eq</Text>
                <Text style={styles.kpiVal}>{currentRun.summary.overall_leq_dba.toFixed(1)} dBA</Text>
              </View>
              <View style={styles.kpiBox}>
                <Text style={styles.kpiLabel}>Exceeding</Text>
                <Text style={styles.kpiVal}>
                  {currentRun.summary.total_exceeding_observations}/{currentRun.summary.total_observations}
                </Text>
              </View>
              <View style={styles.kpiBox}>
                <Text style={styles.kpiLabel}>Zones</Text>
                <Text style={styles.kpiVal}>{currentRun.zone_assessments.length}</Text>
              </View>
            </View>
            {currentRun.region && (
              <Text style={styles.regionMeta}>
                Source: {currentRun.region.data_source} · {currentRun.region.roads_count} OSM roads ·{" "}
                {currentRun.region.zones_count} zones
              </Text>
            )}
          </>
        ) : (
          <Text style={styles.hintText}>
            Tap anywhere on the map to fetch local OSM roads &amp; zones, or tap GPS Analyze / Run Demo.
          </Text>
        )}
      </View>
    </View>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f172a" },
  controlBar: {
    flexDirection: "row",
    flexWrap: "wrap",
    gap: 6,
    padding: 8,
    backgroundColor: "#111c33",
    borderBottomWidth: 1,
    borderBottomColor: "#253659",
  },
  pillGroup: { flexDirection: "row", gap: 4 },
  pill: {
    paddingHorizontal: 8,
    paddingVertical: 5,
    borderRadius: 999,
    backgroundColor: "#182644",
    borderWidth: 1,
    borderColor: "#253659",
  },
  pillActive: { backgroundColor: "#0284c7", borderColor: "#38bdf8" },
  pillText: { color: "#94a3b8", fontSize: 11, fontWeight: "600" },
  pillTextActive: { color: "#ffffff" },
  mapWrap: { flex: 1, position: "relative" },
  map: { flex: 1 },
  floatingActions: {
    position: "absolute",
    top: 12,
    right: 12,
    gap: 8,
  },
  fabPrimary: {
    backgroundColor: "#38bdf8",
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 8,
    elevation: 4,
  },
  fabSecondary: {
    backgroundColor: "#0f172a",
    borderWidth: 1,
    borderColor: "#38bdf8",
    paddingHorizontal: 12,
    paddingVertical: 8,
    borderRadius: 8,
    elevation: 4,
  },
  fabText: { color: "#ffffff", fontWeight: "700", fontSize: 12 },
  loadingBanner: {
    position: "absolute",
    bottom: 12,
    left: 12,
    right: 12,
    backgroundColor: "rgba(15, 23, 42, 0.92)",
    borderRadius: 8,
    padding: 10,
    flexDirection: "row",
    alignItems: "center",
    gap: 10,
  },
  loadingText: { color: "#e2e8f0", fontSize: 12, fontWeight: "600" },
  bottomCard: {
    backgroundColor: "#111c33",
    padding: 12,
    borderTopWidth: 1,
    borderTopColor: "#253659",
  },
  kpiRow: { flexDirection: "row", justifyContent: "space-between", gap: 8 },
  kpiBox: {
    flex: 1,
    backgroundColor: "#182644",
    padding: 8,
    borderRadius: 8,
    alignItems: "center",
  },
  kpiLabel: { color: "#94a3b8", fontSize: 11 },
  kpiVal: { color: "#f8fafc", fontSize: 15, fontWeight: "700", marginTop: 2 },
  regionMeta: { color: "#38bdf8", fontSize: 11, marginTop: 6, textAlign: "center" },
  hintText: { color: "#94a3b8", fontSize: 12, textAlign: "center" },
});
