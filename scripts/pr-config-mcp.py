#!/usr/bin/env python3
"""Zero-dependency stdio MCP App server for Swift PR Auto-Reviewer live settings.

Implements JSON-RPC 2.0 over newline-delimited stdio and serves the single-file
interactive HTML view (ui://swift-pr-reviewer/settings.html) for Antigravity App,
with plain-text fallbacks for CLI/non-UI MCP clients.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
UI_HTML_PATH = SCRIPTS_DIR / "pr-config-ui.html"
PLUGIN_JSON_PATH = SCRIPTS_DIR.parent / "plugin.json"
UI_RESOURCE_URI = "ui://swift-pr-reviewer/settings.html"
UI_MIME_TYPE = "text/html;profile=mcp-app"
SUPPORTED_PROTOCOL_VERSION = "2025-11-25"


def _load_script(name: str, filename: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / filename)
    if not spec or not spec.loader:
        raise RuntimeError(f"Could not load {filename}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _plugin_version() -> str:
    try:
        return str(json.loads(PLUGIN_JSON_PATH.read_text(encoding="utf-8"))["version"])
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown"


pr_config = _load_script("pr_config", "pr-config.py")
plugin_update = _load_script("plugin_update", "plugin_update.py")

# plugin.json changes on disk during an update, but this process keeps running the code it started with.
RUNNING_VERSION = _plugin_version()

_UI_META_PANEL = {
    "ui": {
        "resourceUri": UI_RESOURCE_URI,
        "visibility": ["model", "app"],
    },
    "com.google.antigravity/ui": {
        "entrypoints": [
            {
                "type": "aux_pane",
                "title": "PR Reviewer Settings",
                "tabKey": "resourceUri",
            },
            {
                "type": "global",
                "title": "Swift PR Reviewer Settings",
            },
        ]
    },
}

_APP_AND_MODEL_META = {
    "ui": {
        "visibility": ["model", "app"],
    }
}

# Tools that change something are for the panel's buttons. In chat, use the swift-pr-config skill.
_APP_ONLY_META = {
    "ui": {
        "visibility": ["app"],
    }
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "open_settings",
        "description": "Open the interactive Swift PR Auto-Reviewer settings panel (or return a plain-text snapshot).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "_meta": _UI_META_PANEL,
    },
    {
        "name": "get_settings",
        "description": "Read effective Swift PR Auto-Reviewer settings (WEBHOOK_URL masked) and tracked PR state.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "_meta": _APP_AND_MODEL_META,
    },
    {
        "name": "get_dashboard_snapshot",
        "description": "Read effective settings and dashboard PR entries for the interactive panel.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "update_settings",
        "description": "Validate and save one or more live setting overrides to config.env (mode 600).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "updates": {
                    "type": "object",
                    "description": "Map of setting keys to new values (e.g. REVIEW_MODE, NOTIFY_CHANNEL, INCLUDE_DRAFTS).",
                    "additionalProperties": {"type": ["string", "number", "boolean"]},
                }
            },
            "required": ["updates"],
            "additionalProperties": False,
        },
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "unset_settings",
        "description": "Remove one or more setting overrides from config.env so config.json or defaults apply.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "keys": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "required": ["keys"],
            "additionalProperties": False,
        },
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "reset_pr_state",
        "description": "Forget the last review of a tracked PR so the next run reviews it again.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pr_key": {"type": "string", "description": "PR key in owner/repo#number format."}
            },
            "required": ["pr_key"],
            "additionalProperties": False,
        },
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "scan_open_prs",
        "description": "Scan GitHub via gh for all open PRs across WATCHED_REPOS and cache them for the dashboard.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "run_now",
        "description": "Start (or queue) an immediate poll of watched repos, bypassing pause or schedule once.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "review_pr_now",
        "description": "Reset a tracked PR and start (or queue) an immediate re-review for that PR.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "pr_key": {"type": "string", "description": "PR key in owner/repo#number format."}
            },
            "required": ["pr_key"],
            "additionalProperties": False,
        },
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "send_test_notification",
        "description": "Send a test notification using current NOTIFY_CHANNEL and WEBHOOK_URL settings.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "repo": {"type": "string", "description": "Optional repository from WATCHED_REPOS."}
            },
            "additionalProperties": False,
        },
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "list_releases",
        "description": "List this plugin's published releases and the installed version.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "_meta": _APP_ONLY_META,
    },
    {
        "name": "install_release",
        "description": "Update this plugin to its newest release, or install one published release and stay on it.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "version": {"type": "string", "description": "Release number. Leave out for the newest release."},
                "confirmed": {"type": "boolean", "description": "Install a release that has no release dropdown."},
            },
            "additionalProperties": False,
        },
        "_meta": _APP_ONLY_META,
    },
]


def _tool_result(text: str, structured: dict[str, Any] | None = None, *, is_error: bool = False) -> dict[str, Any]:
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "isError": is_error,
    }
    if structured is not None:
        result["structuredContent"] = structured
    return result


def _config_dir() -> Path:
    return pr_config.notify.CONFIG_ENV_PATH.parent


def handle_tool_call(name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
    args = arguments if isinstance(arguments, dict) else {}
    try:
        if name in ("open_settings", "get_settings"):
            snap = pr_config.get_snapshot(include_remote_text=False)
            return _tool_result(pr_config.format_snapshot_text(snap), snap)

        if name == "get_dashboard_snapshot":
            snap = pr_config.get_snapshot()
            return _tool_result(pr_config.format_snapshot_text(snap), snap)

        if name == "update_settings":
            updates = args.get("updates")
            if not isinstance(updates, dict):
                raise ValueError("'updates' must be an object.")
            saved = pr_config.apply_updates(updates)
            snap = pr_config.get_snapshot()
            snap["updated"] = sorted(saved.keys())
            overridden = pr_config.overridden_keys(list(saved), snap["sources"])
            headline = f"Saved settings: {', '.join(sorted(saved.keys()))}"
            if overridden:
                snap["warning"] = pr_config.overridden_message(overridden, snap["sources"])
                headline += f"\n{snap['warning']}"
            msg = f"{headline}\n\n{pr_config.format_snapshot_text(snap)}"
            return _tool_result(msg, snap)

        if name == "unset_settings":
            keys = args.get("keys")
            if not isinstance(keys, list):
                raise ValueError("'keys' must be an array of strings.")
            removed = pr_config.unset_settings([str(k) for k in keys])
            snap = pr_config.get_snapshot()
            snap["unset"] = removed
            msg = f"Removed override(s): {', '.join(removed)}\n\n{pr_config.format_snapshot_text(snap)}"
            return _tool_result(msg, snap)

        if name == "reset_pr_state":
            pr_key = str(args.get("pr_key", "")).strip()
            was_reset = pr_config.reset_pr_state(pr_key)
            snap = pr_config.get_snapshot()
            snap["reset_pr"] = {"pr_key": pr_key, "reset": was_reset}
            label = f"Reset {pr_key}. The next run reviews it again." if was_reset else f"{pr_key} was not in state.json."
            return _tool_result(f"{label}\n\n{pr_config.format_snapshot_text(snap)}", snap, is_error=not was_reset)

        if name == "scan_open_prs":
            res = pr_config.scan_open_prs()
            snap = pr_config.get_snapshot()
            snap["scan_open_prs"] = {
                "count": len(res.get("prs") or []),
                "errors": res.get("errors") or [],
                "scanned_at": res.get("scanned_at", 0),
            }
            count = len(res.get("prs") or [])
            err_count = len(res.get("errors") or [])
            headline = f"Found {count} open PR(s) across watched repos."
            if err_count:
                headline += f" ({err_count} repo error(s).)"
            return _tool_result(f"{headline}\n\n{pr_config.format_snapshot_text(snap)}", snap)

        if name == "run_now":
            res = pr_config.trigger_run_now()
            snap = pr_config.get_snapshot()
            snap["run_now"] = res
            return _tool_result(f"{res['message']}\n\n{pr_config.format_snapshot_text(snap)}", snap)

        if name == "review_pr_now":
            pr_key = str(args.get("pr_key", "")).strip()
            res = pr_config.trigger_run_now(pr_key)
            snap = pr_config.get_snapshot()
            snap["review_pr_now"] = res
            return _tool_result(f"{res['message']}\n\n{pr_config.format_snapshot_text(snap)}", snap)

        if name == "send_test_notification":
            repo = str(args.get("repo", "")).strip()
            res = pr_config.send_test_notification(repo)
            ok = bool(res.get("ok"))
            summary = f"Test notification ({res['repo']}): {res['channels']}"
            return _tool_result(summary, res, is_error=not ok)

        if name == "list_releases":
            info = plugin_update.get_release_info(_config_dir())
            info["running"] = RUNNING_VERSION
            return _tool_result(f"Installed: {info['installed']}. Releases: {', '.join(info['versions'])}", info)

        if name == "install_release":
            pr_config._require_interactive()
            version = args.get("version", "")
            if not isinstance(version, str):
                raise ValueError("'version' must be a string.")
            res = plugin_update.install(
                version,
                confirmed=args.get("confirmed") is True,
                watch_prs=pr_config.watch_prs,
                state_dir=pr_config.notify.resolve_state_dir(),
                config_dir=_config_dir(),
            )
            return _tool_result(f"{res['version']}: {res['status'].replace('_', ' ')}", res)

        return _tool_result(f"Unknown tool: {name}", is_error=True)
    except (ValueError, RuntimeError, OSError) as exc:
        return _tool_result(str(exc), is_error=True)


def handle_request(msg: dict[str, Any]) -> dict[str, Any] | None:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    # Notifications have no id and expect no reply.
    if msg_id is None:
        return None

    if method == "initialize":
        client_version = params.get("protocolVersion")
        version = client_version if isinstance(client_version, str) and client_version else SUPPORTED_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": version,
                "capabilities": {
                    "tools": {},
                    "resources": {},
                    "extensions": {
                        "io.modelcontextprotocol/ui": {
                            "mimeTypes": [UI_MIME_TYPE],
                        }
                    },
                },
                "serverInfo": {
                    "name": "swift-pr-reviewer-settings",
                    "version": _plugin_version(),
                },
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "resources": [
                    {
                        "uri": UI_RESOURCE_URI,
                        "name": "Swift PR Auto-Reviewer Settings",
                        "description": "Interactive panel for updating live reviewer settings without disabling the plugin.",
                        "mimeType": UI_MIME_TYPE,
                        "_meta": {"ui": {"prefersBorder": True}},
                    }
                ]
            },
        }

    if method == "resources/read":
        uri = params.get("uri")
        if uri != UI_RESOURCE_URI:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32002, "message": f"Resource not found: {uri}"},
            }
        html = UI_HTML_PATH.read_text(encoding="utf-8").replace("__PLUGIN_VERSION__", _plugin_version())
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "contents": [
                    {
                        "uri": UI_RESOURCE_URI,
                        "mimeType": UI_MIME_TYPE,
                        "text": html,
                        "_meta": {"ui": {"prefersBorder": True}},
                    }
                ]
            },
        }

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        tool_name = str(params.get("name", ""))
        tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        return {"jsonrpc": "2.0", "id": msg_id, "result": handle_tool_call(tool_name, tool_args)}

    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(msg, dict):
            continue
        reply = handle_request(msg)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
