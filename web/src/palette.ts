const regionTones = [
  "#acbdcc",
  "#c2aba0",
  "#bdbba0",
  "#a0b8ad",
  "#b4a9c0",
  "#a9b8bb",
];
const regionIndices: Record<string, number> = {
  US: 0,
  CN: 1,
  DE: 2,
  SG: 3,
  KR: 4,
  JP: 5,
};

export function regionColor(code: string) {
  if (!/^[A-Z]{2}$/.test(code)) return "#80878c";
  const index =
    regionIndices[code] ??
    (code.charCodeAt(0) * 31 + code.charCodeAt(1)) % regionTones.length;
  return regionTones[index];
}
export const timeWindows = [
  { key: "15m", label: "近 15 分钟" },
  { key: "1h", label: "近 1 小时" },
  { key: "24h", label: "近 24 小时" },
] as const;
export function recency(age: number) {
  if (age < 60) return { label: "1 分钟内", color: "#a5bcb2" };
  if (age < 300) return { label: "1–5 分钟", color: "#aab8c6" };
  return { label: "较早", color: "#92999f" };
}
export const kindColors: Record<string, string> = {
  auth_attempt: "#a6b7c7",
  policy_denied: "#bf978c",
  token_seen: "#c4ac7b",
};
