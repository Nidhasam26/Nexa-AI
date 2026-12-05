export type DependencyState =
  | "not_configured"
  | "configured_unverified"
  | "healthy"
  | "unhealthy";

export interface ComponentStatus {
  name: string;
  state: DependencyState;
  detail: string;
  latency_ms?: number | null;
}

export interface HealthReport {
  status: "ok" | "degraded";
  service: string;
  version: string;
  environment: string;
  timestamp: string;
  uptime_seconds: number;
  components: ComponentStatus[];
}

export type ModuleStatus = "active" | "scaffolded";

export interface ModuleInfo {
  name: string;
  status: ModuleStatus;
  responsibility: string;
}

export interface SystemModulesReport {
  service: string;
  version: string;
  architecture: string;
  total_modules: number;
  active_modules: number;
  scaffolded_modules: number;
  modules: ModuleInfo[];
}
