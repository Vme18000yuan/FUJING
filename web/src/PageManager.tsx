import { Brand } from "./Brand";
import { useEffect, useRef, useState } from "react";
import { Shield, FileCode2, Plus, Upload, ExternalLink } from "lucide-react";

type Fields = { title: string; scenario: string; source: string };
type Meta = {
  id: string;
  title: string;
  revision: number;
  published_revision: number | null;
};
type Stored = Meta & Fields;
type Index = {
  pages: Meta[];
  token: string;
  public_base: string;
  model_ready: boolean;
  catalog: Record<string, Record<string, string>>;
  labels: string[];
};
const starter: Fields = {
  title: "工单查询",
  scenario: "ticket",
  source: `<main class="container stack">
  <header>
    <h1>{{title}}</h1>
    <p class="muted">{{summary}}</p>
  </header>
  <section class="panel">
    <h2>{{section}}</h2>
    <dl class="columns">
      <div><dt>编号</dt><dd>{{reference}}</dd></div>
      <div><dt>状态</dt><dd class="status">{{status}}</dd></div>
    </dl>
  </section>
  <footer class="note">{{note}}</footer>
</main>`,
};
async function request<T>(
  url: string,
  token?: string,
  body?: unknown,
): Promise<T> {
  const resp = await fetch(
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
  const json = await resp.json();
  if (!resp.ok) throw Error(json.error ?? "请求失败");
  return json;
}
function status(page: Meta) {
  return page.published_revision === null
    ? "草稿"
    : page.published_revision === page.revision
      ? "已发布"
      : "有未发布修改";
}

export function PageManager() {
  const [index, setIndex] = useState<Index | null>(null),
    [saved, setSaved] = useState<Stored | null>(null);
  const [fields, setFields] = useState<Fields>(starter),
    [preview, setPreview] = useState(""),
    [busy, setBusy] = useState(false);
  const [message, setMessage] = useState(""),
    [fault, setFault] = useState(false);
  const [history, setHistory] = useState<number[]>([]);
  const [version, setVersion] = useState("");
  useEffect(() => {
    let active = true;
    setHistory([]);
    setVersion("");
    if (saved)
      request<{ versions: number[] }>(`/api/pages/${saved.id}/history`)
        .then((r) => {
          if (active) setHistory(r.versions);
        })
        .catch(() => {
          if (active) {
            setFault(true);
            setMessage("发布版本读取失败");
          }
        });
    return () => {
      active = false;
    };
  }, [saved?.id, saved?.revision]);
  const upload = useRef<HTMLInputElement>(null);
  const baseline = saved ?? starter,
    dirty =
      fields.title !== baseline.title ||
      fields.scenario !== baseline.scenario ||
      fields.source !== baseline.source;
  useEffect(() => {
    let disposed = false;
    request<Index>("/api/pages")
      .then((i) => {
        if (!disposed) setIndex(i);
      })
      .catch((e) => {
        if (!disposed) {
          setFault(true);
          setMessage(e.message);
        }
      });
    return () => {
      disposed = true;
    };
  }, []);
  useEffect(() => {
    if (!dirty) return;
    const guard = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [dirty]);
  function edit(patch: Partial<Fields>) {
    setFields((f) => ({ ...f, ...patch }));
    setPreview("");
    setMessage("");
  }
  function apply(page: Stored) {
    setSaved(page);
    setFields({
      title: page.title,
      scenario: page.scenario,
      source: page.source,
    });
    setIndex(
      (i) =>
        i && {
          ...i,
          pages: [page, ...i.pages.filter((p) => p.id !== page.id)],
        },
    );
  }
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setMessage("");
    setFault(false);
    try {
      await fn();
    } catch (e) {
      setFault(true);
      setMessage(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }
  function canSwitch() {
    return !dirty || window.confirm("当前编辑尚未保存，放弃这次修改？");
  }
  function open(id: string) {
    if (!canSwitch()) return;
    void run(async () => {
      apply(await request<Stored>("/api/pages/" + id));
      setPreview("");
    });
  }
  async function persist() {
    if (saved && !dirty) return saved;
    const page = await request<Stored>(
      saved ? `/api/pages/${saved.id}/save` : "/api/pages",
      index?.token,
      { ...fields, revision: saved?.revision },
    );
    apply(page);
    return page;
  }
  async function publish() {
    const page = await persist();
    apply(
      await request<Stored>(`/api/pages/${page.id}/publish`, index?.token, {
        revision: page.revision,
      }),
    );
    setMessage("已发布，访问地址见下方。");
  }
  return (
    <div className="board page-manager">
      <header className="mast">
        <Shield size={25} />
        <Brand />
        <i className="divider" />
        <h1>幻阵 · 仿真页面</h1>
        <a className="manager-back" href="/console/">
          安全运营
        </a>
        <a href="/">监控大屏</a>
      </header>
      <main className="page-layout">
        <aside className="pages-list">
          <div className="section-title">
            <h2>页面列表</h2>
            <button
              disabled={busy}
              title="新建草稿"
              aria-label="新建草稿"
              onClick={() => {
                if (canSwitch()) {
                  setSaved(null);
                  setFields(starter);
                  setPreview("");
                  setMessage("");
                }
              }}
            >
              <Plus size={16} />
            </button>
          </div>
          {index?.pages.length ? (
            index.pages.map((p) => (
              <button
                className="page-item"
                key={p.id}
                disabled={busy}
                aria-pressed={p.id === saved?.id}
                onClick={() => open(p.id)}
              >
                <span>{p.title}</span>
                <small>{status(p)}</small>
              </button>
            ))
          ) : (
            <p className="empty">
              {index ? "暂无已保存页面" : "正在读取页面…"}
            </p>
          )}
        </aside>
        <section className="page-editor">
          <div className="section-title">
            <h2>
              <FileCode2 size={17} /> HTML 模板
            </h2>
            <small>
              {saved ? `版本 ${saved.revision} · ${status(saved)}` : "新草稿"}
              {dirty ? " · 未保存" : ""}
            </small>
          </div>
          <fieldset disabled={busy || !index}>
            <div className="field-row">
              <label>
                管理名称
                <input
                  maxLength={80}
                  value={fields.title}
                  onChange={(e) => edit({ title: e.target.value })}
                />
              </label>
              <label>
                业务场景
                <select
                  value={fields.scenario}
                  onChange={(e) => edit({ scenario: e.target.value })}
                >
                  {Object.entries(
                    index?.catalog ?? { ticket: { title: "工单查询" } },
                  ).map(([key, c]) => (
                    <option key={key} value={key}>
                      {c.title}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <div className="source-heading">
              <label htmlFor="template-source">HTML 源码</label>
              <button
                className="frame-button"
                onClick={() => upload.current?.click()}
              >
                <Upload size={13} /> 导入 HTML
              </button>
              <input
                ref={upload}
                type="file"
                accept=".html,.htm,text/html"
                hidden
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  e.target.value = "";
                  if (file)
                    void run(async () => {
                      if (file.size > 65536)
                        throw Error("HTML 文件不能超过 64 KiB");
                      edit({ source: await file.text() });
                    });
                }}
              />
            </div>
            <textarea
              id="template-source"
              value={fields.source}
              spellCheck={false}
              onChange={(e) => edit({ source: e.target.value })}
            />
            <details className="template-help">
              <summary>可用字段与排版</summary>
              <p>发布正文使用所选场景的合成内容。管理名称仅在此处显示。</p>
              <dl>
                {Object.entries(index?.catalog[fields.scenario] ?? {}).map(
                  ([key, value]) => (
                    <div key={key}>
                      <dt>{`{{${key}}}`}</dt>
                      <dd>{value}</dd>
                    </div>
                  ),
                )}
              </dl>
              <p>
                固定标签可用「{index?.labels.join("、")}」。布局 class 可用
                container、panel、columns、stack、muted、label、status、note。支持标题、段落、列表和表格。
              </p>
            </details>
            <p className="model-status">
              {index?.model_ready ? "编写模型已配置" : "编写模型未配置"} ·
              草稿通过校验后发布
            </p>
            <button
              className="frame-button"
              disabled={busy || !index?.model_ready}
              onClick={() =>
                void run(async () => {
                  const r = await request<{
                    source: string;
                    html: string;
                    model: string;
                  }>("/api/pages/generate", index?.token, {
                    scenario: fields.scenario,
                    goal: "readability",
                  });
                  edit({ source: r.source });
                  setPreview(r.html);
                  setMessage("AI 草稿已生成，待预览和发布");
                })
              }
            >
              AI 生成布局
            </button>
            <div className="editor-actions">
              <button
                className="frame-button"
                onClick={() =>
                  void run(async () => {
                    const r = await request<{ html: string }>(
                      "/api/pages/preview",
                      index?.token,
                      fields,
                    );
                    setPreview(r.html);
                    setMessage("当前草稿校验通过");
                  })
                }
              >
                校验并预览
              </button>
              <button
                className="frame-button"
                onClick={() =>
                  void run(async () => {
                    await persist();
                    setMessage("草稿已保存");
                  })
                }
              >
                保存草稿
              </button>
              <button
                className="frame-button publish-button"
                onClick={() => void run(publish)}
              >
                发布页面
              </button>
            </div>
          </fieldset>
          {saved && history.length > 0 && (
            <div className="release-history">
              <label>
                历史版本{" "}
                <select
                  aria-label="历史版本"
                  value={version}
                  onChange={(e) => setVersion(e.target.value)}
                >
                  <option value="">选择版本</option>
                  {history.map((v) => (
                    <option key={v} value={v}>
                      v{v}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="frame-button"
                disabled={
                  busy ||
                  dirty ||
                  !version ||
                  Number(version) === saved.published_revision
                }
                onClick={() =>
                  void run(async () => {
                    const next = await request<Stored>(
                      `/api/pages/${saved.id}/rollback`,
                      index?.token,
                      { revision: saved.revision, version: Number(version) },
                    );
                    apply(next);
                    setMessage("新会话已切换至所选版本");
                  })
                }
              >
                回滚发布
              </button>
            </div>
          )}
          <p role="status" className={fault ? "page-fault" : "page-msg"}>
            {message}
          </p>
          {saved?.published_revision != null && (
            <div className="published-link">
              <a
                href={`${index?.public_base}/p/${saved.id}`}
                target="_blank"
                rel="noreferrer"
              >
                <ExternalLink size={14} /> 访问已发布版本 v
                {saved.published_revision}
              </a>
              <button
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    const page = await request<Stored>(
                      `/api/pages/${saved.id}/unpublish`,
                      index?.token,
                      { revision: saved.revision },
                    );
                    const edits = fields;
                    apply(page);
                    if (dirty) setFields(edits);
                    setMessage("已撤回，原访问地址停止提供页面");
                  })
                }
              >
                撤回发布
              </button>
            </div>
          )}
        </section>
        <aside className="page-preview">
          <div className="section-title">
            <h2>发布预览</h2>
          </div>
          {preview ? (
            <iframe title="校验后的页面预览" sandbox="" srcDoc={preview} />
          ) : (
            <p className="empty">校验当前草稿后，在此查看最终页面。</p>
          )}
        </aside>
      </main>
    </div>
  );
}
