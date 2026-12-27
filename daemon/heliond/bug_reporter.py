"""Privacy-preserving bug report collector & optional opaque HTTPS relay submitter.

Never embeds or exposes the maintainer's personal email address in source code or UI.
Supports an opaque HTTPS relay endpoint (e.g. Formspree / Web3Forms / Cloudflare Worker)
configured via HELION_BUG_RELAY_URL or packaging/bug-relay.json, with automatic fallback
to a pre-filled GitHub Issue link and copyable anonymized diagnostics.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from . import __version__

GITHUB_ISSUES_NEW_URL = "https://github.com/ATO3FIX/helion/issues/new"
RELAY_CONFIG_PATHS = (
    Path("/opt/helion/packaging/bug-relay.json"),
    Path(__file__).resolve().parent.parent.parent / "packaging" / "bug-relay.json",
)
REQUEST_TIMEOUT_SEC = 8.0
_HOME_SCRUB_RE = re.compile(r"/home/[^/\s'\"]+")


def _scrub(text: str) -> str:
    return _HOME_SCRUB_RE.sub("/home/<user>", str(text or ""))


def get_relay_endpoint() -> Optional[str]:
    """Return configured opaque https:// bug relay endpoint, or None if not configured."""
    env_url = str(os.environ.get("HELION_BUG_RELAY_URL") or "").strip()
    if env_url.startswith("https://"):
        return env_url
    for cfg_path in RELAY_CONFIG_PATHS:
        if not cfg_path.is_file():
            continue
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                ep = str(data.get("endpoint") or "").strip()
                if ep.startswith("https://"):
                    return ep
        except (OSError, json.JSONDecodeError):
            continue
    return None


def collect_anonymized_diagnostics(controller: Any) -> Dict[str, Any]:
    """Collect minimal anonymized system metadata (no hostname, serials, IPs, or username)."""
    tel = controller.get_telemetry() if controller is not None else {}
    sys_info = tel.get("system") or {}
    drv_info = tel.get("driver") or {}
    cpu_info = tel.get("cpu") or {}
    gpu_info = tel.get("gpu") or {}
    dgpu = gpu_info.get("dgpu") or {}
    igpu = gpu_info.get("igpu") or {}

    return {
        "helion_version": __version__,
        "os_name": _scrub(sys_info.get("os_name") or "Linux"),
        "kernel": _scrub(sys_info.get("kernel") or "unknown"),
        "product_name": _scrub(sys_info.get("product_name") or "unknown"),
        "board_name": _scrub(sys_info.get("board_name") or "unknown"),
        "bios_version": _scrub(sys_info.get("bios_version") or "unknown"),
        "cpu_model": _scrub(cpu_info.get("model") or "unknown"),
        "cpu_vendor": _scrub(cpu_info.get("vendor") or "unknown"),
        "igpu_driver": _scrub(igpu.get("driver") or "unknown"),
        "dgpu_name": _scrub(dgpu.get("name") or "unknown"),
        "dgpu_driver": _scrub(dgpu.get("driver") or "unknown"),
        "dgpu_runtime_status": _scrub(dgpu.get("runtime_status") or "unknown"),
        "ec_backend": _scrub(drv_info.get("backend") or "none"),
        "ec_version": _scrub(drv_info.get("version") or "none"),
        "secure_boot": _scrub(drv_info.get("secure_boot") or "unknown"),
    }


def format_diagnostics_text(diag: Dict[str, Any]) -> str:
    lines = [
        f"HELION Version: {diag.get('helion_version')}",
        f"OS / Kernel: {diag.get('os_name')} / {diag.get('kernel')}",
        f"Laptop / Board / BIOS: {diag.get('product_name')} / {diag.get('board_name')} / {diag.get('bios_version')}",
        f"CPU: {diag.get('cpu_model')} ({diag.get('cpu_vendor')})",
        f"iGPU Driver: {diag.get('igpu_driver')}",
        f"dGPU: {diag.get('dgpu_name')} ({diag.get('dgpu_driver')}, state={diag.get('dgpu_runtime_status')})",
        f"EC Backend: {diag.get('ec_backend')} ({diag.get('ec_version')})",
        f"Secure Boot: {diag.get('secure_boot')}",
    ]
    return "\n".join(lines)


def get_bug_report_preview(controller: Any) -> Dict[str, Any]:
    diag = collect_anonymized_diagnostics(controller)
    endpoint = get_relay_endpoint()
    return {
        "relay_configured": bool(endpoint),
        "diagnostics": diag,
        "diagnostic_text": format_diagnostics_text(diag),
        "github_issues_url": GITHUB_ISSUES_NEW_URL,
    }


def submit_bug_report(
    *,
    title: str,
    category: str = "bug",
    description: str,
    contact: str = "",
    attach_diagnostics: bool = True,
    controller: Any = None,
) -> Dict[str, Any]:
    clean_title = _scrub(str(title or "").strip())[:120]
    clean_cat = _scrub(str(category or "bug").strip().lower())[:40]
    clean_desc = _scrub(str(description or "").strip())[:4000]
    clean_contact = _scrub(str(contact or "").strip())[:160]

    if not clean_title:
        return {"sent": False, "mode": "validation_error", "error": "Please enter a short bug title."}
    if not clean_desc:
        return {"sent": False, "mode": "validation_error", "error": "Please describe what happened."}

    diag = collect_anonymized_diagnostics(controller) if attach_diagnostics else {}
    diag_text = format_diagnostics_text(diag) if attach_diagnostics else "(diagnostics omitted by user)"

    endpoint = get_relay_endpoint()
    if endpoint:
        payload = {
            "_subject": f"[HELION v{__version__} {clean_cat.upper()}] {clean_title}",
            "category": clean_cat,
            "title": clean_title,
            "description": clean_desc,
            "reporter_contact": clean_contact or "(not provided)",
            "diagnostics": diag_text,
            "helion_version": __version__,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "User-Agent": f"HELION-BugReporter/{__version__}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
                if 200 <= resp.status < 300:
                    return {
                        "sent": True,
                        "mode": "relay",
                        "message": "Bug report sent privately to ATO3FIX. Thank you!",
                        "diagnostic_text": diag_text,
                    }
                return {
                    "sent": False,
                    "mode": "relay_error",
                    "error": f"Relay returned HTTP {resp.status}. You can still copy diagnostics or open a GitHub Issue.",
                    "diagnostic_text": diag_text,
                }
        except urllib.error.HTTPError as exc:
            return {
                "sent": False,
                "mode": "relay_error",
                "error": f"Relay HTTP {exc.code}. You can copy diagnostics or submit via GitHub Issue.",
                "diagnostic_text": diag_text,
            }
        except Exception as exc:
            return {
                "sent": False,
                "mode": "relay_error",
                "error": f"Network error sending bug report: {exc}",
                "diagnostic_text": diag_text,
            }

    # No relay endpoint configured yet — return pre-filled GitHub Issue URL + copyable diagnostics
    issue_body = (
        f"### Category\n{clean_cat}\n\n"
        f"### Description\n{clean_desc}\n\n"
        f"### System Diagnostics\n```text\n{diag_text}\n```\n"
    )
    if clean_contact:
        issue_body += f"\n### Contact\n{clean_contact}\n"
    q = urllib.parse.urlencode(
        {
            "title": f"[{clean_cat.upper()}] {clean_title}",
            "body": issue_body[:3500],
        }
    )
    return {
        "sent": False,
        "mode": "github_fallback",
        "issue_url": f"{GITHUB_ISSUES_NEW_URL}?{q}",
        "diagnostic_text": diag_text,
        "message": "Private email relay isn't configured yet — copy your anonymized diagnostics or open a pre-filled GitHub Issue.",
    }
