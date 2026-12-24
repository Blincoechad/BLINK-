"""
File & developer actions.

  create_project      new folder from a template: html (plain HTML/CSS/JS), vite, node, python
  start/stop/list dev servers (tracked by PID in blink/data/dev_servers.json)
  run_script          npm run <script> / python <file>
  git_status          safe;  git_commit and git_push are `confirm`
  move_to_trash       `confirm`; uses the Finder Trash, never `rm`
  dev_build           `confirm`; hands a big job (scaffold an app, multi-file change) to Claude Code in
                      the background and tells Chad when it's finished
Projects live in BLINK_PROJECTS_DIR (default ~/DesktopFolders/WebsiteBuild).
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

from blink.config import settings
from blink.tools.macos import osascript, q, run
from blink.tools.registry import notify, tool

SERVERS_FILE = settings.data_dir / "dev_servers.json"
_background: set[asyncio.Task] = set()


# ============================================================================ paths
def slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip()).strip("-").lower()
    return s or "new-project"


def resolve_project(name_or_path: str, base: Path | None = None) -> Path:
    """'portfolio' -> ~/DesktopFolders/WebsiteBuild/portfolio (case-insensitive match if it exists)."""
    base = base or settings.projects_dir
    p = Path(name_or_path).expanduser()
    if p.is_absolute():
        return p
    direct = base / name_or_path
    if direct.exists():
        return direct
    wanted = slugify(name_or_path).replace("-", "")
    if base.exists():
        for child in base.iterdir():
            if child.is_dir() and slugify(child.name).replace("-", "") == wanted:
                return child
    return base / slugify(name_or_path)


# ============================================================================ templates
HTML_TEMPLATE = {
    "index.html": """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <link rel="stylesheet" href="style.css">
</head>
<body>
  <main>
    <h1>{title}</h1>
    <p>Scaffolded by BLINK.</p>
  </main>
  <script src="script.js"></script>
</body>
</html>
""",
    "style.css": """*, *::before, *::after { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, sans-serif; line-height: 1.5; }
main { max-width: 60rem; margin: 0 auto; padding: 2rem; }
""",
    "script.js": """// {title}
console.log("{title} loaded");
""",
    "README.md": "# {title}\n\nPlain HTML/CSS/JS project. Open index.html or run a dev server.\n",
}

NODE_TEMPLATE = {
    "index.js": "// {title}\nconsole.log('Hello from {title}');\n",
    "README.md": "# {title}\n\nNode project. Run with `npm start`.\n",
}

PYTHON_TEMPLATE = {
    "main.py": '"""{title}"""\n\n\ndef main() -> None:\n    print("Hello from {title}")\n\n\nif __name__ == "__main__":\n    main()\n',
    "requirements.txt": "",
    "README.md": "# {title}\n\nPython project. Run with `python3 main.py`.\n",
    ".gitignore": ".venv/\n__pycache__/\n",
}


def _write_template(folder: Path, files: dict[str, str], title: str) -> None:
    for rel, content in files.items():
        f = folder / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(content.replace("{title}", title))


@tool("create_project", "Create a new project folder from a template: html (plain HTML/CSS/JS), vite, node, or python.",
      {"name": {"type": "string"}, "template": {"type": "string", "enum": ["html", "vite", "node", "python"]}},
      required=["name"], category="dev", timeout=240)
async def create_project(name: str, template: str = "html"):
    folder = resolve_project(name)
    if folder.exists() and any(folder.iterdir()):
        return {"error": f"{folder} already exists and isn't empty"}
    title = name.strip()
    folder.parent.mkdir(parents=True, exist_ok=True)
    if template == "vite":
        # create-vite accepts an absolute target folder, so cwd doesn't matter.
        r = await run(["npx", "--yes", "create-vite@latest", str(folder), "--template", "vanilla", "--no-interactive"],
                      timeout=180)
        if not folder.exists():
            return {"error": f"Vite scaffold failed: {r.err[:300]}"}
    else:
        folder.mkdir(parents=True, exist_ok=True)
        if template == "node":
            _write_template(folder, NODE_TEMPLATE, title)
            pkg = {"name": folder.name, "version": "0.1.0", "private": True, "type": "module",
                   "scripts": {"start": "node index.js", "dev": "node --watch index.js"}}
            (folder / "package.json").write_text(json.dumps(pkg, indent=2) + "\n")
            (folder / ".gitignore").write_text("node_modules/\n")
        elif template == "python":
            _write_template(folder, PYTHON_TEMPLATE, title)
        else:
            _write_template(folder, HTML_TEMPLATE, title)
    if folder.exists():
        await run(["git", "init", "-q", str(folder)])
    return {"created": str(folder), "template": template,
            "spoken": f"{title} is ready in your WebsiteBuild folder, sir."}


# ============================================================================ dev servers
def _load_servers() -> dict:
    try:
        return json.loads(SERVERS_FILE.read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def _save_servers(data: dict) -> None:
    SERVERS_FILE.write_text(json.dumps(data, indent=2))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _dev_command(folder: Path) -> list[str]:
    pkg = folder / "package.json"
    if pkg.exists():
        scripts = json.loads(pkg.read_text()).get("scripts", {})
        for s in ("dev", "start", "serve"):
            if s in scripts:
                return ["npm", "run", s]
    if (folder / "manage.py").exists():
        return ["python3", "manage.py", "runserver"]
    return ["python3", "-m", "http.server", "5500"]


@tool("start_dev_server", "Start a project's dev server (npm run dev / start, or a static server) and report its URL.",
      {"project": {"type": "string"}}, required=["project"], category="dev", timeout=40)
async def start_dev_server(project: str):
    folder = resolve_project(project)
    if not folder.exists():
        return {"error": f"no project at {folder}"}
    servers = _load_servers()
    existing = servers.get(folder.name)
    if existing and _alive(existing["pid"]):
        return {"already_running": True, **existing}
    if (folder / "package.json").exists() and not (folder / "node_modules").exists():
        await run(["npm", "install", "--prefix", str(folder)], timeout=180)
    cmd = _dev_command(folder)
    log_path = settings.logs_dir / f"devserver-{folder.name}.log"
    logf = open(log_path, "w")
    proc = subprocess.Popen(cmd, cwd=folder, stdout=logf, stderr=subprocess.STDOUT, start_new_session=True)
    url = None
    for _ in range(30):                      # look for the URL in its output for up to ~6 s
        await asyncio.sleep(0.2)
        text = log_path.read_text(errors="ignore")
        m = re.search(r"https?://(localhost|127\.0\.0\.1|0\.0\.0\.0)(:\d+)?[^\s]*", text)
        if m:
            url = m.group(0).replace("0.0.0.0", "localhost")
            break
        if proc.poll() is not None:
            return {"error": f"dev server exited: {text[-300:]}"}
    if not url and "http.server" in cmd:
        url = "http://localhost:5500"
    servers[folder.name] = {"pid": proc.pid, "cmd": " ".join(cmd), "url": url, "folder": str(folder),
                            "started": time.strftime("%H:%M")}
    _save_servers(servers)
    return {"started": folder.name, "url": url, "pid": proc.pid,
            "spoken": f"{folder.name} is running{' at ' + url.split('//')[1] if url else ''}."}


@tool("stop_dev_server", "Stop a running dev server by project name, or 'all'.", {"project": {"type": "string"}},
      required=["project"], category="dev")
async def stop_dev_server(project: str):
    servers = _load_servers()
    names = list(servers) if project.lower() == "all" else [resolve_project(project).name]
    stopped = []
    for n in names:
        info = servers.pop(n, None)
        if info and _alive(info["pid"]):
            try:
                os.killpg(os.getpgid(info["pid"]), signal.SIGTERM)
            except OSError:
                os.kill(info["pid"], signal.SIGTERM)
            stopped.append(n)
    _save_servers(servers)
    if not stopped:
        return {"error": "nothing was running", "spoken": "Nothing was running, sir."}
    return {"stopped": stopped}


@tool("list_dev_servers", "List dev servers BLINK started that are still running.", category="dev")
async def list_dev_servers():
    servers = {n: s for n, s in _load_servers().items() if _alive(s["pid"])}
    _save_servers(servers)
    return {"running": servers}


# ============================================================================ scripts & git
@tool("run_script", "Run an npm script (e.g. build, test, lint) or a python file inside a project; returns the output tail.",
      {"project": {"type": "string"}, "script": {"type": "string", "description": "npm script name or a .py file"}},
      required=["project", "script"], category="dev", timeout=320)
async def run_script(project: str, script: str):
    folder = resolve_project(project)
    if not folder.exists():
        return {"error": f"no project at {folder}"}
    if script.endswith(".py"):
        cmd = ["python3", str(folder / script)]
    else:
        cmd = ["npm", "run", script, "--prefix", str(folder)]
    r = await run(cmd, timeout=300)
    return {"ok": r.ok, "exit_code": r.code, "output": (r.out + "\n" + r.err).strip()[-2000:]}


async def _git(folder: Path, *args: str, timeout: float = 60) -> tuple[bool, str]:
    r = await run(["git", "-C", str(folder), *args], timeout=timeout)
    return r.ok, (r.out or r.err)


@tool("git_status", "Show git status (branch, changed files) for a project.", {"project": {"type": "string"}},
      required=["project"], category="dev")
async def git_status(project: str):
    folder = resolve_project(project)
    ok, out = await _git(folder, "status", "--short", "--branch")
    return {"status": out[:2000]} if ok else {"error": out}


@tool("git_commit", "Stage all changes and commit them in a project.",
      {"project": {"type": "string"}, "message": {"type": "string"}}, required=["project", "message"],
      risk="confirm", category="dev",
      readback=lambda a: f"Committing everything in {a['project']} with the message '{a['message']}'. Shall I, sir?")
async def git_commit(project: str, message: str):
    folder = resolve_project(project)
    ok, out = await _git(folder, "add", "-A")
    if not ok:
        return {"error": out}
    ok, out = await _git(folder, "commit", "-m", message)
    return {"committed": True, "output": out[:500], "spoken": "Committed."} if ok else {"error": out[:500]}


@tool("git_push", "Push a project's current branch to its remote.", {"project": {"type": "string"}},
      required=["project"], risk="confirm", category="dev", timeout=120,
      readback=lambda a: f"Pushing {a['project']} to its remote. Shall I, sir?")
async def git_push(project: str):
    folder = resolve_project(project)
    ok, out = await _git(folder, "push", timeout=110)
    return {"pushed": True, "output": out[-500:], "spoken": "Pushed."} if ok else {"error": out[-500:]}


# ============================================================================ trash
@tool("move_to_trash", "Delete a file or folder by moving it to the Trash (recoverable).",
      {"path": {"type": "string"}}, required=["path"], risk="confirm", category="dev",
      readback=lambda a: f"Moving {Path(a['path']).name} to the Trash. Shall I, sir?")
async def move_to_trash(path: str):
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = resolve_project(path)
    if not p.exists():
        return {"error": f"{p} doesn't exist"}
    r = await osascript(f"tell application \"Finder\" to delete (POSIX file {q(str(p.resolve()))})")
    return {"trashed": str(p), "spoken": "It's in the Trash."} if r.ok else {"error": r.err}


# ============================================================================ Claude Code hand-off
def _dev_build_readback(a: dict) -> str:
    """Project and job, short enough to listen to (the job itself can be several paragraphs)."""
    folder = resolve_project(a["project"])
    job = " ".join(str(a["instruction"]).split())
    if len(job) > 220:
        job = job[:220].rsplit(" ", 1)[0].rstrip(",;:.") + ", and some more detail"
    where = folder.name if folder.exists() else f"a new project, {folder.name}"
    return f"I'd have Claude work on {where}. The job: {job.rstrip('.')}. Shall I start it, sir?"


@tool("dev_build", "Hand a substantial coding job to Claude Code (scaffold an app, add a feature, multi-file changes, "
                   "fix a bug) inside a project folder. Runs in the background; BLINK announces when it's done.",
      {"project": {"type": "string"}, "instruction": {"type": "string", "description": "detailed description of the job"}},
      required=["project", "instruction"], category="dev", risk="confirm", readback=_dev_build_readback)
async def dev_build(project: str, instruction: str):
    from blink.brain.claude_code import ClaudeCodeProvider
    provider = ClaudeCodeProvider()
    if not provider.available():
        return {"error": "Claude Code isn't installed or logged in"}
    folder = resolve_project(project)

    async def job():
        try:
            summary = await provider.run_dev_task(instruction, folder)
            await notify(f"Sir, the {folder.name} job is finished. {summary}")
        except Exception as e:
            await notify(f"The {folder.name} build ran into trouble, sir: {str(e)[:150]}")

    task = asyncio.create_task(job())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"started": True, "folder": str(folder),
            "spoken": f"Claude's on it in {folder.name}. I'll let you know when it's done."}
