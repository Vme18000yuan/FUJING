import tempfile
import unittest
from pathlib import Path

from page_store import PageError, PageStore, render_page


class PublishingTests(unittest.TestCase):
    def test_original_markup_is_rebuilt(self):
        source = '<!doctype html><html lang="zh-CN"><head><title>private editor title</title></head><body><main class="stack"><h1>{{title}}</h1><br/><p>{{status}}</p></main></body></html>'
        compiled = render_page(source, "ticket")
        self.assertIn('<main class="stack"><h1>工单查询</h1>', compiled)
        self.assertNotIn("private editor title", compiled)
        self.assertNotIn("{{", compiled)

    def test_only_catalog_content_and_layout_can_be_released(self):
        for source in (
            "<p>private note</p>",
            '<p title="private">{{title}}</p>',
            "<!--draft--><p>{{title}}</p>",
            "<p>{{missing}}</p>",
            "<img>",
            "<p>{{title}}</div>",
        ):
            with self.subTest(source=source), self.assertRaises(PageError):
                render_page(source, "ticket")

    def test_draft_release_and_withdraw_are_independent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "pages.sqlite3"
            store = PageStore(path)
            draft = store.write(
                None,
                "create",
                dict(
                    title="private name", scenario="ticket", source="<p>{{title}}</p>"
                ),
            )
            ident = draft["id"]
            with self.assertRaises(PageError):
                store.get(ident, public=True)
            live = store.write(ident, "publish", draft)
            original = store.get(ident, public=True)
            self.assertNotIn("private name", original)
            edit = store.write(ident, "save", {**live, "source": "<p>private note</p>"})
            with self.assertRaises(PageError) as stale:
                store.write(ident, "unpublish", live)
            self.assertEqual(409, stale.exception.status)
            with self.assertRaises(PageError):
                store.write(ident, "publish", edit)
            self.assertEqual(PageStore(path).get(ident, public=True), original)
            store.write(ident, "unpublish", edit)
            with self.assertRaises(PageError) as missing:
                store.get(ident, public=True)
            self.assertEqual(404, missing.exception.status)
            self.assertEqual(store.get(ident)["source"], "<p>private note</p>")


if __name__ == "__main__":
    unittest.main()
