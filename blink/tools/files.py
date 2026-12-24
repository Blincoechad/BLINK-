"""
Find a file or folder by its spoken name and open it.

"Open WebsiteBuild", "open my B_L_I_N_K folder", "open cleaning site build on my desktop":
spoken names rarely match the real ones letter for letter (CleaningSiteBuild, FinalProjectPM,
B_L_I_N_K), so instead of guessing a path the brain calls `find_and_open`, which asks Spotlight
(`mdfind`, home folder only) and compares names with spaces, case and punctuation ignored.

Ranking: exact name match > name starts with / contains the words > weaker hits; a match nested
inside another match drops out (B_L_I_N_K/blink is part of B_L_I_N_K); a spoken
location ("on my desktop", "in iCloud") narrows the field; among equals, the one used or changed
much more recently wins. Still a tie: Blink asks which one. Nothing found: Blink says so.
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from blink.tools.macos import run
from blink.tools.registry import tool

HOME = Path.home()
ICLOUD = HOME / "Library" / "Mobile Documents" / "com~apple~CloudDocs"

# Never offer things inside these folders (unless the user's home-level folder itself).
SKIP_DIRS = {"node_modules", ".git", ".venv", "venv", "__pycache__", "site-packages", ".Trash", "Caches",
             "vendor", "bower_components", ".next", ".cache", "DerivedData"}
LOCATIONS = {
    "desktop": [HOME / "Desktop"],
    "documents": [HOME / "Documents"],
    "downloads": [HOME / "Downloads"],
    "icloud": [ICLOUD, HOME / "iCloud Drive (Archive)"],
    "pictures": [HOME / "Pictures"],
    "home": [HOME],
}
CLEAR_WINNER_DAYS = 60          # one match used/changed this much more recently than the next wins outright
MAX_CHOICES = 5


def norm(text: str) -> str:
    """'Cleaning Site Build' == 'CleaningSiteBuild' == 'cleaning-site_build' -> 'cleaningsitebuild'."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def clean_spoken_name(name: str) -> tuple[str, str | None]:
    """Drop 'my'/'the' and a trailing 'folder'/'file' that the brain may pass along. Returns (name, kind)."""
    n = name.strip().strip("\"'.,!?")
    kind = None
    m = re.search(r"\s+(folder|directory|file)$", n, re.I)
    if m:
        kind = "file" if m.group(1).lower() == "file" else "folder"
        n = n[: m.start()]
    n = re.sub(r"^(my|the|our)\s+", "", n, flags=re.I).strip()
    return n, kind


@dataclass
class Candidate:
    path: Path
    tier: int                   # 0 exact name, 1 starts with / contains, 2 all words somewhere
    recency: float = 0.0        # unix time: last used (Spotlight) or modified, whichever is later

    @property
    def is_dir(self) -> bool:
        return self.path.is_dir()

    def describe(self) -> str:
        """Speakable location: 'CleaningSiteBuild on your Desktop'."""
        parent = self.path.parent
        try:
            if parent == HOME:
                where = "your home folder"
            elif ICLOUD in (parent, *parent.parents):
                rel = parent.relative_to(ICLOUD)
                where = "iCloud Drive" + (f" in {rel}" if str(rel) != "." else "")
            else:
                where = "your " + str(parent.relative_to(HOME)).replace("/", " / ")
        except ValueError:
            where = str(parent)
        return f"{self.path.name} in {where}"


def _skippable(p: Path) -> bool:
    try:
        rel = p.relative_to(HOME)
    except ValueError:
        return True
    parents = rel.parts[:-1]
    if any(part in SKIP_DIRS or part.endswith((".app", ".photoslibrary", ".bundle", ".framework")) for part in parents):
        return True
    if any(part.startswith(".") for part in rel.parts):
        return True
    if parents and parents[0] == "Library":               # only iCloud Drive inside ~/Library
        return not (len(parents) >= 3 and parents[1] == "Mobile Documents" and parents[2] == "com~apple~CloudDocs")
    return False


def _tier(name: str, query: str) -> int | None:
    stem = name.rsplit(".", 1)[0] if "." in name.strip(".") else name
    q = norm(query)
    if not q:
        return None
    if norm(name) == q or norm(stem) == q:
        return 0
    if norm(stem).startswith(q) or q in norm(stem):
        return 1
    words = [w for w in re.split(r"\s+", query.lower()) if w]
    if len(words) > 1 and all(norm(w) in norm(name) for w in words):
        return 2
    return None


async def _mdfind(query: str) -> list[str]:
    args = ["mdfind", "-onlyin", str(HOME), "-name", query]
    r = await run(args, timeout=10)
    return [line for line in r.out.splitlines() if line.startswith("/")] if r.ok else []


async def _recency(paths: list[Path]) -> dict[Path, float]:
    """Latest of Spotlight's 'last used' date and the modification time."""
    out = {p: _mtime(p) for p in paths}
    if not paths:
        return out
    r = await run(["mdls", "-name", "kMDItemLastUsedDate", "-raw", "-nullMarker", "NONE", *map(str, paths)], timeout=10)
    if r.ok:
        for p, value in zip(paths, r.out.split("\0")):
            try:
                used = datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S %z").timestamp()
                out[p] = max(out[p], used)
            except ValueError:
                pass
    return out


def _mtime(p: Path) -> float:
    try:
        return p.stat().st_mtime
    except OSError:
        return 0.0


def _in_location(p: Path, location: str | None) -> bool:
    roots = LOCATIONS.get(norm(location or "").replace("drive", ""), [])
    return any(root == p or root in p.parents for root in roots)


async def find_matches(name: str, kind: str | None = None, location: str | None = None) -> list[Candidate]:
    """Best matches first (only the best tier is returned)."""
    query, spoken_kind = clean_spoken_name(name)
    kind = (kind or "").lower()
    if kind not in ("folder", "file"):
        kind = spoken_kind or "any"            # "budget folder" -> folder, unless the brain said otherwise
    if not norm(query):
        return []
    seen: dict[Path, int] = {}

    def consider(paths: list[str]) -> None:
        for s in paths:
            p = Path(s)
            if p in seen or _skippable(p):
                continue
            t = _tier(p.name, query)
            if t is None:
                continue
            if kind == "folder" and not p.is_dir() or kind == "file" and p.is_dir():
                continue
            seen[p] = t

    consider(await _mdfind(query))
    compact = norm(query)
    if compact != query.lower():
        consider(await _mdfind(compact))                                   # "cleaning site build" -> CleaningSiteBuild
    if 3 <= len(compact) <= 12 and " " not in query.strip():
        # Spelled-out names: "blink" -> B_L_I_N_K. Spotlight splits names at _ - . and spaces, so search the
        # letters as separate words (wildcards don't work across those separators), keep exact spellings only.
        found = await _mdfind(" ".join(compact))
        consider([s for s in found if norm(Path(s).name) == compact or norm(Path(s).stem) == compact])
    if not seen:
        return []

    best = min(seen.values())
    cands = [Candidate(p, t) for p, t in seen.items() if t == best]
    # A match inside another match is part of it (B_L_I_N_K/blink is BLINK's source folder): keep the outer one.
    outer = [c for c in cands if not any(o.path in c.path.parents for o in cands)]
    cands = outer or cands
    if location and norm(location) not in ("", "anywhere", "mac", "computer"):
        here = [c for c in cands if _in_location(c.path, location)]
        cands = here or cands                         # a wrong guess about the location shouldn't hide the match
    rec = await _recency([c.path for c in cands])
    for c in cands:
        c.recency = rec.get(c.path, 0.0)
    cands.sort(key=lambda c: (-c.recency, len(c.path.parts)))
    return cands


@tool("find_and_open",
      "Find a file or folder on Chad's Mac by the name he SAID and open it (Finder for folders, the default app "
      "for files). ALWAYS use this when he asks to open/show a folder, project folder or document by name — e.g. "
      "'open WebsiteBuild', 'open my B_L_I_N_K folder', 'open cleaning site build on my desktop'. Pass the name as "
      "spoken; never guess a path. If it returns `choices`, ask him which one (read the short descriptions), then "
      "call open_file with that choice's path. If it returns an error, tell him nothing matched.",
      {"name": {"type": "string", "description": "the file or folder name as spoken, e.g. 'cleaning site build'"},
       "kind": {"type": "string", "enum": ["folder", "file", "any"], "description": "folder or file, if he said"},
       "location": {"type": "string",
                    "description": "where he said it is, if he did: desktop, documents, downloads, icloud, home"}},
      required=["name"], category="mac", timeout=30.0)
async def find_and_open(name: str, kind: str = "any", location: str | None = None, exact: bool = False):
    """`exact` (not offered to the brain): only a name that matches exactly counts, never "contains"."""
    started = time.time()
    cands = await find_matches(name, kind, location)
    if exact:
        cands = [c for c in cands if c.tier == 0]
    query = clean_spoken_name(name)[0]
    if not cands:
        what = {"folder": "folder", "file": "file"}.get((kind or "").lower(), "file or folder")
        return {"error": f"no {what} called '{query}' in the home folder",
                "spoken": f"I couldn't find a {what} called {query}, sir."}
    top = cands[0]
    clear = len(cands) == 1 or top.recency - cands[1].recency > CLEAR_WINNER_DAYS * 86400
    if not clear:
        choices = [{"path": str(c.path), "description": c.describe(),
                    "last_used": datetime.fromtimestamp(c.recency).strftime("%Y-%m-%d") if c.recency else "unknown"}
                   for c in cands[:MAX_CHOICES]]
        return {"choices": choices, "count": len(cands),
                "ask_user": f"I found {len(cands)} matches for '{query}'. Ask which one he means."}
    r = await run(["open", str(top.path)])
    if not r.ok:
        return {"error": f"found {top.path} but couldn't open it: {r.err or 'unknown error'}"}
    return {"opened": str(top.path), "kind": "folder" if top.is_dir else "file", "other_matches": len(cands) - 1,
            "secs": round(time.time() - started, 2), "spoken": f"Opening {top.path.name}, sir."}


__all__ = ["find_and_open", "find_matches", "norm", "clean_spoken_name"]
