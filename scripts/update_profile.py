#!/usr/bin/env python3
"""Refresh profile-card SVGs from GitHub profile and repository metadata."""

from __future__ import annotations

import base64
import calendar
import copy
import colorsys
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageFilter, UnidentifiedImageError


ROOT = Path(__file__).resolve().parents[1]
USERNAME = "NotAzie"
API_ROOT = "https://api.github.com"
GRAPHQL_URL = "https://api.github.com/graphql"
SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

COMPUTER_LANGUAGES = {
    "CSS",
    "CSV",
    "Dockerfile",
    "HTML",
    "INI",
    "JSON",
    "Makefile",
    "Markdown",
    "Nix",
    "Properties",
    "TOML",
    "XML",
    "YAML",
}
PACKAGE_TYPES = ("container", "docker", "maven", "npm", "nuget", "rubygems")
CARD_X = 460
VALUE_RIGHT = 970
MONO_CHAR_WIDTH = 9.0
ASCII_COLUMNS = 80
ASCII_FONT_SIZE = 9
ASCII_TOP = 50
ASCII_LINE_HEIGHT = 9
ASCII_CELL_ASPECT = 0.6
ASCII_DENSITY_RAMP = " .,:;irsXA253hMHGS#9B&@"
CADENCE_WEEKS = 26
MAX_PROFILE_IMAGE_BYTES = 2 * 1024 * 1024
DEFAULT_PROFILE_IMAGE = ROOT / "assets" / "archlinux-mark.png"


class GitHub:
    def __init__(self) -> None:
        self.token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not self.token:
            raise RuntimeError("GITHUB_TOKEN is required to fetch GitHub profile data.")

    def request(
        self,
        url: str,
        *,
        payload: dict | None = None,
        token: str | None = None,
    ) -> tuple[dict | list, dict[str, str]]:
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": "NotAzie-profile-card",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        auth_token = token or self.token
        headers["Authorization"] = f"Bearer {auth_token}"
        body = json.dumps(payload).encode() if payload is not None else None
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                data = json.loads(response.read())
                return data, dict(response.headers.items())
        except urllib.error.HTTPError as error:
            details = error.read().decode("utf-8", errors="replace")[:400]
            if error.code == 403 and "packages" in url:
                raise RuntimeError(
                    "GitHub Packages could not be read. Set the repository secret "
                    "GH_PACKAGES_TOKEN to a token with read:packages access."
                ) from error
            if error.code == 403 and "/user/repos?" in url:
                raise RuntimeError(
                    "GH_REPOS_TOKEN cannot list all owned repositories. Grant it "
                    "read-only metadata access to all repositories."
                ) from error
            if error.code == 403 and "/actions/runs" in url:
                raise RuntimeError(
                    "GitHub Actions status requires the workflow token to have "
                    "actions:read permission."
                ) from error
            raise RuntimeError(
                f"GitHub API returned HTTP {error.code} for {url}: {details}"
            ) from error
        except urllib.error.URLError as error:
            raise RuntimeError(f"GitHub API request failed for {url}: {error.reason}") from error

    def get(self, path: str, *, token: str | None = None) -> dict | list:
        data, _ = self.request(f"{API_ROOT}{path}", token=token)
        return data

    def graphql(self, query: str, variables: dict) -> dict:
        data, _ = self.request(
            GRAPHQL_URL,
            payload={"query": query, "variables": variables},
        )
        if data.get("errors"):
            messages = "; ".join(
                error.get("message", "Unknown GraphQL error") for error in data["errors"]
            )
            raise RuntimeError(f"GitHub GraphQL request failed: {messages}")
        return data["data"]


def paginated_get(api: GitHub, path: str, *, token: str | None = None) -> list[dict]:
    records: list[dict] = []
    page = 1
    while True:
        separator = "&" if "?" in path else "?"
        data = api.get(f"{path}{separator}per_page=100&page={page}", token=token)
        if not isinstance(data, list):
            raise RuntimeError(f"Expected a list from GitHub API: {path}")
        records.extend(data)
        if len(data) < 100:
            return records
        page += 1


def add_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def age_text(birthday: date, today: date) -> str:
    if birthday > today:
        raise RuntimeError("PROFILE_BIRTHDAY cannot be in the future.")
    months_total = (today.year - birthday.year) * 12 + today.month - birthday.month
    anniversary = add_months(birthday, months_total)
    if anniversary > today:
        months_total -= 1
        anniversary = add_months(birthday, months_total)
    years, months = divmod(months_total, 12)
    days = (today - anniversary).days

    def unit(value: int, name: str) -> str:
        return f"{value} {name}{'' if value == 1 else 's'}"

    return ", ".join((unit(years, "year"), unit(months, "month"), unit(days, "day")))


def get_repositories(api: GitHub) -> list[dict]:
    repos = paginated_get(api, f"/users/{USERNAME}/repos?type=owner&sort=pushed")
    return [repo for repo in repos if repo.get("visibility", "public") == "public"]


def get_total_repo_count(api: GitHub) -> int:
    token = os.environ.get("GH_REPOS_TOKEN")
    if not token:
        raise RuntimeError(
            "Set GH_REPOS_TOKEN to a token with read-only metadata access to all owned "
            "repositories so the profile can count private repos."
        )
    repos = paginated_get(
        api,
        "/user/repos?affiliation=owner&visibility=all",
        token=token,
    )
    return len(repos)


def get_package_count(api: GitHub) -> int:
    token = os.environ.get("GH_PACKAGES_TOKEN")
    if not token:
        raise RuntimeError(
            "Set the repository secret GH_PACKAGES_TOKEN to a token with read:packages "
            "access so the profile can count your published GitHub Packages."
        )
    packages: set[tuple[str, int | str]] = set()
    for package_type in PACKAGE_TYPES:
        items = paginated_get(
            api,
            f"/users/{USERNAME}/packages?package_type={package_type}",
            token=token,
        )
        packages.update((package_type, item.get("id", item.get("name", ""))) for item in items)
    return len(packages)


def extract_profile_palette(image_data: bytes, color_count: int = 12) -> list[str]:
    try:
        with Image.open(BytesIO(image_data)) as image:
            if image.width * image.height > 4_000_000:
                raise RuntimeError("Profile image dimensions are too large.")
            image = denoise_profile_image(image)
            image.thumbnail((128, 128), Image.Resampling.LANCZOS)
            pixels = image.convert("RGBA").tobytes()
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise RuntimeError("Could not decode the profile image.") from error

    visible_pixels = [
        pixels[index:index + 3]
        for index in range(0, len(pixels), 4)
        if pixels[index + 3] >= 128
    ]
    if not visible_pixels:
        raise RuntimeError("The profile image contains no visible pixels.")

    samples = Image.new("RGB", (len(visible_pixels), 1))
    samples.putdata([tuple(pixel) for pixel in visible_pixels])
    quantized = samples.quantize(
        colors=max(16, color_count), method=Image.Quantize.MEDIANCUT
    )
    histogram = quantized.getcolors(maxcolors=256)
    palette = quantized.getpalette()
    if histogram is None or palette is None:
        raise RuntimeError("Could not extract colors from the profile image.")

    samples_by_color = []
    for count, index in histogram:
        rgb = tuple(palette[index * 3:index * 3 + 3])
        samples_by_color.append((count, rgb))
    samples_by_color.sort(key=lambda sample: (-sample[0], sample[1]))
    return [
        "#{:02x}{:02x}{:02x}".format(*rgb)
        for _, rgb in samples_by_color[:color_count]
    ]


def denoise_profile_image(image: Image.Image) -> Image.Image:
    rgba = image.convert("RGBA")
    rgb = rgba.convert("RGB").filter(ImageFilter.ModeFilter(size=3))
    rgb.putalpha(rgba.getchannel("A"))
    return rgb


def rgb_to_lab(rgb: tuple[int, int, int]) -> tuple[float, float, float]:
    channels = []
    for value in rgb:
        channel = value / 255
        channels.append(
            channel / 12.92
            if channel <= 0.04045
            else ((channel + 0.055) / 1.055) ** 2.4
        )

    x = (
        0.4124564 * channels[0]
        + 0.3575761 * channels[1]
        + 0.1804375 * channels[2]
    ) / 0.95047
    y = 0.2126729 * channels[0] + 0.7151522 * channels[1] + 0.0721750 * channels[2]
    z = (0.0193339 * channels[0] + 0.1191920 * channels[1] + 0.9503041 * channels[2]) / 1.08883

    def lab_curve(value: float) -> float:
        delta = 6 / 29
        return (
            value ** (1 / 3)
            if value > delta ** 3
            else value / (3 * delta ** 2) + 4 / 29
        )

    fx, fy, fz = (lab_curve(value) for value in (x, y, z))
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def fetch_profile_image(image_url: str) -> bytes:
    parts = urllib.parse.urlsplit(image_url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.password is not None
    ):
        raise RuntimeError("PROFILE_IMAGE_URL must be a public HTTPS image URL.")

    request = urllib.request.Request(
        image_url, headers={"User-Agent": "NotAzie-profile-card"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            final_url = urllib.parse.urlsplit(response.geturl())
            if final_url.scheme != "https" or not final_url.hostname:
                raise RuntimeError("PROFILE_IMAGE_URL redirected to a non-HTTPS URL.")
            image_data = response.read(MAX_PROFILE_IMAGE_BYTES + 1)
    except (urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(f"Could not download PROFILE_IMAGE_URL: {error}") from error
    if len(image_data) > MAX_PROFILE_IMAGE_BYTES:
        raise RuntimeError("PROFILE_IMAGE_URL image exceeds the 2 MiB limit.")
    return image_data


def load_profile_image(image_url: str) -> bytes:
    image_url = image_url.strip()
    if image_url:
        return fetch_profile_image(image_url)
    try:
        return DEFAULT_PROFILE_IMAGE.read_bytes()
    except OSError as error:
        raise RuntimeError(
            f"Could not read the bundled Arch Linux portrait image: "
            f"{DEFAULT_PROFILE_IMAGE}"
        ) from error


def existing_portrait_palette(path: Path) -> list[str]:
    root = ET.parse(path).getroot()
    portrait = next(
        (
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == "ascii-art"
        ),
        None,
    )
    if portrait is None:
        raise RuntimeError(f"Profile SVG has no ASCII portrait: {path}")
    palette = list(
        dict.fromkeys(
            element.attrib["fill"]
            for element in portrait.iter(f"{{{SVG_NS}}}tspan")
            if element.attrib.get("fill")
        )
    )
    if not palette:
        raise RuntimeError(f"Profile SVG portrait has no color palette: {path}")
    return palette


def color_contrast(first: tuple[int, int, int], second: tuple[int, int, int]) -> float:
    def luminance(rgb: tuple[int, int, int]) -> float:
        channels = []
        for value in rgb:
            channel = value / 255
            channels.append(
                channel / 12.92
                if channel <= 0.04045
                else ((channel + 0.055) / 1.055) ** 2.4
            )
        return sum(
            channel * weight
            for channel, weight in zip(channels, (0.2126, 0.7152, 0.0722))
        )

    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def portrait_palette_for_theme(palette: list[str], light: bool) -> list[str]:
    if not palette or any(
        not re.fullmatch(r"#[0-9a-fA-F]{6}", color) for color in palette
    ):
        raise RuntimeError("A valid image-derived profile palette is required.")

    background = (246, 248, 250) if light else (22, 27, 34)
    minimum_contrast = 1.4 if light else 1.8
    adjusted = []
    for color in palette:
        rgb = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
        hue, lightness, saturation = colorsys.rgb_to_hls(
            *(channel / 255 for channel in rgb)
        )

        def color_at(candidate_lightness: float) -> tuple[int, int, int]:
            return tuple(
                round(channel * 255)
                for channel in colorsys.hls_to_rgb(
                    hue, candidate_lightness, saturation
                )
            )

        if color_contrast(rgb, background) < minimum_contrast:
            if light:
                lower, upper = 0.0, lightness
                for _ in range(24):
                    candidate = (lower + upper) / 2
                    if (
                        color_contrast(color_at(candidate), background)
                        >= minimum_contrast
                    ):
                        lower = candidate
                    else:
                        upper = candidate
                lightness = lower
            else:
                lower, upper = lightness, 1.0
                for _ in range(24):
                    candidate = (lower + upper) / 2
                    if (
                        color_contrast(color_at(candidate), background)
                        >= minimum_contrast
                    ):
                        upper = candidate
                    else:
                        lower = candidate
                lightness = upper

        adjusted.append(
            "#{:02x}{:02x}{:02x}".format(*color_at(lightness))
        )
    return adjusted


def parse_cadence_data(data: str) -> list[int]:
    if re.fullmatch(r"\d+(?:,\d+)*", data):
        return [int(value) for value in data.split(",")]
    raise RuntimeError("Commit cadence must contain non-negative weekly counts.")


def set_cadence_bars(
    root: ET.Element, values: list[int], y: int, light: bool
) -> None:
    if len(values) != CADENCE_WEEKS or any(value < 0 for value in values):
        raise RuntimeError(
            f"Commit cadence requires {CADENCE_WEEKS} non-negative weekly counts."
        )

    for element in list(root):
        if element.attrib.get("id") == "commit-cadence-bars":
            root.remove(element)

    bar_width = 8
    gap = 3
    total_width = len(values) * bar_width + (len(values) - 1) * gap
    start_x = VALUE_RIGHT - total_width
    baseline = y + 2
    green = "#2da44e" if light else "#39d353"
    group = ET.Element(
        f"{{{SVG_NS}}}g",
        {
            "id": "commit-cadence-bars",
            "aria-label": (
                f"Recent {CADENCE_WEEKS}-week commit cadence: "
                + ", ".join(str(value) for value in values)
            ),
        },
    )
    ET.SubElement(
        group,
        f"{{{SVG_NS}}}rect",
        {
            "x": str(start_x),
            "y": str(baseline),
            "width": str(total_width),
            "height": "1",
            "fill": green,
            "opacity": "0.28",
        },
    )
    maximum = max(values, default=0)
    if maximum:
        for index, value in enumerate(values):
            if not value:
                continue
            height = max(2, round(value / maximum * 12))
            ET.SubElement(
                group,
                f"{{{SVG_NS}}}rect",
                {
                    "x": str(start_x + index * (bar_width + gap)),
                    "y": str(baseline - height),
                    "width": str(bar_width),
                    "height": str(height),
                    "fill": green,
                },
            )
    root.append(group)


def get_contribution_data(
    api: GitHub, start: date, end: date
) -> tuple[str, int, int]:
    query = """
    query($login: String!, $from: DateTime!, $to: DateTime!) {
      user(login: $login) {
        id
        repositoriesContributedTo(
          first: 100
          contributionTypes: [COMMIT, ISSUE, PULL_REQUEST]
          includeUserRepositories: false
        ) {
          nodes { isPrivate }
          pageInfo { hasNextPage endCursor }
        }
        contributionsCollection(from: $from, to: $to) {
          totalCommitContributions
          contributionCalendar {
            weeks { contributionDays { contributionCount } }
          }
        }
      }
    }
    """
    result = api.graphql(
        query,
        {
            "login": USERNAME,
            "from": datetime.combine(start, datetime.min.time(), timezone.utc).isoformat(),
            "to": datetime.combine(end, datetime.max.time(), timezone.utc).isoformat(),
        },
    )["user"]
    contributed = sum(
        not repo["isPrivate"]
        for repo in result["repositoriesContributedTo"]["nodes"]
    )
    collection = result["contributionsCollection"]
    active_days = sum(
        day["contributionCount"] > 0
        for week in collection["contributionCalendar"]["weeks"]
        for day in week["contributionDays"]
    )
    return result["id"], contributed, active_days


def get_language_totals(api: GitHub, repos: list[dict]) -> dict[str, int]:
    totals: dict[str, int] = {}
    for repo in repos:
        if repo.get("fork") or repo.get("archived"):
            continue
        languages = api.get(f"/repos/{USERNAME}/{repo['name']}/languages")
        for language, size in languages.items():
            totals[language] = totals.get(language, 0) + size
    return totals


def top_languages(totals: dict[str, int], computer: bool, limit: int) -> str:
    selected = [
        (name, size)
        for name, size in totals.items()
        if (name in COMPUTER_LANGUAGES) == computer
    ]
    selected.sort(key=lambda item: (-item[1], item[0].lower()))
    names = [name for name, _ in selected[:limit]]
    return ", ".join(names) if names else "None detected"


def get_search_count(api: GitHub, query: str) -> int:
    path = "/search/issues?" + urllib.parse.urlencode({"q": query, "per_page": 1})
    return api.get(path)["total_count"]


def read_repo_file(api: GitHub, repo: dict, path: str) -> str:
    data = api.get(
        f"/repos/{USERNAME}/{repo['name']}/contents/{urllib.parse.quote(path)}"
    )
    if not isinstance(data, dict) or data.get("encoding") != "base64":
        return ""
    content = data.get("content")
    return base64.b64decode(content).decode("utf-8", errors="replace") if content else ""


def get_runtime(api: GitHub, repo: dict) -> str:
    contents = api.get(f"/repos/{USERNAME}/{repo['name']}/contents")
    if not isinstance(contents, list):
        raise RuntimeError(f"Expected repository file listing for {repo['name']}.")
    names = {item.get("name") for item in contents if item.get("type") == "file"}
    language = repo.get("language") or ""

    if language == "Python":
        for filename in (".python-version", "runtime.txt", ".tool-versions"):
            if filename in names:
                text = read_repo_file(api, repo, filename)
                match = re.search(r"(?m)^\s*(?:python-?)?\s*v?(\d+\.\d+)", text)
                if match:
                    return f"Python {match.group(1)}"
        if "pyproject.toml" in names:
            text = read_repo_file(api, repo, "pyproject.toml")
            requirement = re.search(
                r"""requires-python\s*=\s*["']([^"']+)""", text, re.IGNORECASE
            )
            version = re.search(r"(\d+\.\d+)", requirement.group(1)) if requirement else None
            if version:
                suffix = "+" if any(symbol in requirement.group(1) for symbol in (">", ",")) else ""
                return f"Python {version.group(1)}{suffix}"
        return "Python 3 (unpinned)"

    if language in {"JavaScript", "TypeScript"}:
        for filename in (".nvmrc", ".node-version", ".tool-versions"):
            if filename in names:
                text = read_repo_file(api, repo, filename)
                match = re.search(r"(?m)^\s*(?:nodejs?\s+)?v?(\d+)", text, re.IGNORECASE)
                if match:
                    return f"Node.js {match.group(1)}"
        if "package.json" in names:
            package = json.loads(read_repo_file(api, repo, "package.json"))
            node_engine = package.get("engines", {}).get("node", "")
            version = re.search(r"(\d+)", node_engine)
            if version:
                return f"Node.js {version.group(1)}"
        return "Node.js (unpinned)"

    if language == "Go" and "go.mod" in names:
        text = read_repo_file(api, repo, "go.mod")
        version = re.search(r"(?m)^go\s+(\d+\.\d+)", text)
        if version:
            return f"Go {version.group(1)}"
    if language == "Rust":
        for filename in ("rust-toolchain.toml", "rust-toolchain"):
            if filename in names:
                text = read_repo_file(api, repo, filename)
                version = re.search(r"\b(?:channel\s*=\s*)?[\"']?(\d+\.\d+)", text)
                if version:
                    return f"Rust {version.group(1)}"
                if "stable" in text or "nightly" in text:
                    return f"Rust {('nightly' if 'nightly' in text else 'stable')}"
        return "Rust (unpinned)"

    return f"{language} (version unpinned)" if language else "Not detected"


def infer_focus(repo: dict) -> str:
    description = " ".join((repo.get("description") or "").split())
    lowered = description.lower()
    if "local-first" in lowered and "agent" in lowered:
        return "Local-first agents"
    if "agent" in lowered or "autonomous" in lowered:
        return "Autonomous systems"
    if "music" in lowered or "acoustic" in lowered:
        return "Music intelligence"
    if "compiler" in lowered:
        return "Compiler tooling"
    if "horror" in lowered:
        return "Interactive horror"
    if not description:
        return f"{repo.get('language') or 'Software'} projects"
    words = description.split()
    focus = " ".join(words[:5])
    return focus if len(focus) <= 36 else focus[:33].rsplit(" ", 1)[0]


def get_build_status(api: GitHub) -> str:
    result = api.get(
        f"/repos/{USERNAME}/{USERNAME}/actions/runs"
        "?branch=main&status=completed&per_page=1"
    )
    if not isinstance(result, dict):
        raise RuntimeError("Expected workflow run data from GitHub Actions API.")
    runs = result.get("workflow_runs")
    if not isinstance(runs, list):
        raise RuntimeError("GitHub Actions response is missing workflow runs.")
    if not runs:
        return "No runs"
    conclusion = runs[0].get("conclusion")
    return {
        "success": "Passing",
        "failure": "Failing",
        "cancelled": "Cancelled",
        "timed_out": "Timed out",
        "action_required": "Action needed",
    }.get(conclusion, "Unknown")


def get_code_stats(
    api: GitHub, repos: list[dict], author_id: str, end: date | None = None
) -> tuple[int, int, int, str, str]:
    query = """
    query($owner: String!, $repo: String!, $authorId: ID!, $cursor: String) {
      repository(owner: $owner, name: $repo) {
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, after: $cursor, author: {id: $authorId}) {
                edges { node { additions deletions committedDate } }
                pageInfo { endCursor hasNextPage }
              }
            }
          }
        }
      }
    }
    """
    commit_count = additions = deletions = 0
    top_repo = ""
    top_repo_commits = 0
    weekly_counts = [0] * CADENCE_WEEKS
    end = end or datetime.now(timezone.utc).date()
    for repo in repos:
        cursor = None
        repo_commit_count = 0
        while True:
            data = api.graphql(
                query,
                {
                    "owner": USERNAME,
                    "repo": repo["name"],
                    "authorId": author_id,
                    "cursor": cursor,
                },
            )["repository"]
            branch = data.get("defaultBranchRef") if data else None
            target = branch.get("target") if branch else None
            history = target.get("history") if target else None
            if not history:
                break
            edges = history["edges"]
            commit_count += len(edges)
            repo_commit_count += len(edges)
            additions += sum(edge["node"]["additions"] for edge in edges)
            deletions += sum(edge["node"]["deletions"] for edge in edges)
            for edge in edges:
                commit_date = datetime.fromisoformat(
                    edge["node"]["committedDate"].replace("Z", "+00:00")
                ).date()
                days_ago = (end - commit_date).days
                if 0 <= days_ago < CADENCE_WEEKS * 7:
                    weekly_counts[CADENCE_WEEKS - 1 - days_ago // 7] += 1
            page = history["pageInfo"]
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
        if (
            repo["name"] != USERNAME
            and not repo.get("fork")
            and not repo.get("archived")
            and repo_commit_count > top_repo_commits
        ):
            top_repo = repo["name"]
            top_repo_commits = repo_commit_count
    return (
        commit_count,
        additions,
        deletions,
        top_repo,
        ",".join(str(value) for value in weekly_counts),
    )


def make_tspan(
    text: str,
    *,
    css_class: str | None = None,
    x: int | None = None,
    y: int | None = None,
    font_size: int | None = None,
    text_anchor: str | None = None,
) -> ET.Element:
    attrs: dict[str, str] = {}
    if css_class:
        attrs["class"] = css_class
    if x is not None:
        attrs["x"] = str(x)
    if y is not None:
        attrs["y"] = str(y)
    if font_size is not None:
        attrs["font-size"] = str(font_size)
    if text_anchor is not None:
        attrs["text-anchor"] = text_anchor
    node = ET.Element(f"{{{SVG_NS}}}tspan", attrs)
    node.text = text
    return node


def unwrap_links(element: ET.Element) -> None:
    for child in list(element):
        if child.tag == f"{{{SVG_NS}}}a":
            index = list(element).index(child)
            element.remove(child)
            for offset, nested in enumerate(list(child)):
                element.insert(index + offset, nested)
        else:
            unwrap_links(child)


def set_row(card_text: ET.Element, y: int, label: str, value: str) -> ET.Element:
    children = list(card_text)
    start = None
    for index, child in enumerate(children[:-1]):
        if (
            child.tag == f"{{{SVG_NS}}}tspan"
            and child.attrib.get("x") == str(CARD_X)
            and child.text == ". "
            and (
                child.attrib.get("y") == str(y)
                or (
                    children[index + 1].attrib.get("class") == "key"
                    and children[index + 1].text == label
                )
            )
        ):
            start = index
            child.set("y", str(y))
            break
    if start is None:
        marker = make_tspan(". ", css_class="cc", x=CARD_X, y=y)
        start = next(
            (
                index for index, child in enumerate(children)
                if child.attrib.get("x") == str(CARD_X)
                and child.attrib.get("y") is not None
                and float(child.attrib["y"]) > y
            ),
            len(children),
        )
        card_text.insert(start, marker)
        children = list(card_text)
    end = next(
        (
            index for index in range(start + 1, len(children))
            if children[index].tag == f"{{{SVG_NS}}}tspan"
            and children[index].attrib.get("x") == str(CARD_X)
            and children[index].attrib.get("y") is not None
        ),
        len(children),
    )
    for child in children[start + 1:end]:
        card_text.remove(child)

    label_node = make_tspan(label, css_class="key")
    dots_node = make_tspan("", css_class="cc")
    value_node = make_tspan(value, css_class="value", y=y, font_size=13)
    for offset, node in enumerate((label_node, dots_node, value_node), start=1):
        card_text.insert(start + offset, node)

    label_end = CARD_X + 18 + len(label) * MONO_CHAR_WIDTH
    font_size = 13.0
    value_start = VALUE_RIGHT - len(value) * font_size * 0.6
    while font_size > 10.0 and value_start < label_end + 16:
        font_size -= 0.5
        value_start = VALUE_RIGHT - len(value) * font_size * 0.6
    value_node.set("font-size", str(font_size))
    value_node.set("x", str(VALUE_RIGHT))
    value_node.set("text-anchor", "end")
    dot_count = max(0, int((value_start - label_end) / MONO_CHAR_WIDTH) - 1)
    dots_node.text = "." * dot_count
    return value_node


def set_section_heading_y(card_text: ET.Element, heading: str, y: int) -> None:
    text = f"- {heading} "
    node = next(
        element for element in card_text
        if element.tag == f"{{{SVG_NS}}}tspan"
        and element.attrib.get("x") == str(CARD_X)
        and element.text == text
    )
    node.set("y", str(y))


def remove_row(card_text: ET.Element, y: int) -> None:
    children = list(card_text)
    start = next((
        index for index, child in enumerate(children)
        if child.tag == f"{{{SVG_NS}}}tspan"
        and child.attrib.get("x") == str(CARD_X)
        and child.attrib.get("y") == str(y)
        and child.text == ". "
    ), None)
    if start is None:
        return
    end = next(
        (
            index for index in range(start + 1, len(children))
            if children[index].tag == f"{{{SVG_NS}}}tspan"
            and children[index].attrib.get("x") == str(CARD_X)
            and children[index].attrib.get("y") is not None
        ),
        len(children),
    )
    for child in children[start:end]:
        card_text.remove(child)


def set_code_palette(root: ET.Element, light: bool) -> None:
    style = root.find(f"{{{SVG_NS}}}style")
    if style is None:
        raise RuntimeError("Profile SVG is missing its style block.")
    style_text = style.text or ""
    additions = ".addColor {fill:#1a7f37;}" if light else ".addColor {fill:#3fb950;}"
    deletions = ".delColor {fill:#cf222e;}" if light else ".delColor {fill:#f85149;}"
    if ".addColor" not in style_text:
        style.text = f"{style_text}\n{additions}\n{deletions}"


def style_ascii_art(
    root: ET.Element,
    source_palette: list[str],
    palette: list[str],
    image_data: bytes,
) -> None:
    art = next(
        element for element in root.iter(f"{{{SVG_NS}}}text")
        if element.attrib.get("x") == "15"
    )
    art.set("class", "ascii-art")
    art.set("x", "15")
    art.set("y", str(ASCII_TOP))
    art.set("font-size", str(ASCII_FONT_SIZE))
    art.set("fill", palette[0])
    rows = list(art)
    width = ASCII_COLUMNS
    if not width or len(source_palette) != len(palette):
        raise RuntimeError("The ASCII portrait requires a usable image palette.")
    try:
        with Image.open(BytesIO(image_data)) as image:
            source_image = denoise_profile_image(image)
            corners = [
                source_image.getpixel(point)
                for point in (
                    (0, 0),
                    (source_image.width - 1, 0),
                    (0, source_image.height - 1),
                    (source_image.width - 1, source_image.height - 1),
                )
            ]
            visible_corners = [pixel[:3] for pixel in corners if pixel[3] >= 32]
            background_color = None
            if len(visible_corners) == 4:
                background_color = tuple(
                    round(sum(pixel[channel] for pixel in visible_corners) / 4)
                    for channel in range(3)
                )
                if any(
                    sum(
                        (pixel[channel] - background_color[channel]) ** 2
                        for channel in range(3)
                    ) > 24**2
                    for pixel in visible_corners
                ):
                    background_color = None
            content_height = round(
                width * ASCII_CELL_ASPECT / (source_image.width / source_image.height)
            )
            content_height = max(1, min(len(rows), content_height))
            sampled = source_image.resize(
                (width, content_height), Image.Resampling.LANCZOS
            )
            pixel_rows = [
                [
                    sampled.getpixel((x, y))
                    for x in range(width)
                ]
                for y in range(content_height)
            ]
    except (UnidentifiedImageError, OSError, ValueError) as error:
        raise RuntimeError("Could not sample colors from the profile image.") from error

    first_content_row = (len(rows) - content_height) // 2
    source_rgb = [
        tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
        for color in source_palette
    ]
    source_lab = [rgb_to_lab(color) for color in source_rgb]

    def is_background(pixel: tuple[int, int, int, int]) -> bool:
        return (
            background_color is not None
            and sum(
                (pixel[channel] - background_color[channel]) ** 2
                for channel in range(3)
            ) <= 24**2
        )

    def luminance(pixel: tuple[int, int, int, int]) -> float:
        linear_channels = []
        for channel in pixel[:3]:
            channel /= 255
            linear_channels.append(
                channel / 12.92
                if channel <= 0.04045
                else ((channel + 0.055) / 1.055) ** 2.4
            )
        return sum(
            channel * weight
            for channel, weight in zip(
                linear_channels, (0.2126, 0.7152, 0.0722)
            )
        )

    sampled_brightness = sorted(
        luminance(pixel)
        for pixel_row in pixel_rows
        for pixel in pixel_row
        if pixel[3] >= 32 and not is_background(pixel)
    )
    if sampled_brightness:
        lower = sampled_brightness[round((len(sampled_brightness) - 1) * 0.03)]
        upper = sampled_brightness[round((len(sampled_brightness) - 1) * 0.97)]
    else:
        lower, upper = 0.0, 1.0
    if upper - lower < 1e-6:
        lower, upper = 0.0, 1.0

    for row_index, row in enumerate(rows):
        row.set("x", "15")
        row.set("y", str(ASCII_TOP + row_index * ASCII_LINE_HEIGHT))
        for child in list(row):
            row.remove(child)
        sampled_row = row_index - first_content_row
        if not 0 <= sampled_row < content_height:
            row.text = " " * width
            continue

        def color_for(pixel: tuple[int, int, int]) -> str:
            pixel_lab = rgb_to_lab(pixel)
            color_index = min(
                range(len(source_lab)),
                key=lambda index: sum(
                    (pixel_lab[axis] - source_lab[index][axis]) ** 2
                    for axis in range(3)
                ),
            )
            return palette[color_index]

        cells = []
        for pixel in pixel_rows[sampled_row]:
            if pixel[3] < 32 or is_background(pixel):
                cells.append((" ", palette[0]))
                continue
            brightness = max(
                0.0, min(1.0, (luminance(pixel) - lower) / (upper - lower))
            )
            brightness = brightness ** 0.9
            character = ASCII_DENSITY_RAMP[
                round((1 - brightness) * (len(ASCII_DENSITY_RAMP) - 1))
            ]
            cells.append((character, color_for(pixel[:3])))

        row.text = None
        run_start = 0
        run_character, run_color = cells[0]
        for index in range(1, len(cells) + 1):
            next_cell = cells[index] if index < len(cells) else None
            if next_cell == (run_character, run_color):
                continue
            segment = ET.SubElement(
                row, f"{{{SVG_NS}}}tspan", {"fill": run_color}
            )
            segment.text = "".join(character for character, _ in cells[run_start:index])
            run_start = index
            if next_cell is not None:
                run_character, run_color = next_cell

    definitions = root.find(f"{{{SVG_NS}}}defs")
    if definitions is not None:
        for element in list(definitions):
            if element.attrib.get("id") == "portraitGradient":
                definitions.remove(element)
        if not len(definitions):
            root.remove(definitions)

    darkest = min(
        palette,
        key=lambda color: color_contrast(
            tuple(int(color[index:index + 2], 16) for index in (1, 3, 5)),
            (0, 0, 0),
        ),
    )
    for element in list(root):
        if element.attrib.get("class", "").startswith("ascii-depth"):
            root.remove(element)

    depth = copy.deepcopy(art)
    depth.set("class", "ascii-depth")
    depth.set("fill", darkest)
    depth.set("opacity", "0.2")
    for element in depth.iter():
        for axis in ("x", "y"):
            coordinate = element.attrib.get(axis)
            if coordinate is not None:
                element.set(axis, str(float(coordinate) + 1))
    for element in depth.iter(f"{{{SVG_NS}}}tspan"):
        element.set("fill", darkest)
    root.insert(list(root).index(art), depth)


def set_profile_accents(root: ET.Element, light: bool) -> None:
    style = root.find(f"{{{SVG_NS}}}style")
    if style is None:
        raise RuntimeError("Profile SVG is missing its style block.")
    style_text = style.text or ""
    accents = {
        ".key": "#953800" if light else "#ffa657",
        ".value": "#0a3069" if light else "#a5d6ff",
    }
    for selector, color in accents.items():
        pattern = rf"({re.escape(selector)}\s*\{{\s*fill:)[^;]+(;)"
        style_text, count = re.subn(
            pattern, rf"\g<1>{color}\2", style_text, count=1
        )
        if count != 1:
            raise RuntimeError(f"Profile SVG is missing the {selector} color rule.")
    style.text = style_text
    for element in root.iter(f"{{{SVG_NS}}}tspan"):
        if element.attrib.get("class") == "key":
            element.attrib.pop("fill", None)


def render_svg(path: Path, fields: dict[str, str]) -> bytes:
    tree = ET.parse(path)
    root = tree.getroot()
    root.set("font-size", "15")
    unwrap_links(root)
    for element in root.iter():
        element.attrib.pop("href", None)
        element.attrib.pop("{http://www.w3.org/1999/xlink}href", None)

    card_text = next(
        element for element in root.iter(f"{{{SVG_NS}}}text")
        if "Az@NotAzie" in "".join(element.itertext())
    )
    previous_card_x = card_text.attrib.get("x")
    for element in card_text.iter():
        if element.attrib.get("x") == previous_card_x:
            element.set("x", str(CARD_X))
    light = "light" in path.name
    source_palette = fields["palette"].split(",")
    portrait_palette = portrait_palette_for_theme(source_palette, light)
    profile_image = base64.b64decode(fields["profile_image"], validate=True)
    if profile_image:
        style_ascii_art(root, source_palette, portrait_palette, profile_image)
    set_section_heading_y(card_text, "Contact", 326)
    remove_row(card_text, 510)
    remove_row(card_text, 492)
    rows = (
        (50, "System", fields["os"]),
        (66, "Uptime", fields["uptime"]),
        (82, "Host", fields["host"]),
        (98, "Kernel", fields["kernel"]),
        (114, "DE / WM", fields["desktop"]),
        (130, "Shell / Term", fields["terminal"]),
        (146, "IDE", fields["ide"]),
        (162, "Runtime/Toolchain", fields["runtime"]),
        (178, "Languages.Programming", fields["programming"]),
        (194, "Languages.Computer", fields["computer"]),
        (210, "Languages.Real", fields["real"]),
        (226, "Hobbies.Software", fields["software_hobbies"]),
        (242, "Hobbies.Hardware", fields["hardware_hobbies"]),
        (258, "Building", fields["latest_name"]),
        (274, "Focus", fields["focus"]),
        (290, "Top Repo", fields["top_repo"]),
        (306, "Packages", fields["packages"]),
        (344, "Email.Personal", fields["email"]),
        (360, "LinkedIn", fields["linkedin"]),
        (376, "Discord", fields["discord"]),
        (392, "Instagram", fields["instagram"]),
        (
            438,
            "Repos",
            f"{fields['repos']} {{Contributed: {fields['contributed']}}} | "
            f"Merged PRs: {fields['merged_prs']}",
        ),
        (
            454,
            "Commits",
            f"{fields['commits']} | Active days (past year): {fields['active_days']}",
        ),
        (502, "Build / CI", fields["build_status"]),
    )
    for y, label, value in rows:
        set_row(card_text, y, label, value)

    cadence_row = set_row(card_text, 470, "Commit Cadence", "")
    cadence_row.text = None
    cadence_children = list(card_text)
    cadence_value_index = cadence_children.index(cadence_row)
    cadence_leader = cadence_children[cadence_value_index - 1]
    if cadence_leader.attrib.get("class") == "cc":
        cadence_leader.text = ""
    set_cadence_bars(root, parse_cadence_data(fields["cadence"]), 470, light)

    loc_text = (
        f"{fields['loc']} ( {fields['additions']}++, {fields['deletions']}-- )"
    )
    loc_row = set_row(card_text, 486, "Lines of Code on GitHub", loc_text)
    loc_row.text = f"{fields['loc']} ( "
    loc_row.append(make_tspan(f"{fields['additions']}++", css_class="addColor"))
    loc_row.append(make_tspan(", ", css_class="value"))
    loc_row.append(make_tspan(f"{fields['deletions']}--", css_class="delColor"))
    loc_row.append(make_tspan(" )", css_class="value"))
    set_code_palette(root, light="light" in path.name)
    set_profile_accents(root, light)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def fetch_fields(api: GitHub) -> dict[str, str]:
    birthday_raw = os.environ.get("PROFILE_BIRTHDAY")
    if not birthday_raw:
        raise RuntimeError(
            "Set the repository secret PROFILE_BIRTHDAY (YYYY-MM-DD) to calculate Uptime."
        )
    birthday = date.fromisoformat(birthday_raw)
    today = datetime.now(timezone.utc).date()
    total_repos = get_total_repo_count(api)
    package_count = get_package_count(api)
    repos = get_repositories(api)
    if not repos:
        raise RuntimeError(f"No public repositories found for {USERNAME}.")

    profile = api.get(f"/users/{USERNAME}")
    profile_image_url = os.environ.get("PROFILE_IMAGE_URL", "").strip()
    profile_image = load_profile_image(profile_image_url)
    palette = extract_profile_palette(profile_image)
    start = today - timedelta(days=365)
    author_id, contributed, active_days = get_contribution_data(api, start, today)
    code_commits, additions, deletions, top_repo_name, cadence = get_code_stats(
        api, repos, author_id
    )
    languages = get_language_totals(api, repos)
    active_repos = [
        repo for repo in repos
        if repo["name"] != USERNAME and not repo.get("fork") and not repo.get("archived")
    ]
    if not active_repos:
        raise RuntimeError(f"No active public repositories found for {USERNAME}.")
    latest = max(active_repos, key=lambda repo: repo.get("pushed_at") or "")
    top_repo = next(
        (repo for repo in active_repos if repo["name"] == top_repo_name),
        latest,
    )
    runtime = get_runtime(api, top_repo)
    focus = infer_focus(top_repo)
    build_status = get_build_status(api)
    merged_prs = get_search_count(api, f"author:{USERNAME} is:pr is:merged")
    email = profile.get("email") or ""

    return {
        "os": "Win 10/11, Android 12+, Linux",
        "host": "CS Undergrad",
        "kernel": "Linux, Windows",
        "desktop": "Hyprland, KDE",
        "terminal": "TTY, Bash, Kitty",
        "ide": "VS Code, JetBrains, Vim/Neovim",
        "real": "HI, TA, EN, UR, AR, DE(l)",
        "software_hobbies": "Discord bots, FNF mods, net diving, ricing",
        "hardware_hobbies": "Art, psychology, philosophy",
        "uptime": age_text(birthday, today),
        "palette": ",".join(palette),
        "profile_image": base64.b64encode(profile_image).decode("ascii"),
        "runtime": runtime,
        "programming": top_languages(languages, computer=False, limit=4),
        "computer": top_languages(languages, computer=True, limit=5),
        "latest_name": latest["name"],
        "focus": focus,
        "top_repo": top_repo["name"],
        "packages": str(package_count),
        "email": email,
        "linkedin": "mohammed-mazin-ullah",
        "discord": "2__o.",
        "instagram": "a._zix",
        "repos": str(total_repos),
        "contributed": str(contributed),
        "merged_prs": f"{merged_prs:,}",
        "active_days": f"{active_days:,}",
        "cadence": cadence,
        "build_status": build_status,
        "commits": f"{code_commits:,}",
        "loc": f"{additions - deletions:,}",
        "additions": f"{additions:,}",
        "deletions": f"{deletions:,}",
    }


def main() -> int:
    try:
        api = GitHub()
        fields = fetch_fields(api)
        for mode in ("dark", "light"):
            path = ROOT / f"{mode}_mode.svg"
            path.write_bytes(render_svg(path, fields))
        print("Updated dark_mode.svg and light_mode.svg.")
        return 0
    except (RuntimeError, ValueError, StopIteration, KeyError) as error:
        print(f"Profile update failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
