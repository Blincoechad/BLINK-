"""
GitHub (free personal access token in GITHUB_TOKEN): my repos, open PRs and issues, recent commits.
Read-only — pushing code goes through the developer tools' `git_push` (confirm).
"""
from __future__ import annotations

import httpx

from blink.config import settings
from blink.tools.registry import tool

API = "https://api.github.com"


def _ready() -> bool:
    return bool(settings.github_token)


async def _get(path: str, params: dict | None = None):
    headers = {"Authorization": f"Bearer {settings.github_token}", "Accept": "application/vnd.github+json",
               "X-GitHub-Api-Version": "2022-11-28"}
    async with httpx.AsyncClient(timeout=12, headers=headers) as c:
        r = await c.get(API + path, params=params)
    if r.status_code == 401:
        return {"error": "GitHub rejected the token"}
    if r.status_code == 404:
        return {"error": "not found on GitHub"}
    r.raise_for_status()
    return r.json()


def _repo(name: str) -> str:
    return name if "/" in name else f"{settings.github_user}/{name}"


@tool("github_repos", "List Chad's GitHub repositories, most recently updated first.", category="github", available=_ready)
async def github_repos():
    data = await _get("/user/repos", {"sort": "updated", "per_page": 15})
    if isinstance(data, dict):
        return data
    return {"repos": [{"name": r["full_name"], "private": r["private"], "updated": r["updated_at"][:10],
                       "open_issues": r["open_issues_count"]} for r in data]}


@tool("github_pull_requests", "Open pull requests for a repo (name like 'JobFisher' or 'owner/repo'), or across all of Chad's repos.",
      {"repo": {"type": "string"}}, category="github", available=_ready)
async def github_pull_requests(repo: str = ""):
    if repo:
        data = await _get(f"/repos/{_repo(repo)}/pulls", {"state": "open", "per_page": 10})
        if isinstance(data, dict):
            return data
        return {"repo": _repo(repo), "pulls": [{"number": p["number"], "title": p["title"], "author": p["user"]["login"]}
                                               for p in data]}
    data = await _get("/search/issues", {"q": f"is:pr is:open user:{settings.github_user}", "per_page": 10})
    if "error" in data:
        return data
    return {"pulls": [{"title": i["title"], "repo": i["repository_url"].split("/repos/")[1]} for i in data.get("items", [])]}


@tool("github_issues", "Open issues for a repo, or across all of Chad's repos.", {"repo": {"type": "string"}},
      category="github", available=_ready)
async def github_issues(repo: str = ""):
    if repo:
        data = await _get(f"/repos/{_repo(repo)}/issues", {"state": "open", "per_page": 10})
        if isinstance(data, dict):
            return data
        return {"repo": _repo(repo), "issues": [{"number": i["number"], "title": i["title"]}
                                                for i in data if "pull_request" not in i]}
    data = await _get("/search/issues", {"q": f"is:issue is:open user:{settings.github_user}", "per_page": 10})
    if "error" in data:
        return data
    return {"issues": [{"title": i["title"], "repo": i["repository_url"].split("/repos/")[1]} for i in data.get("items", [])]}


@tool("github_recent_commits", "Recent commits on a repo's default branch.", {"repo": {"type": "string"}},
      required=["repo"], category="github", available=_ready)
async def github_recent_commits(repo: str):
    data = await _get(f"/repos/{_repo(repo)}/commits", {"per_page": 8})
    if isinstance(data, dict):
        return data
    return {"repo": _repo(repo), "commits": [
        {"sha": c["sha"][:7], "message": c["commit"]["message"].splitlines()[0][:120],
         "author": c["commit"]["author"]["name"], "date": c["commit"]["author"]["date"][:10]} for c in data]}
