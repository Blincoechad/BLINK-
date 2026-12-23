"""
Screen control: which apps BLINK may touch. Enforced in Python before every action,
whatever the model asks for.

  blocked       never read or operated: password managers, Keychain Access, System Settings,
                banking / trading apps and sites, BLINK's own windows
  view_only     may be read and screenshotted, never clicked or typed into: terminals, code editors
  allowed       on SCREEN_CONTROL_APPS, or approved aloud for this job
  needs_approval  anything else: BLINK asks "yes" first (that approval lasts one job)
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from blink.control.mac import AppInfo

BLOCKED_BUNDLES = {
    "com.apple.keychainaccess", "com.apple.Passwords", "com.apple.systempreferences", "com.apple.Settings",
    "com.apple.SecurityAgent", "com.apple.LocalAuthentication.UIAgent",
    "com.1password.1password", "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.lastpass.LastPass",
    "com.dashlane.dashlanephonefinal", "org.keepassxc.keepassxc", "com.keepersecurity.keeper",
    "com.github.Electron",                                # BLINK's orb and HUD
}
# Banks and card issuers by name (whole words), for both app names and window titles / URLs.
BANK_BRANDS = (
    "chase", "wells fargo", "bank of america", "capital one", "citi", "citibank", "us bank", "pnc", "ally",
    "discover", "american express", "amex", "truist", "td bank", "navy federal", "usaa", "synchrony", "barclays",
    "hsbc", "santander", "regions", "fifth third", "huntington", "keybank", "m&t", "suncoast", "fidelity",
)
# Lower-case words that block an app by name, or a window by title / URL.
BLOCKED_APP_WORDS = (
    "1password", "bitwarden", "lastpass", "dashlane", "keepass", "keeper", "enpass", "nordpass", "proton pass",
    "keychain", "passwords", "system settings", "system preferences", "blink",
    "bank", "credit union", "robinhood", "webull", "schwab", "fidelity", "vanguard", "e*trade", "etrade",
    "ameritrade", "thinkorswim", "interactive brokers", "tws", "coinbase", "binance", "kraken", "gemini",
    "metamask", "ledger live", "trezor", "exodus", "paypal", "venmo", "cash app", "zelle", "sofi", "chime",
    "quicken", "trading", "brokerage", "electron",
)
BLOCKED_SITE_WORDS = (
    "bank", "chase.com", "wellsfargo", "bankofamerica", "capitalone", "citi.com", "usbank", "pnc.com", "ally.com",
    "discover.com", "americanexpress", "amex", "paypal", "venmo", "cash.app", "zelle", "robinhood", "webull",
    "schwab", "fidelity", "vanguard", "etrade", "e*trade", "tdameritrade", "interactivebrokers", "coinbase",
    "binance", "kraken", "crypto.com", "sofi.com", "chime.com", "brokerage", "credit union", "sign in to your account",
    "1password", "bitwarden", "lastpass", "passwords.google",
)
VIEW_ONLY_BUNDLES = {
    "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty",
    "org.alacritty", "net.kovidgoyal.kitty", "com.microsoft.VSCode", "com.todesktop.230313mzl4w4u92",
    "com.apple.dt.Xcode", "com.sublimetext.4", "dev.zed.Zed", "com.panic.Nova", "com.jetbrains.pycharm",
    "com.jetbrains.intellij", "com.jetbrains.WebStorm",
}
VIEW_ONLY_WORDS = ("terminal", "iterm", "warp", "ghostty", "alacritty", "kitty", "visual studio code", "code",
                   "cursor", "xcode", "sublime", "zed", "nova", "pycharm", "intellij", "webstorm", "windsurf")

ALLOWED, VIEW_ONLY, BLOCKED, NEEDS_APPROVAL = "allowed", "view_only", "blocked", "needs_approval"


@dataclass
class Verdict:
    kind: str
    reason: str = ""

    @property
    def can_write(self) -> bool:
        return self.kind == ALLOWED

    @property
    def can_read(self) -> bool:
        return self.kind in (ALLOWED, VIEW_ONLY, NEEDS_APPROVAL)


@dataclass
class Policy:
    allowed_apps: list[str]
    own_pids: set[int] = field(default_factory=lambda: {os.getpid()})
    approved: set[str] = field(default_factory=set)       # this job only

    def classify(self, app: "AppInfo | None", window_title: str = "", url: str = "") -> Verdict:
        if app is None:
            return Verdict(BLOCKED, "no app is in front")
        name, bundle = app.name.lower(), (app.bundle_id or "")
        if (app.pid in self.own_pids or bundle in BLOCKED_BUNDLES or _has_word(name, BLOCKED_APP_WORDS)
                or _has_word(name, BANK_BRANDS)):
            return Verdict(BLOCKED, f"{app.name} is off limits")
        place = f"{window_title} {url}".lower()
        if place.strip() and (_has_word(place, BLOCKED_SITE_WORDS) or _has_word(place, BANK_BRANDS)):
            return Verdict(BLOCKED, "that page looks like banking, payments or passwords, which are off limits")
        if bundle in VIEW_ONLY_BUNDLES or _has_word(name, VIEW_ONLY_WORDS):
            return Verdict(VIEW_ONLY, f"{app.name} is view-only: I can look but not click or type")
        if self._listed(app):
            return Verdict(ALLOWED)
        return Verdict(NEEDS_APPROVAL, f"{app.name} isn't on my list of apps to control")

    def approve_for_job(self, app_name: str) -> None:
        self.approved.add(app_name.lower())

    def end_job(self) -> None:
        self.approved.clear()

    def _listed(self, app: "AppInfo") -> bool:
        names = {a.strip().lower() for a in self.allowed_apps if a.strip()} | self.approved
        return app.name.lower() in names or (app.bundle_id or "").lower() in names


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Whole-word (or whole-phrase) match, so 'code' matches 'Code' but not 'Xcode' or 'barcode'."""
    return any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) for w in words)


# ---------------------------------------------------------------------------- spoken yes
# Labels that send, post, submit, buy, delete, overwrite or change an account.
RISKY_WORDS = (
    "send", "send now", "post", "publish", "tweet", "reply", "reply all", "forward", "submit", "confirm",
    "buy", "purchase", "pay", "place order", "order", "checkout", "check out", "subscribe", "unsubscribe",
    "donate", "transfer", "delete", "remove", "erase", "trash", "move to trash", "empty trash", "discard",
    "overwrite", "replace", "don't save", "revert", "sign out", "log out", "logout", "sign in", "log in",
    "change password", "reset", "deactivate", "close account", "share", "invite", "accept", "decline",
    "upload", "install", "uninstall", "allow", "grant", "approve", "book", "reserve", "schedule send",
)
# Per app: labels that look risky but aren't there (Calculator's backspace is "Delete").
SAFE_IN_APP = {
    "calculator": {"*"},                          # nothing in Calculator sends, buys or deletes data
    "calendar": {"today", "day", "week", "month", "year"},
    "notes": set(), "textedit": set(),
}
# Apps where Return in a text box sends a message.
MESSAGING_APPS = ("messages", "mail", "slack", "discord", "microsoft teams", "teams", "whatsapp", "telegram",
                  "signal", "messenger", "outlook", "zoom", "facetime", "skype", "wechat", "spark", "airmail")
TEXT_EDITING_APPS = ("textedit", "notes", "pages", "microsoft word", "stickies")
# Key presses that send, submit, delete or overwrite in most apps.
RISKY_COMBOS = {"cmd+return", "ctrl+return", "shift+cmd+return", "cmd+delete", "shift+cmd+delete",
                "alt+cmd+delete", "cmd+backspace", "cmd+s", "shift+cmd+s", "cmd+d", "shift+cmd+d"}


def needs_yes(app_name: str, *, label: str = "", role: str = "", keys: str = "",
              focused_role: str = "", known_label: bool = True) -> str:
    """
    Should BLINK get a spoken "yes" before this action? Returns the reason ("" = go ahead).
    Considers the app as well as the label, and asks whenever it can't tell.
    """
    app = (app_name or "").lower()
    safe = SAFE_IN_APP.get(app)
    if keys:
        combo = keys.lower().replace(" ", "")
        if combo in RISKY_COMBOS and not (safe and "*" in safe):
            return f"pressing {keys} may send, delete or overwrite something"
        if combo in ("return", "enter"):
            if safe and "*" in safe:
                return ""
            if _has_word(app, MESSAGING_APPS):
                return f"pressing Return in {app_name} may send a message"
            if focused_role in ("AXTextArea",) and _has_word(app, TEXT_EDITING_APPS):
                return ""
            if focused_role in ("AXTextField", "AXSearchField", "AXComboBox", ""):
                if focused_role == "AXSearchField":
                    return ""
                return f"pressing Return here may submit a form in {app_name}" if app not in SAFE_IN_APP else ""
        return ""
    text = (label or "").lower().strip()
    if not text and not known_label:
        # An unlabeled control in an app we don't know: can't tell what it does.
        return "" if app in SAFE_IN_APP or role not in ("AXButton", "AXMenuItem") else \
            f"I can't tell what that unlabeled button in {app_name} does"
    if safe and ("*" in safe or text in safe):
        return ""
    if _has_word(text, RISKY_WORDS):
        return f"'{label}' in {app_name} may send, buy, delete or change something"
    return ""
