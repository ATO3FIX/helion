"""HELION automatic application update checker against GitHub Releases."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from . import __version__

GITHUB_REPO = "ATO3FIX/helion"
RELEASES_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
TAGS_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/tags?per_page=10"
RELEASES_PAGE_URL = f"https://github.com/{GITHUB_REPO}/releases"
REQUEST_TIMEOUT_SEC = 5.0

_SEMVER_RE = re.compile(r"^[vV]?(\d+)(?:\.(\d+))?(?:\.(\d+))?")


def parse_version(raw: Optional[str]) -> Optional[Tuple[int, int, int]]:
    """Parse a tag or version string like 'v3.1.0' or '3.1' into a 3-tuple."""
    if not raw:
        return None
    m = _SEMVER_RE.match(str(raw).strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0))


def _normalize_version(raw: Optional[str]) -> Optional[str]:
    parsed = parse_version(raw)
    if parsed is None:
        return None
    return f"{parsed[0]}.{parsed[1]}.{parsed[2]}"


def _fetch_json(url: str, user_agent: str, timeout: float = REQUEST_TIMEOUT_SEC) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": user_agent,
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def _compare_versions(current_ver: str, latest_ver: str) -> Tuple[str, bool]:
    cur_t = parse_version(current_ver) or (0, 0, 0)
    lat_t = parse_version(latest_ver)
    if lat_t is None:
        return "offline", False
    if lat_t > cur_t:
        return "update_available", True
    if lat_t < cur_t:
        return "dev_ahead", False
    return "up_to_date", False


class AppUpdateChecker:
    """Checks GitHub Releases (with tag fallback) for newer official HELION builds."""

    def __init__(self, current_version: Optional[str] = None, repo: str = GITHUB_REPO) -> None:
        self.current_version = _normalize_version(current_version or __version__) or str(current_version or __version__)
        self.repo = repo
        self.releases_api_url = f"https://api.github.com/repos/{repo}/releases/latest"
        self.tags_api_url = f"https://api.github.com/repos/{repo}/tags?per_page=10"
        self.releases_page_url = f"https://github.com/{repo}/releases"
        self.user_agent = f"HELION-Updater/{self.current_version}"

    def _base_payload(self) -> Dict[str, Any]:
        return {
            "current_version": self.current_version,
            "latest_version": None,
            "update_available": False,
            "status": "offline",
            "release_name": None,
            "release_notes": None,
            "release_url": self.releases_page_url,
            "checked_at": round(time.time(), 1),
            "error": None,
        }

    def check_for_updates(self, timeout: float = REQUEST_TIMEOUT_SEC) -> Dict[str, Any]:
        result = self._base_payload()
        try:
            data = _fetch_json(self.releases_api_url, self.user_agent, timeout=timeout)
            if isinstance(data, dict) and data.get("tag_name"):
                latest_raw = str(data["tag_name"])
                latest_norm = _normalize_version(latest_raw) or latest_raw.lstrip("vV")
                status, update_avail = _compare_versions(self.current_version, latest_norm)
                body = str(data.get("body") or "").strip()
                if len(body) > 1200:
                    body = body[:1197].rstrip() + "..."
                url = str(data.get("html_url") or self.releases_page_url)
                if not url.startswith("https://"):
                    url = self.releases_page_url
                result.update(
                    {
                        "latest_version": latest_norm,
                        "update_available": update_avail,
                        "status": status,
                        "release_name": str(data.get("name") or latest_raw),
                        "release_notes": body or None,
                        "release_url": url,
                        "error": None,
                    }
                )
                return result
        except urllib.error.HTTPError as exc:
            # 404 means no published GitHub Release yet — try tags fallback below.
            if exc.code != 404:
                result["error"] = f"GitHub API HTTP {exc.code}"
                return result
        except Exception as exc:
            result["error"] = str(exc) or "Network unavailable"
            return result

        # Fallback: inspect repository tags
        try:
            tags = _fetch_json(self.tags_api_url, self.user_agent, timeout=timeout)
            if isinstance(tags, list) and tags:
                parsed_tags: List[Tuple[Tuple[int, int, int], str]] = []
                for entry in tags:
                    if not isinstance(entry, dict):
                        continue
                    tname = str(entry.get("name") or "").strip()
                    pt = parse_version(tname)
                    if pt is not None:
                        parsed_tags.append((pt, tname))
                if parsed_tags:
                    parsed_tags.sort(key=lambda item: item[0], reverse=True)
                    _, best_tag = parsed_tags[0]
                    latest_norm = _normalize_version(best_tag) or best_tag.lstrip("vV")
                    status, update_avail = _compare_versions(self.current_version, latest_norm)
                    result.update(
                        {
                            "latest_version": latest_norm,
                            "update_available": update_avail,
                            "status": status,
                            "release_name": best_tag,
                            "release_notes": None,
                            "release_url": f"https://github.com/{self.repo}/releases/tag/{best_tag}",
                            "error": None,
                        }
                    )
                    return result
            # No releases or tags yet — treat as up to date cleanly
            result.update(
                {
                    "latest_version": self.current_version,
                    "update_available": False,
                    "status": "up_to_date",
                    "release_name": f"v{self.current_version}",
                    "release_notes": None,
                    "release_url": self.releases_page_url,
                    "error": None,
                }
            )
            return result
        except Exception as exc:
            result["error"] = str(exc) or "Network unavailable"
            return result
