"""Generate a cohesive Midnight Obsidian Bento telemetry SVG from GitHub GraphQL data."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path
from xml.sax.saxutils import escape

USERNAME = os.environ.get("GITHUB_USERNAME", "dhana123-m")
OUTPUT_PATH = Path(os.environ.get("TELEMETRY_OUTPUT", "assets/live-telemetry.svg"))
EXCLUDED_LANGS = {"Cython", "Fortran", "Procfile", "Makefile", "Shell", "Batchfile"}

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    followers { totalCount }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC, orderBy: {field: PUSHED_AT, direction: DESC}) {
      totalCount
      nodes {
        name
        stargazerCount
        forkCount
        pushedAt
        languages(first: 6, orderBy: {field: SIZE, direction: DESC}) {
          edges {
            size
            node { name color }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays { contributionCount date }
        }
      }
    }
  }
}
"""


def fetch_github_data(username: str, token: str) -> dict:
    """Query GitHub GraphQL API for user metrics and calendar data."""
    payload = json.dumps({"query": GRAPHQL_QUERY, "variables": {"login": username}}).encode("utf-8")
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": f"{username}-profile-telemetry",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "errors" in data:
        raise RuntimeError(f"GraphQL errors: {data['errors']}")
    return data["data"]["user"]


def compute_streaks(days: list[dict]) -> tuple[int, int, int]:
    """Return (active_days, current_streak, best_streak) from chronological contribution days."""
    active_days = sum(1 for d in days if d["contributionCount"] > 0)
    best_streak = 0
    running = 0
    for d in days:
        if d["contributionCount"] > 0:
            running += 1
            best_streak = max(best_streak, running)
        else:
            running = 0

    current_streak = 0
    if days:
        idx = len(days) - 1
        # Allow today to have 0 commits so far without resetting an active streak from yesterday
        if days[idx]["contributionCount"] == 0 and idx > 0:
            idx -= 1
        while idx >= 0 and days[idx]["contributionCount"] > 0:
            current_streak += 1
            idx -= 1

    return active_days, current_streak, best_streak


def compute_top_languages(repos: list[dict], limit: int = 6) -> list[tuple[str, float, str]]:
    """Compute per-repo normalized language shares so single-repo vendored files do not skew stats."""
    scores: defaultdict[str, float] = defaultdict(float)
    colors: dict[str, str] = {}

    for repo in repos:
        edges = [e for e in repo["languages"]["edges"] if e["node"]["name"] not in EXCLUDED_LANGS]
        total_bytes = sum(e["size"] for e in edges)
        if total_bytes <= 0:
            continue
        for edge in edges:
            name = edge["node"]["name"]
            scores[name] += edge["size"] / total_bytes
            colors[name] = edge["node"]["color"] or "#38BDF8"

    total_score = sum(scores.values())
    if total_score <= 0:
        return [("Python", 35.0, "#3572A5"), ("JavaScript", 35.0, "#F1E05A"), ("Java", 30.0, "#B07219")]

    ranked = sorted(scores.items(), key=lambda kv: -kv[1])[:limit]
    return [(name, round((val / total_score) * 100.0, 1), colors[name]) for name, val in ranked]


def build_velocity_chart(days: list[dict], x0: float, y0: float, width: float, height: float) -> tuple[str, int, int]:
    """Render SVG bar + area sparkline for the most recent 60 days."""
    window = days[-60:] if len(days) >= 60 else days
    if not window:
        return "", 0, 0

    counts = [d["contributionCount"] for d in window]
    total_60 = sum(counts)
    peak = max(counts) if counts else 0
    scale_max = max(peak, 4)

    n = len(window)
    step = width / max(n, 1)
    bar_w = max(step - 2.6, 2.5)
    base_y = y0 + height

    elements: list[str] = []
    # Subtle horizontal guide lines
    for frac in (0.25, 0.5, 0.75, 1.0):
        gy = base_y - frac * height
        elements.append(
            f'<line x1="{x0:.1f}" y1="{gy:.1f}" x2="{x0 + width:.1f}" y2="{gy:.1f}" '
            f'stroke="#1E293B" stroke-width="0.8" stroke-dasharray="3 4" />'
        )

    points: list[tuple[float, float]] = []
    for idx, count in enumerate(counts):
        bx = x0 + idx * step
        cx = bx + bar_w / 2.0
        bh = (count / scale_max) * (height - 8) if count > 0 else 2.0
        by = base_y - bh
        points.append((cx, by))
        fill = "#38BDF8" if count > 0 else "#1E293B"
        op = "0.28" if count > 0 else "0.45"
        elements.append(
            f'<rect x="{bx:.1f}" y="{by:.1f}" width="{bar_w:.1f}" height="{bh:.1f}" rx="2" fill="{fill}" opacity="{op}" />'
        )

    if len(points) >= 2:
        line_pts = " ".join(f"{px:.1f},{py:.1f}" for px, py in points)
        area_pts = f"{points[0][0]:.1f},{base_y:.1f} {line_pts} {points[-1][0]:.1f},{base_y:.1f}"
        elements.append(f'<polygon points="{area_pts}" fill="url(#sparkArea)" />')
        elements.append(
            f'<polyline points="{line_pts}" fill="none" stroke="#38BDF8" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" />'
        )
        # Highlight peak dot
        peak_idx = counts.index(peak)
        pkx, pky = points[peak_idx]
        if peak > 0:
            elements.append(f'<circle cx="{pkx:.1f}" cy="{pky:.1f}" r="4" fill="#0B1220" stroke="#38BDF8" stroke-width="2" />')

    return "\n    ".join(elements), total_60, peak


def render_svg(user: dict, username: str) -> str:
    """Build complete Midnight Obsidian Bento telemetry SVG."""
    repos_node = user["repositories"]
    repos = repos_node["nodes"]
    public_repos = repos_node["totalCount"]
    total_stars = sum(r["stargazerCount"] for r in repos)

    contrib = user["contributionsCollection"]
    commits_ytd = contrib["totalCommitContributions"]
    prs_ytd = contrib["totalPullRequestContributions"]
    calendar_total = contrib["contributionCalendar"]["totalContributions"]
    days = [d for w in contrib["contributionCalendar"]["weeks"] for d in w["contributionDays"]]

    active_days, current_streak, best_streak = compute_streaks(days)
    top_langs = compute_top_languages(repos, limit=6)
    top_stack_label = " · ".join(lang for lang, _, _ in top_langs[:3])
    top_stack_size = 18.5 if len(top_stack_label) <= 20 else 15.5

    chart_svg, total_60, peak_60 = build_velocity_chart(days, x0=50, y0=216, width=578, height=106)
    start_date = days[-60]["date"] if len(days) >= 60 else (days[0]["date"] if days else "")
    end_date = days[-1]["date"] if days else ""
    updated_utc = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    # Language bar segments (x=698, y=224, width=452, height=14)
    bar_x = 698.0
    bar_w = 452.0
    lang_sum_pct = sum(pct for _, pct, _ in top_langs) or 100.0
    seg_elements: list[str] = []
    cur_x = bar_x
    for idx, (_, pct, color) in enumerate(top_langs):
        seg_w = (pct / lang_sum_pct) * bar_w if idx < len(top_langs) - 1 else (bar_x + bar_w - cur_x)
        seg_elements.append(
            f'<rect x="{cur_x:.1f}" y="224" width="{max(seg_w, 2.0):.1f}" height="12" fill="{escape(color)}" />'
        )
        cur_x += seg_w

    # 2-column language legend (3 rows x 2 cols)
    legend_elements: list[str] = []
    for idx, (lang_name, pct, color) in enumerate(top_langs):
        col = idx % 2
        row = idx // 2
        lx = 698 + col * 230
        ly = 266 + row * 28
        legend_elements.append(
            f'<circle cx="{lx + 6}" cy="{ly - 4}" r="4.5" fill="{escape(color)}" />'
            f'<text x="{lx + 18}" y="{ly}" class="sans" font-size="13" font-weight="600" fill="#E2E8F0">{escape(lang_name)}</text>'
            f'<text x="{lx + 212}" y="{ly}" text-anchor="end" class="mono" font-size="12" fill="#94A3B8">{pct:.1f}%</text>'
        )

    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="380" viewBox="0 0 1200 380" role="img" aria-label="Live GitHub Telemetry for {escape(username)}">
  <defs>
    <linearGradient id="panelBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#070B14" />
      <stop offset="100%" stop-color="#0D1526" />
    </linearGradient>
    <linearGradient id="kpiBg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#0B1220" />
      <stop offset="100%" stop-color="#111C31" />
    </linearGradient>
    <linearGradient id="sparkArea" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.34" />
      <stop offset="100%" stop-color="#38BDF8" stop-opacity="0.02" />
    </linearGradient>
    <linearGradient id="topGlow" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="#38BDF8" stop-opacity="0" />
      <stop offset="50%" stop-color="#38BDF8" stop-opacity="0.85" />
      <stop offset="100%" stop-color="#818CF8" stop-opacity="0" />
    </linearGradient>
    <clipPath id="langBarClip">
      <rect x="698" y="224" width="452" height="12" rx="6" />
    </clipPath>
  </defs>
  <style>
    .sans {{ font-family: ui-sans-serif, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; }}
    .mono {{ font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, 'Liberation Mono', monospace; }}
  </style>

  <!-- Outer Frame -->
  <rect x="1" y="1" width="1198" height="378" rx="18" fill="url(#panelBg)" stroke="#1E293B" stroke-width="1.4" />
  <rect x="120" y="1" width="960" height="2" fill="url(#topGlow)" />

  <!-- Header -->
  <circle cx="34" cy="34" r="4.5" fill="#10B981" />
  <text x="48" y="38" class="mono" font-size="12" font-weight="600" letter-spacing="1.6" fill="#38BDF8">AUTOMATED GITHUB TELEMETRY  ·  @{escape(username.upper())}</text>
  <text x="1172" y="38" text-anchor="end" class="mono" font-size="11" fill="#64748B">Synced {escape(updated_utc)}</text>

  <!-- KPI Row (4 Cards) -->
  <!-- KPI 1 -->
  <rect x="28" y="58" width="272" height="90" rx="12" fill="url(#kpiBg)" stroke="#1E293B" stroke-width="1.1" />
  <text x="46" y="82" class="mono" font-size="10.5" font-weight="600" letter-spacing="1" fill="#94A3B8">ANNUAL CONTRIBUTIONS</text>
  <text x="46" y="117" class="sans" font-size="28" font-weight="800" fill="#F8FAFC">{calendar_total}</text>
  <text x="46" y="136" class="mono" font-size="11" fill="#38BDF8">{active_days} active days in 12m</text>

  <!-- KPI 2 -->
  <rect x="318" y="58" width="272" height="90" rx="12" fill="url(#kpiBg)" stroke="#1E293B" stroke-width="1.1" />
  <text x="336" y="82" class="mono" font-size="10.5" font-weight="600" letter-spacing="1" fill="#94A3B8">CONTRIBUTION STREAK</text>
  <text x="336" y="117" class="sans" font-size="28" font-weight="800" fill="#F8FAFC">{current_streak}d <tspan font-size="14" font-weight="500" fill="#94A3B8">current</tspan></text>
  <text x="336" y="136" class="mono" font-size="11" fill="#818CF8">Best streak: {best_streak} days</text>

  <!-- KPI 3 -->
  <rect x="608" y="58" width="272" height="90" rx="12" fill="url(#kpiBg)" stroke="#1E293B" stroke-width="1.1" />
  <text x="626" y="82" class="mono" font-size="10.5" font-weight="600" letter-spacing="1" fill="#94A3B8">PUBLIC REPOSITORIES</text>
  <text x="626" y="117" class="sans" font-size="28" font-weight="800" fill="#F8FAFC">{public_repos}</text>
  <text x="626" y="136" class="mono" font-size="11" fill="#34D399">{commits_ytd} commits · {prs_ytd} PRs · {total_stars} stars</text>

  <!-- KPI 4 -->
  <rect x="898" y="58" width="274" height="90" rx="12" fill="url(#kpiBg)" stroke="#1E293B" stroke-width="1.1" />
  <text x="916" y="82" class="mono" font-size="10.5" font-weight="600" letter-spacing="1" fill="#94A3B8">TOP REPO FOOTPRINT</text>
  <text x="916" y="115" class="sans" font-size="{top_stack_size}" font-weight="700" fill="#F8FAFC">{escape(top_stack_label)}</text>
  <text x="916" y="136" class="mono" font-size="11" fill="#FBBF24">Normalized across {len(repos)} repos</text>

  <!-- Bottom Left: 60-Day Activity Sparkline -->
  <rect x="28" y="166" width="626" height="190" rx="12" fill="#09101D" stroke="#1E293B" stroke-width="1.1" />
  <text x="50" y="194" class="sans" font-size="14.5" font-weight="700" fill="#F8FAFC">60-Day Activity Velocity</text>
  <text x="632" y="194" text-anchor="end" class="mono" font-size="11" fill="#38BDF8">{total_60} contributions · Peak {peak_60}/day</text>
  {chart_svg}
  <text x="50" y="344" class="mono" font-size="10" fill="#64748B">{escape(start_date)}</text>
  <text x="632" y="344" text-anchor="end" class="mono" font-size="10" fill="#64748B">{escape(end_date)}</text>

  <!-- Bottom Right: Language Distribution -->
  <rect x="674" y="166" width="498" height="190" rx="12" fill="#09101D" stroke="#1E293B" stroke-width="1.1" />
  <text x="698" y="194" class="sans" font-size="14.5" font-weight="700" fill="#F8FAFC">Language Distribution</text>
  <text x="1150" y="194" text-anchor="end" class="mono" font-size="11" fill="#64748B">Weighted by repo</text>
  <rect x="698" y="224" width="452" height="12" rx="6" fill="#1E293B" />
  <g clip-path="url(#langBarClip)">
    {"".join(seg_elements)}
  </g>
  {"".join(legend_elements)}
</svg>
"""
    ET.fromstring(svg)
    return svg


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        print("Error: GITHUB_TOKEN or GH_TOKEN environment variable is required.", file=sys.stderr)
        return 1

    user_data = fetch_github_data(USERNAME, token)
    svg = render_svg(user_data, USERNAME)
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(svg, encoding="utf-8")
    print(f"Generated {OUTPUT_PATH} ({len(svg)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
