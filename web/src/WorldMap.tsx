import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { geoNaturalEarth1, geoPath } from "d3-geo";
import type { FeatureCollection, Geometry } from "geojson";
import { ArrowRight, Minus, Plus, Route } from "lucide-react";
import {
  number,
  kindLabels,
  type EventRow,
  type Locations,
  type Snapshot,
  type Target,
} from "./types";
import { useAttackFlows, AttackFlow } from "./AttackFlows";
import { regionColor } from "./palette";

export type World = FeatureCollection<
  Geometry,
  { code: string; name: string; lon: number; lat: number }
>;
type Props = {
  world: World;
  places: Locations;
  data: Snapshot | null;
  selected: string;
  filter: string;
  frozen: boolean;
  inspect: (row: EventRow, trigger: HTMLElement) => void;
  select: (code: string) => void;
};
type Point = [number, number];
const origin: Point = [0, 0];

export function WorldMap({
  world,
  places,
  data,
  selected,
  select,
  filter,
  frozen,
  inspect,
}: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState<Point>([900, 360]);
  const [zoom, setZoom] = useState(1),
    [pan, setPan] = useState<Point>(origin),
    [hover, setHover] = useState("");
  const drag = useRef<{
    x: number;
    y: number;
    at: Point;
    moved: boolean;
  } | null>(null);
  const suppressClick = useRef(false);
  useEffect(() => {
    const panel = box.current;
    if (!panel) return;
    const observer = new ResizeObserver(([entry]) =>
      setSize([
        Math.max(1, entry.contentRect.width),
        Math.max(1, entry.contentRect.height),
      ]),
    );
    observer.observe(panel);
    return () => observer.disconnect();
  }, []);
  const [w, h] = size;
  const { projection, path, shapes } = useMemo(() => {
    const features = world.features.filter((f) => f.properties.code !== "AQ");
    const projection = geoNaturalEarth1()
      .rotate([-105, 0])
      .fitExtent(
        [
          [5, 8],
          [Math.max(8, w - 5), Math.max(12, h - 8)],
        ],
        { type: "FeatureCollection", features },
      );
    const path = geoPath(projection);
    return {
      projection,
      path,
      shapes: features.map((f) => ({
        code: f.properties.code,
        d: path(f) ?? "",
      })),
    };
  }, [world, w, h]);
  const sources = data?.sources ?? [],
    sourceMap = new Map(sources.map((s) => [s.code, s]));
  const focus = hover || selected,
    current = sourceMap.get(focus);
  const [showFlows, setShowFlows] = useState(true);
  const [hoverFlow, setHoverFlow] = useState("");
  const flows = useAttackFlows(data, places, selected, filter);
  const snapshotClock = useMemo(() => performance.now(), [data]);
  const projectLine = useCallback(
    (coordinates: number[][]) =>
      path({ type: "LineString", coordinates }) ?? "",
    [path],
  );
  const visibleFlows = showFlows ? flows : [];
  const currentFlow =
    visibleFlows.find((f) => f.key === hoverFlow) ??
    visibleFlows.find((f) => f.source === focus) ??
    visibleFlows[0];
  const example = currentFlow?.events[0];
  const targets = new Map<string, Target>();
  if (data?.node) targets.set(data.node.ip ?? "", data.node);
  for (const flow of visibleFlows) targets.set(flow.target.ip, flow.target);
  const targetLabel = currentFlow?.target.ip ?? data?.node?.ip;
  const clock = new Intl.DateTimeFormat("zh-CN", {
    timeZone: "Asia/Shanghai",
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
  const markers = sources
    .filter((s) => places[s.code])
    .map((s) => ({
      ...s,
      p: projection([places[s.code].lon, places[s.code].lat])!,
    }));
  const labels = new Set<string>(),
    occupied: Point[] = [];
  const candidates = [...markers].sort(
    (a, b) =>
      Number(b.code === focus) - Number(a.code === focus) || b.count - a.count,
  );
  for (const s of candidates) {
    if (labels.size === 8) break;
    if (
      !occupied.some(
        (p) =>
          Math.abs(p[0] - s.p[0]) * zoom < 40 &&
          Math.abs(p[1] - s.p[1]) * zoom < 24,
      )
    ) {
      occupied.push(s.p);
      labels.add(s.code);
    }
  }
  function scale(value: number) {
    setZoom(Math.max(1, Math.min(3, value)));
    if (value <= 1) setPan(origin);
  }
  function reset() {
    scale(1);
    select("");
    setHover("");
  }
  return (
    <section className="map-pane" aria-label="全球攻击来源地图">
      <div className="section-title">
        <h2>全球攻击流向</h2>
        <span>
          <b>
            {data?.connected
              ? number.format(data.stats.events - data.unmapped)
              : "—"}
          </b>{" "}
          条已定位{" "}
          <button
            className="flow-toggle"
            aria-pressed={showFlows}
            aria-label="显示攻击流"
            onClick={() => setShowFlows((v) => !v)}
          >
            <Route size={13} />
            攻击流
          </button>
        </span>
      </div>
      <div className="map-canvas" ref={box}>
        <svg
          role="img"
          className="world"
          aria-label="中国居中的世界地图，箭头从攻击来源指向接收事件的蜜罐"
          viewBox={`0 0 ${w} ${h}`}
          style={{
            touchAction: zoom > 1 ? "none" : "pan-y",
            cursor: zoom > 1 ? "grab" : undefined,
          }}
          onPointerDown={(e) => {
            suppressClick.current = false;
            if (zoom > 1) {
              drag.current = {
                x: e.clientX,
                y: e.clientY,
                at: pan,
                moved: false,
              };
            }
          }}
          onPointerMove={(e) => {
            const d = drag.current;
            if (!d) return;
            const dx = e.clientX - d.x,
              dy = e.clientY - d.y;
            if (Math.abs(dx) + Math.abs(dy) > 4 && !d.moved) {
              d.moved = true;
              e.currentTarget.setPointerCapture(e.pointerId);
            }
            if (d.moved) {
              const mx = (w * (zoom - 1)) / 2,
                my = (h * (zoom - 1)) / 2;
              setPan([
                Math.max(-mx, Math.min(mx, d.at[0] + dx)),
                Math.max(-my, Math.min(my, d.at[1] + dy)),
              ]);
            }
          }}
          onPointerUp={() => {
            suppressClick.current = !!drag.current?.moved;
            drag.current = null;
          }}
          onPointerCancel={() => {
            drag.current = null;
          }}
          onClickCapture={(e) => {
            if (suppressClick.current) {
              e.stopPropagation();
              suppressClick.current = false;
            }
          }}
        >
          <g
            transform={`translate(${((1 - zoom) * w) / 2 + pan[0]},${((1 - zoom) * h) / 2 + pan[1]}) scale(${zoom})`}
          >
            {shapes.map((s) => (
              <path
                key={s.code}
                data-country={s.code}
                d={s.d}
                vectorEffect="non-scaling-stroke"
                fill={s.code === focus ? "#414b52" : "#252c31"}
                stroke="#5e686f"
                strokeWidth=".63"
                onMouseEnter={() =>
                  setHover(sourceMap.has(s.code) ? s.code : "")
                }
                onMouseLeave={() => setHover("")}
                onClick={() => sourceMap.has(s.code) && select(s.code)}
                style={{
                  cursor: sourceMap.has(s.code) ? "pointer" : undefined,
                }}
              />
            ))}
            {visibleFlows.map((flow) => (
              <AttackFlow
                key={flow.key}
                flow={flow}
                places={places}
                projection={projection}
                projectLine={projectLine}
                serverTime={data!.time}
                snapshotClock={snapshotClock}
                zoom={zoom}
                frozen={frozen}
                highlighted={flow.key === currentFlow?.key}
                onFocus={setHoverFlow}
              />
            ))}
            {markers.map((s) => {
              const recent = data && s.last >= data.time - 60;
              const r = 3 + Math.sqrt(s.count / (sources[0]?.count || 1)) * 4;
              return (
                <g
                  key={s.code}
                  className="map-mark"
                  transform={`translate(${s.p[0]} ${s.p[1]}) scale(${1 / zoom})`}
                  onMouseEnter={() => setHover(s.code)}
                  onMouseLeave={() => setHover("")}
                  onClick={() => select(s.code)}
                >
                  <title>
                    {places[s.code].name} · {number.format(s.count)} 次
                  </title>
                  <circle
                    r={r + 4}
                    fill={regionColor(s.code)}
                    fillOpacity=".12"
                    stroke={regionColor(s.code)}
                    strokeOpacity={recent ? 0.5 : 0.19}
                    strokeWidth=".8"
                  />
                  <circle
                    r={r * 0.65}
                    fill={regionColor(s.code)}
                    stroke="#ebedef"
                    strokeWidth=".8"
                  />
                  {currentFlow?.source === s.code && example && (
                    <text
                      className="flow-peer-label"
                      textAnchor={s.p[0] > w * 0.7 ? "end" : "start"}
                      x={s.p[0] > w * 0.7 ? -10 : 10}
                      y="-7"
                    >
                      源 {example.peer}
                    </text>
                  )}
                  {labels.has(s.code) && currentFlow?.source !== s.code && (
                    <text y={-r - 7} textAnchor="middle" className="map-label">
                      {number.format(s.count)}
                    </text>
                  )}
                </g>
              );
            })}
            {[...targets.values()].map((target) => {
              const [x, y] = projection([target.lon, target.lat])!;
              const left = (x - w / 2) * zoom + pan[0] + w / 2 > w * 0.72;
              return (
                <g
                  key={target.ip || "configured-node"}
                  className="flow-target"
                  transform={`translate(${x} ${y}) scale(${1 / zoom})`}
                >
                  <title>
                    {target.name}
                    {target.ip ? " · " + target.ip : ""}
                    {target.precision === "country" ? " · 地区级估算" : ""}
                  </title>
                  <circle
                    r="8"
                    fill="#181815"
                    stroke="#cba97b"
                    strokeOpacity=".65"
                  />
                  <path d="M0 -4.5 4.5 0 0 4.5 -4.5 0Z" fill="#e5c69a" />
                  {target.ip === targetLabel && (
                    <text
                      className="target-label"
                      textAnchor={left ? "end" : "start"}
                      x={left ? -11 : 11}
                      y="13"
                    >
                      蜜罐 {target.ip}
                    </text>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
        <div className="map-tools">
          <button
            aria-label="放大地图"
            disabled={zoom >= 3}
            onClick={() => scale(zoom + 0.4)}
          >
            <Plus size={13} />
          </button>
          <button
            aria-label="缩小地图"
            disabled={zoom <= 1}
            onClick={() => scale(zoom - 0.4)}
          >
            <Minus size={13} />
          </button>
          <button aria-label="复位地图" onClick={reset}>
            复位
          </button>
          <small>{zoom.toFixed(1)}×</small>
        </div>
      </div>
      <div className="map-meta">
        <span>中国居中 · 105° E</span>
        <span>
          <i className="source-key" />
          来源地区{" "}
          {targets.size > 0 && (
            <>
              <i className="node-key" />
              蜜罐节点
            </>
          )}
          {showFlows && (
            <span className="direction-key">
              <ArrowRight size={13} /> 入站事件
            </span>
          )}
        </span>
      </div>
      <div className="map-info">
        <span>
          当前地区 <b>{places[focus]?.name ?? "全球"}</b>
        </span>
        <span>
          {current
            ? `${number.format(current.count)} 次事件 · ${number.format(current.ips)} 个 IP`
            : "国家 / 地区级定位"}
        </span>
      </div>
      {showFlows && (
        <div className="flow-readout">
          <span className="flow-window">
            近 60 秒 · {visibleFlows.length} 条线路
          </span>
          {example ? (
            <button
              className="pair"
              onClick={(e) => inspect(example, e.currentTarget)}
              title={`查看事件 · ${kindLabels[example.kind] ?? example.kind} · ${clock.format(example.time * 1000)}`}
            >
              <span>{example.peer}</span>
              <ArrowRight size={13} />
              <span>{example.destination_ip}</span>
              <time>{clock.format(example.time * 1000)}</time>
              <small>本线 {currentFlow?.events.length} 次</small>
            </button>
          ) : (
            <span className="flow-empty">
              {!data?.connected
                ? "等待观测数据"
                : data.recent.some(
                      (e) =>
                        data.time - e.time < 60 &&
                        (!selected || e.code === selected) &&
                        (filter === "all" || e.kind === filter),
                    )
                  ? "缺少可定位的来源或蜜罐 IP"
                  : "暂无近期匹配事件"}
            </span>
          )}
        </div>
      )}
    </section>
  );
}
