"""
Simple one-step commands answered on this Mac, with no AI call.

parse() turns a sentence into a LocalCommand, or None when it isn't certain. None means the
sentence goes to the brain exactly as before, so a missed match only costs time.

Only harmless, reversible actions belong here: opening an app, website or folder, the volume, the
time. Quitting, deleting, sending, typing and clicking always go through the brain, the read-back
and the spoken yes. Files are left to the brain too: opening one can run it (.command, .app, .pkg).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

# Spoken name -> address. Add your own.
SITES = {
    "youtube": "https://www.youtube.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "google": "https://www.google.com",
}

# What he calls an app -> its real name. macOS can't launch "Chrome" or "Word", and the folder search that
# follows would then open some unrelated folder with that word in its name.
APPS = {
    "chrome": "Google Chrome", "edge": "Microsoft Edge", "word": "Microsoft Word", "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint", "outlook": "Microsoft Outlook", "teams": "Microsoft Teams",
    "vs code": "Visual Studio Code", "vscode": "Visual Studio Code", "code": "Visual Studio Code",
    "zoom": "zoom.us",
}

_LEAD = r"^\W*(?:(?:hey\s+)?blink\W+)?(?:(?:please|(?:can|could|would) you(?: please)?)\s+)?"
_TAIL = r"(?:\s+(?:please|for me|sir|blink))*\W*$"

OPEN_RE = re.compile(_LEAD + r"(?:open(?:\s+up)?|launch|pull\s+up)\s+(?P<name>[\w][\w .&'+-]{0,39}?)" + _TAIL, re.I)
VOLUME_RE = re.compile(_LEAD + r"(?:(?:set|turn|put)\s+)?(?:the\s+|my\s+)?volume\s+(?:up\s+|down\s+)?(?:to\s+|at\s+)?"
                       r"(?P<level>\d{1,3})(?:\s*%|\s+percent)?" + _TAIL, re.I)
MUTE_RE = re.compile(_LEAD + r"(?P<un>un)?mute\s+(?:the\s+|my\s+)?(?:sound|volume|audio|speakers?)" + _TAIL, re.I)
TIME_RE = re.compile(_LEAD + r"(?:what time is it|what(?:'s| is) the time)(?:\s+(?:right\s+)?now)?" + _TAIL, re.I)

# Any of these means more than "open <name>": a second step, something on screen, or a reference only
# the brain can follow.
NOT_A_NAME_RE = re.compile(
    r"\b(?:and|then|or|but|except|with|in|on|at|from|to|for|about|called|named|it|that|this|these|those|them|one|"
    r"first|second|third|last|latest|recent|next|previous|another|other|same|new|all|every|some|"
    r"link|tab|tabs|result|window|windows|menu|page|button|file|files|document|email|message|settings? for)\b", re.I)
DOMAIN_RE = re.compile(r"^(?:[a-z0-9-]+\.)+(?:com|org|net|edu|gov|io|dev|app|co|ai|tv|us)$", re.I)


@dataclass
class LocalCommand:
    kind: str                                                   # open | volume | mute | time
    tries: list[tuple[str, dict]] = field(default_factory=list)  # tools in order; the first success wins
    reply: str = ""                                             # said on success (else the tool's own line)


def parse(text: str) -> LocalCommand | None:
    if TIME_RE.match(text):
        return LocalCommand("time")
    m = VOLUME_RE.match(text)
    if m:
        level = int(m["level"])
        return LocalCommand("volume", [("set_volume", {"level": level})], f"Volume at {level}.") if level <= 100 else None
    m = MUTE_RE.match(text)
    if m:
        mute = not m["un"]
        return LocalCommand("mute", [("set_volume", {"mute": mute})], "Muted." if mute else "Sound's back on, sir.")
    m = OPEN_RE.match(text)
    return _open(m["name"].strip(" .")) if m else None


def _open(spoken: str) -> LocalCommand | None:
    if DOMAIN_RE.match(spoken):
        return LocalCommand("open", [("open_url", {"url": f"https://{spoken.lower()}"})], f"Opening {spoken}, sir.")
    name = re.sub(r"^(?:my|the)\s+", "", spoken, flags=re.I)
    folder = re.search(r"\s+(?:folder|directory)$", name, re.I)
    app = re.search(r"\s+(?:app|application)$", name, re.I)
    bare = name[: (folder or app).start()].strip() if (folder or app) else name
    if not bare or re.match(r"(?:a|an)\s", bare, re.I) or NOT_A_NAME_RE.search(bare):
        return None
    find = ("find_and_open", {"name": bare, "kind": "folder"})
    launch = ("open_app", {"app": APPS.get(bare.lower(), bare)})
    if folder:
        return LocalCommand("open", [find])
    if app:
        return LocalCommand("open", [launch])
    if bare.lower() in SITES:
        return LocalCommand("open", [("open_url", {"url": SITES[bare.lower()]})], f"Opening {bare}, sir.")
    # He didn't say "folder", so only a folder with exactly that name counts; a near miss goes to the brain.
    return LocalCommand("open", [launch, ("find_and_open", {"name": bare, "kind": "folder", "exact": True})])


def time_reply(now: datetime) -> str:
    return f"It's {now.strftime('%-I:%M %p')}, sir."
