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
    repo_label,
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

    def test_latest_repository_label_uses_first_three_letters(self):
        self.assertEqual(repo_label("ai-folder-organizer"), "[AIF]")

    def test_package_count_requires_read_packages_secret(self):
        with patch.dict("os.environ", {"GH_PACKAGES_TOKEN": ""}):
            with self.assertRaisesRegex(RuntimeError, "GH_PACKAGES_TOKEN"):
                get_package_count(None)

    def test_svg_includes_dynamic_fields_and_clickable_links(self):
        fields = {
            "os": "Win 10/11, Android 12+, Linux",
            "uptime": "18 years, 9 months, 21 days",
            "host": "CS Undergrad",
            "kernel": "Linux, Windows",
            "desktop": "Hyprland, KDE",
            "terminal": "TTY, Bash, Kitty",
            "ide": "VS Code, Visual Studio, JetBrains, Neovim, Vim",
            "programming": "Python, TypeScript, JavaScript",
            "computer": "CSS, HTML, JSON",
            "real": "Hindi, Tamil, English",
            "software_hobbies": "Discord bots/modding and game modding",
            "hardware_hobbies": "Art, psychology, philosophy",
            "latest_label": "[AIF]",
            "latest_url": "https://github.com/NotAzie/ai-folder-organizer",
            "packages": "3",
            "email": "az@example.com",
            "discord": "2__o.",
            "repos": "19",
            "contributed": "1",
            "merged_prs": "2",
            "active_days": "40",
            "commits": "951",
            "loc": "1,234",
            "additions": "2,345",
            "deletions": "1,111",
        }
        rendered = render_svg(ROOT / "dark_mode.svg", fields)
        root = ET.fromstring(rendered)
        content = "".join(root.itertext())
        links = {
            element.attrib["href"]
            for element in root.iter(f"{{{SVG_NS}}}a")
        }

        self.assertIn("Languages.Programming", content)
        self.assertIn("18 years, 9 months, 21 days", content)
        self.assertIn("[AIF]", content)
        self.assertIn(fields["latest_url"], links)
        self.assertIn("mailto:az@example.com", links)
        self.assertIn("https://www.linkedin.com/in/mohammed-mazin-ullah/", links)
        self.assertIn("https://www.instagram.com/a._zix/", links)


if __name__ == "__main__":
    unittest.main()
