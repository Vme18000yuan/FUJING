export type Mode = "live" | "demo";
export type WindowKey = "15m" | "1h" | "24h";
export type Location = { name: string; lon: number; lat: number };
export type Locations = Record<string, Location>;
export type Target = Location & {
  ip: string;
  precision: "configured" | "country" | "demo";
};
export type Source = { code: string; count: number; ips: number; last: number };
export type EventRow = {
  id: string;
  time: number;
  peer: string;
  code: string;
  protocol: string;
  kind: string;
  destination_ip: string | null;
  destination_source: "event" | "configured" | "demo" | null;
};
export type Stats = {
  events: number;
  ips: number;
  regions: number;
  tokens: number;
};
export type Snapshot = {
  mode: Mode;
  connected: boolean;
  geoip_ready: boolean;
  time: number;
  window_seconds: number;
  stats: Stats;
  buckets: Stats[];
  sources: Source[];
  recent: EventRow[];
  unmapped: number;
  node: Target | null;
  targets: Record<string, Target>;
};
export const kindLabels: Record<string, string> = {
  auth_attempt: "登录尝试",
  policy_denied: "策略拒绝",
  token_seen: "蜜标命中",
};
export const number = new Intl.NumberFormat("zh-CN");
