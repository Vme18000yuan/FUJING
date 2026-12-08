import { Brand } from "./Brand";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Shield,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Pause,
  Play,
  RefreshCw,
  X,
} from "lucide-react";
import { Console } from "./Console";
import { PageManager } from "./PageManager";
import { WorldMap, type World } from "./WorldMap";
import { Distribution, SourcesPanel, Trends } from "./DashboardPanels";
import {
  kindLabels,
  number,
  type Locations,
  type Mode,
  type Snapshot,
  type WindowKey,
} from "./types";
import { kindColors, recency, timeWindows } from "./palette";
import "./style.css";
const clockFormat = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai",
  hour12: false,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
});
const dateFormat = new Intl.DateTimeFormat("sv-SE", {
  timeZone: "Asia/Shanghai",
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const clock = (s: number) => clockFormat.format(s * 1000);
const fmt = (n: number | undefined) =>
  n === undefined ? "—" : number.format(n);

async function read<T>(url: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(url, { signal, cache: "no-store" });
  if (!response.ok) throw Error("暂时无法读取观测数据");
  return response.json() as Promise<T>;
}
function App() {
  const [mode, setMode] = useState<Mode | null>(null),
    [windowKey, setWindowKey] = useState<WindowKey>("1h");
  const [data, setData] = useState<Snapshot | null>(null),
    [world, setWorld] = useState<World | null>(null),
    [places, setPlaces] = useState<Locations>({});
  const [paused, setPaused] = useState(false),
    [error, setError] = useState(""),
    [assetError, setAssetError] = useState(false);
  const [selected, setSelected] = useState(""),
    [filter, setFilter] = useState("all"),
    [page, setPage] = useState(0),
    [full, setFull] = useState(false);
  const [tick, setTick] = useState(Date.now()),
    [retry, setRetry] = useState(0);
  const [details, setDetails] = useState<null | Snapshot["recent"][number]>(
    null,
  );
  const dialog = useRef<HTMLDialogElement>(null),
    returnFocus = useRef<HTMLElement | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    read<{ live_configured: boolean }>(
      "/api/attack-map/config",
      controller.signal,
    )
      .then((c) => setMode(c.live_configured ? "live" : "demo"))
      .catch(() => {
        if (!controller.signal.aborted) setMode("live");
      });
    return () => controller.abort();
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      read<World>("/data/world.geo.json", controller.signal),
      read<Locations>("/data/regions.json", controller.signal),
    ])
      .then(([geo, names]) => {
        setWorld(geo);
        setPlaces(names);
        setAssetError(false);
      })
      .catch(() => {
        if (!controller.signal.aborted) setAssetError(true);
      });
    return () => controller.abort();
  }, [retry]);
  useEffect(() => {
    const id = setInterval(() => setTick(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    const onChange = () => setFull(Boolean(document.fullscreenElement));
    document.addEventListener("fullscreenchange", onChange);
    return () => document.removeEventListener("fullscreenchange", onChange);
  }, []);
  useEffect(() => {
    if (!mode || paused) return;
    let disposed = false,
      timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    const refresh = async () => {
      try {
        const result = await read<Snapshot>(
          `/api/attack-map?mode=${mode}&window=${windowKey}`,
          controller.signal,
        );
        if (!disposed) {
          setData(result);
          setError("");
        }
      } catch {
        if (!disposed) setError("观测源暂时不可用");
      } finally {
        if (!disposed) timer = setTimeout(refresh, 5000);
      }
    };
    void refresh();
    return () => {
      disposed = true;
      controller.abort();
      clearTimeout(timer);
    };
  }, [mode, windowKey, paused, retry]);
  useEffect(() => {
    if (details && !dialog.current?.open) dialog.current?.showModal();
    else if (!details && dialog.current?.open) dialog.current.close();
  }, [details]);
  const chooseRegion = useCallback((code: string) => {
    setSelected((prev) => (prev === code ? "" : code));
    setPage(0);
  }, []);
  const changeSource = (m: Mode) => {
    setMode(m);
    setData(null);
    setError("");
    setPaused(false);
    setSelected("");
    setPage(0);
    setDetails(null);
  };
  const changeWindow = (value: WindowKey) => {
    setWindowKey(value);
    setData(null);
    setError("");
    setPaused(false);
    setPage(0);
  };
  const available = !!data?.connected;
  const status = error
    ? "连接中断"
    : paused
      ? "刷新暂停"
      : !mode || !data
        ? "正在连接"
        : !available
          ? "未接入数据源"
          : mode === "demo"
            ? "演示推演中"
            : "实时监测中";
  const subset = useMemo(
    () =>
      (data?.recent ?? []).filter(
        (e) =>
          (!selected || e.code === selected) &&
          (filter === "all" || e.kind === filter),
      ),
    [data, selected, filter],
  );
  const size = 6,
    totalPages = Math.max(1, Math.ceil(subset.length / size)),
    curPage = Math.min(page, totalPages - 1);
  const showDetail = (
    row: Snapshot["recent"][number],
    trigger: HTMLElement,
  ) => {
    returnFocus.current = trigger;
    setDetails(row);
  };
  function changeKind(key: string) {
    setFilter(key);
    setPage(0);
  }
  const shown = available ? data : null;
  const mapped = shown ? shown.stats.events - shown.unmapped : undefined;
  const windowName = timeWindows.find((w) => w.key === windowKey)!.label;
  const metrics = [
    ["攻击事件总量", shown?.stats.events, windowName + "观测"],
    ["独立来源 IP", shown?.stats.ips, "去重来源地址"],
    ["来源地区", shown?.stats.regions, "国家 / 地区"],
    ["已定位事件", mapped, "已映射至世界地图"],
    ["蜜标命中", shown?.stats.tokens, "合成资源访问"],
    ["未定位事件", shown?.unmapped, "无有效地理位置"],
  ] as const;
  const notice = error
    ? data
      ? "读取失败 · 保留上次观测"
      : "观测源暂时不可用"
    : !data
      ? "正在读取观测…"
      : !available
        ? "实时源未接入"
        : !data.geoip_ready && mode === "live"
          ? "缺少本地 IP 地理库"
          : !data.sources.length
            ? "当前范围内无可定位事件"
            : "";
  return (
    <div className={full ? "board is-full" : "board"}>
      <header className="mast">
        <Shield size={25} strokeWidth={1.6} />
        <Brand />
        <i className="divider" />
        <h1>监控大屏</h1>
        <a className="pages-entry" href="/console/">
          安全运营
        </a>
        <a className="pages-entry" href="/pages/">
          仿真页面
        </a>
        <div className="clock">
          <strong>{clockFormat.format(tick)}</strong>
          <time>{dateFormat.format(tick)} · 北京时间</time>
        </div>
        <button
          className="frame-button"
          aria-label={full ? "退出全屏" : "全屏展示"}
          onClick={() => {
            if (full) void document.exitFullscreen().catch(() => {});
            else
              void document.documentElement.requestFullscreen().catch(() => {});
          }}
        >
          {full ? "退出全屏" : "全屏"}
        </button>
      </header>
      <div className="toolbar">
        <div className="update-status" role="status">
          <i className={available && !error && !paused ? "on" : ""} />
          {status}
          <span>{data ? "更新于 " + clock(data.time) : ""}</span>
        </div>
        <div className="controls">
          <button
            className="pause"
            onClick={() => setPaused(!paused)}
            aria-label={paused ? "继续刷新" : "暂停刷新"}
          >
            {paused ? <Play /> : <Pause />}
            {paused ? "继续刷新" : "暂停刷新"}
          </button>
          <button
            className="refresh"
            aria-label="立即刷新"
            title="立即刷新"
            onClick={() => {
              setPaused(false);
              setRetry((n) => n + 1);
            }}
          >
            <RefreshCw />
          </button>
          <label className="selector">
            <select
              aria-label="时间范围"
              value={windowKey}
              onChange={(e) => changeWindow(e.target.value as WindowKey)}
            >
              {timeWindows.map((w) => (
                <option key={w.key} value={w.key}>
                  {w.label}
                </option>
              ))}
            </select>
            <ChevronDown />
          </label>
          <label className="selector">
            <select
              aria-label="数据来源"
              value={mode ?? "live"}
              onChange={(e) => changeSource(e.target.value as Mode)}
            >
              <option value="live">实时数据</option>
              <option value="demo">演示数据</option>
            </select>
            <ChevronDown />
          </label>
        </div>
      </div>
      <main>
        <section className="metrics" aria-label="观测指标">
          {metrics.map(([name, value, caption]) => (
            <div key={name}>
              <span>{name}</span>
              <strong>{fmt(value)}</strong>
              <small>{caption}</small>
            </div>
          ))}
        </section>
        <div className="middle">
          <SourcesPanel
            data={data}
            places={places}
            selected={selected}
            select={chooseRegion}
          />
          <div className="map-wrap">
            {world ? (
              <WorldMap
                world={world}
                places={places}
                data={data}
                selected={selected}
                select={chooseRegion}
                filter={filter}
                frozen={paused || Boolean(error)}
                inspect={showDetail}
              />
            ) : (
              <div className="map-loading">
                {assetError ? "地图加载失败" : "正在加载地图…"}
                {assetError && (
                  <button onClick={() => setRetry((n) => n + 1)}>重试</button>
                )}
              </div>
            )}
            {world && notice && (
              <div className="map-notice" role="status">
                {notice}
                {error && (
                  <button onClick={() => setRetry((n) => n + 1)}>重试</button>
                )}
              </div>
            )}
          </div>
          <Distribution data={data} filter={filter} change={changeKind} />
        </div>
        <div className="bottom">
          <Trends data={data} />
          <section className="feed" id="events">
            <div className="section-title">
              <h2>最新攻击事件</h2>
              <div className="feed-tools">
                {selected && (
                  <button
                    className="clear-filter"
                    onClick={() => chooseRegion("")}
                  >
                    {places[selected]?.name ?? selected}
                    <X />
                  </button>
                )}
                {filter !== "all" && (
                  <button
                    className="clear-filter"
                    onClick={() => changeKind("all")}
                  >
                    {kindLabels[filter]}
                    <X />
                  </button>
                )}
                <small>最近 {fmt(data?.recent.length ?? 0)} 条</small>
              </div>
            </div>
            <div className="scroll">
              <table>
                <thead>
                  <tr>
                    <th>事件类型</th>
                    <th>来源 IP</th>
                    <th>来源地区</th>
                    <th>协议</th>
                    <th>观测时间</th>
                  </tr>
                </thead>
                <tbody>
                  {subset
                    .slice(curPage * size, (curPage + 1) * size)
                    .map((e) => (
                      <tr key={e.id}>
                        <td>
                          <i
                            className="swatch"
                            style={{ background: kindColors[e.kind] }}
                          />
                          {kindLabels[e.kind] ?? e.kind}
                        </td>
                        <td>
                          <button
                            className="ip"
                            onClick={(ev) => showDetail(e, ev.currentTarget)}
                          >
                            {e.peer || "未知"}
                          </button>
                        </td>
                        <td>{places[e.code]?.name ?? "未定位"}</td>
                        <td>{e.protocol.toUpperCase()}</td>
                        <td
                          title={recency((data?.time ?? e.time) - e.time).label}
                          style={{
                            color: recency((data?.time ?? e.time) - e.time)
                              .color,
                          }}
                        >
                          {clock(e.time)}
                        </td>
                      </tr>
                    ))}
                </tbody>
              </table>
            </div>
            {!subset.length && (
              <p className="empty">最近事件中无符合条件的记录</p>
            )}
            <div className="pages">
              <button
                aria-label="上一页"
                disabled={!curPage}
                onClick={() => setPage(curPage - 1)}
              >
                <ChevronLeft />
              </button>
              {curPage + 1} / {totalPages}
              <button
                aria-label="下一页"
                disabled={curPage + 1 >= totalPages}
                onClick={() => setPage(curPage + 1)}
              >
                <ChevronRight />
              </button>
            </div>
          </section>
        </div>
      </main>
      <footer>
        <span>
          GeoIP 地区级估算 ·{" "}
          <a href="https://db-ip.com" target="_blank" rel="noreferrer">
            IP Geolocation by DB-IP
          </a>{" "}
          · Natural Earth
        </span>
        <span>每 5 秒刷新</span>
      </footer>
      <dialog
        ref={dialog}
        onClose={() => {
          setDetails(null);
          returnFocus.current?.focus();
        }}
        onClick={(e) => {
          if (e.target === dialog.current) setDetails(null);
        }}
      >
        <div className="dialog-header">
          <h2>事件详情</h2>
          <button
            className="square"
            aria-label="关闭详情"
            onClick={() => setDetails(null)}
          >
            <X />
          </button>
        </div>
        {details && (
          <dl>
            {Object.entries({
              数据来源: mode === "demo" ? "演示数据" : "已记录观测",
              观测时间:
                dateFormat.format(details.time * 1000) +
                " " +
                clock(details.time) +
                " CST",
              "来源 IP": details.peer || "未知",
              来源地区: places[details.code]?.name ?? "未定位",
              "蜜罐 IP": details.destination_ip ?? "未记录",
              目标依据:
                (
                  {
                    event: "事件记录",
                    configured: "本机节点配置",
                    demo: "演示节点",
                  } as Record<string, string>
                )[details.destination_source ?? ""] ?? "未知",
              协议: details.protocol.toUpperCase(),
              事件类型: kindLabels[details.kind],
              "事件 ID": details.id,
            }).map(([k, v]) => (
              <div key={k}>
                <dt>{k}</dt>
                <dd>{v}</dd>
              </div>
            ))}
          </dl>
        )}
      </dialog>
    </div>
  );
}
const isConsole = /^\/console\/?$/.test(location.pathname);
const isPageManager = /^\/pages\/?$/.test(location.pathname);
if (isConsole) document.title = "安全运营 · 伏镜 FUJING";
if (isPageManager) document.title = "仿真页面 · 伏镜·幻阵 | FUJING";
createRoot(document.getElementById("root")!).render(
  isConsole ? <Console /> : isPageManager ? <PageManager /> : <App />,
);
