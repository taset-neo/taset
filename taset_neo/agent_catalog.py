"""Which agents can chat inside Taset: found on this Mac, connected only when the person says so.

Each known agent has three parts:
- how to notice it on this Mac (its command, its settings folder, its app). Taset only checks
  that these exist; it never reads them;
- how to start its Agent Client Protocol (ACP) mode: its own installed command first, then the
  adapter from the public ACP registry (``agent_registry.json``, a pinned snapshot) through
  npx, then the registry's prebuilt download;
- its official mark (``logos/``, from the same registry, or the vendor's own repository) and
  brand colour, so people can tell agents apart at a glance.

Downloads happen only when the person clicks Connect, only from the URL pinned in the snapshot,
and only when the snapshot carries a SHA-256 for the archive. The archive is checked before it
is unpacked, and nothing outside the target folder is written.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import tarfile
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
REGISTRY_FILE = HERE / "agent_registry.json"
LOGOS = HERE / "logos"

# id, name, vendor, registry id, logo file, brand colour (None: the theme's text colour),
# detection (commands, folders under ~, apps), the agent's own ACP command, sign-in command.
KNOWN = [
    {"id": "claude", "name": "Claude Code", "vendor": "Anthropic", "registry": "claude-acp", "logo": "claude-acp.svg",
     "color": "#D97757", "bins": ["claude"], "dirs": [".claude"], "apps": ["Claude.app"],
     "local": None, "login": ["claude", "auth", "login"],
     "about": "Uses your Claude subscription or API key through Claude Code's own sign-in."},
    {"id": "codex", "name": "Codex", "vendor": "OpenAI", "registry": "codex-acp", "logo": "codex-acp.svg",
     "color": None, "bins": ["codex"], "dirs": [".codex"], "apps": ["Codex.app"],
     "local": None, "login": ["codex", "login"],
     "about": "Uses your ChatGPT plan or OpenAI key through Codex's own sign-in."},
    {"id": "gemini", "name": "Gemini CLI", "vendor": "Google", "registry": "gemini", "logo": "gemini.svg",
     "color": "#4E7BF6", "bins": ["gemini"], "dirs": [".gemini/oauth_creds.json", ".gemini/google_accounts.json"],
     "apps": ["Gemini.app"], "local": ["gemini", "--acp"], "login": None,
     "about": "Google's Gemini agent. Signs in with your Google account the first time."},
    {"id": "antigravity", "name": "Antigravity", "vendor": "Google", "registry": "antigravity-acp",
     "logo": "antigravity-acp.svg", "color": "#3C7BF0", "bins": [], "dirs": [".gemini/antigravity"],
     "apps": ["Antigravity.app"], "local": None, "login": None,
     "about": "Google's Antigravity agent through Google's own ACP connector, with your Antigravity sign-in."},
    {"id": "hermes", "name": "Hermes", "vendor": "Nous Research", "registry": None, "logo": "hermes.svg",
     "color": None, "bins": ["hermes"], "dirs": [".hermes"], "apps": [],
     "local": ["hermes", "acp"], "login": ["hermes", "acp", "--setup"],
     "about": "Nous Research's Hermes Agent with your configured model provider."},
    {"id": "copilot", "name": "GitHub Copilot", "vendor": "GitHub", "registry": "github-copilot-cli",
     "logo": "github-copilot-cli.svg", "color": None, "bins": ["copilot"], "dirs": [".copilot"], "apps": [],
     "local": ["copilot", "--acp"], "login": ["copilot", "login"],
     "about": "GitHub Copilot's agent with your GitHub account."},
    {"id": "cursor", "name": "Cursor", "vendor": "Anysphere", "registry": "cursor", "logo": "cursor.svg",
     "color": None, "bins": ["cursor-agent"], "dirs": [".cursor"], "apps": ["Cursor.app"],
     "local": ["cursor-agent", "acp"], "login": ["cursor-agent", "login"],
     "about": "Cursor's agent with your Cursor account. Needs Cursor's agent command (cursor-agent)."},
    {"id": "goose", "name": "goose", "vendor": "Block", "registry": "goose", "logo": "goose.svg",
     "color": None, "bins": ["goose"], "dirs": [".config/goose"], "apps": ["Goose.app"],
     "local": ["goose", "acp"], "login": ["goose", "configure"],
     "about": "Block's open-source agent with the model provider you configured."},
    {"id": "opencode", "name": "OpenCode", "vendor": "OpenCode", "registry": "opencode", "logo": "opencode.svg",
     "color": None, "bins": ["opencode"], "dirs": [".config/opencode", ".local/share/opencode"], "apps": [],
     "local": ["opencode", "acp"], "login": ["opencode", "auth", "login"],
     "about": "The open-source coding agent with the provider you configured."},
    {"id": "qwen", "name": "Qwen Code", "vendor": "Alibaba", "registry": "qwen-code", "logo": "qwen-code.svg",
     "color": "#615CED", "bins": ["qwen"], "dirs": [".qwen"], "apps": [],
     "local": ["qwen", "--acp"], "login": None, "about": "Alibaba's Qwen coding agent."},
    {"id": "kiro", "name": "Kiro", "vendor": "AWS", "registry": "kiro", "logo": "kiro.svg",
     "color": "#9046FF", "bins": ["kiro-cli"], "dirs": [".kiro"], "apps": ["Kiro.app"],
     "local": ["kiro-cli", "acp"], "login": ["kiro-cli", "login"], "about": "The Kiro agent with your Kiro sign-in."},
    {"id": "amp", "name": "Amp", "vendor": "Amp", "registry": "amp-acp", "logo": "amp-acp.svg",
     "color": "#F34E3F", "bins": ["amp"], "dirs": [".config/amp"], "apps": [],
     "local": None, "login": ["amp", "login"], "about": "Amp's agent with your Amp account."},
    {"id": "cline", "name": "Cline", "vendor": "Cline", "registry": "cline", "logo": "cline.svg",
     "color": None, "bins": ["cline"], "dirs": [".cline"], "apps": [],
     "local": ["cline", "--acp"], "login": ["cline", "auth"], "about": "Cline's agent with the provider you configured."},
    {"id": "auggie", "name": "Auggie", "vendor": "Augment Code", "registry": "auggie", "logo": "auggie.svg",
     "color": None, "bins": ["auggie"], "dirs": [".augment"], "apps": [],
     "local": ["auggie", "--acp"], "login": ["auggie", "login"], "about": "Augment Code's agent."},
    {"id": "mistral", "name": "Mistral Vibe", "vendor": "Mistral AI", "registry": "mistral-vibe",
     "logo": "mistral-vibe.svg", "color": "#FA500F", "bins": ["vibe"], "dirs": [".vibe"], "apps": [],
     "local": None, "login": None, "about": "Mistral's open-source coding agent."},
    {"id": "devin", "name": "Devin", "vendor": "Cognition", "registry": "devin", "logo": "devin.svg",
     "color": None, "bins": ["devin"], "dirs": [".devin"], "apps": [],
     "local": ["devin", "acp"], "login": ["devin", "login"], "about": "Cognition's Devin CLI."},
    {"id": "kilo", "name": "Kilo", "vendor": "Kilo Code", "registry": "kilo", "logo": "kilo.svg",
     "color": None, "bins": ["kilo"], "dirs": [".kilocode"], "apps": [],
     "local": ["kilo", "acp"], "login": None, "about": "Kilo's open-source coding agent."},
    {"id": "droid", "name": "Factory Droid", "vendor": "Factory", "registry": "factory-droid",
     "logo": "factory-droid.svg", "color": None, "bins": ["droid"], "dirs": [".factory"], "apps": [],
     "local": ["droid", "exec", "--output-format", "acp-daemon"], "login": None, "about": "Factory's Droid agent."},
]
IDS = [k["id"] for k in KNOWN]
BY_ID = {k["id"]: k for k in KNOWN}


def registry():
    data = json.loads(REGISTRY_FILE.read_text(encoding="utf-8"))
    return {a["id"]: a for a in data["agents"]}


def logo_path(agent_id):
    spec = BY_ID.get(agent_id)
    path = LOGOS / spec["logo"] if spec else None
    return str(path) if path and path.is_file() else None


def platform_key():
    import platform
    return "darwin-aarch64" if platform.machine() in ("arm64", "aarch64") else "darwin-x86_64"


# -- connected agents (the person's choice, kept beside the workspaces) ----------------------

def _state_file(home):
    return Path(home).expanduser() / "agents.json"


def state(home):
    try:
        data = json.loads(_state_file(home).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {"connected": [a for a in data.get("connected", []) if isinstance(a, str)],
            "asked": [a for a in data.get("asked", []) if isinstance(a, str)]}


def _save(home, data):
    path = _state_file(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def set_connected(home, agent_id, on=True):
    data = state(home)
    connected = [a for a in data["connected"] if a != agent_id]
    if on:
        connected.append(agent_id)
    data["connected"] = connected
    data["asked"] = sorted(set(data["asked"]) | {agent_id})
    _save(home, data)
    return data


def mark_asked(home, ids):
    data = state(home)
    data["asked"] = sorted(set(data["asked"]) | set(ids))
    _save(home, data)


# -- detection and how to start ---------------------------------------------------------------

def _installed_download(home, agent_id, reg):
    """The command of a registry download already unpacked under ``home/agents``."""
    if not reg or "binary" not in reg.get("distribution", {}):
        return None
    target = reg["distribution"]["binary"].get(platform_key())
    if not target:
        return None
    folder = Path(home).expanduser() / "agents" / agent_id / reg["version"]
    exe = (folder / target["cmd"]).resolve()
    if folder.resolve() in exe.parents and exe.is_file() and os.access(exe, os.X_OK):
        return [str(exe), *target.get("args", [])]
    return None


def resolve(spec, env, home=None, user_home=None, apps_dir="/Applications", reg=None):
    """Whether one agent is on this Mac and how Taset would start it.

    ``method`` is ``installed`` (its own command), ``npx`` (the registry adapter through
    Node.js), ``downloaded`` (a registry download already unpacked), ``download`` (needs a
    download the person must approve) or None (cannot start here yet).
    """
    path = env.get("PATH", "")
    user_home = Path(user_home or Path.home())
    reg_entry = (reg if reg is not None else registry()).get(spec["registry"]) if spec.get("registry") else None
    evidence = []
    bins = {b: shutil.which(b, path=path) for b in spec["bins"]}
    evidence += [f"{b} command" for b, where in bins.items() if where]
    evidence += [f"~/{d}" for d in spec["dirs"] if (user_home / d).exists()]
    evidence += [a.removesuffix(".app") + " app" for a in spec["apps"] if (Path(apps_dir) / a).exists()]
    out = {"id": spec["id"], "name": spec["name"], "vendor": spec["vendor"], "about": spec["about"],
           "login": spec["login"], "logo": logo_path(spec["id"]), "color": spec["color"],
           "found": bool(evidence), "evidence": evidence, "method": None, "command": None,
           "missing": [], "download": None, "website": (reg_entry or {}).get("website")}
    local = spec.get("local")
    if local and shutil.which(local[0], path=path):
        out.update(method="installed", command=list(local))
    elif reg_entry and "npx" in reg_entry["distribution"] and shutil.which("npx", path=path):
        npx = reg_entry["distribution"]["npx"]
        out.update(method="npx", command=["npx", "-y", npx["package"], *npx.get("args", [])])
    elif home and _installed_download(home, spec["id"], reg_entry):
        out.update(method="downloaded", command=_installed_download(home, spec["id"], reg_entry))
    elif reg_entry and "binary" in reg_entry["distribution"]:
        target = reg_entry["distribution"]["binary"].get(platform_key())
        if target and target.get("sha256"):
            out.update(method="download", download={"url": target["archive"], "sha256": target["sha256"],
                                                    "cmd": target["cmd"], "args": target.get("args", []),
                                                    "version": reg_entry["version"]})
            out["missing"] = ["a one-time download of " + spec["vendor"] + "'s connector"]
    if out["method"] is None:
        if reg_entry and "npx" in reg_entry["distribution"]:
            out["missing"] = ["Node.js (npx)"]
        elif local:
            out["missing"] = [local[0] + " command"]
        else:
            out["missing"] = ["its command-line tool"]
    # Agents whose adapter drives their own CLI need that CLI's sign-in to exist.
    if spec["id"] in ("claude", "codex") and not bins.get(spec["bins"][0]) and not evidence:
        out["missing"].insert(0, spec["bins"][0])
    out["ready"] = out["method"] in ("installed", "npx", "downloaded") and not (
        spec["id"] in ("claude", "codex") and not evidence)
    return out


def discover(env, home=None, user_home=None, apps_dir="/Applications"):
    reg = registry()
    connected = set(state(home)["connected"]) if home else set()
    rows = []
    for spec in KNOWN:
        row = resolve(spec, env, home, user_home, apps_dir, reg)
        row["connected"] = row["id"] in connected
        rows.append(row)
    return rows


# -- the one download a person approves ---------------------------------------------------------

class DownloadError(Exception):
    pass


def _safe_extract(archive, kind, dest):
    dest = dest.resolve()

    def inside(name):
        target = (dest / name).resolve()
        if target != dest and dest not in target.parents:
            raise DownloadError(f"the archive tried to write outside its folder: {name}")
        return target

    if kind == "zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                inside(info.filename)
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise DownloadError("the archive contains a link, which Taset does not unpack")
            z.extractall(dest)
            for info in z.infolist():  # zipfile drops the executable bit
                mode = info.external_attr >> 16
                if mode & 0o111:
                    os.chmod(dest / info.filename, (mode & 0o777) | 0o500)
    else:
        with tarfile.open(archive) as t:
            for member in t.getmembers():
                inside(member.name)
                if member.issym() or member.islnk():
                    inside(os.path.join(os.path.dirname(member.name), member.linkname))
                if member.isdev() or member.isfifo():
                    raise DownloadError("the archive contains a device file")
            t.extractall(dest, filter="data")


def install(home, agent_id, download, opener=None, progress=None, limit=400 * 1024 * 1024):
    """Fetch, check and unpack the pinned connector; returns the command to start it."""
    import urllib.request

    if not download or not download.get("sha256"):
        raise DownloadError("no checksum is published for this download, so Taset will not fetch it")
    url = download["url"]
    if not url.startswith("https://"):
        raise DownloadError("only https downloads are allowed")
    folder = Path(home).expanduser() / "agents" / agent_id / download["version"]
    opener = opener or urllib.request.urlopen
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "archive"
        total = 0
        with opener(url) as response, archive.open("wb") as out:
            size = int(getattr(response, "headers", {}).get("Content-Length") or 0)
            while chunk := response.read(1 << 16):
                total += len(chunk)
                if total > limit:
                    raise DownloadError("the download is larger than expected")
                digest.update(chunk)
                out.write(chunk)
                if progress:
                    progress(total, size)
        if digest.hexdigest() != download["sha256"].lower():
            raise DownloadError("the download does not match its published checksum; nothing was installed")
        kind = "zip" if url.endswith(".zip") else "tar"
        staging = Path(tmp) / "unpacked"
        staging.mkdir()
        _safe_extract(archive, kind, staging)
        exe = (staging / download["cmd"]).resolve()
        if staging.resolve() not in exe.parents or not exe.is_file():
            raise DownloadError("the download does not contain the expected program")
        exe.chmod(exe.stat().st_mode | 0o500)
        if folder.exists():
            shutil.rmtree(folder)
        folder.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.move(str(staging), str(folder))
    return [str((folder / download["cmd"]).resolve()), *download.get("args", [])]
