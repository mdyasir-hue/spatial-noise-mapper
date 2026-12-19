/** REST client connecting the mobile app to the Python FastAPI backend. */

import type {
  CapturedReading,
  RunHistoryItem,
  RunResponse,
  TimePeriod,
  TrafficDensity,
} from "../types/noise";

export class NoiseApiClient {
  constructor(private baseUrl: string) {}

  setBaseUrl(url: string): void {
    this.baseUrl = url.replace(/\/+$/, "");
  }

  getBaseUrl(): string {
    return this.baseUrl;
  }

  private async parseJson<T>(resp: Response): Promise<T> {
    const data = (await resp.json()) as T & { detail?: string };
    if (!resp.ok) {
      throw new Error(data.detail || `Request failed with HTTP ${resp.status}`);
    }
    return data;
  }

  async checkHealth(): Promise<{ status: string; pyqgis_available: boolean }> {
    const resp = await fetch(`${this.baseUrl}/api/health`);
    return this.parseJson(resp);
  }

  async runDemo(periodFilter: string = ""): Promise<RunResponse> {
    const fd = new FormData();
    fd.append("period_filter", periodFilter);
    fd.append("grid_resolution_m", "30");
    const resp = await fetch(`${this.baseUrl}/api/run-demo`, {
      method: "POST",
      body: fd,
    });
    return this.parseJson(resp);
  }

  async analyzeRegion(params: {
    center_lat: number;
    center_lon: number;
    radius_m: number;
    period: TimePeriod;
    traffic_density: TrafficDensity;
    grid_resolution_m?: number;
  }): Promise<RunResponse> {
    const resp = await fetch(`${this.baseUrl}/api/analyze-region`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        grid_resolution_m: 30,
        ...params,
      }),
    });
    return this.parseJson(resp);
  }

  async analyzeCapturedReadings(readings: CapturedReading[]): Promise<RunResponse> {
    const resp = await fetch(`${this.baseUrl}/api/analyze-inline`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        points: readings,
        grid_resolution_m: 25,
        on_invalid: "drop",
      }),
    });
    return this.parseJson(resp);
  }

  async listRuns(limit: number = 20): Promise<RunHistoryItem[]> {
    const resp = await fetch(`${this.baseUrl}/api/runs?limit=${limit}`);
    const data = await this.parseJson<{ runs: RunHistoryItem[] }>(resp);
    return data.runs;
  }

  async getRunSnapshot(runId: string): Promise<RunResponse> {
    const resp = await fetch(`${this.baseUrl}/api/runs/${encodeURIComponent(runId)}`);
    return this.parseJson(resp);
  }

  buildArtifactUrl(relativePath: string): string {
    if (relativePath.startsWith("http")) return relativePath;
    return `${this.baseUrl}${relativePath}`;
  }
}
