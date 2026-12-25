#!/usr/bin/env python3
"""Refresh profile-card SVGs from GitHub profile and repository metadata."""

from __future__ import annotations

import calendar
import copy
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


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
VALUE_RIGHT = 970
MONO_CHAR_WIDTH = 9.0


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


def get_contribution_data(api: GitHub, start: date, end: date) -> tuple[str, int, int]:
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


def get_code_stats(api: GitHub, repos: list[dict], author_id: str) -> tuple[int, int, int]:
    query = """
    query($owner: String!, $repo: String!, $authorId: ID!, $cursor: String) {
      repository(owner: $owner, name: $repo) {
        defaultBranchRef {
          target {
            ... on Commit {
              history(first: 100, after: $cursor, author: {id: $authorId}) {
                edges { node { additions deletions } }
                pageInfo { endCursor hasNextPage }
              }
            }
          }
        }
      }
    }
    """
    commit_count = additions = deletions = 0
    for repo in repos:
        cursor = None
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
            additions += sum(edge["node"]["additions"] for edge in edges)
            deletions += sum(edge["node"]["deletions"] for edge in edges)
            page = history["pageInfo"]
            if not page["hasNextPage"]:
                break
            cursor = page["endCursor"]
    return commit_count, additions, deletions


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
    start = next((
        index for index, child in enumerate(children)
        if child.tag == f"{{{SVG_NS}}}tspan"
        and child.attrib.get("x") == "390"
        and child.attrib.get("y") == str(y)
        and child.text == ". "
    ), None)
    if start is None:
        marker = make_tspan(". ", css_class="cc", x=390, y=y)
        card_text.append(marker)
        start = len(card_text) - 1
        children = list(card_text)
    end = next(
        (
            index for index in range(start + 1, len(children))
            if children[index].tag == f"{{{SVG_NS}}}tspan"
            and children[index].attrib.get("x") == "390"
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

    label_end = 408 + len(label) * MONO_CHAR_WIDTH
    font_size = 13.0
    value_start = VALUE_RIGHT - len(value) * font_size * 0.6
    while font_size > 10.0 and value_start < label_end + 16:
        font_size -= 0.5
        value_start = VALUE_RIGHT - len(value) * font_size * 0.6
    value_node.set("font-size", str(font_size))
    value_node.set("x", str(VALUE_RIGHT))
    value_node.set("text-anchor", "end")
    dot_count = max(1, int((value_start - label_end) / MONO_CHAR_WIDTH) - 1)
    dots_node.text = "." * dot_count
    return value_node


def remove_row(card_text: ET.Element, y: int) -> None:
    children = list(card_text)
    start = next((
        index for index, child in enumerate(children)
        if child.tag == f"{{{SVG_NS}}}tspan"
        and child.attrib.get("x") == "390"
        and child.attrib.get("y") == str(y)
        and child.text == ". "
    ), None)
    if start is None:
        return
    end = next(
        (
            index for index in range(start + 1, len(children))
            if children[index].tag == f"{{{SVG_NS}}}tspan"
            and children[index].attrib.get("x") == "390"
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


def style_ascii_art(root: ET.Element, light: bool) -> None:
    art = next(
        element for element in root.iter(f"{{{SVG_NS}}}text")
        if element.attrib.get("x") == "15"
    )
    art.set("class", "ascii-art")
    art.set("fill", "url(#portraitGradient)")

    definitions = root.find(f"{{{SVG_NS}}}defs")
    if definitions is None:
        definitions = ET.Element(f"{{{SVG_NS}}}defs")
        root.insert(0, definitions)
    gradient = next(
        (
            element for element in definitions
            if element.tag == f"{{{SVG_NS}}}linearGradient"
            and element.attrib.get("id") == "portraitGradient"
        ),
        None,
    )
    if gradient is None:
        gradient = ET.SubElement(
            definitions,
            f"{{{SVG_NS}}}linearGradient",
            {
                "id": "portraitGradient",
                "x1": "0%",
                "y1": "0%",
                "x2": "0%",
                "y2": "100%",
            },
        )
    else:
        gradient.clear()
        gradient.set("id", "portraitGradient")
        gradient.set("x1", "0%")
        gradient.set("y1", "0%")
        gradient.set("x2", "0%")
        gradient.set("y2", "100%")
    blue, orange = ("#0a3069", "#953800") if light else ("#a5d6ff", "#ffa657")
    gradient_stops = (("0%", blue), ("40%", blue), ("60%", orange), ("100%", orange))
    for offset, color in gradient_stops:
        ET.SubElement(
            gradient,
            f"{{{SVG_NS}}}stop",
            {"offset": offset, "stop-color": color},
        )

    depth_layers = (
        ("ascii-depth-far", 4, "#b8c2cd" if light else "#1c2733", "0.55"),
        ("ascii-depth", 2, "#75869a" if light else "#303d4b", "0.85"),
    )
    for css_class, offset, fill, opacity in depth_layers:
        depth = next(
            (
                element for element in root.iter(f"{{{SVG_NS}}}text")
                if element.attrib.get("class") == css_class
            ),
            None,
        )
        if depth is None:
            depth = copy.deepcopy(art)
            depth.set("class", css_class)
            for element in depth.iter():
                for axis in ("x", "y"):
                    coordinate = element.attrib.get(axis)
                    if coordinate is not None:
                        element.set(axis, str(float(coordinate) + offset))
            root.insert(list(root).index(art), depth)
        depth.set("fill", fill)
        depth.set("opacity", opacity)

    for css_class, _, _, _ in depth_layers:
        depth = next(
            element for element in root.iter(f"{{{SVG_NS}}}text")
            if element.attrib.get("class") == css_class
        )
        root.remove(depth)
        root.insert(list(root).index(art), depth)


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
        if element.attrib.get("x") == "390" and "Az@NotAzie" in "".join(element.itertext())
    )
    style_ascii_art(root, light="light" in path.name)
    remove_row(card_text, 510)
    remove_row(card_text, 492)
    rows = (
        (50, "OS", fields["os"]),
        (68, "Uptime", fields["uptime"]),
        (86, "Host", fields["host"]),
        (104, "Kernel", fields["kernel"]),
        (122, "DE / WM", fields["desktop"]),
        (140, "Shell / Term", fields["terminal"]),
        (158, "IDE", fields["ide"]),
        (178, "Languages.Programming", fields["programming"]),
        (196, "Languages.Computer", fields["computer"]),
        (214, "Languages.Real", fields["real"]),
        (234, "Hobbies.Software", fields["software_hobbies"]),
        (252, "Hobbies.Hardware", fields["hardware_hobbies"]),
        (274, "Building", fields["latest_name"]),
        (292, "Packages", fields["packages"]),
        (338, "Email.Personal", fields["email"]),
        (356, "LinkedIn", fields["linkedin"]),
        (374, "Discord", fields["discord"]),
        (392, "Instagram", fields["instagram"]),
        (
            438,
            "Repos",
            f"{fields['repos']} {{Contributed: {fields['contributed']}}} | "
            f"Merged PRs: {fields['merged_prs']}",
        ),
        (
            456,
            "Commits",
            f"{fields['commits']} | Active days (past year): {fields['active_days']}",
        ),
    )
    for y, label, value in rows:
        set_row(card_text, y, label, value)

    loc_text = (
        f"{fields['loc']} ( {fields['additions']}++, {fields['deletions']}-- )"
    )
    loc_row = set_row(card_text, 474, "Lines of Code on GitHub", loc_text)
    loc_row.text = f"{fields['loc']} ( "
    loc_row.append(make_tspan(f"{fields['additions']}++", css_class="addColor"))
    loc_row.append(make_tspan(", ", css_class="value"))
    loc_row.append(make_tspan(f"{fields['deletions']}--", css_class="delColor"))
    loc_row.append(make_tspan(" )", css_class="value"))
    set_code_palette(root, light="light" in path.name)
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
    start = today - timedelta(days=365)
    author_id, contributed, active_days = get_contribution_data(api, start, today)
    code_commits, additions, deletions = get_code_stats(api, repos, author_id)
    languages = get_language_totals(api, repos)
    latest = max(repos, key=lambda repo: repo.get("pushed_at") or "")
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
        "programming": top_languages(languages, computer=False, limit=4),
        "computer": top_languages(languages, computer=True, limit=5),
        "latest_name": latest["name"],
        "packages": str(package_count),
        "email": email,
        "linkedin": "mohammed-mazin-ullah",
        "discord": "2__o.",
        "instagram": "a._zix",
        "repos": str(total_repos),
        "contributed": str(contributed),
        "merged_prs": f"{merged_prs:,}",
        "active_days": f"{active_days:,}",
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
