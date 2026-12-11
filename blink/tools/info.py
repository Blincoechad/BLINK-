"""
Information on demand — all free, no keys:
  time/date, weather (Open-Meteo), web search (DuckDuckGo), news (RSS),
  stocks (Yahoo Finance public chart endpoint), crypto (CoinGecko), summarise a URL.
Tavily / Brave are used for search only if their keys are set AND the budget allows.
"""
from __future__ import annotations

import asyncio
import html
import re
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from blink.config import settings
from blink.context import SituationalContext
from blink.tools.registry import tool

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) BLINK-assistant"}
_context = SituationalContext()

CRYPTO_IDS = {"btc": "bitcoin", "bitcoin": "bitcoin", "eth": "ethereum", "ethereum": "ethereum", "sol": "solana",
              "solana": "solana", "doge": "dogecoin", "dogecoin": "dogecoin", "xrp": "ripple", "ada": "cardano",
              "cardano": "cardano", "ltc": "litecoin", "litecoin": "litecoin"}

NEWS_FEEDS = {
    "top": "https://feeds.bbci.co.uk/news/rss.xml",
    "world": "https://feeds.bbci.co.uk/news/world/rss.xml",
    "us": "https://feeds.bbci.co.uk/news/world/us_and_canada/rss.xml",
    "technology": "https://feeds.bbci.co.uk/news/technology/rss.xml",
    "business": "https://feeds.bbci.co.uk/news/business/rss.xml",
    "science": "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml",
    "florida": "https://news.google.com/rss/search?q=Lakeland+Florida&hl=en-US&gl=US&ceid=US:en",
}


# --------------------------------------------------------------------- time
@tool("get_time", "Current local time, date and day of the week.", category="core")
async def get_time():
    now = datetime.now(ZoneInfo(settings.timezone))
    return {"time": now.strftime("%-I:%M %p"), "date": now.strftime("%A, %B %-d, %Y"), "timezone": settings.timezone}


# --------------------------------------------------------------------- weather
@tool("get_weather", "Weather now and the forecast for today and the next two days (Lakeland, FL by default).",
      {"day": {"type": "string", "enum": ["today", "tomorrow", "day_after"], "description": "which day"}},
      category="core")
async def get_weather(day: str = "today"):
    w = await _context.fetch_weather(force=False)
    if not w:
        return {"error": "weather service unreachable"}
    idx = {"today": 0, "tomorrow": 1, "day_after": 2}.get(day, 0)
    d = w["days"][idx] if len(w["days"]) > idx else {}
    return {"location": settings.location, "now": {k: w[k] for k in ("temp", "feels_like", "conditions", "humidity", "wind_mph")},
            "day": day, "forecast": d, "units": "Fahrenheit, mph"}


# --------------------------------------------------------------------- search
async def _ddg(query: str, max_results: int = 5, news: bool = False) -> list[dict]:
    def run():
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS  # older package name
        with DDGS() as d:
            fn = d.news if news else d.text
            return list(fn(query, max_results=max_results))
    return await asyncio.to_thread(run)


async def _tavily(query: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post("https://api.tavily.com/search", json={"api_key": settings.tavily_api_key, "query": query,
                                                                  "max_results": 5})
        r.raise_for_status()
        return [{"title": x["title"], "href": x["url"], "body": x["content"]} for x in r.json().get("results", [])]


@tool("web_search", "Search the web (DuckDuckGo) and return the top results with snippets.",
      {"query": {"type": "string"}}, required=["query"], category="info")
async def web_search(query: str):
    from blink.cost.tracker import get_tracker
    tracker = get_tracker()
    results = []
    if settings.tavily_api_key and tracker.can_spend(0.008):
        try:
            results = await _tavily(query)
            tracker.log("tavily", "search", "search", cost=0.008)
        except httpx.HTTPError:
            results = []
    if not results:
        try:
            results = await _ddg(query)
            tracker.log("duckduckgo", "ddgs", "search")
        except Exception as e:
            return {"error": f"search failed: {e}"}
    return {"query": query, "results": [
        {"title": r.get("title"), "url": r.get("href") or r.get("url"), "snippet": (r.get("body") or "")[:300]}
        for r in results[:5]
    ]}


@tool("get_news", "Latest news headlines. Topics: top, world, us, technology, business, science, florida, or any search term.",
      {"topic": {"type": "string"}}, category="info")
async def get_news(topic: str = "top"):
    import feedparser
    url = NEWS_FEEDS.get(topic.lower().strip())
    if not url:
        q = httpx.QueryParams({"q": topic, "hl": "en-US", "gl": "US", "ceid": "US:en"})
        url = f"https://news.google.com/rss/search?{q}"
    try:
        async with httpx.AsyncClient(timeout=10, headers=UA, follow_redirects=True) as c:
            r = await c.get(url)
        feed = feedparser.parse(r.text)
    except httpx.HTTPError as e:
        return {"error": f"news unavailable: {e}"}
    items = [{"title": html.unescape(e.get("title", "")), "source": e.get("source", {}).get("title", "")}
             for e in feed.entries[:6]]
    return {"topic": topic, "headlines": items}


# --------------------------------------------------------------------- markets
@tool("get_stock_price", "Current stock or ETF price and today's change, by ticker symbol (e.g. AAPL, TSLA, SPY).",
      {"symbol": {"type": "string"}}, required=["symbol"], category="info")
async def get_stock_price(symbol: str):
    symbol = symbol.upper().strip()
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d"
    try:
        async with httpx.AsyncClient(timeout=8, headers=UA) as c:
            r = await c.get(url)
            r.raise_for_status()
            meta = r.json()["chart"]["result"][0]["meta"]
    except (httpx.HTTPError, KeyError, IndexError, TypeError):
        return {"error": f"couldn't get a price for {symbol}"}
    price, prev = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
    change = (price - prev) / prev * 100 if price and prev else None
    return {"symbol": symbol, "price": price, "currency": meta.get("currency", "USD"),
            "change_pct": round(change, 2) if change is not None else None}


@tool("get_crypto_price", "Current cryptocurrency price in USD and 24-hour change (bitcoin, ethereum, solana...).",
      {"coin": {"type": "string"}}, required=["coin"], category="info")
async def get_crypto_price(coin: str):
    cid = CRYPTO_IDS.get(coin.lower().strip(), coin.lower().strip())
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get("https://api.coingecko.com/api/v3/simple/price",
                            params={"ids": cid, "vs_currencies": "usd", "include_24hr_change": "true"})
            r.raise_for_status()
            data = r.json().get(cid)
    except httpx.HTTPError as e:
        return {"error": f"crypto price unavailable: {e}"}
    if not data:
        return {"error": f"unknown coin {coin}"}
    return {"coin": cid, "usd": data["usd"], "change_24h_pct": round(data.get("usd_24h_change", 0), 2)}


# --------------------------------------------------------------------- URLs
def html_to_text(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript|svg|nav|footer|header).*?</\1>", " ", page)
    page = re.sub(r"(?s)<[^>]+>", " ", page)
    return re.sub(r"\s+", " ", html.unescape(page)).strip()


@tool("read_url", "Fetch a web page and return its main text so you can summarise or answer questions about it.",
      {"url": {"type": "string"}}, required=["url"], category="info")
async def read_url(url: str):
    if not url.startswith("http"):
        url = "https://" + url
    try:
        async with httpx.AsyncClient(timeout=12, headers=UA, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
    except httpx.HTTPError as e:
        return {"error": f"couldn't open the page: {e}"}
    title = re.search(r"(?is)<title>(.*?)</title>", r.text)
    return {"url": str(r.url), "title": html.unescape(title.group(1).strip()) if title else "",
            "text": html_to_text(r.text)[:5000]}
