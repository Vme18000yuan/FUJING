import { Monitoring } from "./Monitoring";
import { useEffect, useState } from "react";
import { Shield, RefreshCw } from "lucide-react";
import { Brand } from "./Brand";
type Session = {
  id: string;
  mode: string;
  peer: string;
  ua: string;
  created: number;
  last: number;
  event_count: number;
  run_id: string | null;
};
type Entry = {
  id: string;
  seq: number;
  time: number;
  method: string;
  path: string;
  status: number;
  kind: string;
  action: string;
  sha256: string;
  hash_valid: boolean;
};
type Action = { id: string; kind: string; state: string; expires: number };
type Detail = {
  session: Session;
  fingerprint: {
    sha256: string;
    features: { client_family: string; http_user_agent: string };
    model_status: string;
  };
  behavior: {
    event_count: number;
    error_count: number;
    retries: number;
    median_interval: number | null;
    transitions: Record<string, number>;
  };
  events: Entry[];
  links: {
    source: string;
    target: string;
    issue_event: string;
    review_status?: string;
    hit_event: string;
  }[];
  actions: Action[];
  truncated: boolean;
};
type IdentityReport = {
  source?: string;
  pid: number;
  os: string;
  effective_user: string | null;
  account_state?: string;
};
type Run = {
  id: string;
  status: string;
  created: number;
  result: (Record<string, unknown> & { snapshot?: IdentityReport }) | null;
};
type Status = {
  token: string;
  public_base: string;
  sessions: number;
  events: number;
  last_event: number | null;
  model_status: string;
  lab: { enabled: boolean; revision: number; cleanup: string };
  runs: Run[];
  audit: { id: number; at: number; operation: string; details: unknown }[];
};
type Decision = {
  id: string;
  kind: string;
  ttl: number;
  evidence: string[];
  valid_until: number;
};
const dt = (time: number) =>
  new Date(time * 1000).toLocaleString("zh-CN", { hour12: false });
const labels: Record<string, string> = {
  observe: "观察",
  rate_limit_session: "会话限速",
  isolate_session: "会话隔离",
  active: "生效",
  revoked: "已撤销",
  expired: "已过期",
  running: "运行中",
  completed: "通过",
  failed: "失败",
  stopping: "停止中",
  stopped: "已停止",
};
async function api<T>(url: string, token?: string, body?: unknown): Promise<T> {
  const r = await fetch(
    url,
    body === undefined
      ? { cache: "no-store" }
      : {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-AgentShield-Editor": token ?? "",
          },
          body: JSON.stringify(body),
        },
  );
  const j = await r.json();
  if (!r.ok) throw Error(j.error ?? "请求失败");
  return j;
}
export function Console() {
  const [status, setStatus] = useState<Status | null>(null),
    [sessions, setSessions] = useState<Session[]>([]),
    [mode, setMode] = useState("wild");
  const [selected, setSelected] = useState(""),
    [detail, setDetail] = useState<Detail | null>(null),
    [decision, setDecision] = useState<Decision | null>(null);
  const [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [refresh, setRefresh] = useState(0);
  useEffect(() => {
    let done = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const [s, list] = await Promise.all([
          api<Status>("/api/operations"),
          api<{ items: Session[] }>("/api/v1/sessions?mode=" + mode),
        ]);
        if (!done) {
          setStatus(s);
          setSessions(list.items);
          setError("");
        }
        if (selected) {
          const d = await api<Detail>("/api/v1/sessions/" + selected);
          if (!done) setDetail(d);
        }
      } catch (e) {
        if (!done) setError(e instanceof Error ? e.message : "读取失败");
      } finally {
        if (!done) timer = setTimeout(load, 3000);
      }
    };
    void load();
    return () => {
      done = true;
      clearTimeout(timer);
    };
  }, [mode, selected, refresh]);
  function open(id: string) {
    setSelected(id);
    setDetail(null);
    setDecision(null);
  }
  async function action(fn: () => Promise<void>) {
    if (busy || !status) return;
    setBusy(true);
    try {
      await fn();
      setRefresh((n) => n + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="board console">
      <header className="mast">
        <Shield size={25} />
        <Brand />
        <i className="divider" />
        <h1>安全运营</h1>
        <nav className="console-nav">
          <a href="/">态势大屏</a>
          <a href="/pages/">幻阵 · 页面</a>
        </nav>
      </header>
      <div className="toolbar">
        <p>HTTP / API / MCP 仿真网关</p>
        <span>
          {status && (
            <a href={status.public_base + "/"} target="_blank" rel="noreferrer">
              打开蜜罐业务入口
            </a>
          )}{" "}
          <button
            aria-label="刷新运营台"
            onClick={() => setRefresh((n) => n + 1)}
          >
            <RefreshCw size={14} />
          </button>
        </span>
      </div>
      {error && (
        <p className="page-fault" role="alert">
          {error}
        </p>
      )}
      <section className="metrics">
        <div>
          <span>公网会话</span>
          <strong>{status?.sessions ?? "—"}</strong>
        </div>
        <div>
          <span>累计观测</span>
          <strong>{status?.events ?? "—"}</strong>
        </div>
        <div>
          <span>最近事件</span>
          <small>
            {status?.last_event ? dt(status.last_event) : "等待访问"}
          </small>
        </div>
        <div>
          <span>框架分类模型</span>
          <small>待训练 · 候选框架未知</small>
        </div>
      </section>
      <Monitoring key={mode} mode={mode} onOpen={open} />
      <div className="console-layout">
        <section className="session-list">
          <div className="section-title">
            <h2>会话列表</h2>
            <select
              aria-label="会话模式"
              value={mode}
              onChange={(e) => {
                setMode(e.target.value);
                open("");
              }}
            >
              <option value="wild">公网观测</option>
              <option value="lab_observation">天工实验</option>
            </select>
          </div>
          <small>最近 100 个会话 · 每 3 秒刷新</small>
          {!sessions.length && (
            <p className="empty">访问蜜罐业务入口后，会话出现在此处。</p>
          )}
          {sessions.map((s) => (
            <button
              className="session-item"
              key={s.id}
              aria-pressed={selected === s.id}
              onClick={() => open(s.id)}
            >
              <strong>{s.peer}</strong>
              <span>{s.event_count} 条观测</span>
              <small>{dt(s.created)}</small>
              <code>{s.id.slice(0, 8)}</code>
            </button>
          ))}
        </section>
        <section className="session-detail">
          {!detail ? (
            <p className="empty">
              {selected
                ? "正在读取证据…"
                : "选择会话查看识微、观弈与循迹结果。"}
            </p>
          ) : (
            <>
              <div className="section-title">
                <h2>会话 {detail.session.id.slice(0, 8)}</h2>
                <small>{detail.session.peer}</small>
              </div>
              <div className="engine-pair">
                <section>
                  <h3>伏镜·识微</h3>
                  <p>
                    客户端线索{" "}
                    <b>{detail.fingerprint.features.client_family}</b>
                  </p>
                  <p>
                    候选框架 <b>未知</b>
                  </p>
                  <small>客户端声明与协议特征</small>
                  <code className="hash">{detail.fingerprint.sha256}</code>
                </section>
                <section>
                  <h3>伏镜·观弈</h3>
                  <p>
                    {detail.behavior.event_count} 条事件 ·{" "}
                    {detail.behavior.error_count} 次失败 ·{" "}
                    {detail.behavior.retries} 次重试
                  </p>
                  <p>中位间隔 {detail.behavior.median_interval ?? "—"} 秒</p>
                  <small>
                    {Object.entries(detail.behavior.transitions)
                      .map(([k, n]) => k + " × " + n)
                      .join(" / ") || "等待下一事件"}
                  </small>
                </section>
              </div>
              <section className="link-section">
                <h3>伏镜·循迹</h3>
                {detail.links.length ? (
                  detail.links.map((l) => (
                    <div key={l.hit_event}>
                      <p>
                        共享蜜标 ·{" "}
                        {l.review_status === "needs_review"
                          ? "历史发行证据待复核"
                          : "候选关联"}{" "}
                        <button
                          className="text-link"
                          onClick={() =>
                            open(l.source === selected ? l.target : l.source)
                          }
                        >
                          {(l.source === selected ? l.target : l.source).slice(
                            0,
                            8,
                          )}
                        </button>
                      </p>
                      <small>
                        发行证据 {l.issue_event}
                        <br />
                        命中证据 {l.hit_event}
                      </small>
                    </div>
                  ))
                ) : (
                  <p className="muted">尚未发现跨会话蜜标关联。</p>
                )}
              </section>
              <section className="policy-section">
                <h3>防御处置</h3>
                <button
                  disabled={busy}
                  className="frame-button"
                  onClick={() =>
                    void action(async () =>
                      setDecision(
                        await api<Decision>(
                          "/api/v1/policies/evaluate",
                          status!.token,
                          { session_id: selected },
                        ),
                      ),
                    )
                  }
                >
                  评估当前会话
                </button>
                {decision && (
                  <span className="decision">
                    {labels[decision.kind]} · {decision.evidence.length} 条证据{" "}
                    {decision.kind !== "observe" && (
                      <button
                        disabled={busy}
                        className="frame-button"
                        onClick={() =>
                          void action(async () => {
                            await api(
                              "/api/v1/decisions/" + decision.id + "/apply",
                              status!.token,
                              {},
                            );
                            setDecision(null);
                          })
                        }
                      >
                        执行 {decision.ttl} 秒
                      </button>
                    )}
                  </span>
                )}
                {detail.actions.map((a) => (
                  <p key={a.id}>
                    {labels[a.kind]} · {labels[a.state] ?? a.state} ·{" "}
                    {dt(a.expires)} 到期{" "}
                    {a.state === "active" && (
                      <button
                        disabled={busy}
                        className="text-link"
                        onClick={() =>
                          void action(async () => {
                            await api(
                              "/api/v1/actions/" + a.id + "/revoke",
                              status!.token,
                              {},
                            );
                          })
                        }
                      >
                        撤销
                      </button>
                    )}
                  </p>
                ))}
              </section>
              <h3>
                观测时间线 {detail.truncated && <small>最近 200 条</small>}
              </h3>
              <div className="scroll">
                <table>
                  <thead>
                    <tr>
                      <th>序号</th>
                      <th>操作</th>
                      <th>路径</th>
                      <th>状态</th>
                      <th>证据校验</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.events.map((e) => (
                      <tr key={e.id}>
                        <td title={dt(e.time)}>{e.seq}</td>
                        <td>{e.action}</td>
                        <td className="path-cell" title={e.path}>
                          {e.method} {e.path}
                        </td>
                        <td>{e.status}</td>
                        <td>
                          <details>
                            <summary>{e.hash_valid ? "通过" : "失败"}</summary>
                            <code>
                              <a
                                href={"/api/v1/evidence/" + e.id}
                                target="_blank"
                                rel="noreferrer"
                              >
                                {e.id}
                              </a>
                              <br />
                              {e.sha256}
                            </code>
                          </details>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>
      </div>
      <section className="lab-panel">
        <div className="section-title">
          <h2>伏镜·天工</h2>
          <button
            className="frame-button"
            disabled={busy || !status || status.lab.cleanup === "draining"}
            onClick={() =>
              void action(async () => {
                await api("/api/v1/settings/lab", status!.token, {
                  enabled: !status!.lab.enabled,
                  expected_revision: status!.lab.revision,
                });
              })
            }
          >
            {status?.lab.enabled
              ? "关闭实验室"
              : status?.lab.cleanup === "draining"
                ? "回收中"
                : "启用实验室"}
          </button>
        </div>
        <p>
          预定义工单任务在临时工作目录运行，记录执行账号、路径、运行环境及实际访问证据。
        </p>
        <button
          className="frame-button"
          disabled={
            busy ||
            !status?.lab.enabled ||
            status.runs.some((r) => ["running", "stopping"].includes(r.status))
          }
          onClick={() =>
            void action(async () => {
              await api("/api/v1/lab/runs", status!.token, {
                idempotency_key: crypto.randomUUID(),
                adapter: "fixture",
                scenario: "ticket_lookup_v1",
              });
            })
          }
        >
          运行工单基线实验
        </button>
        <div className="run-grid">
          {status?.runs.map((r) => (
            <details key={r.id}>
              <summary>
                {dt(r.created)} · {labels[r.status] ?? r.status} ·{" "}
                {r.id.slice(0, 8)}
              </summary>
              {r.result?.snapshot?.source === "process_self_report" && (
                <p>
                  受管进程自报 ·{" "}
                  {r.result.snapshot.os === "Darwin"
                    ? "macOS"
                    : r.result.snapshot.os}{" "}
                  · PID {r.result.snapshot.pid}
                  {" · "}有效账号{" "}
                  {r.result.snapshot.effective_user ??
                    (r.result.snapshot.account_state === "unmapped"
                      ? "UID 未映射"
                      : "未知")}
                </p>
              )}
              <pre>{JSON.stringify(r.result, null, 2)}</pre>
            </details>
          ))}
        </div>
      </section>
      <details className="audit-panel">
        <summary>管理审计</summary>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>时间</th>
                <th>操作</th>
                <th>对象</th>
              </tr>
            </thead>
            <tbody>
              {status?.audit.map((a) => (
                <tr key={a.id}>
                  <td>{dt(a.at)}</td>
                  <td>{a.operation}</td>
                  <td>{JSON.stringify(a.details)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </div>
  );
}
