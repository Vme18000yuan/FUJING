"""Optional model authoring using catalog-bound inputs and the normal page compiler."""

import json
import os
import urllib.request
import urllib.error
from page_store import PageError, render_page

LAYOUTS = {
    "summary": '<main class="container stack"><header><h1>{{title}}</h1><p>{{summary}}</p></header><section class="panel"><h2>{{section}}</h2><dl class="columns"><div><dt>编号</dt><dd>{{reference}}</dd></div><div><dt>状态</dt><dd class="status">{{status}}</dd></div></dl></section><footer class="note">{{note}}</footer></main>',
    "status": '<article class="container"><h1>{{title}}</h1><p class="status">{{status}}</p><section class="panel stack"><h2>{{section}}</h2><p>编号</p><strong>{{reference}}</strong><p>{{summary}}</p></section><p class="muted">{{note}}</p></article>',
    "table": '<main class="container"><h1>{{title}}</h1><p>{{summary}}</p><table><tbody><tr><th>编号</th><td>{{reference}}</td></tr><tr><th>状态</th><td>{{status}}</td></tr></tbody></table><footer class="note">{{note}}</footer></main>',
}


def configured():
    return bool(
        os.getenv("FUJING_MODEL_URL")
        and os.getenv("FUJING_MODEL_NAME")
        and os.getenv("FUJING_MODEL_KEY")
    )


def generate(payload):
    if not configured():
        raise PageError("尚未配置编写模型", 503)
    scenario = payload.get("scenario")
    goal = payload.get("goal")
    if scenario not in ("ticket", "service", "notice") or goal not in (
        "readability",
        "status",
        "comparison",
    ):
        raise PageError("无效的场景或排版目标")
    prompt = dict(scenario=scenario, goal=goal, allowed_layouts=list(LAYOUTS))
    body = dict(
        model=os.environ["FUJING_MODEL_NAME"],
        temperature=0,
        max_tokens=100,
        messages=[
            dict(
                role="system",
                content='Choose one layout for a synthetic business page. Return only JSON {"layout":"summary"|"status"|"table"}.',
            ),
            dict(role="user", content=json.dumps(prompt)),
        ],
    )
    request = urllib.request.Request(
        os.environ["FUJING_MODEL_URL"],
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["FUJING_MODEL_KEY"],
        },
    )

    # Endpoint is explicitly configured by the operator. No URL is derived from visitor content.
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    try:
        with urllib.request.build_opener(NoRedirect).open(
            request, timeout=15
        ) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise ValueError()
        chosen = json.loads(json.loads(raw)["choices"][0]["message"]["content"])[
            "layout"
        ]
        source = LAYOUTS[chosen]
        compiled = render_page(source, scenario)
        return dict(
            source=source,
            html=compiled,
            model=os.environ["FUJING_MODEL_NAME"],
            layout=chosen,
        )
    except (
        urllib.error.URLError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        TimeoutError,
    ):
        raise PageError("编写模型未返回有效布局，当前草稿可继续手工编辑", 502)
