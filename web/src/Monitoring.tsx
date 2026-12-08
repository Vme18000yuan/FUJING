import { useEffect, useState } from "react";
type Counts = {
  sessions: number;
  suspected_agent_sessions: number;
  honeytoken_sessions: number;
};
type Bucket = { from: string; to: string; counts: Counts };
type Overview = {
  snapshot_id: string;
  as_of: string;
  coverage: string;
  totals: Counts;
  buckets: Bucket[];
};
type Result = {
  total: number;
  items: {
    session_id: string;
    created_at: string;
    subject: string;
    has_token_hit: boolean;
  }[];
  next_cursor: string | null;
};
type Health = {
  sensors: {
    sensor_id: string;
    state: string;
    last_heartbeat_at: string | null;
  }[];
  queue_pending: number | null;
};
async function get<T>(path: string, params?: URLSearchParams): Promise<T> {
  const res = await fetch(path + (params ? "?" + params : ""), {
    cache: "no-store",
  });
  if (!res.ok)
    throw Error(
      res.status === 410
        ? "快照已过期，请刷新"
        : "监控查询失败 (" + res.status + ")",
    );
  return res.json();
}
const metrics: Record<keyof Counts, string> = {
  sessions: "会话",
  suspected_agent_sessions: "疑似 Agent",
  honeytoken_sessions: "命中蜜标",
};
export function Monitoring({
  mode,
  onOpen,
}: {
  mode: string;
  onOpen: (id: string) => void;
}) {
  const [view, setView] = useState<Overview | null>(null),
    [health, setHealth] = useState<Health | null>(null),
    [error, setError] = useState("");
  const [result, setResult] = useState<Result | null>(null),
    [rev, setRev] = useState(0),
    [query, setQuery] = useState<URLSearchParams | null>(null);
  useEffect(() => {
    let active = true;
    const end = new Date(),
      from = new Date(end.getTime() - 3600000);
    setView(null);
    setQuery(null);
    setResult(null);
    Promise.all([
      get<Overview>(
        "/api/v1/monitoring/overview",
        new URLSearchParams({
          from: from.toISOString(),
          to: end.toISOString(),
          mode,
          bucket_minutes: "5",
        }),
      ),
      get<Health>("/api/v1/monitoring/health"),
    ])
      .then(([v, h]) => {
        if (active) {
          setView(v);
          setHealth(h);
          setError("");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [mode, rev]);
  useEffect(() => {
    if (!query) return;
    let active = true;
    setResult(null);
    get<Result>("/api/v1/sessions", query)
      .then((r) => {
        if (active) {
          setResult(r);
          setError("");
        }
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [query]);
  function drill(metric: keyof Counts, from: string, to: string) {
    if (view)
      setQuery(
        new URLSearchParams({
          mode,
          from,
          to,
          metric,
          snapshot_id: view.snapshot_id,
          limit: "10",
        }),
      );
  }
  return (
    <details className="monitor-panel">
      <summary>会话趋势与采集健康</summary>
      <div className="section-title">
        <h3>最近一小时 · 每五分钟</h3>
        <button className="frame-button" onClick={() => setRev((n) => n + 1)}>
          刷新统计
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {view && (
        <>
          <p>
            快照 {new Date(view.as_of).toLocaleTimeString()} · 历史覆盖未知 ·{" "}
            {health?.sensors
              .map((s) =>
                s.state === "healthy"
                  ? "采集心跳正常"
                  : s.state === "stale"
                    ? "采集心跳超时"
                    : "采集心跳未知",
              )
              .join("、")}{" "}
            · 待投递 {health?.queue_pending ?? "未知"}
          </p>
          <div className="snapshot-totals">
            {(Object.keys(metrics) as (keyof Counts)[]).map((k) => (
              <button
                key={k}
                onClick={() =>
                  drill(
                    k,
                    view.buckets[0].from,
                    view.buckets[view.buckets.length - 1].to,
                  )
                }
              >
                {metrics[k]} {view.totals[k]}
              </button>
            ))}
          </div>
          <div className="histogram">
            {view.buckets.map((b) => (
              <button
                key={b.from}
                title={
                  new Date(b.from).toLocaleTimeString() +
                  " · " +
                  b.counts.sessions +
                  " 个会话"
                }
                onClick={() => drill("sessions", b.from, b.to)}
              >
                <i
                  style={{
                    height:
                      4 +
                      (36 * b.counts.sessions) /
                        Math.max(
                          1,
                          ...view.buckets.map((r) => r.counts.sessions),
                        ) +
                      "px",
                  }}
                />
                <small>
                  {new Date(b.from).toLocaleTimeString("zh-CN", {
                    hour: "2-digit",
                    minute: "2-digit",
                  })}
                </small>
              </button>
            ))}
          </div>
        </>
      )}
      {result && (
        <div className="snapshot-list">
          <span>匹配 {result.total} 个会话</span>
          {result.items.map((s) => (
            <button
              key={s.session_id}
              className="text-link"
              onClick={() => onOpen(s.session_id)}
            >
              {s.session_id.slice(0, 8)}
            </button>
          ))}
          {result.next_cursor && (
            <button
              className="frame-button"
              onClick={() => {
                const q = new URLSearchParams(query!);
                q.set("cursor", result.next_cursor!);
                setQuery(q);
              }}
            >
              下一页
            </button>
          )}
        </div>
      )}
    </details>
  );
}
