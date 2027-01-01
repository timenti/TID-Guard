"""Cross-check the source manual, the downloadable viewer and local links."""
import hashlib
import json
from pathlib import Path
import re
import unittest
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
PAGES = sorted(ROOT.glob("*.md")) + sorted(DOCS.glob("*.md"))


def read(path):
    return path.read_text(encoding="utf-8")


class Docs(unittest.TestCase):
    def test_links_and_sections(self):
        for page in PAGES:
            body = re.sub(r"```.*?```", "", read(page), flags=re.S)
            for path, attr in re.findall(r'\]\(([^)]+)\)|(?:src|href)="([^"]+)"', body):
                url = urlsplit(path or attr)
                if url.scheme or url.netloc:
                    continue
                target = (page.parent / unquote(url.path)).resolve() if url.path else page
                with self.subTest(page=page.name, link=url.geturl()):
                    self.assertTrue(target.is_relative_to(ROOT) and target.exists(), str(target))
                    if url.fragment and target.suffix == ".md":
                        headings = re.findall(r"^#+ +(.+)$", read(target), re.M)
                        slugs = [re.sub(r"[^\w -]", "", h.lower()).replace(" ", "-") for h in headings]
                        self.assertIn(unquote(url.fragment), slugs)

    def test_offline_viewer(self):
        src = read(DOCS / "ARCHITECTURE.md")
        html = read(DOCS / "TID-Architecture.html")
        digest = hashlib.sha256(src.encode()).hexdigest()
        self.assertIn(f'name="architecture-sha256" content="{digest}"', html,
                      "Regenerate the HTML using tools/diagrams.cjs")
        diagrams = json.loads(re.search(r"^const data=(.*);$", html, re.M)[1])
        self.assertEqual(len(diagrams), src.count("```mermaid"))
        self.assertEqual([d["number"] for d in diagrams],
                         "01 02 03 04 05 06 07 08.1 08.2 09".split())
        for d in diagrams:
            self.assertTrue(d["w"] > 0 and d["h"] > 0 and d["html"].startswith("<svg "))
        ElementTree.parse(ROOT / "assets/architecture.svg")

    def test_current_release_artwork(self):
        import runpy
        from PIL import Image
        compiler = runpy.run_path(str(ROOT / "tools/release_notes.py"))
        version = compiler["HEADER"].search(read(DOCS / "RELEASES.md"))[1]
        commit = "3" * 40
        body = compiler["render"](version, commit)
        self.assertNotIn("\n## ", body)
        self.assertNotIn("../assets/releases/", body)
        urls = re.findall(r'!\[[^]]+\]\(([^)]+\.gif)\)', body)
        prefix = f"https://raw.githubusercontent.com/timenti/TID-Guard/{commit}/assets/releases/"
        self.assertTrue(urls)
        self.assertEqual(len(urls), len(set(urls)))
        self.assertEqual(set(urls), {prefix + f.name for f in (ROOT / 'assets/releases').glob(version + '-*.gif')})
        for url in urls:
            self.assertTrue(url.startswith(prefix + version + '-'))
            with Image.open(ROOT / "assets/releases" / url.split('/')[-1]) as preview:
                self.assertEqual(preview.format, "GIF")
                self.assertTrue(preview.is_animated)
                self.assertEqual(preview.info['loop'], 0)
        # Published before the animation requirement. Its historical cover
        # and commit-qualified URL must continue to work for notes-only edits.
        legacy = compiler["render"]("0.9.3", commit)
        self.assertIn(prefix + "0.9.3.png)", legacy)
        with Image.open(ROOT / "assets/releases/0.9.3.png") as preview:
            self.assertEqual(preview.format, "PNG")
            preview.verify()
        with self.assertRaises(ValueError):
            compiler["animations"]("No demo", version, ROOT)
        with self.assertRaises(ValueError):
            compiler["render"](version, "main")

    def test_release_links(self):
        version = re.search(r"^## (\d+\.\d+\.\d+) ·", read(DOCS / "RELEASES.md"), re.M)[1]
        base = f"https://github.com/timenti/TID-Guard/releases/download/v{version}"
        for page in (ROOT / "README.md", DOCS / "ARCHITECTURE.md"):
            self.assertIn(base + "/TID-Architecture.html", read(page))
            self.assertNotRegex(read(page), r"raw[^)]*TID-Architecture\.html")
        # Download links stay on stable. The viewer bundled with a tag identifies that exact build.
        current = re.search(r"^## (\d+\.\d+\.\d+(?:-beta\.[1-9]\d{0,3})?) ·", read(DOCS / "RELEASES.md"), re.M)[1]
        self.assertIn(f" / {current}</small>", read(DOCS / "TID-Architecture.html"))
        for page in (DOCS / "SETUP.md", DOCS / "SUITE.md"):
            text = read(page)
            self.assertIn(f"{base}/tid-guard-{version}.tar.gz", text)
            self.assertIn(base + "/SHA256SUMS", text)
            self.assertLess(text.index("sha256sum -c -"), text.index("tar -xzf"))

    def test_tool_counts(self):
        rows = [r for r in read(DOCS / "TOOLS.md").splitlines() if r.startswith("| ") and "`" in r]
        commands = {c for r in rows for c in re.findall(r"`([a-z_]+)`", r.split("|")[-2])}
        service = {c for r in rows if r.startswith("| Служба KVM ") for c in re.findall(r"`([a-z_]+)`", r)}
        self.assertEqual(service, {"windows_stage_command", "windows_execute_command", "windows_job_finish"})
        self.assertEqual(sorted(commands), json.loads(read(DOCS / "mcp-catalogue.json")))
        self.assertEqual(len(commands), 48)
        self.assertEqual(sum(r.split("|")[-2].count("`") for r in rows), 2 * len(commands))
        self.assertIn(f"**{len(commands - service)} из {len(commands)} команд**", read(DOCS / "TOOLS.md"))
