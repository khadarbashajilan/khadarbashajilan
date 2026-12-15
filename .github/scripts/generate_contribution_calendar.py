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
HISTORY_START = dt.date(2008, 1, 1)

SINCE = dt.datetime.combine(
    HISTORY_START,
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
    "text": "#c9d1d9",
    "muted": "#8b949e",
    "divider": "#30363d",
}

LIGHT = {
    "bg": "#ffffff",
    "line": "#0969da",
    "point": "#0969da",
    "text": "#24292f",
    "muted": "#57606a",
    "divider": "#d0d7de",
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
                next_url = (
                    link.split(";")[0]
                    .strip()
                    .strip("<>")
                )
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

    for repo in paginate(
        f"/users/{USERNAME}/repos",
        {"type": "owner"},
    ):
        repositories[repo["id"]] = repo

    return list(repositories.values())


# ============================================================
# FETCH COMMITS FROM ALL BRANCHES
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

                    if sha in seen_commits:
                        continue

                    author = commit.get("author") or {}

                    if (
                        author.get("login", "").lower()
                        != USERNAME.lower()
                    ):
                        continue

                    timestamp = (
                        commit["commit"]["author"]["date"]
                    )

                    date = dt.datetime.fromisoformat(
                        timestamp.replace("Z", "+00:00")
                    ).astimezone(TIMEZONE).date()

                    if HISTORY_START <= date <= TODAY:

                        seen_commits.add(sha)
                        daily[date] += 1

        except urllib.error.HTTPError as error:

            if error.code == 409:
                print(f"Skipping empty repository: {name}")
                continue

            raise RuntimeError(
                f"Unable to scan {name}: HTTP {error.code}"
            ) from error

    print(f"Branches scanned: {scanned_branches}")
    print(f"Unique commits: {len(seen_commits)}")

    return daily


# ============================================================
# PREPARE 31-DAY GRAPH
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
# SMOOTH GRAPH CURVE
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
# CONTRIBUTION GRAPH SVG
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
# CALCULATE ALL-BRANCH STREAKS
# ============================================================

def calculate_streaks(daily):

    active_days = sorted(
        date for date, count in daily.items()
        if count > 0 and date <= TODAY
    )

    total_commits = sum(daily.values())

    longest = 0
    running = 0
    previous = None

    longest_start = None
    longest_end = None
    running_start = None

    for date in active_days:

        if previous and date == previous + dt.timedelta(days=1):
            running += 1
        else:
            running = 1
            running_start = date

        if running > longest:
            longest = running
            longest_start = running_start
            longest_end = date

        previous = date

    # Today does not break the streak until the day ends.
    cursor = TODAY

    if daily.get(cursor, 0) == 0:
        cursor -= dt.timedelta(days=1)

    current_end = cursor
    current = 0

    while daily.get(cursor, 0) > 0:
        current += 1
        cursor -= dt.timedelta(days=1)

    current_start = (
        cursor + dt.timedelta(days=1)
        if current > 0
        else None
    )

    return {
        "total": total_commits,
        "current": current,
        "longest": longest,
        "first_commit": (
            active_days[0] if active_days else None
        ),
        "current_start": current_start,
        "current_end": current_end if current else None,
        "longest_start": longest_start,
        "longest_end": longest_end,
    }


def format_range(start, end):

    if not start or not end:
        return "No active streak"

    if start == end:
        return start.strftime("%b %d, %Y")

    if start.year == end.year:
        return (
            f"{start.strftime('%b %d')} - "
            f"{end.strftime('%b %d, %Y')}"
        )

    return (
        f"{start.strftime('%b %d, %Y')} - "
        f"{end.strftime('%b %d, %Y')}"
    )


# ============================================================
# CUSTOM STREAK CARD SVG
# ============================================================

def generate_streak_card(theme, filename):

    stats = calculate_streaks(daily)

    total = stats["total"]
    current = stats["current"]
    longest = stats["longest"]

    bg = theme["bg"]
    text = theme["text"]
    muted = theme["muted"]
    accent = theme["line"]
    divider = theme["divider"]

    first_commit = stats["first_commit"]

    total_range = (
        f"{first_commit.strftime('%b %d, %Y')} - Present"
        if first_commit
        else "No commits"
    )

    current_range = format_range(
        stats["current_start"],
        stats["current_end"],
    )

    longest_range = format_range(
        stats["longest_start"],
        stats["longest_end"],
    )

    svg = f"""
<svg xmlns="http://www.w3.org/2000/svg"
     width="495" height="180"
     viewBox="0 0 495 180"
     role="img">

    <title>All-branch commit streak</title>

    <desc>
        Total commits: {total}.
        Current streak: {current} days.
        Longest streak: {longest} days.
        Timezone: Asia/Kolkata.
    </desc>

    <rect width="495" height="180"
          rx="12" fill="{bg}"/>

    <g font-family="Arial, Helvetica, sans-serif"
       text-anchor="middle">

        <line x1="165" y1="30"
              x2="165" y2="150"
              stroke="{divider}"/>

        <line x1="330" y1="30"
              x2="330" y2="150"
              stroke="{divider}"/>

        <!-- Total commits -->

        <text x="82.5" y="75"
              font-size="28"
              font-weight="700"
              fill="{text}">
            {total:,}
        </text>

        <text x="82.5" y="102"
              font-size="13"
              fill="{muted}">
            Total Commits
        </text>

        <text x="82.5" y="124"
              font-size="9"
              fill="{muted}">
            {html.escape(total_range)}
        </text>

        <!-- Current streak -->

        <circle cx="247.5" cy="68"
                r="37"
                fill="none"
                stroke="{accent}"
                stroke-width="3"/>

        <text x="247.5" y="78"
              font-size="30"
              font-weight="700"
              fill="{text}">
            {current}
        </text>

        <text x="247.5" y="125"
              font-size="14"
              font-weight="600"
              fill="{accent}">
            Current Streak
        </text>

        <text x="247.5" y="145"
              font-size="9"
              fill="{muted}">
            {html.escape(current_range)}
        </text>

        <!-- Longest streak -->

        <text x="412.5" y="75"
              font-size="28"
              font-weight="700"
              fill="{text}">
            {longest}
        </text>

        <text x="412.5" y="102"
              font-size="13"
              fill="{muted}">
            Longest Streak
        </text>

        <text x="412.5" y="124"
              font-size="9"
              fill="{muted}">
            {html.escape(longest_range)}
        </text>

    </g>

</svg>
"""

    output_path = OUTPUT / filename

    output_path.write_text(
        svg.strip(),
        encoding="utf-8",
    )

    print(f"Generated: {output_path}")


# ============================================================
# GENERATE ALL FOUR CARDS
# ============================================================

generate_svg(
    DARK,
    "contributions-dark.svg",
)

generate_svg(
    LIGHT,
    "contributions-light.svg",
)

generate_streak_card(
    DARK,
    "streak-dark.svg",
)

generate_streak_card(
    LIGHT,
    "streak.svg",
)


# ============================================================
# SUMMARY
# ============================================================

stats = calculate_streaks(daily)

print("--------------------------------------")
print("GITHUB ACTIVITY AND STREAK UPDATED")
print("--------------------------------------")
print(f"Username: {USERNAME}")
print(f"Timezone: {TIMEZONE}")
print(f"Graph period: {START_DATE} to {TODAY}")
print(f"Last 31 days: {TOTAL} commits")
print(f"Today's commits: {daily.get(TODAY, 0)}")
print(f"Peak per day: {PEAK}")
print(f"Total commits: {stats['total']}")
print(f"Current streak: {stats['current']} days")
print(f"Longest streak: {stats['longest']} days")
print("--------------------------------------")
