"""Local page drafts and immutable-at-publication, catalog-backed HTML."""

from contextlib import closing
from html import escape
from html.parser import HTMLParser
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

MAX_HTML = 64 * 1024
TAGS = set(
    "main article section header footer div p h1 h2 h3 span strong em small ul ol li dl dt dd table thead tbody tr th td hr br".split()
)
VOID = {"hr", "br"}
CLASSES = set("container panel columns stack muted label status note".split())
CATALOG = {
    "ticket": dict(
        title="工单查询",
        section="工单详情",
        reference="TK-2048",
        status="复核中",
        summary="退款申请已进入复核流程。",
        note="状态以最新工单记录为准。",
    ),
    "service": dict(
        title="服务状态",
        section="服务概况",
        reference="SVC-104",
        status="正常运行",
        summary="本周期内的例行维护已完成。",
        note="服务状态按维护窗口更新。",
    ),
    "notice": dict(
        title="业务公告",
        section="公告详情",
        reference="NT-320",
        status="已发布",
        summary="本期业务通知已完成登记。",
        note="此记录归档于公告中心。",
    ),
}
LABELS = {
    "编号",
    "状态",
    "摘要",
    "说明",
    "记录",
    "详情",
    "服务状态",
    "工单详情",
    "公告详情",
}
PAGE_CSS = """*{box-sizing:border-box}body{margin:0;color:#222b30;background:#f5f6f6;font:16px/1.6 system-ui,sans-serif}body>main,body>article,.container{max-width:880px;margin:4vh auto;padding:24px}h1,h2,h3{line-height:1.3}h1{font-size:32px}h2{font-size:22px}.panel,.note{border:1px solid #ccd2d4;background:white;padding:18px}.columns{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(190px,100%),1fr));gap:14px}.stack>*+*{margin-top:12px}.muted,.label,small{color:#54646b}.status{display:inline-block;background:#e2eee9;padding:2px 10px;color:#205840}.note{border-left:3px solid #92ada1}table{border-collapse:collapse}td,th{border:1px solid #bdc6c9;padding:6px}dt{font-weight:bold}dd{margin-left:0}"""
TOKEN = re.compile(r"\{\{([a-z]+)\}\}")
DOCUMENT_TAGS = {"html", "head", "body", "title"}


class PageError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class Template(HTMLParser):
    def __init__(self, catalog):
        super().__init__(convert_charrefs=True)
        self.catalog, self.stack, self.output = catalog, [], []
        self.count = 0
        self.visible = False

    def reject(self, reason):
        raise PageError(f"第 {self.getpos()[0]} 行：{reason}", 422)

    def handle_decl(self, decl):
        if decl.lower() != "doctype html":
            self.reject("仅支持标准 HTML 文档声明")

    def handle_comment(self, _):
        self.reject("发布模板中不允许 HTML 注释")

    def handle_pi(self, _):
        self.reject("不支持处理指令")

    def unknown_decl(self, _):
        self.reject("不支持此文档声明")

    def handle_starttag(self, tag, attrs):
        self.count += 1
        if self.count > 1200 or len(self.stack) >= 48:
            self.reject("模板层级或元素数量过多")
        if (
            tag == "meta"
            and self.stack[-1:] == ["head"]
            and attrs == [("charset", "utf-8")]
        ):
            return
        if tag in DOCUMENT_TAGS:
            if attrs and not (
                tag == "html"
                and attrs in ([("lang", "zh-CN")], [("lang", "zh")], [("lang", "en")])
            ):
                self.reject("文档结构标签包含不支持的属性")
            self.stack.append(tag)
            return
        if tag not in TAGS or "head" in self.stack or "title" in self.stack:
            self.reject(f"不支持的标签 <{tag}>")
        classes = []
        for key, value in attrs:
            if key != "class" or not value or not set(value.split()) <= CLASSES:
                self.reject(f"<{tag}> 仅支持预设布局 class")
            classes.extend(value.split())
        attribute = (
            ' class="' + " ".join(dict.fromkeys(classes)) + '"' if classes else ""
        )
        self.output.append(f"<{tag}{attribute}>")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID | {"meta"}:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack[-1] != tag:
            self.reject(f"闭合标签 </{tag}> 与模板结构不匹配")
        self.stack.pop()
        if tag not in DOCUMENT_TAGS:
            self.output.append(f"</{tag}>")

    def handle_data(self, text):
        if not text.strip():
            self.output.append(" ")
            return
        if "head" in self.stack or "title" in self.stack:
            return  # Document metadata always comes from the selected catalog.
        chunks = re.split(r"(\{\{[a-z]+\}\})", text)
        for chunk in chunks:
            token = TOKEN.fullmatch(chunk)
            if token and token[1] in self.catalog:
                self.output.append(escape(self.catalog[token[1]]))
            elif (
                not chunk.strip()
                or chunk.strip() in LABELS
                or chunk.strip() in self.catalog.values()
            ):
                self.output.append(escape(chunk))
            else:
                self.reject("正文请使用业务字段或已列出的固定标签")
        self.visible = True


def render_page(source, scenario):
    if scenario not in CATALOG:
        raise PageError("未知业务场景")
    parser = Template(CATALOG[scenario])
    try:
        parser.feed(source)
        parser.close()
    except (ValueError, AssertionError) as exc:
        raise PageError("无法解析 HTML 结构", 422) from exc
    if parser.stack or not parser.visible:
        raise PageError("模板须包含可见业务内容，且标签完整闭合", 422)
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(CATALOG[scenario]['title'])}</title><style>{PAGE_CSS}</style>"
        f"</head><body>{''.join(parser.output)}</body></html>"
    )


def draft_fields(payload):
    title, scenario, source = (payload.get(k) for k in ("title", "scenario", "source"))
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 80:
        raise PageError("管理名称应为 1 至 80 个字符")
    if not isinstance(scenario, str) or scenario not in CATALOG:
        raise PageError("请选择业务场景")
    if not isinstance(source, str) or not 0 < len(source.encode()) <= MAX_HTML:
        raise PageError("HTML 不能为空且不能超过 64 KiB")
    return title.strip(), scenario, source


class PageStore:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS pages(
                id TEXT PRIMARY KEY, title TEXT NOT NULL, scenario TEXT NOT NULL, source TEXT NOT NULL,
                revision INTEGER NOT NULL, published_revision INTEGER, published_html TEXT)""")

            db.executescript("""
                CREATE TABLE IF NOT EXISTS versions(page_id TEXT NOT NULL,revision INTEGER NOT NULL,html TEXT NOT NULL,PRIMARY KEY(page_id,revision));
                CREATE TABLE IF NOT EXISTS bindings(page_id TEXT NOT NULL,session_id TEXT NOT NULL,revision INTEGER NOT NULL,PRIMARY KEY(page_id,session_id));
                INSERT OR IGNORE INTO versions SELECT id,published_revision,published_html FROM pages WHERE published_html IS NOT NULL;
            """)

    def for_session(self, ident, sid):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            page = db.execute(
                "SELECT published_revision FROM pages WHERE id=?", (ident,)
            ).fetchone()
            if not page or page[0] is None:
                raise PageError("页面不存在或已撤回", 404)
            db.execute(
                "INSERT OR IGNORE INTO bindings VALUES(?,?,?)", (ident, sid, page[0])
            )
            row = db.execute(
                "SELECT v.html FROM bindings b JOIN versions v ON b.page_id=v.page_id AND b.revision=v.revision WHERE b.page_id=? AND b.session_id=?",
                (ident, sid),
            ).fetchone()
            if not row:
                raise PageError("场景版本不可用", 503)
            return row[0]

    def history(self, ident):
        with closing(self.connect()) as db:
            return [
                r[0]
                for r in db.execute(
                    "SELECT revision FROM versions WHERE page_id=? ORDER BY revision DESC",
                    (ident,),
                )
            ]

    def connect(self):
        con = sqlite3.connect(self.path, timeout=5)
        con.row_factory = sqlite3.Row
        return con

    def listing(self):
        with closing(self.connect()) as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT id,title,revision,published_revision FROM pages ORDER BY rowid DESC"
                )
            ]

    def get(self, ident, public=False):
        cols = (
            "published_html"
            if public
            else "id,title,scenario,source,revision,published_revision"
        )
        with closing(self.connect()) as db:
            row = db.execute(
                f"SELECT {cols} FROM pages WHERE id=?", (ident,)
            ).fetchone()
            if row is None or (public and row[0] is None):
                raise PageError("页面不存在或已撤回", 404)
            return row[0] if public else dict(row)

    def write(self, ident, action, payload):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if action == "create":
                ident = str(uuid4())
                db.execute(
                    "INSERT INTO pages(id,title,scenario,source,revision) VALUES(?,?,?,?,1)",
                    (ident, *draft_fields(payload)),
                )
            else:
                row = db.execute("SELECT * FROM pages WHERE id=?", (ident,)).fetchone()
                if row is None:
                    raise PageError("找不到该草稿", 404)
                if (
                    type(payload.get("revision")) is not int
                    or payload["revision"] != row["revision"]
                ):
                    raise PageError("版本已变化，请重新载入最新草稿", 409)
                if action == "save":
                    db.execute(
                        "UPDATE pages SET title=?,scenario=?,source=?,revision=revision+1 WHERE id=?",
                        (*draft_fields(payload), ident),
                    )
                elif action == "publish":
                    html = render_page(row["source"], row["scenario"])
                    if row["published_revision"] != row["revision"]:
                        db.execute(
                            "INSERT INTO versions VALUES(?,?,?)",
                            (ident, row["revision"] + 1, html),
                        )
                        db.execute(
                            "UPDATE pages SET published_html=?,published_revision=revision+1,revision=revision+1 WHERE id=?",
                            (html, ident),
                        )
                elif action == "rollback":
                    version = payload.get("version")
                    if type(version) is not int:
                        raise PageError("请选择历史发布版本")
                    previous = db.execute(
                        "SELECT html FROM versions WHERE page_id=? AND revision=?",
                        (ident, version),
                    ).fetchone()
                    if not previous:
                        raise PageError("版本不存在", 404)
                    db.execute(
                        "UPDATE pages SET published_html=?,published_revision=?,revision=revision+1 WHERE id=?",
                        (previous[0], version, ident),
                    )
                elif action == "unpublish":
                    if row["published_revision"] is not None:
                        db.execute(
                            "UPDATE pages SET published_html=NULL,published_revision=NULL,revision=revision+1 WHERE id=?",
                            (ident,),
                        )
                else:
                    raise PageError("未知操作", 404)
            return dict(
                db.execute(
                    "SELECT id,title,scenario,source,revision,published_revision FROM pages WHERE id=?",
                    (ident,),
                ).fetchone()
            )
