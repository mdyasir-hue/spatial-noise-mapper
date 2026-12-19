import React, { useState } from "react";
import { ScrollView, StyleSheet, Text, TouchableOpacity, View } from "react-native";

import type { RunResponse } from "../types/noise";
import { getPriorityColor } from "../utils/acoustics";

interface InterventionsScreenProps {
  currentRun: RunResponse | null;
}

const FILTERS = ["All", "Critical", "High", "Medium", "Compliant / Low"];

export const InterventionsScreen: React.FC<InterventionsScreenProps> = ({
  currentRun,
}) => {
  const [tierFilter, setTierFilter] = useState<string>("All");
  const [expandedZone, setExpandedZone] = useState<string | null>(null);

  if (!currentRun) {
    return (
      <View style={styles.emptyWrap}>
        <Text style={styles.emptyText}>
          No assessment loaded yet. Tap a region on the Map tab or capture readings on the Meter tab.
        </Text>
      </View>
    );
  }

  const zones = currentRun.zone_assessments.filter(
    (z) => tierFilter === "All" || z.priority_tier === tierFilter
  );

  return (
    <View style={styles.container}>
      <ScrollView horizontal showsHorizontalScrollIndicator={false} style={styles.filterBar}>
        {FILTERS.map((f) => (
          <TouchableOpacity
            key={f}
            style={[styles.filterPill, tierFilter === f && styles.filterActive]}
            onPress={() => setTierFilter(f)}
          >
            <Text style={[styles.filterText, tierFilter === f && styles.filterTextActive]}>
              {f}
            </Text>
          </TouchableOpacity>
        ))}
      </ScrollView>

      <ScrollView contentContainerStyle={styles.list}>
        {zones.map((z) => {
          const badgeColor = getPriorityColor(z.priority_tier);
          const sign = z.exceedance_margin_dba > 0 ? "+" : "";
          const isOpen = expandedZone === z.zone_id;

          return (
            <TouchableOpacity
              key={z.zone_id}
              activeOpacity={0.85}
              onPress={() => setExpandedZone(isOpen ? null : z.zone_id)}
              style={[styles.card, { borderLeftColor: badgeColor }]}
            >
              <View style={styles.cardHeader}>
                <Text style={styles.zoneName}>{z.zone_name}</Text>
                <View style={[styles.badge, { backgroundColor: badgeColor }]}>
                  <Text style={styles.badgeText}>
                    {z.priority_tier} · {z.priority_score}
                  </Text>
                </View>
              </View>

              <Text style={styles.metaLine}>
                {z.land_use} · L_eq {z.measured_leq_dba.toFixed(1)} dBA · {z.worst_period} margin{" "}
                {sign}
                {z.exceedance_margin_dba.toFixed(1)} dBA
              </Text>
              <Text style={styles.metaLine}>
                Driver: {z.primary_noise_driver} · Est. Pop: {z.affected_population_proxy.toLocaleString()} ·{" "}
                {z.affected_area_km2} km²
              </Text>

              {(isOpen || zones.length <= 3) && (
                <View style={styles.actionsBox}>
                  {z.recommended_interventions.map((act, idx) => (
                    <View key={idx} style={styles.actionRow}>
                      <Text style={styles.actionTitle}>
                        [{act.category}] {act.action}
                      </Text>
                      <Text style={styles.actionSub}>
                        Expected: {act.expected_reduction_dba} · Complexity:{" "}
                        {act.implementation_complexity} · {act.timeframe}
                      </Text>
                    </View>
                  ))}
                </View>
              )}
            </TouchableOpacity>
          );
        })}
      </ScrollView>
    </View>
  );
};

const styles = StyleSheet.create({
  container: { flex: 1, backgroundColor: "#0f172a" },
  emptyWrap: { flex: 1, backgroundColor: "#0f172a", justifyContent: "center", padding: 24 },
  emptyText: { color: "#94a3b8", textAlign: "center", fontSize: 13 },
  filterBar: {
    maxHeight: 48,
    paddingHorizontal: 10,
    paddingVertical: 8,
    backgroundColor: "#111c33",
    borderBottomWidth: 1,
    borderBottomColor: "#253659",
  },
  filterPill: {
    paddingHorizontal: 12,
    paddingVertical: 5,
    borderRadius: 999,
    backgroundColor: "#182644",
    marginRight: 6,
  },
  filterActive: { backgroundColor: "#0284c7" },
  filterText: { color: "#94a3b8", fontSize: 12, fontWeight: "600" },
  filterTextActive: { color: "#ffffff" },
  list: { padding: 12, gap: 10 },
  card: {
    backgroundColor: "#111c33",
    borderRadius: 10,
    padding: 12,
    borderWidth: 1,
    borderColor: "#253659",
    borderLeftWidth: 5,
  },
  cardHeader: {
    flexDirection: "row",
    justifyContent: "space-between",
    alignItems: "center",
    gap: 8,
    marginBottom: 4,
  },
  zoneName: { color: "#f8fafc", fontWeight: "700", fontSize: 14, flex: 1 },
  badge: { paddingHorizontal: 8, paddingVertical: 3, borderRadius: 999 },
  badgeText: { color: "#ffffff", fontSize: 11, fontWeight: "700" },
  metaLine: { color: "#cbd5e1", fontSize: 12, marginTop: 2 },
  actionsBox: { marginTop: 10, gap: 6 },
  actionRow: {
    backgroundColor: "#182644",
    borderRadius: 8,
    padding: 8,
    borderWidth: 1,
    borderColor: "#253659",
  },
  actionTitle: { color: "#f1f5f9", fontSize: 12, fontWeight: "600" },
  actionSub: { color: "#94a3b8", fontSize: 11, marginTop: 3 },
});
