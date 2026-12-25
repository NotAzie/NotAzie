#!/usr/bin/env python3
"""Refresh the profile-card SVGs from public GitHub data."""

from __future__ import annotations

import calendar
import json
import os
import re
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
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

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
CONTACT_LINKS = {
    "LinkedIn": "https://www.linkedin.com/in/mohammed-mazin-ullah/",
    "Instagram": "https://www.instagram.com/a._zix/",
}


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


def repo_label(repo_name: str) -> str:
    letters = re.findall(r"[A-Za-z]", repo_name)
    return f"[{''.join(letters[:3]).upper()}]"


def add_tspan(
    parent: ET.Element,
    text: str,
    *,
    x: float | None = None,
    y: int | None = None,
    css_class: str | None = None,
    font_size: float | None = None,
    text_anchor: str | None = None,
) -> ET.Element:
    attrs: dict[str, str] = {}
    if x is not None:
        attrs["x"] = str(x)
    if y is not None:
        attrs["y"] = str(y)
    if css_class:
        attrs["class"] = css_class
    if font_size is not None:
        attrs["font-size"] = str(font_size)
    if text_anchor:
        attrs["text-anchor"] = text_anchor
    child = ET.SubElement(parent, f"{{{SVG_NS}}}tspan", attrs)
    child.text = text
    return child


def add_link(parent: ET.Element, href: str, label: str, *, css_class: str = "key") -> None:
    link = ET.SubElement(parent, f"{{{SVG_NS}}}a", {"href": href, f"{{{XLINK_NS}}}href": href})
    add_tspan(link, label, css_class=css_class)


def add_row(
    parent: ET.Element,
    y: int,
    label: str,
    value: str = "",
    *,
    label_href: str | None = None,
    value_href: str | None = None,
) -> None:
    add_tspan(parent, ". ", x=390, y=y, css_class="cc")
    if label_href:
        add_link(parent, label_href, label)
    else:
        add_tspan(parent, label, css_class="key")

    label_end = 406 + len(label) * 8.4
    if value:
        font_size = 12.0
        right_edge = 970.0
        while font_size > 9.0 and right_edge - len(value) * font_size * 0.6 < label_end + 16:
            font_size -= 0.5
        value_start = right_edge - len(value) * font_size * 0.6
        dot_count = max(1, int((value_start - label_end) / 8.4) - 1)
        add_tspan(parent, " " + "." * dot_count + " ", css_class="cc")
        if value_href:
            link = ET.SubElement(parent, f"{{{SVG_NS}}}a", {
                "href": value_href,
                f"{{{XLINK_NS}}}href": value_href,
            })
            add_tspan(
                link,
                value,
                x=right_edge,
                y=y,
                css_class="value",
                font_size=font_size,
                text_anchor="end",
            )
        else:
            add_tspan(
                parent,
                value,
                x=right_edge,
                y=y,
                css_class="value",
                font_size=font_size,
                text_anchor="end",
            )


def add_section(parent: ET.Element, title: str, y: int) -> None:
    add_tspan(parent, f"- {title} ", x=390, y=y)
    add_tspan(parent, "—" * 50, css_class="cc")


def render_svg(path: Path, fields: dict[str, str]) -> bytes:
    tree = ET.parse(path)
    root = tree.getroot()
    card_text = next(
        element for element in root.iter(f"{{{SVG_NS}}}text")
        if element.attrib.get("x") == "390" and "Az@NotAzie" in "".join(element.itertext())
    )
    card_text.clear()
    card_text.attrib.update({"x": "390", "y": "30", "fill": "#c9d1d9" if "dark" in path.name else "#24292f"})

    add_tspan(card_text, "Az@NotAzie", x=390, y=30)
    add_tspan(card_text, " —" + "—" * 44, css_class="cc")

    add_row(card_text, 50, "OS", fields["os"])
    add_row(card_text, 68, "Uptime", fields["uptime"])
    for y, label, key in (
        (86, "Host", "host"),
        (104, "Kernel", "kernel"),
        (122, "DE / WM", "desktop"),
        (140, "Shell / Term", "terminal"),
        (158, "IDE", "ide"),
    ):
        add_row(card_text, y, label, fields[key])

    for y, label, key in (
        (178, "Languages.Programming", "programming"),
        (196, "Languages.Computer", "computer"),
        (214, "Languages.Real", "real"),
        (234, "Hobbies.Software", "software_hobbies"),
        (252, "Hobbies.Hardware", "hardware_hobbies"),
    ):
        add_row(card_text, y, label, fields[key])

    add_row(card_text, 274, "Building / Latest Repo", fields["latest_label"], value_href=fields["latest_url"])
    add_row(card_text, 292, "Packages", fields["packages"])
    add_section(card_text, "Contact", 320)
    email_link = f"mailto:{fields['email']}" if fields["email"] else None
    add_row(
        card_text,
        338,
        "Email.Personal",
        fields["email"],
        label_href=email_link,
        value_href=email_link,
    )
    add_row(card_text, 356, "LinkedIn", "", label_href=CONTACT_LINKS["LinkedIn"])
    add_row(card_text, 374, "Discord", fields["discord"])
    add_row(card_text, 392, "Instagram", "", label_href=CONTACT_LINKS["Instagram"])
    add_section(card_text, "GitHub Stats", 420)
    add_row(
        card_text,
        438,
        "Repos",
        f"{fields['repos']} public {{Contributed: {fields['contributed']}}} | "
        f"Merged PRs: {fields['merged_prs']}",
    )
    add_row(
        card_text,
        456,
        "Commits",
        f"{fields['commits']} | Active days (past year): {fields['active_days']}",
    )
    add_row(
        card_text,
        474,
        "Lines of Code on GitHub",
        f"{fields['loc']} ( {fields['additions']}++, {fields['deletions']}-- )",
    )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def fetch_fields(api: GitHub) -> dict[str, str]:
    birthday_raw = os.environ.get("PROFILE_BIRTHDAY")
    if not birthday_raw:
        raise RuntimeError(
            "Set the repository secret PROFILE_BIRTHDAY (YYYY-MM-DD) to calculate Uptime."
        )
    birthday = date.fromisoformat(birthday_raw)
    today = datetime.now(timezone.utc).date()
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
        "ide": "VS Code, Visual Studio, JetBrains, Neovim, Vim",
        "real": "Hindi, Tamil, English, Urdu, Arabic, German (learning)",
        "software_hobbies": "Discord bots/modding, game modding (FNF), net exploration, ricing",
        "hardware_hobbies": "Art, psychology, philosophy",
        "uptime": age_text(birthday, today),
        "programming": top_languages(languages, computer=False, limit=4),
        "computer": top_languages(languages, computer=True, limit=5),
        "latest_label": repo_label(latest["name"]),
        "latest_url": latest["html_url"],
        "packages": str(package_count),
        "email": email,
        "discord": "2__o.",
        "repos": str(len(repos)),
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
