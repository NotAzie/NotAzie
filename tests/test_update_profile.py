import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path
from unittest.mock import patch

from scripts.update_profile import (
    age_text,
    add_months,
    get_package_count,
    get_total_repo_count,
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
            "latest_name": "ai-folder-organizer",
            "packages": "3",
            "email": "az@example.com",
            "linkedin": "mohammed-mazin-ullah",
            "discord": "2__o.",
            "instagram": "a._zix",
            "repos": "43",
            "contributed": "1",
            "merged_prs": "2",
            "active_days": "40",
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
        aligned_values = [
            (node.attrib["x"], node.attrib.get("text-anchor"))
            for node in card.iter(f"{{{SVG_NS}}}tspan")
            if node.attrib.get("class") == "value" and node.attrib.get("x")
        ]

        self.assertIn("Languages.Programming", content)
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
            len([
                element for element in root.iter(f"{{{SVG_NS}}}linearGradient")
                if element.attrib.get("id") == "portraitGradient"
            ]),
            1,
        )
        self.assertEqual(
            {
                element.attrib.get("class")
                for element in root.iter(f"{{{SVG_NS}}}text")
                if element.attrib.get("class", "").startswith("ascii-depth")
            },
            {"ascii-depth", "ascii-depth-far"},
        )
        gradient = next(
            element for element in root.iter(f"{{{SVG_NS}}}linearGradient")
            if element.attrib.get("id") == "portraitGradient"
        )
        self.assertEqual(
            {element.attrib["stop-color"] for element in gradient},
            {"#a5d6ff", "#ffa657"},
        )
        light_gradient = next(
            element for element in light_root.iter(f"{{{SVG_NS}}}linearGradient")
            if element.attrib.get("id") == "portraitGradient"
        )
        self.assertEqual(
            {element.attrib["stop-color"] for element in light_gradient},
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
