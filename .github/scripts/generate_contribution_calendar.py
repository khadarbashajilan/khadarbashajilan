import datetime as dt
import html
import json
import math
import os
import pathlib
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from zoneinfo import ZoneInfo


# ============================================================
# CONFIGURATION
# ============================================================

TOKEN = os.environ["STATS_TOKEN"].strip()
USERNAME = os.environ["GITHUB_USERNAME"].strip()

API_URL = "https://api.github.com"

TIMEZONE = ZoneInfo("Asia/Kolkata")
NOW = dt.datetime.now(TIMEZONE)
TODAY = NOW.date()
START_DATE = TODAY - dt.timedelta(days=30)

SINCE = dt.datetime.combine(
    START_DATE,
    dt.time.min,
    tzinfo=TIMEZONE,
).astimezone(dt.timezone.utc).isoformat()

UNTIL = NOW.astimezone(dt.timezone.utc).isoformat()

OUTPUT = pathlib.Path(__file__).resolve().parents[2] / "profile"
OUTPUT.mkdir(parents=True, exist_ok=True)

WIDTH = 960
HEIGHT = 280

LEFT = 12
RIGHT = 12
TOP = 12
BOTTOM = 238

CHART_WIDTH = WIDTH - LEFT - RIGHT
CHART_HEIGHT = BOTTOM - TOP

MAX_RETRIES = 5

DARK = {
    "bg": "#0d1117",
    "line": "#58a6ff",
    "point": "#79c0ff",
}

LIGHT = {
    "bg": "#ffffff",
    "line": "#0969da",
    "point": "#0969da",
}


# ============================================================
# GITHUB REST API
# ============================================================

def request_json(url):

    if not url.startswith(API_URL + "/"):
        raise RuntimeError("Unexpected API URL")

    request = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "GitHub-Activity-Graph",
        },
    )

    for attempt in range(MAX_RETRIES):

        try:
            with urllib.request.urlopen(
                request,
                timeout=60,
            ) as response:

                return (
                    json.loads(response.read().decode("utf-8")),
                    response.headers,
                )

        except urllib.error.HTTPError as error:

            retryable = (
                error.code in {429, 500, 502, 503, 504}
                or (
                    error.code == 403
                    and (
                        error.headers.get("Retry-After")
                        or error.headers.get(
                            "X-RateLimit-Remaining"
                        ) == "0"
                    )
                )
            )

            if not retryable or attempt == MAX_RETRIES - 1:
                raise

            retry_after = error.headers.get("Retry-After")
            reset = error.headers.get("X-RateLimit-Reset")

            if retry_after:
                delay = float(retry_after)
            elif reset and error.headers.get(
                "X-RateLimit-Remaining"
            ) == "0":
                delay = max(1, int(reset) - time.time() + 2)
            else:
                delay = min(2 ** (attempt + 1), 60)

            if delay > 300:
                raise RuntimeError(
                    "GitHub API rate limit exhausted."
                ) from error

            print(f"API retry in {delay:.0f}s")
            time.sleep(delay)

        except (urllib.error.URLError, TimeoutError):

            if attempt == MAX_RETRIES - 1:
                raise

            time.sleep(min(2 ** (attempt + 1), 60))

    raise RuntimeError("GitHub API request failed")


# ============================================================
# PAGINATION
# ============================================================

def paginate(path, params=None):

    params = dict(params or {})
    params["per_page"] = 100

    url = (
        f"{API_URL}{path}?"
        + urllib.parse.urlencode(params)
    )

    while url:

        data, headers = request_json(url)

        if not isinstance(data, list):
            raise RuntimeError(
                f"Unexpected API response: {path}"
            )

        yield from data

        next_url = None

        for link in headers.get("Link", "").split(","):

            if 'rel="next"' in link:
                next_url = link.split(";")[0].strip().strip("<>")
                break

        url = next_url


# ============================================================
# FETCH ACCESSIBLE REPOSITORIES
# ============================================================

def fetch_repositories():

    account, _ = request_json(f"{API_URL}/user")

    if account["login"].lower() != USERNAME.lower():
        raise RuntimeError(
            "STATS_TOKEN belongs to a different account."
        )

    repositories = {}

    # Personal, collaborator and organization repositories.
    for repo in paginate(
        "/user/repos",
        {
            "visibility": "all",
            "affiliation": (
                "owner,collaborator,organization_member"
            ),
        },
    ):
        repositories[repo["id"]] = repo

    # Include publicly owned repositories.
    for repo in paginate(
        f"/users/{USERNAME}/repos",
        {"type": "owner"},
    ):
        repositories[repo["id"]] = repo

    return list(repositories.values())


# ============================================================
# FETCH COMMITS FROM EVERY BRANCH
# ============================================================

def fetch_all_commits():

    repositories = fetch_repositories()

    seen_commits = set()
    daily = Counter()

    scanned_branches = 0

    print(f"Repositories discovered: {len(repositories)}")

    for repo in repositories:

        name = repo["full_name"]

        if repo.get("size") == 0:
            continue

        print(f"Scanning repository: {name}")

        try:

            branches = list(
                paginate(f"/repos/{name}/branches")
            )

            seen_heads = set()

            for branch in branches:

                head_sha = branch["commit"]["sha"]

                # Avoid scanning identical branch heads.
                if head_sha in seen_heads:
                    continue

                seen_heads.add(head_sha)
                scanned_branches += 1

                print(f"  Branch: {branch['name']}")

                commits = paginate(
                    f"/repos/{name}/commits",
                    {
                        "sha": head_sha,
                        "author": USERNAME,
                        "since": SINCE,
                        "until": UNTIL,
                    },
                )

                for commit in commits:

                    sha = commit["sha"]

                    # Avoid counting the same commit twice.
                    if sha in seen_commits:
                        continue

                    author = commit.get("author") or {}

                    if author.get("login", "").lower() != USERNAME.lower():
                        continue

                    timestamp = commit["commit"]["author"]["date"]

                    date = dt.datetime.fromisoformat(
                        timestamp.replace("Z", "+00:00")
                    ).astimezone(TIMEZONE).date()

                    if START_DATE <= date <= TODAY:

                        seen_commits.add(sha)
                        daily[date] += 1

        except urllib.error.HTTPError as error:

            # Empty Git repository.
            if error.code == 409:
                print(f"Skipping empty repository: {name}")
                continue

            # Fail instead of publishing incomplete statistics.
            raise RuntimeError(
                f"Unable to scan {name}: HTTP {error.code}"
            ) from error

    print(f"Branches scanned: {scanned_branches}")
    print(f"Unique commits: {len(seen_commits)}")

    return daily


# ============================================================
# PREPARE GRAPH DATA
# ============================================================

daily = fetch_all_commits()

DATES = [
    START_DATE + dt.timedelta(days=i)
    for i in range(31)
]

COUNTS = [
    daily.get(date, 0)
    for date in DATES
]

PEAK = max(COUNTS, default=0)
TOTAL = sum(COUNTS)

SCALE = max(
    4,
    math.ceil(PEAK / 4) * 4,
)


def get_x(index):
    return LEFT + (index / 30) * CHART_WIDTH


def get_y(value):
    return BOTTOM - (value / SCALE) * CHART_HEIGHT


POINTS = [
    (get_x(index), get_y(count))
    for index, count in enumerate(COUNTS)
]


# ============================================================
# SMOOTH CURVE
# ============================================================

def clamp(value, minimum, maximum):
    return max(minimum, min(value, maximum))


def smooth_path(points):

    if not points:
        return ""

    path = f"M {points[0][0]:.2f} {points[0][1]:.2f}"

    for index in range(len(points) - 1):

        p0 = points[max(0, index - 1)]
        p1 = points[index]
        p2 = points[index + 1]
        p3 = points[min(len(points) - 1, index + 2)]

        cp1_x = p1[0] + (p2[0] - p0[0]) / 6
        cp2_x = p2[0] - (p3[0] - p1[0]) / 6

        cp1_y = p1[1] + (p2[1] - p0[1]) / 6
        cp2_y = p2[1] - (p3[1] - p1[1]) / 6

        segment_min = max(TOP, min(p1[1], p2[1]))
        segment_max = min(BOTTOM, max(p1[1], p2[1]))

        cp1_y = clamp(cp1_y, segment_min, segment_max)
        cp2_y = clamp(cp2_y, segment_min, segment_max)

        cp1_x = clamp(cp1_x, LEFT, WIDTH - RIGHT)
        cp2_x = clamp(cp2_x, LEFT, WIDTH - RIGHT)

        path += (
            f" C {cp1_x:.2f} {cp1_y:.2f},"
            f" {cp2_x:.2f} {cp2_y:.2f},"
            f" {p2[0]:.2f} {p2[1]:.2f}"
        )

    return path


LINE_PATH = smooth_path(POINTS)

AREA_PATH = (
    LINE_PATH
    + f" L {POINTS[-1][0]:.2f} {BOTTOM}"
    + f" L {POINTS[0][0]:.2f} {BOTTOM} Z"
)


# ============================================================
# SVG GENERATOR
# ============================================================

def generate_svg(theme, filename):

    svg = []

    svg.append(
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{WIDTH}" height="{HEIGHT}" '
        f'viewBox="0 0 {WIDTH} {HEIGHT}">'
    )

    svg.append(
        f'<defs>'
        f'<linearGradient id="areaGradient" '
        f'x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0%" '
        f'stop-color="{theme["line"]}" '
        f'stop-opacity="0.38"/>'
        f'<stop offset="100%" '
        f'stop-color="{theme["line"]}" '
        f'stop-opacity="0.01"/>'
        f'</linearGradient>'
        f'</defs>'
    )

    svg.append(
        f'<rect width="100%" height="100%" '
        f'rx="12" fill="{theme["bg"]}"/>'
    )

    svg.append(
        f'<path d="{AREA_PATH}" '
        f'fill="url(#areaGradient)" stroke="none"/>'
    )

    svg.append(
        f'<path d="{LINE_PATH}" '
        f'fill="none" '
        f'stroke="{theme["line"]}" '
        f'stroke-width="2.5" '
        f'stroke-linecap="round" '
        f'stroke-linejoin="round"/>'
    )

    for date, count, point in zip(DATES, COUNTS, POINTS):

        x, y = point

        tooltip = html.escape(
            f"Date: {date.strftime('%d %b %Y')} | "
            f"Commits: {count}"
        )

        svg.append(
            f'<circle cx="{x:.2f}" cy="{y:.2f}" '
            f'r="11" fill="#ffffff" '
            f'fill-opacity="0" pointer-events="all">'
            f'<title>{tooltip}</title>'
            f'</circle>'
        )

        svg.append(
            f'<circle cx="{x:.2f}" cy="{y:.2f}" '
            f'r="2.5" fill="{theme["point"]}" '
            f'pointer-events="none"/>'
        )

    svg.append("</svg>")

    output_path = OUTPUT / filename

    output_path.write_text(
        "\n".join(svg),
        encoding="utf-8",
    )

    print(f"Generated: {output_path}")


# ============================================================
# GENERATE BOTH THEMES
# ============================================================

generate_svg(DARK, "contributions-dark.svg")
generate_svg(LIGHT, "contributions-light.svg")


# ============================================================
# SUMMARY
# ============================================================

print("--------------------------------------")
print("GITHUB ACTIVITY GRAPH UPDATED")
print("--------------------------------------")
print(f"Username: {USERNAME}")
print(f"Timezone: {TIMEZONE}")
print(f"Period: {START_DATE} to {TODAY}")
print(f"Total unique commits: {TOTAL}")
print(f"Today's commits: {daily.get(TODAY, 0)}")
print(f"Peak per day: {PEAK}")
print("--------------------------------------")
