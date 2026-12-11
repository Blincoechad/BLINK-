"""
Adapters for Chad's own apps: JobFisher (job-search dashboard) and MyBudgetDash (budgeting).

Each adapter is a small class with a clear interface, so wiring in the real API later
means editing one method. Base URLs come from .env (JOBFISHER_API_URL, BUDGET_API_URL).

Expected endpoints (placeholders — change `PATHS` to match the real apps):
  JobFisher     GET {JOBFISHER_API_URL}/applications?updated_since=ISO
                -> [{"id", "company", "role", "status", "updated_at"}]
  MyBudgetDash  GET {BUDGET_API_URL}/summary?period=week
                -> {"budget": 400, "spent": 250.5, "remaining": 149.5, "top_categories": [...]}
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta

import httpx

from blink.config import settings
from blink.tools.registry import tool


@dataclass
class AppAdapter:
    name: str
    base_url: str

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    async def get(self, path: str, params: dict | None = None):
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(self.base_url + path, params=params)
            r.raise_for_status()
            return r.json()


class JobFisher(AppAdapter):
    PATHS = {"applications": "/applications"}

    async def applications(self, since: datetime | None = None) -> list[dict]:
        params = {"updated_since": since.isoformat()} if since else None
        data = await self.get(self.PATHS["applications"], params)
        return data if isinstance(data, list) else data.get("applications", [])

    async def recent_updates(self, days: int = 3) -> list[dict]:
        return await self.applications(datetime.now() - timedelta(days=days))


class MyBudgetDash(AppAdapter):
    PATHS = {"summary": "/summary"}

    async def summary(self, period: str = "week") -> dict:
        return await self.get(self.PATHS["summary"], {"period": period})


jobfisher = JobFisher("JobFisher", settings.jobfisher_api_url)
budget = MyBudgetDash("MyBudgetDash", settings.budget_api_url)

NOT_SET_UP = "{app} isn't connected yet, sir. Add {var} to the .env file when its API is ready."


@tool("job_application_updates", "Recent job-application status changes from JobFisher.",
      {"days": {"type": "integer", "description": "look back this many days (default 3)"}}, category="my_apps")
async def job_application_updates(days: int = 3):
    if not jobfisher.configured:
        return {"error": "JobFisher not configured", "spoken": NOT_SET_UP.format(app="JobFisher", var="JOBFISHER_API_URL")}
    try:
        updates = await jobfisher.recent_updates(days)
    except (httpx.HTTPError, json.JSONDecodeError) as e:
        return {"error": f"JobFisher didn't answer: {e}"}
    return {"count": len(updates), "updates": updates[:10]}


@tool("budget_remaining", "How much money is left in Chad's budget this week (or month), from MyBudgetDash.",
      {"period": {"type": "string", "enum": ["week", "month"]}}, category="my_apps", private=True)
async def budget_remaining(period: str = "week"):
    if not budget.configured:
        return {"error": "MyBudgetDash not configured", "spoken": NOT_SET_UP.format(app="MyBudgetDash", var="BUDGET_API_URL")}
    try:
        return await budget.summary(period)
    except (httpx.HTTPError, json.JSONDecodeError) as e:
        return {"error": f"MyBudgetDash didn't answer: {e}"}
