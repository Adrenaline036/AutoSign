"""Guard the new tree separately until the previous UI is retired."""

import re
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "frontend"
EXTRA = [
    "tools/ui_preview_driver.js",
    "tools/ui_preview_server.py",
    "tests/test_frontend_hygiene.py",
    "tests/test_ui_preview_server.py",
    "tests/test_ui_preview_browser.py",
]


class FrontendHygiene(unittest.TestCase):
    def test_physical_limits(self):
        files = [p for p in WEB.rglob("*") if p.is_file()]
        self.assertIn(WEB / "index.html", files)
        tools = [p for p in (ROOT / "tools").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts]
        self.assertEqual(set(tools), {ROOT / f for f in EXTRA[:2]})
        for group, limit in [(files, 2800), (tools, 700), ([ROOT / x for x in EXTRA[2:]], 800)]:
            sizes = {}
            for path in group:
                self.assertEqual(path.resolve(), path)
                raw = path.read_bytes()
                self.assertTrue(raw.endswith(b"\n"), path)
                self.assertFalse(any(line.rstrip() != line for line in raw.splitlines()), path)
                sizes[path] = len(raw.splitlines())
                self.assertLessEqual(sizes[path], 500, path)
            self.assertLessEqual(sum(sizes.values()), limit)

    def test_favicon(self):
        source = (WEB / "favicon.svg").read_text(encoding="utf-8")
        self.assertNotRegex(source.lower(), r"href|url\s*\(|@import|<\?|<!|\son\w+\s*=")
        svg = ET.fromstring(source)
        ns = "{http://www.w3.org/2000/svg}"
        self.assertEqual([node.tag for node in svg.iter()],
                         [ns + tag for tag in ("svg", "style", "path", "path")])
        self.assertEqual(svg.get("viewBox"), "0 0 32 32")
        self.assertEqual(svg.get("stroke"), "#3B71F6")
        self.assertIn("prefers-color-scheme: dark", svg[0].text)
        self.assertIn("#5B93FF", svg[0].text)
        self.assertEqual([p.get("stroke-width") for p in svg[1:]], ["2.8", "3"])
        self.assertTrue(all(p.get("d") for p in svg[1:]))

    def test_clean_frontend(self):
        for path in WEB.rglob("*"):
            if not path.is_file():
                continue
            if path != WEB / "favicon.svg":
                self.assertIn(path.suffix, {".html", ".js", ".css"})
            source = path.read_text(encoding="utf-8")
            self.assertNotRegex(
                source.lower(), r"mock|fixture|preview|虚拟数据|模拟|localhost|127\.0\.0\.1|"
                r"_screen|_scene|vikacg|napcat|autosign_master_key|storage_state|"
                r"document\.cookie|console\.|sessionstorage|<pre\b|<textarea\b",
            )
            self.assertNotRegex(source.lower(), r"backup|kuma|备份|上次签到|定时设置")
            if path.name != "api.js":
                self.assertNotIn("JSON.stringify", source)
                self.assertNotRegex(source, r"\bfetch\s*\(|/api/v1/")
            for url in re.findall(r'(?:src|href)="([^"]+)"', source):
                self.assertTrue(url.startswith(("/", "#", "data:image/")))
                self.assertFalse(url.startswith("//"))
            if path.name != "theme.js":
                self.assertNotIn("localStorage", source)
            for spec in re.findall(r"(?:from |import\()'(\.[\w./-]+\.js)", source):
                dependency = (path.parent / spec).resolve()
                self.assertTrue(dependency.is_relative_to(WEB) and dependency.is_file())


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), "test_frontend_hygiene.py")
    suite.addTests(unittest.defaultTestLoader.discover(str(ROOT / "tests"),
                                                       "test_ui_preview_server.py"))
    raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
