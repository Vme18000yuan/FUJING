import { useLayoutEffect, useMemo, useRef } from "react";
import { geoInterpolate, type GeoProjection } from "d3-geo";
import type { EventRow, Locations, Snapshot, Target } from "./types";

type Flow = {
  key: string;
  source: string;
  target: Target;
  events: EventRow[];
};
const MAX_ROUTES = 8,
  WINDOW_SECONDS = 60,
  TRAVEL_SECONDS = 9;

export function useAttackFlows(
  data: Snapshot | null,
  places: Locations,
  selected: string,
  kind: string,
) {
  return useMemo(() => {
    const result = new Map<string, Flow>();
    if (!data) return [];
    for (const event of data.recent) {
      const age = data.time - event.time;
      const target =
        event.destination_ip && data?.targets?.[event.destination_ip];
      if (
        age < 0 ||
        age >= WINDOW_SECONDS ||
        !target ||
        !event.peer ||
        !places[event.code]
      )
        continue;
      if (
        (selected && event.code !== selected) ||
        (kind !== "all" && event.kind !== kind)
      )
        continue;
      const key = event.code + "/" + target.ip;
      const line = result.get(key);
      if (line) line.events.push(event);
      else if (result.size < MAX_ROUTES)
        result.set(key, { key, source: event.code, target, events: [event] });
    }
    return [...result.values()];
  }, [data, places, selected, kind]);
}

type Props = {
  flow: Flow;
  places: Locations;
  projection: GeoProjection;
  projectLine: (points: number[][]) => string;
  serverTime: number;
  snapshotClock: number;
  zoom: number;
  frozen: boolean;
  highlighted: boolean;
  onFocus: (key: string) => void;
};

export function AttackFlow({
  flow,
  places,
  projection,
  projectLine,
  serverTime,
  snapshotClock,
  zoom,
  frozen,
  highlighted,
  onFocus,
}: Props) {
  const track = useRef<SVGPathElement>(null),
    arrow = useRef<SVGPathElement>(null);
  const pulses = useRef<SVGGElement>(null);
  const d = useMemo(() => {
    const place = places[flow.source];
    const from: [number, number] = [place.lon, place.lat];
    const to: [number, number] = [flow.target.lon, flow.target.lat];
    const [x, y] = projection(from)!,
      [tx, ty] = projection(to)!;
    // Both IPs can resolve to the same country anchor. Keep the direction visible.
    if (Math.hypot(x - tx, y - ty) < 7)
      return `M${x} ${y} C${x - 25} ${y - 30} ${tx + 25} ${ty - 30} ${tx} ${ty}`;
    const along = geoInterpolate(from, to);
    return projectLine(Array.from({ length: 65 }, (_, i) => along(i / 64)));
  }, [flow.source, flow.target, places, projection, projectLine]);
  const fresh = useMemo(
    () =>
      flow.events
        .filter((e) => serverTime - e.time < TRAVEL_SECONDS)
        .slice(0, 3),
    [flow, serverTime],
  );
  useLayoutEffect(() => {
    const path = track.current;
    if (!path || !pulses.current) return;
    const length = path.getTotalLength();
    if (length <= 0) return;
    function transformAt(fraction: number) {
      const pos = length * fraction,
        p = path!.getPointAtLength(pos);
      const prev = path!.getPointAtLength(Math.max(0, pos - 0.5));
      const next = path!.getPointAtLength(Math.min(length, pos + 0.5));
      // At a projection seam, use the tangent on the same subpath.
      const ahead = Math.hypot(next.x - p.x, next.y - p.y) <= 2 && pos < length;
      const angle =
        (Math.atan2(
          ahead ? next.y - p.y : p.y - prev.y,
          ahead ? next.x - p.x : p.x - prev.x,
        ) *
          180) /
        Math.PI;
      return `translate(${p.x} ${p.y}) rotate(${angle}) scale(${1 / zoom})`;
    }
    arrow.current?.setAttribute("transform", transformAt(0.7));
    const heads = Array.from(pulses.current.children);
    const media = window.matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0;
    function paint(now: number) {
      let moving = false;
      heads.forEach((head, i) => {
        const age = serverTime - fresh[i].time + (now - snapshotClock) / 1000;
        const active =
          !frozen && !media.matches && age >= 0 && age < TRAVEL_SECONDS;
        head.setAttribute("visibility", active ? "visible" : "hidden");
        if (active) {
          head.setAttribute("transform", transformAt(age / TRAVEL_SECONDS));
          moving = true;
        }
      });
      if (moving) frame = requestAnimationFrame(paint);
    }
    function restart() {
      cancelAnimationFrame(frame);
      paint(performance.now());
    }
    restart();
    media.addEventListener("change", restart);
    return () => {
      cancelAnimationFrame(frame);
      media.removeEventListener("change", restart);
    };
  }, [d, fresh, serverTime, snapshotClock, zoom, frozen]);
  return (
    <g
      className={highlighted ? "attack-flow active" : "attack-flow"}
      data-source={flow.source}
      data-destination={flow.target.ip}
    >
      <path
        ref={track}
        className="flow-track"
        style={{
          strokeWidth: Math.min(
            2.6,
            0.85 + Math.log2(1 + flow.events.length) * 0.42,
          ),
        }}
        d={d}
        vectorEffect="non-scaling-stroke"
      />
      <path
        className="flow-hit"
        d={d}
        vectorEffect="non-scaling-stroke"
        onMouseEnter={() => onFocus(flow.key)}
        onMouseLeave={() => onFocus("")}
      >
        <title>
          {flow.events[0].peer} → {flow.target.ip} · {flow.events.length} 条观测
        </title>
      </path>
      <path ref={arrow} className="flow-direction" d="M-4 -2.8 1 0 -4 2.8" />
      <g ref={pulses} pointerEvents="none">
        {fresh.map((e) => (
          <g key={e.id} visibility="hidden" data-event={e.id}>
            <path className="flow-trail" d="M-9 0H0" />
            <path className="flow-tip" d="M-3 -2.7 3 0 -3 2.7Z" />
          </g>
        ))}
      </g>
    </g>
  );
}
