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

    def test_svg_updates_existing_rows_without_links(self):
        fields = {
            "os": "Win 10/11, Android 12+, Linux",
            "uptime": "18 years, 9 months, 21 days",
            "host": "CS Undergrad",
            "kernel": "Linux, Windows",
            "desktop": "Hyprland, KDE",
            "terminal": "TTY, Bash, Kitty",
            "ide": "VS Code, JetBrains, Vim/Neovim",
            "programming": "Python, TypeScript, JavaScript",
            "computer": "CSS, HTML, JSON",
            "real": "HI, TA, EN, UR, AR, DE(l)",
            "software_hobbies": "Discord bots, FNF modding, net diving, ricing",
            "hardware_hobbies": "Art, psych, phil",
            "latest_name": "ai-folder-organizer",
            "packages": "3",
            "email": "az@example.com",
            "linkedin": "mohammed-mazin-ullah",
            "discord": "2__o.",
            "instagram": "a._zix",
            "repos": "19",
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
            node.attrib["x"]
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
        self.assertNotIn("Latest Repo", content)
        self.assertNotIn("https://", content)
        self.assertEqual(content.count("Merged PRs"), 1)
        self.assertEqual(content.count("Active days"), 1)
        self.assertFalse(any(element.tag == f"{{{SVG_NS}}}a" for element in root.iter()))
        self.assertFalse(any("href" in element.attrib for element in root.iter()))
        self.assertEqual(aligned_values, ["620"] * len(aligned_values))
        self.assertEqual("".join(source_art.itertext()), "".join(rendered_art.itertext()))
        self.assertTrue(any(node.attrib.get("class") == "addColor" for node in card.iter()))
        self.assertTrue(any(node.attrib.get("class") == "delColor" for node in card.iter()))

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "dark_mode.svg"
            path.write_bytes(rendered)
            self.assertEqual(render_svg(path, fields), rendered)


if __name__ == "__main__":
    unittest.main()
