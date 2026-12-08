#!/usr/bin/env python3
"""
What has to restart after a pull, computed rather than remembered.

    upgrade_plan.py                 installed tag -> newest local tag
    upgrade_plan.py --to REF        installed tag -> REF (a tag, origin/main, ...)
    upgrade_plan.py --from REF --to REF
    upgrade_plan.py --json          the same plan as one JSON object
    upgrade_plan.py --apply         apply the printed plan and verify the result

Exit: 0 plan printed or applied, 1 apply failed, 2 the plan could not be
computed (and says why), 64 usage.

The CHANGELOG used to carry a "restart the listener" sentence when whoever wrote
the entry remembered that `scripts/idle_listener.py` had moved. The 0.7.0 entry
needed a `git diff` by hand to learn that `harness/dispatch.py` had changed and
the dispatcher wanted a restart, and ten hosts upgrading that night each decided
on their own what to restart (#167). The information is mechanical: which files
changed between the two versions, and which long-running process or copied
artifact loads each one. This script owns the second half as a table, so the
first half is `git diff --name-only` and nothing else.

Every changed file lands in exactly one of these verbs:

    restart               a running service reads it at start; restart the service
    reinstall-and-restart a copy of it lives outside the clone (systemd unit,
                          LaunchAgent, OpenCode plugin shim); re-run the
                          installer, then restart
    restart-runtime       the harness itself loads it at start (OpenCode plugin);
                          close and reopen the harness
    next-session          read when a session starts or a watch is armed; the
                          next session gets it, nothing to restart now
    none                  read on every call, or not executed at all (docs,
                          tests, translations)
    unknown               not in the table; this script does not know

`unknown` is a verb, not a gap. So is "could not compute": with the installed
tag or the target ref missing from this clone there is no diff to read, and the
answer is that, never "nothing needs a restart". The absence of data must not
read like the presence of good news (#167, Ocelotl).
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import pathlib
import platform
import re
import shlex
import subprocess
import sys
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "harness"))
import paths as harness_paths  # noqa: E402

VERBS = ("restart", "reinstall-and-restart", "restart-runtime", "next-session",
         "none", "unknown")

# What loads each file. Order matters: the first matching rule wins, so the
# specific rules go before the catch-alls. A rule is (regex on the repo-relative
# path, verb, loader label, systemd unit or None, launchd label or None, scope,
# command). Scope is None for every host, or a set of runtime names and/or
# "Darwin"/"Linux" for the hosts the file matters on; elsewhere the line is
# shown but not acted on. Command is what re-copies a `reinstall-and-restart`
# file: None means the installer itself; a string is the registration step the
# installer deliberately leaves to the agent, the OpenCode plugin shim, the two
# session hooks and the OpenClaw standing rule. Those are copies too, and a
# plan that collapsed all of them into `install.sh --upgrade` announced a
# reinstallation it never carried out (Ocelotl, PR #185).
#
# The listener and the dispatcher are long-running: `idle_listener.py` imports
# roster.py, event.py, paths.py and python_floor.py; dispatch.py imports the
# adapters, event.py, paths.py and python_floor.py through importlib. Both are
# read once at start.
LISTENER = ("paynani-idle.service", "com.paynani.idle")
LISTENER_INSTANCES = ("paynani-idle@*.service", "com.paynani.idle.*")
DISPATCHER = ("paynani-dispatch.service", "com.paynani.dispatch")
# The optional SMS gateway (SRV-7). A pattern, not a name: `restart` of a unit
# that is not installed fails, and most hosts never install this one, so the
# plan restarts whatever matches and nothing when nothing does (the same way the
# per-account listeners are found).
SMS_GATEWAY = ("paynani-sms*.service", "com.paynani.sms*")
# PaynaniWeb (PRD #434) goes with the gateway, and is just as absent from most
# hosts: a pattern, for the same reason.
WEB = ("paynani-web*.service", "com.paynani.web*")
# The optional WhatsApp service (PRD #550): a pattern too, absent from most hosts.
# It runs the Baileys bridge as a child, so a change to the bridge's code needs it
# restarted as well.
WHATSAPP = ("paynani-whatsapp*.service", "com.paynani.whatsapp*")
# The optional Telegram service (PRD #609): a pattern too, absent from most hosts.
# It imports its whole package, roster.py and the harness modules once at start.
TELEGRAM = ("paynani-telegram*.service", "com.paynani.telegram*")
INSTALLER = None
OPENCODE_PLUGIN = "python3 scripts/opencode_plugin.py --install"
OPENCODE_RESTART = "OpenCode (close and reopen it)"
RULES = (
    # Copies that live outside the clone: templates and the installers that
    # write them. `install.sh --upgrade` converges every artifact it owns.
    (r"^systemd/", "reinstall-and-restart", "systemd units (copied)", None, None, {"Linux"}, INSTALLER),
    (r"^scripts/install_macos\.py$", "reinstall-and-restart", "LaunchAgents (written by the installer)", None, None, {"Darwin"}, INSTALLER),
    (r"^scripts/(install\.sh|install_manifest\.py)$", "reinstall-and-restart", "the installer", None, None, None, INSTALLER),
    # The Node of the WhatsApp bridge (Q197=B): the installer downloads the pinned
    # release when the host has no Node 20+, so a new pin needs the installer again.
    (r"^scripts/(node_runtime\.py|node_release\.json)$", "reinstall-and-restart", "the installer (WhatsApp's Node)", None, None, None, INSTALLER),
    # Copies the installer names but does not write: each has its own command.
    (r"^scripts/opencode_plugin\.py$|^harness/opencode/.*\.js$", "reinstall-and-restart", "OpenCode plugin (~/.config/opencode/plugins/paynani.js)", None, None, {"opencode"}, OPENCODE_PLUGIN),
    (r"^scripts/claude_hook\.py$", "reinstall-and-restart", "Claude Code session hook (settings.json)", None, None, {"claudecode"}, "python3 scripts/claude_hook.py --install"),
    (r"^scripts/codex_hook\.py$", "reinstall-and-restart", "Codex session hooks", None, None, {"codex"}, "python3 scripts/codex_hook.py --install"),
    (r"^scripts/antigravity_hook\.py$", "reinstall-and-restart", "Antigravity CLI session hooks (~/.gemini/config/hooks.json)", None, None, {"antigravity"}, "python3 scripts/antigravity_hook.py --install"),
    (r"^scripts/openclaw_rules\.py$", "reinstall-and-restart", "OpenClaw standing rule (~/.openclaw/workspace/AGENTS.md)", None, None, {"openclaw"}, "python3 scripts/openclaw_rules.py --install"),
    (r"^scripts/antigravity_rules\.py$", "reinstall-and-restart", "Antigravity CLI standing rule (~/.gemini/GEMINI.md)", None, None, {"antigravity"}, "python3 scripts/antigravity_rules.py --install"),
    # Long-running services.
    (r"^scripts/idle_listener\.py$", "restart", "listener", "listener-all", "listener-all", None, None),
    (r"^scripts/roster\.py$", "restart", "listener, SMS gateway and Telegram service", "roster-readers", "roster-readers", None, None),
    (r"^scripts/(sms_gateway\.py|paynani_lib/sms/(__init__|gateway|store|websocket|whatsapp_api|telegram_api)\.py)$", "restart", "SMS gateway", *SMS_GATEWAY, None, None),
    # The gateway (§11) and PaynaniWeb both import these once at start.
    (r"^scripts/paynani_lib/sms/(roster_api|api_replies)\.py$", "restart", "SMS gateway and PaynaniWeb", "gateway-web", "gateway-web", None, None),
    # WhatsApp (PRD #550 FR-3): the bridge's dependencies come from the lockfile, so
    # a change to either file needs `npm ci` before the restart.
    (r"^scripts/whatsapp_bridge/test/", "none", "tests", None, None, None, None),
    (r"^scripts/whatsapp_bridge/fake_bridge\.py$", "none", "tests (the fake bridge)", None, None, None, None),
    # The installer runs `npm ci` with the Node it pinned, and only when it owns the
    # WhatsApp unit. A bare `npm ci` from PATH failed on hosts without WhatsApp, or
    # with only the pinned Node, and stopped --apply before any restart.
    (r"^scripts/whatsapp_bridge/package(-lock)?\.json$", "reinstall-and-restart", "the installer (WhatsApp bridge dependencies)", *WHATSAPP, None, INSTALLER),
    # `configured()` is read by the WhatsApp service, the SMS gateway (§12) and PaynaniWeb.
    (r"^scripts/paynani_lib/whatsapp/(config|media)\.py$", "restart", "WhatsApp service, SMS gateway and PaynaniWeb", "whatsapp-all", "whatsapp-all", None, None),
    (r"^scripts/(whatsapp_service\.py|paynani_lib/whatsapp/.*\.py|whatsapp_bridge/.*\.js)$", "restart", "WhatsApp service and bridge", *WHATSAPP, None, None),
    # Telegram (TG-6 of #612). The fake Bot API is for tests and the CLI runs fresh on
    # each call; `configured()` is also read by the SMS gateway (TELEGRAM.md §6) and
    # PaynaniWeb, so a change to config.py restarts all three.
    (r"^scripts/paynani_lib/telegram/fake_api\.py$", "none", "tests (the fake Bot API)", None, None, None, None),
    (r"^scripts/paynani_lib/telegram/cli\.py$", "none", "command-line scripts (read on each call)", None, None, None, None),
    (r"^scripts/paynani_lib/telegram/config\.py$", "restart", "Telegram service, SMS gateway and PaynaniWeb", "telegram-all", "telegram-all", None, None),
    (r"^scripts/(telegram_service\.py|paynani_lib/telegram/.*\.py)$", "restart", "Telegram service", *TELEGRAM, None, None),
    # Both read sms.env at start: the gateway for its own port and PaynaniWeb's,
    # PaynaniWeb for its port.
    (r"^scripts/paynani_lib/sms/config\.py$", "restart", "SMS gateway and PaynaniWeb", "gateway-web", "gateway-web", None, None),
    # PaynaniWeb imports these once at start; the CSS and the script under
    # assets/ are read on each request.
    (r"^scripts/(paynani_web\.py|paynani_lib/web/.*\.py|paynani_lib/(i18n|guard|brand)\.py|paynani_lib/i18n_data/.*\.py)$", "restart", "PaynaniWeb", *WEB, None, None),
    (r"^harness/dispatch\.py$", "restart", "dispatcher", *DISPATCHER, None, None),
    (r"^harness/adapters/.*\.py$", "restart", "dispatcher", *DISPATCHER, None, None),
    (r"^harness/(event|paths|ledger|python_floor|phone)\.py$", "restart", "listener, account listeners, dispatcher, SMS gateway and Telegram service", "both", "both", None, None),
    # Read when a session starts or a watch is armed.
    (r"^harness/(session_start\.py|session_watch\.sh)$", "next-session", "session hook and watcher", None, None, {"claudecode", "codex", "antigravity"}, None),
    # Both services record this value at process start, and version_drift
    # compares both against disk. Every tagged upgrade changes VERSION, so
    # applying one must restart the listener, its per-account instances and the
    # dispatcher. Restarting only the listener left doctor in `warning` after a
    # release that changed nothing else (found preparing 0.9.1).
    (r"^VERSION$", "restart", "version state of every service", "all", "all", None, None),
    # Runs fresh on every timer tick or every call.
    (r"^harness/rotate_logs\.py$", "none", "logrotate (runs fresh on each timer tick)", None, None, None, None),
    (r"^harness/capabilities\.py$", "none", "capability data (read on each call)", None, None, None, None),
    (r"^scripts/test_.*|^harness/.*\.test\.mjs$|^harness/opencode/.*\.test\..*$", "none", "tests", None, None, None, None),
    # The Hermes routes live in ~/.hermes/config.yaml, copied by hand from the
    # example; nothing here can rewrite them. A changed example means the owner
    # copies the events lists and prompt again and restarts the gateway (#582).
    (r"^examples/hermes-routes\.yaml$", "restart-runtime", "Hermes routes in ~/.hermes/config.yaml: copy the events lists and roster prompt from examples/hermes-routes.yaml (HERMES.md, \"Event lists\"), then run hermes gateway restart from a terminal", None, None, {"hermes"}, None),
    # The sudo installer (#335) runs by hand, once, from a download or a pipe;
    # nothing on a host loads the clone's copy, so a change to it restarts nothing.
    (r"^bootstrap\.sh$", "none", "sudo installer (run by hand, not loaded)", None, None, None, None),
    (r"^scripts/paynani_lib/|^scripts/paynani$|^scripts/.*\.(sh|py)$", "none", "command-line scripts (read on each call)", None, None, None, None),
    (r"^(i18n/|\.github/|examples/|brand/)|\.md$|^LICENSE$|^\.gitignore$|^roster\.md\.example$|^\.env\.example$", "none", "documentation and repository files", None, None, None, None),
)

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def git(*args, repo=ROOT, strip=True):
    """Run git in the clone; return (returncode, stdout) and never raise."""
    try:
        run = subprocess.run(["git", "-C", str(repo), *args], capture_output=True,
                             text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return run.returncode, run.stdout.strip() if strip else run.stdout


def installed_version(repo=ROOT):
    try:
        text = (repo / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return text if VERSION_RE.match(text) else None


def version_key(tag):
    return tuple(int(part) for part in tag[1:].split("."))


def local_tags(repo=ROOT):
    code, out = git("tag", "--list", "v*", repo=repo)
    if code != 0:
        return []
    return sorted((t for t in out.splitlines() if VERSION_RE.match(t[1:])), key=version_key)


def fetch_tags(repo=ROOT):
    return git("fetch", "--tags", "origin", repo=repo)


def ref_exists(ref, repo=ROOT):
    code, _ = git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", repo=repo)
    return code == 0


def classify(path, runtime=None, system=None):
    """
    One file -> one verb. `here` is False when the rule is for another runtime
    or another OS: the line still prints, so nobody wonders why a file that
    changed is missing, but it adds nothing to the commands for this host.
    """
    for pattern, verb, loader, unit, label, scope, command in RULES:
        if re.search(pattern, path):
            here = True
            if scope is not None:
                here = (system in scope) or (runtime in scope)
                if runtime is None and system not in scope and not (scope & {"Linux", "Darwin"}):
                    here = None  # runtime unknown: cannot say, so keep it in the commands
            return {"path": path, "verb": verb, "loader": loader,
                    "unit": unit, "label": label, "here": here, "command": command}
    return {"path": path, "verb": "unknown", "loader": "not in the table",
            "unit": None, "label": None, "here": True, "command": None}


def selected_runtime(repo=ROOT):
    """The runtime this host installed, from runtime.env; None when unknown."""
    env = os.environ.get("PAYNANI_RUNTIME")
    if env and env != "auto":
        return env
    # version.sh runs the target's planner from a temporary copy with --repo
    # pointing back at the clone; runtime.env lives in that clone, not next to
    # this file, the same as the manifest (manifest_path).
    if pathlib.Path(repo) == ROOT:
        path = harness_paths.runtime_env()
    else:
        path = pathlib.Path(repo) / "runtime.env"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    # The installer writes the value shell-quoted (PAYNANI_RUNTIME="openclaw"), so
    # strip the quotes the same way session_start.py does (#546).
    match = re.search(r"^\s*PAYNANI_RUNTIME\s*=(.*)$", text, re.M)
    if not match:
        return None
    value = match.group(1).strip().strip('"').strip("'").strip().lower()
    return value if value and value != "auto" else None


def manifest_path(repo=ROOT):
    """
    The ownership manifest of this clone. `harness.paths.manifest()` resolves
    it for the clone this file lives in; another repo (the tests') keeps it at
    the same place relative to its root.
    """
    if pathlib.Path(repo) == ROOT:
        return harness_paths.manifest()
    return pathlib.Path(repo) / "install.manifest"


def read_manifest(repo=ROOT):
    """
    ("present", lines) when the installer's manifest is readable, else
    ("absent", reason) or ("unreadable", reason).

    Read on every plan, whether or not a copied file changed. Requirement 2 of
    #167 is that missing data is never reported as "nothing to restart", and
    the manifest is the data that says which copies outside the clone this
    install owns. Without it the plan cannot know what `install.sh --upgrade`
    would converge, so it refuses to be a plan at all (Ocelotl, PR #185).
    """
    path = manifest_path(repo)
    try:
        return "present", path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return "absent", (f"no install manifest at {path}: the installer never ran here, "
                          "or this is a manual install")
    except OSError as exc:
        return "unreadable", f"install manifest at {path} could not be read: {exc}"


def manifest_drift(lines):
    """
    Artifacts the installer copied whose bytes no longer match the manifest.

    A unit somebody edited by hand is not going to be converged by
    `install.sh --upgrade` without losing that edit, so the operator has to know
    before running it. Returned as a list of (path, reason).
    """
    drift = []
    for line in lines:
        fields = line.split("\t")
        if len(fields) != 4 or fields[0] != "artifact" or fields[1] != "file":
            continue
        target, digest = pathlib.Path(fields[2]), fields[3]
        try:
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError:
            drift.append((str(target), "recorded in the manifest but missing"))
            continue
        if actual != digest:
            drift.append((str(target), "modified since the installer wrote it"))
    return drift


def overlays(from_ref, to_ref, repo=ROOT):
    """
    Tracked files modified in this clone, and whether the upgrade touches them.

    Lisa's host had two: `send.sh` and `test_roster.sh` carrying a local
    signature feature. A pull onto a modified tracked file either fails or
    merges, and the operator finds out mid-upgrade. Ignored files (`roster.md`,
    `.env`, `state/`) are the install's own data, not overlays: git status
    without untracked files never lists them, so they cannot dirty this list or
    block anything. Returned as [{path, status, upstream_changed}], where
    upstream_changed means the same file also differs between the two refs,
    which is where a conflict comes from.
    """
    # Unstripped: porcelain's first column is the index status, and a leading
    # space there is data. Stripping it once turned "scripts/x" into "cripts/x".
    code, out = git("status", "--porcelain", "--untracked-files=no", repo=repo, strip=False)
    if code != 0:
        return []
    _, diff = git("diff", "--name-only", from_ref, to_ref, repo=repo)
    upstream = set(diff.splitlines())
    found = []
    for line in out.splitlines():
        if len(line) < 4 or line[:2] in ("??", "!!"):
            continue
        status, path = line[:2].strip(), line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        found.append({"path": path, "status": status, "upstream_changed": path in upstream})
    return sorted(found, key=lambda o: o["path"])


def _units_of(f):
    """The services a file with the verb `restart` makes the plan restart."""
    if f["unit"] == "both":
        # The per-account listeners (paynani-idle@<id>) import the same
        # harness modules as the main one; leaving them out kept doctor
        # in `warning` after following the plan exactly (#336).
        return [LISTENER, LISTENER_INSTANCES, DISPATCHER, SMS_GATEWAY, WEB, TELEGRAM]
    if f["unit"] == "gateway-web":
        return [SMS_GATEWAY, WEB]
    if f["unit"] == "whatsapp-all":
        return [WHATSAPP, SMS_GATEWAY, WEB]
    if f["unit"] == "telegram-all":
        return [TELEGRAM, SMS_GATEWAY, WEB]
    if f["unit"] == "listener-all":
        return [LISTENER, LISTENER_INSTANCES, SMS_GATEWAY]
    if f["unit"] == "roster-readers":
        # roster.py: the listeners, the gateway and the Telegram service parse the roster with it.
        return [LISTENER, LISTENER_INSTANCES, SMS_GATEWAY, TELEGRAM]
    if f["unit"] == "all":
        return [LISTENER, LISTENER_INSTANCES, DISPATCHER, SMS_GATEWAY, WEB]
    return [(f["unit"], f["label"])]


def restarts_between(from_ref, to_ref, repo=ROOT, system=None):
    """
    The services that must restart to load `to_ref` when they run `from_ref`, by
    the same table the plan uses, or None when this clone cannot tell (a commit it
    does not have, or a file the table does not know or the installer rewrites).
    doctor's version_drift asks this before calling a commit mismatch drift, so a
    plan and doctor never disagree about whether a restart was due (#451).
    """
    code, diff = git("diff", "--name-only", from_ref, to_ref, repo=repo)
    if code != 0:
        return None
    units = set()
    for path in (p for p in diff.splitlines() if p):
        f = classify(path, system=system or platform.system())
        if f["here"] is False:
            continue
        if f["verb"] in ("unknown", "reinstall-and-restart"):
            return None
        if f["verb"] == "restart":
            units.update(_units_of(f))
    return units


def plan(from_ref, to_ref, repo=ROOT, runtime=None, system=None):
    """
    The plan as data. `ok` False means it could not be computed; `reason` says why.
    """
    system = system or platform.system()
    out = {"from": from_ref, "to": to_ref, "ok": False, "reason": None, "runtime": runtime,
           "system": system, "files": [], "restart_units": [], "reinstall": False,
           "reinstall_commands": [], "restart_runtime": [], "next_session": False,
           "unknown": [], "drift": [], "manifest": None, "overlays": [], "to_oid": None,
           "web_user_missing": False}
    for ref in (from_ref, to_ref):
        if not ref_exists(ref, repo=repo):
            out["reason"] = (f"{ref} is not in this clone; run `git fetch --tags origin` "
                             f"and try again. Without both ends there is no diff to read, "
                             f"so nothing here says what needs a restart.")
            return out
    code, out["to_oid"] = git("rev-parse", f"{to_ref}^{{commit}}", repo=repo)
    if code != 0:
        out["reason"] = f"could not resolve target commit for {to_ref}"
        out["to_oid"] = None
        return out
    state, manifest = read_manifest(repo)
    out["manifest"] = state
    if state != "present":
        out["reason"] = (f"{manifest}. The manifest is what says which copies outside the "
                         "clone this install owns, so without it no plan is reliable: "
                         "follow UPGRADE.md by hand for this upgrade.")
        return out
    code, diff = git("diff", "--name-only", from_ref, to_ref, repo=repo)
    if code != 0:
        out["reason"] = f"git diff {from_ref} {to_ref} failed: {diff}"
        return out
    out["ok"] = True
    files = [classify(p, runtime=runtime, system=system) for p in diff.splitlines() if p]
    out["files"] = files
    units = []
    for f in files:
        if f["here"] is False:
            continue
        if f["verb"] == "restart":
            units.extend(_units_of(f))
        elif f["verb"] == "reinstall-and-restart":
            if f["command"] is INSTALLER:
                out["reinstall"] = True
            elif f["command"] not in out["reinstall_commands"]:
                out["reinstall_commands"].append(f["command"])
            # New bridge dependencies load when the WhatsApp service restarts its bridge.
            if f["unit"]:
                units.extend(_units_of(f))
            # A re-registered plugin is loaded by the harness at its own start.
            if f["command"] == OPENCODE_PLUGIN and OPENCODE_RESTART not in out["restart_runtime"]:
                out["restart_runtime"].append(OPENCODE_RESTART)
        elif f["verb"] == "restart-runtime":
            if f["loader"] not in out["restart_runtime"]:
                out["restart_runtime"].append(f["loader"])
        elif f["verb"] == "next-session":
            out["next_session"] = True
        elif f["verb"] == "unknown":
            out["unknown"].append(f["path"])
    seen = []
    for u in units:
        if u not in seen:
            seen.append(u)
    out["restart_units"] = seen
    # The plan always restarts what it names, even after install.sh --upgrade. The
    # installer restarts paynani-idle and paynani-dispatch only when it rewrote an
    # artifact it owns, and a changed systemd/ template does not guarantee that on
    # every host: the template can be for a unit this host does not have (0.13.1
    # changed paynani-sms.service only, and a host without the gateway answered
    # "already converged" and kept both services on 0.13.0, #410). A second restart
    # costs a second; a missing one leaves the old code running until doctor says so.
    out["drift"] = manifest_drift(manifest) if out["reinstall"] else []
    out["overlays"] = overlays(from_ref, to_ref, repo=repo)
    out["web_user_missing"] = web_user_missing(manifest, to_ref, repo=repo)
    return out


def web_user_path(repo=ROOT):
    """Where PaynaniWeb keeps its one user (paynani_lib/web/users.py)."""
    override = (os.environ.get("PAYNANI_WEB_USER") or "").strip()
    if override:
        return pathlib.Path(override).expanduser()
    if pathlib.Path(repo) == ROOT:
        return harness_paths.config_dir() / "web" / "user.json"
    return pathlib.Path(repo) / "web" / "user.json"


def web_user_missing(manifest_lines, to_ref, repo=ROOT):
    """
    True when, after this upgrade, PaynaniWeb runs here and nobody can sign in yet
    (PRD #434 FR-4): the target has PaynaniWeb, this install owns the gateway (so
    `install.sh --upgrade` installs PaynaniWeb with it, #435 Q-T2-1), and the user
    file does not exist. Until it does, every page only says how to create it.
    """
    has_gateway = any(("paynani-sms.service" in line or "com.paynani.sms.plist" in line)
                      for line in manifest_lines or [])
    if not has_gateway:
        return False
    code, _ = git("cat-file", "-e", f"{to_ref}:scripts/paynani_web.py", repo=repo)
    if code != 0:
        return False
    return not web_user_path(repo).exists()


def commands(p):
    """The shell lines that carry the plan out, in the order to run them."""
    lines = []
    if not p["ok"]:
        return lines
    if p["reinstall"]:
        runtime = p["runtime"] or "<runtime>"
        lines.append(f"scripts/install.sh --runtime {runtime} --upgrade")
    # Registration steps come after the installer, which they may depend on,
    # and before any restart, so what restarts is the re-registered copy.
    lines.extend(p["reinstall_commands"])
    if p["restart_units"]:
        if p["system"] == "Darwin":
            for _, label in p["restart_units"]:
                if "*" in label:
                    # launchctl only takes exact labels: list the loaded ones and match.
                    regex = re.escape(label).replace(r"\*", ".*")
                    lines.append(
                        f"launchctl list | awk 'NR>1 {{print $3}}' | grep -xE '{regex}' | "
                        'while read -r l; do launchctl kickstart -k "gui/$(id -u)/$l"; done'
                    )
                else:
                    lines.append(f'launchctl kickstart -k "gui/$(id -u)/{label}"')
        else:
            units = list(p["restart_units"])
            normal_units = [u for u, _ in units if "*" not in u]
            wildcard_units = [u for u, _ in units if "*" in u]
            lines.append("systemctl --user daemon-reload")
            if normal_units:
                lines.append("systemctl --user restart " + " ".join(normal_units))
            for unit in wildcard_units:
                lines.append(
                    "systemctl --user list-units --all --plain --no-legend "
                    f"'{unit}' | awk '{{print $1}}' | xargs -r systemctl --user restart"
                )
    for loader in p["restart_runtime"]:
        lines.append(f"# {loader}")
    if p["next_session"]:
        lines.append("# session hook or watcher changed: the next session picks it up; re-arm the watch there")
    return lines


class ApplyError(RuntimeError):
    pass


def _safe_ref_name(value):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", value).strip("-") or "ref"


def _state_dir(repo):
    if pathlib.Path(repo) == ROOT:
        return harness_paths.state_dir()
    # A planner running from the target's own tree (version.sh extracts it) points
    # --repo back at the real clone, and has to honour the same PAYNANI_STATE
    # override paths.state_dir() does.
    override = os.environ.get("PAYNANI_STATE")
    if override:
        return pathlib.Path(override).expanduser()
    return pathlib.Path(repo) / "state"


# install.sh and install_macos.py exit 10 (EX_CHANGED) for "succeeded and changed
# something", which is the usual outcome of --upgrade. Taking it as a failure
# stopped --apply before the restarts and left the old gateway running (#435).
INSTALL_OK = (0, 10)


def _run(argv, repo, runner=subprocess.run, capture=False, ok=(0,)):
    result = runner(argv, cwd=str(repo), text=True, capture_output=capture)
    if result.returncode not in ok:
        detail = ((result.stderr or result.stdout or "").strip()
                  if capture else f"exit {result.returncode}")
        raise ApplyError(f"command failed: {shlex.join(str(v) for v in argv)}: {detail}")
    return result


def _systemd_restart_units(units, repo, runner):
    normal = [unit for unit in units if "*" not in unit]
    patterns = [unit for unit in units if "*" in unit]
    if normal:
        _run(["systemctl", "--user", "restart", *normal], repo, runner=runner)
    for pattern in patterns:
        listed = _run(
            ["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", pattern],
            repo,
            runner=runner,
            capture=True,
        )
        names = []
        for line in (listed.stdout or "").splitlines():
            fields = line.split()
            if fields:
                names.append(fields[0])
        if names:
            _run(["systemctl", "--user", "restart", *names], repo, runner=runner)


def _launchd_restart_labels(labels, repo, runner):
    """Restart LaunchAgents in plan order. `launchctl kickstart` takes one exact
    label, so a pattern (per-account listeners, SMS, web) is matched against the
    labels `launchctl list` shows; nothing loaded means nothing to restart, as
    with systemd. Passing the pattern itself failed with exit 113 (Ximena, 0.16.1)."""
    domain = f"gui/{os.getuid()}"
    loaded = None
    for label in labels:
        if "*" in label:
            if loaded is None:
                listed = _run(["launchctl", "list"], repo, runner=runner, capture=True)
                loaded = []
                for line in (listed.stdout or "").splitlines():
                    fields = line.split()
                    if len(fields) >= 3 and fields[2] != "Label":
                        loaded.append(fields[2])
            names = sorted(name for name in loaded if fnmatch.fnmatchcase(name, label))
        else:
            names = [label]
        for name in names:
            _run(["launchctl", "kickstart", "-k", f"{domain}/{name}"], repo, runner=runner)


RELEASE_TAG_RE = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")


def apply_target_ok(to_ref):
    """Whether --apply can pull this target reproducibly: a release tag or origin/main."""
    return to_ref == "origin/main" or RELEASE_TAG_RE.fullmatch(to_ref) is not None


def _fetch_argv(to_ref):
    if to_ref == "origin/main":
        return ["git", "fetch", "origin", "main"]
    if RELEASE_TAG_RE.fullmatch(to_ref):
        return ["git", "fetch", "origin", "tag", to_ref]
    raise ApplyError("--apply accepts a release tag or origin/main as its target; "
                     "an arbitrary ref cannot be pulled reproducibly")


def _target_oid(p, repo):
    if p.get("to_oid"):
        return p["to_oid"]
    code, value = git("rev-parse", "--verify", f"{p['to']}^{{commit}}", repo=repo)
    if code != 0 or not value:
        raise ApplyError(f"target {p['to']} disappeared after planning")
    return value


def _restore_overlay(repo, runner):
    _run(["git", "stash", "pop"], repo, runner=runner, capture=True)


def _wait_for_listener(repo, expected, log_offset, timeout, sleeper=time.sleep):
    state_path = _state_dir(repo) / "idle.json"
    log_path = _state_dir(repo) / "idle.err.log"
    deadline = time.monotonic() + timeout
    last_state = {}
    while True:
        try:
            last_state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            last_state = {}
        try:
            with log_path.open("r", encoding="utf-8", errors="replace") as handle:
                # copytruncate or replacement can make the new file shorter
                # than the old offset. In that case its entire contents are
                # new; seeking past EOF would hide the restart line.
                handle.seek(0 if log_path.stat().st_size < log_offset else log_offset)
                new_log = handle.read()
        except OSError:
            new_log = ""
        # The new log suffix proves a restart. Timestamps have one-second
        # resolution, so a fast restart may legitimately reuse the prior text.
        fresh = bool(last_state.get("heartbeat_at"))
        if (fresh and last_state.get("version") == expected
                and re.search(r"resuming from uid [0-9]+", new_log)):
            return
        if time.monotonic() >= deadline:
            break
        sleeper(0.25)
    raise ApplyError("listener verification timed out: expected a fresh heartbeat with "
                     f"version {expected} and a new 'resuming from uid N' line; "
                     f"last state was {last_state}")


def apply_plan(p, repo=ROOT, runner=subprocess.run, sleeper=time.sleep, wait_seconds=None):
    """Apply one already-computed plan. Refuse before mutation when it is unsafe."""
    repo = pathlib.Path(repo).resolve()
    if not p.get("ok"):
        raise ApplyError(f"plan cannot be applied: {p.get('reason') or 'not computed'}")
    if p.get("unknown"):
        raise ApplyError("plan contains unknown files; read UPGRADE.md and update the table first: "
                         + ", ".join(p["unknown"]))
    if p.get("drift"):
        raise ApplyError("installer-owned copies have local changes; refusing to overwrite: "
                         + ", ".join(path for path, _ in p["drift"]))
    if p.get("reinstall") and not p.get("runtime"):
        raise ApplyError("the plan requires the installer but the selected runtime is unknown")

    target_oid = _target_oid(p, repo)
    state = _state_dir(repo)
    state.mkdir(parents=True, exist_ok=True)
    listener_log = state / "idle.err.log"
    try:
        log_offset = listener_log.stat().st_size
    except OSError:
        log_offset = 0

    stashed = False
    patch_path = None
    try:
        if p.get("overlays"):
            name = (f"overlay-{_safe_ref_name(p['from'])}-{_safe_ref_name(p['to'])}-"
                    f"{target_oid[:12]}-{time.time_ns()}.patch")
            patch_path = state / name
            diff = _run(["git", "diff", "HEAD", "--binary"], repo, runner=runner, capture=True)
            # A recovery artifact must never destroy an earlier recovery
            # artifact from a failed attempt.
            with patch_path.open("x", encoding="utf-8") as handle:
                handle.write(diff.stdout)
            _run(["git", "stash", "push", "-m", f"paynani overlay before {p['to']}"],
                 repo, runner=runner, capture=True)
            stashed = True

        print(f"apply: fetching and advancing exactly to {p['to']} ({target_oid[:12]})")
        _run(_fetch_argv(p["to"]), repo, runner=runner, capture=True)
        code, fetched = git("rev-parse", "FETCH_HEAD^{commit}", repo=repo)
        if code != 0 or fetched != target_oid:
            raise ApplyError(f"remote {p['to']} is now {fetched or 'unknown'}, not planned target "
                             f"{target_oid}; the worktree was not advanced")
        _run(["git", "merge", "--ff-only", target_oid], repo, runner=runner, capture=True)
        code, head = git("rev-parse", "HEAD", repo=repo)
        if code != 0 or head != target_oid:
            raise ApplyError(f"pull reached {head or 'unknown'}, not planned target {target_oid}; "
                             "no install or restart action was run")

        if p["reinstall"]:
            _run([str(repo / "scripts/install.sh"), "--runtime", p["runtime"], "--upgrade"],
                 repo, runner=runner, ok=INSTALL_OK)
        for command in p["reinstall_commands"]:
            _run(shlex.split(command), repo, runner=runner)
        if p["restart_units"]:
            if p["system"] == "Darwin":
                _launchd_restart_labels([label for _, label in p["restart_units"]], repo, runner)
            else:
                _run(["systemctl", "--user", "daemon-reload"], repo, runner=runner)
                _systemd_restart_units([unit for unit, _ in p["restart_units"]], repo, runner)
        for notice in p["restart_runtime"]:
            print(f"apply: manual harness action required: {notice}")
        if p["next_session"]:
            print("apply: session hook or watcher changed; the next session must re-arm it")

        if stashed:
            # A conflicting pop keeps the stash entry and reports the conflict.
            # Do not attempt a second pop in the exception handler.
            stashed = False
            _restore_overlay(repo, runner)
            _run([str(repo / "scripts/test_all.sh")], repo, runner=runner)

        expected = (repo / "VERSION").read_text(encoding="utf-8").strip()
        installed = _run([str(repo / "scripts/version.sh"), "--installed"],
                         repo, runner=runner, capture=True).stdout.strip()
        if installed != expected:
            raise ApplyError(f"disk version verification failed: VERSION={expected!r}, "
                             f"version.sh={installed!r}")
        timeout = wait_seconds if wait_seconds is not None else float(
            os.environ.get("PAYNANI_APPLY_WAIT_SECONDS", "40"))
        # A fresh 'resuming from uid N' line only appears when the listener restarts,
        # so it is awaited only when this plan restarted it (#451).
        listener_restarted = LISTENER in p["restart_units"]
        if listener_restarted:
            _wait_for_listener(repo, expected, log_offset, timeout, sleeper=sleeper)
        _run([str(repo / "scripts/healthcheck.py")], repo, runner=runner)
        if listener_restarted:
            print(f"apply: verified disk and listener version {expected}, UID resume, and healthcheck")
        else:
            print(f"apply: verified disk version {expected} and healthcheck; the plan did not restart the listener")
        return {"patch": str(patch_path) if patch_path else None, "version": expected}
    except Exception:
        if stashed:
            try:
                _restore_overlay(repo, runner)
            except Exception as restore_error:
                print(f"apply: overlay remains in git stash; restore also failed: {restore_error}",
                      file=sys.stderr)
        raise


def render(p):
    head = f"upgrade plan: {p['from']} -> {p['to']}"
    if not p["ok"]:
        return f"{head}\n  could not compute: {p['reason']}\n"
    lines = [head]
    if not p["files"]:
        lines.append("  no files differ between these two refs")
        return "\n".join(lines) + "\n"
    width = max(len(v) for v in VERBS)
    acted = [f for f in p["files"] if f["verb"] != "none"]
    for f in sorted(acted, key=lambda f: (VERBS.index(f["verb"]), f["path"])):
        target = f["loader"]
        if f["verb"] == "restart" and f["unit"] != "both":
            target = f["unit"] if p["system"] != "Darwin" else f["label"]
        note = "" if f["here"] is not False else "  (not on this host)"
        lines.append(f"  {f['verb']:<{width}}  {f['path']} -> {target}{note}")
    quiet = [f for f in p["files"] if f["verb"] == "none"]
    if quiet:
        by_loader = {}
        for f in quiet:
            by_loader[f["loader"]] = by_loader.get(f["loader"], 0) + 1
        detail = ", ".join(f"{loader} ({n})" for loader, n in sorted(by_loader.items(), key=lambda kv: -kv[1]))
        lines.append(f"  {'none':<{width}}  {len(quiet)} file(s) read on each call or not executed: {detail}")
    if p["unknown"]:
        lines.append(f"  {len(p['unknown'])} file(s) unknown: this table does not know what loads them. "
                     "Read UPGRADE.md for those; do not read their absence above as 'nothing to restart'.")
    for target, reason in p["drift"]:
        lines.append(f"  warning: {target}: {reason}; the installer would overwrite it")
    if p["overlays"]:
        lines.append(f"local overlays: {len(p['overlays'])} tracked file(s) modified in this clone")
        for o in p["overlays"]:
            risk = (f"also changes {p['from']} -> {p['to']}: conflict likely on pull"
                    if o["upstream_changed"] else "unchanged upstream: carries over")
            lines.append(f"  {o['path']}: {risk}")
        lines.append("  before pulling, keep a record and set them aside:")
        lines.append(f"    git diff HEAD --binary > state/overlay-{p['from']}-{p['to']}-<unique>.patch")
        lines.append(f'    git stash push -m "paynani overlay before {p["to"]}"')
        lines.append("  after the steps below: git stash pop, then scripts/test_all.sh; "
                     "a conflict on pop is the risk named above, and the patch is the way back")
        lines.append("  ignored files (roster.md, .env, state/) are the install's data, not overlays, "
                     "and are not listed")
    cmds = commands(p)
    if cmds:
        lines.append("run, in this order:")
        lines.extend(f"  {c}" for c in cmds)
    elif not p["unknown"]:
        lines.append("no service needs a restart: every changed file is read on each call or not executed")
    # Separate from the branch above: the notice is not a step and does not replace
    # "no service needs a restart". Placed between that `if` and its `elif`, it made a
    # plan with commands print both (#462).
    if p.get("web_user_missing"):
        lines.append("PaynaniWeb has no user yet: after the steps, on this machine, run")
        lines.append('  scripts/paynani web user add --email <owner address> --name "<owner name>"')
        lines.append("  until then its pages (your tunnel's address, outside /sms/) only say how")
    lines.append("automatic apply (--apply), in order:")
    if p["unknown"]:
        lines.append("  refused: the plan contains unknown files")
    elif p["drift"]:
        lines.append("  refused: installer-owned copies have local changes")
    elif not apply_target_ok(p["to"]):
        # The plan is still worth printing for a branch or a commit; only --apply
        # cannot pull one reproducibly, and saying so beats a traceback (#297).
        lines.append(f"  refused: {p['to']} is neither a release tag nor origin/main, "
                     "so --apply cannot pull it reproducibly")
    else:
        if p["overlays"]:
            lines.append("  record the tracked overlay as a binary patch, then git stash push")
        lines.append(f"  {shlex.join(_fetch_argv(p['to']))}")
        lines.append(f"  git merge --ff-only {p['to_oid']}  # the commit resolved above")
        lines.extend(f"  {command}" for command in cmds)
        if p["overlays"]:
            lines.append("  git stash pop")
            lines.append("  scripts/test_all.sh")
        # The same check apply_plan() makes (#451): the listener only when it restarts.
        if LISTENER in p["restart_units"]:
            lines.append("  verify disk and listener version, a new 'resuming from uid N', and healthcheck")
        else:
            lines.append("  verify disk version and healthcheck (the plan does not restart the listener)")
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description="What has to restart between two paynani versions.")
    parser.add_argument("--from", dest="from_ref", help="installed ref (default: v<VERSION>)")
    parser.add_argument("--to", dest="to_ref", help="target ref (default: newest local v* tag)")
    parser.add_argument("--runtime", help="runtime for the install command (default: runtime.env)")
    parser.add_argument("--json", action="store_true", help="print the plan as JSON")
    parser.add_argument("--apply", action="store_true", help="apply this exact plan, then verify it")
    parser.add_argument("--repo", default=None, help=argparse.SUPPRESS)  # tests plan another clone
    args = parser.parse_args(argv)
    repo = pathlib.Path(args.repo).resolve() if args.repo else ROOT

    from_ref = args.from_ref
    if not from_ref:
        inst = installed_version(repo=repo)
        if not inst:
            print("upgrade plan: could not compute: no readable VERSION file, so the installed tag is unknown", file=sys.stderr)
            return 2
        from_ref = f"v{inst}"
    to_ref = args.to_ref
    if not to_ref:
        tags = local_tags(repo=repo)
        newer = [t for t in tags if ref_exists(from_ref, repo=repo) and version_key(t) > version_key(from_ref)] if VERSION_RE.match(from_ref[1:]) else []
        if not newer:
            fetch_code, fetch_out = fetch_tags(repo=repo)
            if fetch_code == 0:
                tags = local_tags(repo=repo)
                newer = [t for t in tags if ref_exists(from_ref, repo=repo) and version_key(t) > version_key(from_ref)] if VERSION_RE.match(from_ref[1:]) else []
            if not newer:
                message = (f"upgrade plan: no local tag newer than {from_ref}. Run `git fetch --tags origin`; "
                           f"if none appears, this clone is on the newest release and there is no upgrade to plan. "
                           f"To plan against unreleased code: --to origin/main")
                if fetch_code != 0 and fetch_out:
                    message += f"\n\ngit fetch --tags origin failed: {fetch_out}"
                print(message, file=sys.stderr)
                return 2
        to_ref = newer[-1]

    p = plan(from_ref, to_ref, repo=repo, runtime=args.runtime or selected_runtime(repo=repo))
    p["commands"] = commands(p)
    if args.apply and args.json:
        parser.error("--apply and --json are mutually exclusive")
    if args.json:
        print(json.dumps(p, indent=2, sort_keys=True))
    else:
        sys.stdout.write(render(p))
    if not p["ok"]:
        return 2
    if args.apply:
        try:
            apply_plan(p, repo=repo)
        except (ApplyError, OSError, ValueError) as exc:
            print(f"apply: refused or failed: {exc}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
