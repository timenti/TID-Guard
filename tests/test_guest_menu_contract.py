"""Compare local UI flags, volume capabilities and transfer lists on synthetic menu data."""
import itertools
import re
import ast
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "guard"), *sys.path]):
    import guest_policy as policy
    from guard_storage import GuestTransfers


class GuestMenu(unittest.TestCase):
    def test_guest_toolbar_matches_preview_order(self):
        guard = Path(__file__).resolve().parents[1] / "guard"
        desktop, = (guard / "web/assets").glob("desktop-*.js")
        src = desktop.read_text(encoding="utf-8")
        end = src.index("Завершить доступ")
        bar = src[src.rindex("can=(key)=>", 0, end):end + 1200]
        self.assertIn("tidItems.includes(key)", bar)
        self.assertIn("tid-exit-access", bar)
        flags = re.findall(r'can\("([a-z]+)"\)', bar)
        # A keyboard handler also consults the flag before the visible menu.
        web = tuple(dict.fromkeys(flags[flags.index("video"):]))
        self.assertEqual(len(web), 12)
        for folder in ("panel", "portable/ui"):
            path = guard / folder / "apps/Guard/editor.py"
            tree = ast.parse(path.read_text(encoding="utf-8"))
            preview, = [x for x in ast.walk(tree) if isinstance(x, ast.FunctionDef) and x.name == "preview_pages"]
            order, = [ast.literal_eval(x.value) for x in preview.body if isinstance(x, ast.Assign)
                      and isinstance(x.targets[0], ast.Name) and x.targets[0].id == "order"]
            self.assertEqual(web, order)
            for preset in [(), policy.STANDARD, policy.TOOLS]:
                self.assertEqual([x for x in order if x in preset], [x for x in web if x in preset])

    def test_file_options_are_independent_of_panel_presets(self):
        names = [name for name in policy.TOOLS if name.startswith("storage_")]
        self.assertEqual(len(names), 6)
        panel = [name for name in policy.TOOLS if not name.startswith("storage")]
        self.assertEqual(len(panel), 11)
        cases = 0
        for bits in itertools.product((False, True), repeat=len(names)):
            files = [key for key, on in zip(names, bits) if on]
            if "storage_links" in files and "storage_download" not in files:
                continue
            flags = {name[8:]: name in files for name in names}
            expected = {"read", "browse", "list"}
            ceiling = set()
            if flags["upload"]:
                expected.update(["mkdir", "upload", "copy", "restore"])
                ceiling.update(["upload", "mkdir"])
            if flags["download"]:
                expected.update(["download", "preview"])
                ceiling.add("download")
            if flags["delete"]:
                expected.update(["trash", "purge", "rename", "move"])
                ceiling.add("delete")
            if flags["delete"] and flags["upload"]:
                expected.add("replace")
                ceiling.add("overwrite")
            if flags["links"]:
                expected.add("share")
            for preset in ([], list(policy.STANDARD), panel):
                tools = policy.selected(preset + ["storage"] + files)
                client = SimpleNamespace(principal=SimpleNamespace(role="guest"), tid_tools=tools)
                self.assertEqual(set(policy.file_ceiling(client)), ceiling)
                ticket, _ = GuestTransfers().prepare("GET", "/api/volumes", {}, b"", **flags)
                self.assertEqual(ticket[1], expected)
                self.assertEqual(ticket[2], dict(transfers=flags["transfers"],
                                               links=flags["links"], connections=flags["devices"]))
                cases += 1
        self.assertEqual(cases, 144)

    def test_transfer_sections_follow_the_active_volume(self):
        one, two = GuestTransfers(), GuestTransfers()
        for client, name in [(one, "example-a"), (two, "example-b")]:
            for volume, gen in [("builtin", ""), ("sd", "first"), ("sd", "second")]:
                client.pending[((volume, gen), "sample")] = dict(name=name, volume=volume, version=gen)
        for client, name in [(one, "example-a"), (two, "example-b")]:
            for volume, gen in [("builtin", ""), ("sd", "first"), ("sd", "second")]:
                ticket, _ = client.prepare("GET", "/api/volumes/" + volume + "/uploads",
                                           {"x-volume-generation": gen}, b"", False, transfers=True)
                self.assertEqual(client.listing(ticket)["uploads"], [dict(name=name, volume=volume, version=gen)])


if __name__ == "__main__":
    unittest.main()
