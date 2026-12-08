import { kindColors, regionColor } from "./palette";
import { kindLabels, number, type Snapshot, type Locations } from "./types";

export function SourcesPanel({
  data,
  places,
  selected,
  select,
}: {
  data: Snapshot | null;
  places: Locations;
  selected: string;
  select: (code: string) => void;
}) {
  const all = data?.stats.events ?? 0;
  const mapped = all - (data?.unmapped ?? 0);
  return (
    <aside className="side left">
      <section>
        <div className="section-title">
          <h2>来源地区排行</h2>
          <small>TOP 6</small>
        </div>
        <ol className="ranks">
          {data?.sources.slice(0, 6).map((s, i) => (
            <li key={s.code}>
              <button
                onClick={() => select(s.code)}
                aria-pressed={s.code === selected}
              >
                <span className="rank-index">
                  {String(i + 1).padStart(2, "0")}
                </span>
                <span className="bar-content">
                  <span className="bar-label">
                    <span>{places[s.code]?.name ?? s.code}</span>
                    <b>{number.format(s.count)}</b>
                  </span>
                  <span className="bar-track">
                    <i
                      style={{
                        width: `${(100 * s.count) / data.sources[0].count}%`,
                        background: regionColor(s.code),
                      }}
                    />
                  </span>
                </span>
              </button>
            </li>
          ))}
        </ol>
        {!data?.sources.length && <p className="empty">暂无已定位地区</p>}
      </section>
      <section>
        <div className="section-title">
          <h2>定位覆盖</h2>
        </div>
        <div className="coverage-value">
          {all ? ((mapped / all) * 100).toFixed(1) : "—"}
          {all > 0 && <small>%</small>}
        </div>
        <div className="bar-track">
          <i style={{ width: `${all ? (mapped / all) * 100 : 0}%` }} />
        </div>
        <div className="stat-line">
          <span>已定位</span>
          <b>{data?.connected ? number.format(mapped) : "—"}</b>
        </div>
        <div className="stat-line">
          <span>未定位</span>
          <b>{data?.connected ? number.format(data.unmapped) : "—"}</b>
        </div>
      </section>
    </aside>
  );
}
export function Distribution({
  data,
  filter,
  change,
}: {
  data: Snapshot | null;
  filter: string;
  change: (key: string) => void;
}) {
  const events = data?.recent ?? [];
  const kinds: Record<string, number> = {},
    protocols: Record<string, number> = {};
  for (const row of events) {
    kinds[row.kind] = (kinds[row.kind] ?? 0) + 1;
    const protocol = row.protocol.toUpperCase();
    protocols[protocol] = (protocols[protocol] ?? 0) + 1;
  }
  return (
    <aside className="side right">
      <section>
        <div className="section-title">
          <h2>事件类型分布</h2>
        </div>
        <div className="sample">
          <b>{data?.connected ? events.length : "—"}</b>
          <span>最近观测样本</span>
        </div>
        <div className="stack" aria-hidden="true">
          {Object.keys(kindLabels).map((k) =>
            kinds[k] ? (
              <i
                key={k}
                style={{ flex: kinds[k], background: kindColors[k] }}
              />
            ) : null,
          )}
        </div>
        <div className="kind-list">
          {Object.entries(kindLabels).map(([key, label]) => (
            <button
              key={key}
              onClick={() => change(filter === key ? "all" : key)}
              aria-pressed={key === filter}
              title={`筛选${label}`}
            >
              <span>
                <i className="swatch" style={{ background: kindColors[key] }} />
                {label}
              </span>
              <b>{data?.connected ? (kinds[key] ?? 0) : "—"}</b>
            </button>
          ))}
        </div>
      </section>
      <section>
        <div className="section-title">
          <h2>协议分布</h2>
          <small>同批样本</small>
        </div>
        {Object.entries(protocols)
          .sort((a, b) => b[1] - a[1])
          .map(([key, n]) => (
            <div className="protocol-row" key={key}>
              <div className="bar-label">
                <span>{key}</span>
                <b>{n}</b>
              </div>
              <div className="bar-track">
                <i style={{ width: `${(n / events.length) * 100}%` }} />
              </div>
            </div>
          ))}
        {!events.length && <p className="empty">暂无协议记录</p>}
      </section>
    </aside>
  );
}
const hm = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});
export function Trends({ data }: { data: Snapshot | null }) {
  return (
    <section className="trends">
      <div className="section-title">
        <h2>观测趋势</h2>
        <small>北京时间</small>
      </div>
      <div className="charts">
        {(["events", "tokens"] as const).map((key) => {
          const vals = data?.connected ? data.buckets.map((b) => b[key]) : [],
            high = Math.max(1, ...vals);
          const cap = high <= 5 ? high : Math.ceil(high / 5) * 5,
            width = 280,
            height = 110,
            left = 32,
            right = 7;
          const pt = (v: number, i: number) => [
            left + ((width - left - right) * i) / Math.max(1, vals.length - 1),
            height - 9 - (v / cap) * (height - 18),
          ];
          const points = vals.map((v, i) => pt(v, i));
          const color = key === "events" ? "#c2cbd0" : "#c6ac84",
            name = key === "events" ? "攻击事件" : "蜜标命中";
          return (
            <figure key={key}>
              <figcaption>
                <span>
                  <i className="swatch" style={{ background: color }} />
                  {name}
                </span>
                <b>{data?.connected ? number.format(data.stats[key]) : "—"}</b>
              </figcaption>
              <svg
                className="trend-plot"
                viewBox={`0 0 ${width} ${height}`}
                preserveAspectRatio="none"
                role="img"
                aria-label={`${name}分时趋势`}
              >
                {[cap, Math.floor(cap / 2), 0]
                  .filter((v, i, a) => a.indexOf(v) === i)
                  .map((v) => {
                    const y = pt(v, 0)[1];
                    return (
                      <g key={v}>
                        <line x1={left} x2={width - right} y1={y} y2={y} />
                        <text x={left - 6} y={y + 3} textAnchor="end">
                          {v}
                        </text>
                      </g>
                    );
                  })}
                {points.length > 0 && (
                  <polyline
                    points={points.map((p) => p.join(",")).join(" ")}
                    fill="none"
                    stroke={color}
                    strokeWidth="1.45"
                    vectorEffect="non-scaling-stroke"
                  />
                )}
                {points.map(([x, y], i) => (
                  <circle key={i} cx={x} cy={y} r="1.6" fill={color}>
                    <title>
                      {data
                        ? hm.format(
                            (data.time -
                              data.window_seconds +
                              ((i + 0.5) * data.window_seconds) / vals.length) *
                              1000,
                          )
                        : ""}{" "}
                      · {vals[i]} 次
                    </title>
                  </circle>
                ))}
              </svg>
              <div className="chart-time">
                {data &&
                  [0, 0.5, 1].map((t) => (
                    <span key={t}>
                      {hm.format(
                        (data.time - (1 - t) * data.window_seconds) * 1000,
                      )}
                    </span>
                  ))}
              </div>
            </figure>
          );
        })}
      </div>
    </section>
  );
}
