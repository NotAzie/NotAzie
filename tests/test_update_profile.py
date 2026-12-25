import base64
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts.update_profile import (
    age_text,
    add_months,
    get_build_status,
    get_code_stats,
    get_package_count,
    get_runtime,
    get_total_repo_count,
    infer_focus,
    make_sparkline,
    render_svg,
)


ROOT = Path(__file__).resolve().parents[1]
SVG_NS = "http://www.w3.org/2000/svg"


class ProfileUpdateTests(unittest.TestCase):
    def test_age_uses_calendar_years_months_and_days(self):
        self.assertEqual(
            age_text(date(2008, 3, 4), date(2026, 12, 25)),
            "18 years, 9 months, 21 days",
        )
        self.assertEqual(add_months(date(2008, 2, 29), 12), date(2009, 2, 28))

    def test_package_count_requires_read_packages_secret(self):
        with patch.dict("os.environ", {"GH_PACKAGES_TOKEN": ""}):
            with self.assertRaisesRegex(RuntimeError, "GH_PACKAGES_TOKEN"):
                get_package_count(None)

    def test_total_repo_count_requires_read_only_repo_token(self):
        with patch.dict("os.environ", {"GH_REPOS_TOKEN": ""}):
            with self.assertRaisesRegex(RuntimeError, "GH_REPOS_TOKEN"):
                get_total_repo_count(None)

    def test_total_repo_count_lists_all_owned_repositories(self):
        class FakeApi:
            request = None

            def get(self, path, *, token=None):
                self.request = (path, token)
                return [{"name": "public"}, {"name": "private"}]

        api = FakeApi()
        with patch.dict("os.environ", {"GH_REPOS_TOKEN": "metadata-token"}):
            self.assertEqual(get_total_repo_count(api), 2)
        self.assertEqual(
            api.request,
            (
                "/user/repos?affiliation=owner&visibility=all&per_page=100&page=1",
                "metadata-token",
            ),
        )

    def test_sparkline_has_one_glyph_per_week(self):
        sparkline = make_sparkline([0, 1, 2, 4, 0, 8, 2, 0])
        self.assertEqual(len(sparkline), 8)
        self.assertEqual(sparkline[0], "·")
        self.assertEqual(sparkline[5], "█")
        self.assertEqual(make_sparkline([]), "········")

    def test_runtime_uses_active_repo_version_file(self):
        class FakeApi:
            def get(self, path, *, token=None):
                if path.endswith("/contents"):
                    return [{"name": ".python-version", "type": "file"}]
                return {
                    "encoding": "base64",
                    "content": base64.b64encode(b"3.12.4").decode(),
                }

        self.assertEqual(
            get_runtime(FakeApi(), {"name": "project", "language": "Python"}),
            "Python 3.12",
        )

    def test_build_status_reads_latest_completed_main_run(self):
        class FakeApi:
            request = None

            def get(self, path, *, token=None):
                self.request = path
                return {"workflow_runs": [{"conclusion": "success"}]}

        api = FakeApi()
        self.assertEqual(get_build_status(api), "Passing")
        self.assertEqual(
            api.request,
            "/repos/NotAzie/NotAzie/actions/runs"
            "?branch=main&status=completed&per_page=1",
        )

    def test_top_repo_counts_authored_commits_and_skips_profile_repo(self):
        class FakeApi:
            def graphql(self, query, variables):
                repo = variables["repo"]
                commit_counts = {"Marrow": 2, "sonic-oracle": 1, "NotAzie": 4}
                committed_date = (
                    datetime.now(timezone.utc) - timedelta(days=1)
                ).isoformat()
                edges = [
                    {
                        "node": {
                            "additions": 3,
                            "deletions": 1,
                            "committedDate": committed_date,
                        }
                    }
                    for _ in range(commit_counts.get(repo, 0))
                ]
                return {
                    "repository": {
                        "defaultBranchRef": {
                            "target": {
                                "history": {
                                    "edges": edges,
                                    "pageInfo": {
                                        "hasNextPage": False,
                                        "endCursor": None,
                                    },
                                }
                            }
                        }
                    }
                }

        self.assertEqual(
            get_code_stats(
                FakeApi(),
                [
                    {"name": "NotAzie"},
                    {"name": "Marrow"},
                    {"name": "sonic-oracle"},
                ],
                "author-id",
            ),
            (7, 21, 7, "Marrow", "·······█"),
        )
        self.assertEqual(
            infer_focus(
                {
                    "description": "Persistent local-first autonomous agent experiment",
                    "language": "Python",
                }
            ),
            "Local-first agents",
        )

    def test_svg_updates_existing_rows_without_links(self):
        fields = {
            "os": "Win 10/11, Android 12+, Linux",
            "uptime": "18 years, 9 months, 21 days",
            "host": "CS Undergrad",
            "kernel": "Linux, Windows",
            "desktop": "Hyprland, KDE",
            "terminal": "TTY, Bash, Kitty",
            "ide": "VS Code, JetBrains, Vim/Neovim",
            "programming": "Python, TypeScript, JavaScript, Lean",
            "computer": "CSS, HTML, JSON",
            "real": "HI, TA, EN, UR, AR, DE(l)",
            "software_hobbies": "Discord bots, FNF mods, net diving, ricing",
            "hardware_hobbies": "Art, psychology, philosophy",
            "runtime": "Python 3.12",
            "latest_name": "ai-folder-organizer",
            "focus": "Local-first agents",
            "top_repo": "Marrow",
            "packages": "3",
            "email": "az@example.com",
            "linkedin": "mohammed-mazin-ullah",
            "discord": "2__o.",
            "instagram": "a._zix",
            "repos": "43",
            "contributed": "1",
            "merged_prs": "2",
            "active_days": "40",
            "cadence": "··▂▄█▆▃▁",
            "build_status": "Passing",
            "commits": "951",
            "loc": "1,234",
            "additions": "2,345",
            "deletions": "1,111",
        }
        source = ET.parse(ROOT / "dark_mode.svg").getroot()
        source_art = next(
            element for element in source.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("x") == "15"
        )
        rendered = render_svg(ROOT / "dark_mode.svg", fields)
        root = ET.fromstring(rendered)
        light_root = ET.fromstring(render_svg(ROOT / "light_mode.svg", fields))
        content = "".join(root.itertext())
        rendered_art = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("x") == "15"
        )
        card = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("x") == "390"
        )
        labels = [
            node.text
            for node in card.iter(f"{{{SVG_NS}}}tspan")
            if node.attrib.get("class") == "key"
        ]
        aligned_values = [
            (node.attrib["x"], node.attrib.get("text-anchor"))
            for node in card.iter(f"{{{SVG_NS}}}tspan")
            if node.attrib.get("class") == "value" and node.attrib.get("x")
        ]

        self.assertIn("Languages.Programming", content)
        self.assertIn("System", content)
        self.assertIn("Runtime/Toolchain", content)
        self.assertIn("Python 3.12", content)
        self.assertIn("Focus", content)
        self.assertIn("Local-first agents", content)
        self.assertIn("Top Repo", content)
        self.assertIn("Marrow", content)
        self.assertIn("Commit Cadence", content)
        self.assertIn("··▂▄█▆▃▁", content)
        self.assertIn("Build / CI", content)
        self.assertIn("Passing", content)
        self.assertEqual(labels.count("System"), 1)
        self.assertNotIn("OS", labels)
        self.assertLess(labels.index("Runtime/Toolchain"), labels.index("Top Repo"))
        self.assertLess(labels.index("Top Repo"), labels.index("Packages"))
        self.assertLess(labels.index("Commit Cadence"), labels.index("Build / CI"))
        self.assertIn("18 years, 9 months, 21 days", content)
        self.assertIn("Building", content)
        self.assertIn("ai-folder-organizer", content)
        self.assertIn("mohammed-mazin-ullah", content)
        self.assertIn("a._zix", content)
        self.assertIn("Vim/Neovim", content)
        self.assertIn("HI, TA, EN, UR, AR, DE(l)", content)
        self.assertIn("Art, psychology, philosophy", content)
        self.assertIn("Discord bots, FNF mods, net diving, ricing", content)
        self.assertIn("43 {Contributed: 1}", content)
        self.assertNotIn("19 public", content)
        self.assertIn("Python, TypeScript, JavaScript, Lean", content)
        self.assertNotIn("Latest Repo", content)
        self.assertNotIn("https://", content)
        self.assertEqual(content.count("Merged PRs"), 1)
        self.assertEqual(content.count("Active days"), 1)
        self.assertFalse(any(element.tag == f"{{{SVG_NS}}}a" for element in root.iter()))
        self.assertFalse(any("href" in element.attrib for element in root.iter()))
        self.assertTrue(aligned_values)
        self.assertEqual(aligned_values, [("970", "end")] * len(aligned_values))
        self.assertEqual(root.attrib["font-size"], "15")
        self.assertTrue(
            all(
                node.attrib["font-size"] == "13.0"
                for node in card.iter(f"{{{SVG_NS}}}tspan")
                if node.attrib.get("class") == "value" and node.attrib.get("x")
            )
        )
        self.assertEqual(
            {
                element.attrib.get("class")
                for element in root.iter(f"{{{SVG_NS}}}text")
                if element.attrib.get("class", "").startswith("ascii-depth")
            },
            {"ascii-depth", "ascii-depth-far"},
        )
        portrait = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        self.assertEqual(
            {
                element.attrib["fill"]
                for element in portrait.iter(f"{{{SVG_NS}}}tspan")
                if element.attrib.get("fill")
            },
            {"#a5d6ff", "#ffa657"},
        )
        light_portrait = next(
            element for element in light_root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        self.assertEqual(
            {
                element.attrib["fill"]
                for element in light_portrait.iter(f"{{{SVG_NS}}}tspan")
                if element.attrib.get("fill")
            },
            {"#0a3069", "#953800"},
        )
        self.assertEqual("".join(source_art.itertext()), "".join(rendered_art.itertext()))
        self.assertTrue(any(node.attrib.get("class") == "addColor" for node in card.iter()))
        self.assertTrue(any(node.attrib.get("class") == "delColor" for node in card.iter()))

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "dark_mode.svg"
            path.write_bytes(rendered)
            self.assertEqual(render_svg(path, fields), rendered)


if __name__ == "__main__":
    unittest.main()
