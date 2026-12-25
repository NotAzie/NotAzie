import base64
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

from scripts.update_cadence import refresh_cadence_svgs
from scripts.update_profile import (
    age_text,
    add_months,
    color_contrast,
    extract_profile_palette,
    existing_portrait_palette,
    fetch_profile_image,
    get_build_status,
    get_code_stats,
    get_package_count,
    get_runtime,
    get_total_repo_count,
    infer_focus,
    load_profile_image,
    parse_cadence_data,
    portrait_palette_for_theme,
    render_svg,
    rgb_to_lab,
    style_ascii_art,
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

    def test_cadence_parser_reads_weekly_commit_counts(self):
        counts = [0, 1, 12, 0]
        self.assertEqual(parse_cadence_data("0,1,12,0"), counts)
        with self.assertRaises(RuntimeError):
            parse_cadence_data("0,-1,12,0")

    def test_cadence_refresh_updates_both_theme_svgs(self):
        counts = [0] * 25 + [3]
        with tempfile.TemporaryDirectory() as temp_dir:
            svg_root = Path(temp_dir)
            for mode in ("dark", "light"):
                (svg_root / f"{mode}_mode.svg").write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg" />',
                    encoding="utf-8",
                )
            with (
                patch("scripts.update_cadence.ROOT", svg_root),
                patch("scripts.update_cadence.get_repositories", return_value=[{}]),
                patch(
                    "scripts.update_cadence.get_contribution_data",
                    return_value=("author-id", 0, 0),
                ),
                patch(
                    "scripts.update_cadence.get_code_stats",
                    return_value=(1, 0, 0, "", ",".join(map(str, counts))),
                ),
            ):
                refresh_cadence_svgs(Mock())

            for mode, expected_color in (
                ("dark", "#39d353"),
                ("light", "#2da44e"),
            ):
                root = ET.parse(svg_root / f"{mode}_mode.svg").getroot()
                bars = root.find(".//*[@id='commit-cadence-bars']")
                self.assertIsNotNone(bars)
                weekly_counts = bars.attrib["aria-label"].partition(": ")[2].split(", ")
                self.assertEqual(len(weekly_counts), 26)
                self.assertEqual(
                    {element.attrib["fill"] for element in bars},
                    {expected_color},
                )

    def test_profile_palette_is_sampled_from_source_image_pixels(self):
        source_colors = ["#e63946", "#457b9d", "#2a9d8f", "#f4a261"]
        image = Image.new("RGB", (16, 16))
        for y in range(16):
            for x in range(16):
                color = source_colors[(x // 8) + (y // 8) * 2]
                image.putpixel(
                    (x, y),
                    tuple(int(color[index:index + 2], 16) for index in (1, 3, 5)),
                )
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        self.assertEqual(set(extract_profile_palette(image_data.getvalue())), set(source_colors))

    def test_profile_palette_ignores_isolated_noise_colors(self):
        image = Image.new("RGB", (64, 64), "#725977")
        for y in range(16, 48):
            for x in range(16, 48):
                image.putpixel((x, y), (244, 207, 188))
        for x, y in ((20, 20), (31, 29), (40, 42)):
            image.putpixel((x, y), (153, 75, 52))
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        self.assertNotIn("#994b34", extract_profile_palette(image_data.getvalue()))

    def test_rgb_to_lab_uses_perceptual_color_coordinates(self):
        red = rgb_to_lab((255, 0, 0))

        self.assertAlmostEqual(red[0], 53.24, places=2)
        self.assertAlmostEqual(red[1], 80.09, places=2)
        self.assertAlmostEqual(red[2], 67.20, places=2)

    def test_profile_image_fetch_accepts_public_https_urls(self):
        image = Image.new("RGB", (4, 4), "#705875")
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        class FakeResponse(BytesIO):
            def geturl(self):
                return "https://images.example.com/arch.png"

        with patch(
            "scripts.update_profile.urllib.request.urlopen",
            return_value=FakeResponse(image_data.getvalue()),
        ) as open_url:
            downloaded = fetch_profile_image(
                "https://images.example.com/arch.png"
            )

        self.assertEqual(downloaded, image_data.getvalue())
        self.assertEqual(
            open_url.call_args.args[0].full_url,
            "https://images.example.com/arch.png",
        )
        with self.assertRaises(RuntimeError):
            fetch_profile_image("http://images.example.com/arch.png")
        with self.assertRaises(RuntimeError):
            fetch_profile_image("https://user:pass@images.example.com/arch.png")

    def test_default_profile_image_is_transparent_arch_symbol(self):
        image_data = load_profile_image("")
        with Image.open(BytesIO(image_data)) as image:
            alpha = image.convert("RGBA").getchannel("A")
            self.assertEqual(alpha.getpixel((0, 0)), 0)
            self.assertIsNotNone(alpha.getbbox())

    def test_custom_profile_image_url_overrides_bundled_default(self):
        with patch(
            "scripts.update_profile.fetch_profile_image",
            return_value=b"custom-image",
        ) as fetch:
            self.assertEqual(
                load_profile_image(" https://images.example.com/custom.png "),
                b"custom-image",
            )
        fetch.assert_called_once_with("https://images.example.com/custom.png")

    def test_existing_portrait_palette_is_available_as_fallback(self):
        palette = existing_portrait_palette(ROOT / "dark_mode.svg")
        self.assertTrue(palette)
        self.assertEqual(len(palette), len(set(palette)))

    def test_transparent_image_background_stays_empty_in_ascii(self):
        image = Image.new("RGBA", (80, 80), (0, 0, 0, 0))
        for y in range(16, 64):
            for x in range(24, 56):
                image.putpixel((x, y), (50, 100, 220, 255))
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        root = ET.parse(ROOT / "dark_mode.svg").getroot()
        style_ascii_art(root, ["#3264dc"], ["#3264dc"], image_data.getvalue())
        portrait = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        rows = ["".join(row.itertext()) for row in portrait]
        self.assertTrue(any(row.strip() for row in rows))
        self.assertTrue(
            all(not row[0].strip() and not row[-1].strip() for row in rows)
        )

    def test_solid_corner_background_stays_empty_in_ascii(self):
        image = Image.new("RGB", (80, 80), "#e8e8e8")
        for y in range(16, 64):
            for x in range(24, 56):
                image.putpixel((x, y), (45, 80, 190))
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        root = ET.parse(ROOT / "dark_mode.svg").getroot()
        style_ascii_art(
            root,
            ["#2d50be", "#e8e8e8"],
            ["#2d50be", "#e8e8e8"],
            image_data.getvalue(),
        )
        portrait = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        rows = ["".join(row.itertext()) for row in portrait]
        self.assertTrue(any(row.strip() for row in rows))
        self.assertTrue(
            all(not row[0].strip() and not row[-1].strip() for row in rows)
        )

    def test_ascii_art_suppresses_isolated_brown_color_speckles(self):
        image = Image.new("RGB", (80, 80), "#725977")
        for y in range(12, 68):
            for x in range(18, 62):
                image.putpixel((x, y), (244, 207, 188))
        image.putpixel((40, 40), (153, 75, 52))
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        colors = ["#725977", "#f4cfbc", "#080808", "#994b34"]
        root = ET.parse(ROOT / "dark_mode.svg").getroot()
        style_ascii_art(root, colors, colors, image_data.getvalue())
        portrait = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        used_colors = {
            element.attrib["fill"]
            for element in portrait.iter(f"{{{SVG_NS}}}tspan")
            if element.attrib.get("fill")
        }

        self.assertIn("#f4cfbc", used_colors)
        self.assertNotIn("#994b34", used_colors)

    def test_portrait_palette_preserves_avatar_colors_and_lifts_only_dark_tones(self):
        palette = ["#725977", "#f4cfbc", "#080808"]
        dark_palette = portrait_palette_for_theme(palette, light=False)
        light_palette = portrait_palette_for_theme(palette, light=True)

        self.assertEqual(dark_palette[:2], palette[:2])
        self.assertNotEqual(dark_palette[2], palette[2])
        dark_black = tuple(
            int(dark_palette[2][index:index + 2], 16) for index in (1, 3, 5)
        )
        self.assertGreaterEqual(color_contrast(dark_black, (22, 27, 34)), 1.8)
        self.assertEqual(light_palette[0], palette[0])
        self.assertEqual(light_palette[2], palette[2])
        self.assertNotEqual(light_palette[1], palette[1])
        light_peach = tuple(
            int(light_palette[1][index:index + 2], 16) for index in (1, 3, 5)
        )
        self.assertGreaterEqual(color_contrast(light_peach, (246, 248, 250)), 1.4)

    def test_portrait_uses_a_fine_grayscale_glyph_ramp(self):
        image = Image.new("RGB", (80, 80))
        for y in range(80):
            for x in range(80):
                shade = round(x * 255 / 79)
                image.putpixel((x, y), (shade, shade, shade))
        image_data = BytesIO()
        image.save(image_data, format="PNG")

        root = ET.parse(ROOT / "dark_mode.svg").getroot()
        style_ascii_art(
            root,
            ["#000000", "#ffffff"],
            ["#000000", "#ffffff"],
            image_data.getvalue(),
        )
        portrait = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        used_glyphs = {
            character
            for row in portrait
            for character in "".join(row.itertext())
            if not character.isspace()
        }
        self.assertGreaterEqual(len(used_glyphs), 18)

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

        stats = get_code_stats(
            FakeApi(),
            [
                {"name": "NotAzie"},
                {"name": "Marrow"},
                {"name": "sonic-oracle"},
            ],
            "author-id",
        )
        self.assertEqual(stats[:4], (7, 21, 7, "Marrow"))
        weekly_counts = [int(value) for value in stats[4].split(",")]
        self.assertEqual(len(weekly_counts), 26)
        self.assertEqual(weekly_counts, [0] * 25 + [7])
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
            "palette": (
                "#a83858,#3378a0,#45a35a,#c99e2a,"
                "#7c47aa,#219a98,#de5b89,#718937"
            ),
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
            "cadence": ",".join(
                ["0"] * 18 + ["0", "1", "2", "0", "8", "6", "6", "6"]
            ),
            "build_status": "Passing",
            "commits": "951",
            "loc": "1,234",
            "additions": "2,345",
            "deletions": "1,111",
        }
        source_palette = fields["palette"].split(",")
        avatar = Image.new("RGB", (52, 50))
        for y in range(50):
            for x in range(52):
                color = source_palette[x * len(source_palette) // 52]
                avatar.putpixel(
                    (x, y),
                    tuple(int(color[index:index + 2], 16) for index in (1, 3, 5)),
                )
        avatar_data = BytesIO()
        avatar.save(avatar_data, format="PNG")
        fields["profile_image"] = base64.b64encode(avatar_data.getvalue()).decode()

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
            if "Az@NotAzie" in "".join(element.itertext())
        )
        light_card = next(
            element for element in light_root.iter(f"{{{SVG_NS}}}text")
            if "Az@NotAzie" in "".join(element.itertext())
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
        self.assertNotIn("··▂▄█▆▃▁", content)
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
        self.assertEqual(
            {
                element.attrib.get("class")
                for element in root.iter(f"{{{SVG_NS}}}text")
                if element.attrib.get("class", "").startswith("ascii-depth")
            },
            {"ascii-depth"},
        )
        portrait = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        portrait_lines = ["".join(row.itertext()) for row in portrait]
        self.assertEqual(len(portrait_lines), 50)
        self.assertEqual({len(line) for line in portrait_lines}, {80})
        self.assertEqual(sum(bool(line.strip()) for line in portrait_lines), 46)
        self.assertNotEqual(
            portrait_lines,
            ["".join(row.itertext()) for row in source_art],
        )
        self.assertEqual(portrait.get("font-size"), "9")
        self.assertEqual(card.get("x"), "460")
        self.assertEqual(
            {
                element.attrib["fill"]
                for element in portrait.iter(f"{{{SVG_NS}}}tspan")
                if element.attrib.get("fill")
            },
            set(portrait_palette_for_theme(fields["palette"].split(","), light=False)),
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
            set(portrait_palette_for_theme(fields["palette"].split(","), light=True)),
        )
        first_content_row = next(row for row in portrait if "".join(row.itertext()).strip())
        self.assertEqual(
            first_content_row[0].attrib["fill"],
            portrait_palette_for_theme(fields["palette"].split(","), light=False)[0],
        )
        self.assertIn(".key {fill:#ffa657;}", root.find(f"{{{SVG_NS}}}style").text)
        self.assertIn(".value {fill:#a5d6ff;}", root.find(f"{{{SVG_NS}}}style").text)
        self.assertIn("#3fb950", root.find(f"{{{SVG_NS}}}style").text)
        self.assertIn("#f85149", root.find(f"{{{SVG_NS}}}style").text)
        self.assertIn(".key {fill:#953800;}", light_root.find(f"{{{SVG_NS}}}style").text)
        self.assertIn(".value {fill:#0a3069;}", light_root.find(f"{{{SVG_NS}}}style").text)
        self.assertTrue(
            all(
                node.attrib.get("fill") is None
                for node in card.iter(f"{{{SVG_NS}}}tspan")
                if node.attrib.get("class") == "key"
            )
        )
        self.assertTrue(
            all(
                node.attrib.get("fill") is None
                for node in light_card.iter(f"{{{SVG_NS}}}tspan")
                if node.attrib.get("class") == "key"
            )
        )
        cadence_bars = root.find(".//*[@id='commit-cadence-bars']")
        self.assertIsNotNone(cadence_bars)
        self.assertEqual(len(list(cadence_bars)), 7)
        self.assertIn("Recent 26-week commit cadence:", cadence_bars.attrib["aria-label"])
        self.assertEqual(list(cadence_bars)[0].attrib["width"], "283")
        self.assertEqual(
            {element.attrib["fill"] for element in cadence_bars},
            {"#39d353"},
        )
        for index, key in enumerate(card):
            if key.attrib.get("class") != "key":
                continue
            leader, value = list(card)[index + 1:index + 3]
            if key.text == "Commit Cadence":
                continue
            label_end = float(card.get("x")) + 18 + len(key.text or "") * 9
            dot_end = label_end + len(leader.text or "") * 9
            value_start = 970 - len("".join(value.itertext())) * float(
                value.attrib["font-size"]
            ) * 0.6
            self.assertLessEqual(dot_end, value_start + 1)
        self.assertTrue(any(node.attrib.get("class") == "addColor" for node in card.iter()))
        self.assertTrue(any(node.attrib.get("class") == "delColor" for node in card.iter()))

        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "dark_mode.svg"
            path.write_bytes(rendered)
            self.assertEqual(render_svg(path, fields), rendered)

        fields["profile_image"] = ""
        preserved = ET.fromstring(render_svg(ROOT / "dark_mode.svg", fields))
        preserved_art = next(
            element for element in preserved.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        )
        self.assertEqual(
            ["".join(row.itertext()) for row in preserved_art],
            ["".join(row.itertext()) for row in source_art],
        )


if __name__ == "__main__":
    unittest.main()
