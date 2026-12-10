import json
import os
import pathlib
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE.parent))
import netbox_catalog as nc  # noqa: E402

FX = HERE / "fixtures"


def entries():
    cfg = nc.load_config(FX / "catalog.toml")
    raw = json.loads((FX / "services.json").read_text())["results"]
    return nc.normalise(raw, cfg)


class Normalise(unittest.TestCase):
    def test_fields_and_order(self):
        es, problems = entries()
        self.assertEqual([e["title"] for e in es], ["DNS", "Files", "Dashboards"])  # core first, then by title
        files = es[1]
        self.assertEqual(files["auth"], "authentik-oidc")
        self.assertEqual(files["purpose"], "Team files and calendars")
        self.assertEqual(files["host_label"], "S1")
        self.assertFalse(es[2]["launcher"])
        self.assertTrue(es[0]["launcher"])  # unset means shown

    def test_incomplete_record_is_skipped_and_reported(self):
        _, problems = entries()
        self.assertEqual(len(problems), 1)
        self.assertIn("service 3", problems[0])


class Portal(unittest.TestCase):
    def test_block_replaced_rest_kept(self):
        es, _ = entries()
        text = (FX / "status.toml").read_text()
        new, problems = nc.render_portal(text, es, {"Files": {"log": "(?i)files"}})
        doc = tomllib.loads(new)
        apps = doc["page"][0]["section"][0]["row"]
        self.assertEqual([r["name"] for r in apps], ["Files", "Dashboards"])
        self.assertEqual(apps[0]["host"], "S1")
        self.assertEqual(apps[0]["log"], "(?i)files")
        self.assertIn("SSO login", apps[0]["desc"])
        self.assertIn("backup files", apps[0]["desc"])
        self.assertNotIn("check", apps[1])
        self.assertNotIn("Stale hand-written row", new)
        self.assertIn("Hand row outside the markers", new)
        self.assertEqual(problems, ["section 'network' has catalog entries but no marker in the file; not rendered"])

    def test_idempotent(self):
        es, _ = entries()
        once, _ = nc.render_portal((FX / "status.toml").read_text(), es, {})
        twice, _ = nc.render_portal(once, es, {})
        self.assertEqual(once, twice)

    def test_unclosed_marker_fails(self):
        with self.assertRaises(nc.CatalogError):
            nc.render_portal("# BEGIN netbox-catalog apps\n", [], {})


class Launcher(unittest.TestCase):
    EXPORT = {"items": [
        {"id": 0, "title": "app.dashboard", "url": "", "type": 1, "pinned": 0, "order": 0},
        {"id": 7, "title": "old files", "url": "http://files-old.example.internal:8080", "type": 0, "pinned": 1, "order": 1},
        {"id": 8, "title": "Bookmark", "url": "https://example.org", "type": 0, "pinned": 1, "order": 2},
    ], "links": [{"item_id": 7, "tag_id": 0}, {"item_id": 8, "tag_id": 0}]}

    def test_first_run_adopts_creates_and_leaves_bookmarks(self):
        es, _ = entries()
        plan, lines, problems = nc.heimdall_plan(es, self.EXPORT, {"adopt": {"Files": 7}})
        self.assertEqual(plan["update"], [{"id": 7, "title": "Files", "url": "https://files.example.internal"}])
        self.assertEqual([c["title"] for c in plan["create"]], ["DNS"])  # Dashboards has launcher false
        self.assertEqual(plan["retire"], [])
        self.assertIn("+ tag 'Catalog' (/tag/catalog)", lines)
        self.assertIn("  untouched hand-kept tiles: 1", lines)
        self.assertEqual(problems, [])

    def test_second_run_matches_by_title_in_tag_and_retires(self):
        es, _ = entries()
        export = {"items": [
            {"id": 9, "title": "Catalog", "url": "catalog", "type": 1, "pinned": 0, "order": 0},
            {"id": 7, "title": "Files", "url": "https://files.example.internal", "type": 0, "pinned": 1, "order": 1},
            {"id": 10, "title": "DNS", "url": "https://dns.example.internal", "type": 0, "pinned": 1, "order": 2},
            {"id": 11, "title": "Gone", "url": "https://gone.example.internal", "type": 0, "pinned": 1, "order": 3},
        ], "links": [{"item_id": i, "tag_id": 9} for i in (7, 10, 11)]}
        plan, _, _ = nc.heimdall_plan(es, export, {})
        self.assertEqual(sorted(plan["keep"]), [7, 10])
        self.assertEqual(plan["update"] + plan["create"], [])
        self.assertEqual(plan["retire"], [11])

    def test_bad_adopt_id_creates_new_tile(self):
        es, _ = entries()
        plan, _, problems = nc.heimdall_plan(es, self.EXPORT, {"adopt": {"Files": 99}})
        self.assertIn("Files", [c["title"] for c in plan["create"]])
        self.assertTrue(problems)

    def test_php_carries_plan_as_base64_only(self):
        plan = {"tag": {"slug": "catalog", "title": "Catalog"}, "keep": [], "update": [],
                "create": [{"title": "x'); DB::statement('drop table items'); //", "url": "https://x.example.internal"}], "retire": []}
        php = nc.heimdall_php(plan, str(HERE.parent / "heimdall" / "apply.php.in"))
        self.assertNotIn("drop table", php)
        self.assertNotIn("__PLAN_B64__", php)


class Cli(unittest.TestCase):
    def run_cli(self, *args, cwd):
        return subprocess.run([sys.executable, str(HERE.parent / "netbox_catalog.py"), *args],
                              cwd=cwd, capture_output=True, text=True, env={**os.environ, "NETBOX_TOKEN": ""})

    def test_dry_run_does_not_write_and_write_does(self):
        with tempfile.TemporaryDirectory() as d:
            for f in ("catalog.toml", "status.toml"):
                (pathlib.Path(d) / f).write_text((FX / f).read_text())
            before = (pathlib.Path(d) / "status.toml").read_text()
            r = self.run_cli("-c", "catalog.toml", "--from-json", str(FX / "services.json"), "portal", cwd=d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("+    name = \"Files\"", r.stdout)
            self.assertEqual((pathlib.Path(d) / "status.toml").read_text(), before)
            r = self.run_cli("-c", "catalog.toml", "--from-json", str(FX / "services.json"), "portal", "--write", cwd=d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn('name = "Files"', (pathlib.Path(d) / "status.toml").read_text())

    def test_catalog_command_prints_json(self):
        r = self.run_cli("-c", str(FX / "catalog.toml"), "--from-json", str(FX / "services.json"), "catalog", cwd=FX)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([e["title"] for e in json.loads(r.stdout)], ["DNS", "Files", "Dashboards"])
        self.assertIn("service 3", r.stderr)

    def test_bad_config_fails(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "c.toml").write_text('[netbox]\nurl = "x"\nhosts = "not a table"\n[portal]\nrows = 1\n')
            r = self.run_cli("-c", "c.toml", "--from-json", str(FX / "services.json"), "catalog", cwd=d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("portal.rows", r.stderr)

    def test_no_token_fails_closed(self):
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "catalog.toml").write_text((FX / "catalog.toml").read_text())
            (pathlib.Path(d) / "status.toml").write_text((FX / "status.toml").read_text())
            r = self.run_cli("-c", "catalog.toml", "portal", "--write", cwd=d)
            self.assertEqual(r.returncode, 1)
            self.assertIn("no token", r.stderr)
            self.assertEqual((pathlib.Path(d) / "status.toml").read_text(), (FX / "status.toml").read_text())

    def test_token_file_mode_checked(self):
        with tempfile.TemporaryDirectory() as d:
            tf = pathlib.Path(d) / "token"
            tf.write_text("x")
            os.chmod(tf, 0o644)
            with self.assertRaises(nc.CatalogError):
                nc.read_token({"netbox": {"token_file": str(tf)}})


class Paging(unittest.TestCase):
    def test_follows_next(self):
        pages = {
            "first": {"results": [{"id": 1}], "next": "https://nb.example.internal/api/ipam/services/?offset=1"},
            "second": {"results": [{"id": 2}], "next": None},
        }
        seen = []

        class Resp:
            def __init__(self, body): self.body = json.dumps(body).encode()
            def read(self, *a): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_urlopen(req, timeout):
            url = req.full_url
            seen.append(url)
            return Resp(pages["second"] if "offset=1" in url else pages["first"])

        with mock.patch.object(nc.urllib.request, "urlopen", fake_urlopen), mock.patch.dict(os.environ, {"NETBOX_TOKEN": "t"}):
            out = nc.fetch_services({"netbox": {"url": "https://nb.example.internal"}})
        self.assertEqual([x["id"] for x in out], [1, 2])
        self.assertEqual(len(seen), 2)
        self.assertIn("tag=catalog", seen[0])

    def test_foreign_next_link_refused(self):
        class Resp:
            def read(self, *a): return json.dumps({"results": [], "next": "https://evil.example.org/x"}).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch.object(nc.urllib.request, "urlopen", lambda req, timeout: Resp()), \
                mock.patch.dict(os.environ, {"NETBOX_TOKEN": "t"}):
            with self.assertRaises(nc.CatalogError):
                nc.fetch_services({"netbox": {"url": "https://nb.example.internal"}})


if __name__ == "__main__":
    unittest.main()
