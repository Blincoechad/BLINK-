"""
Screen control: which apps BLINK may touch. Enforced in Python before every action,
whatever the model asks for.

  blocked       never read or operated: password managers, Keychain Access, System Settings,
                banking / trading apps and sites, BLINK's own windows
  view_only     may be read and screenshotted, never clicked or typed into: terminals, code editors
  allowed       on SCREEN_CONTROL_APPS (or that list is "*"), or approved aloud for this job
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
# Sites blocked by their real domain (and every subdomain): banking, cards, payments, trading, crypto,
# password managers, account settings. Matched against the page's address, never its title or text.
BLOCKED_DOMAINS = (
    "chase.com", "wellsfargo.com", "bankofamerica.com", "bofa.com", "capitalone.com", "citi.com", "citibank.com",
    "usbank.com", "pnc.com", "ally.com", "discover.com", "americanexpress.com", "amex.com", "truist.com",
    "tdbank.com", "navyfederal.org", "usaa.com", "synchrony.com", "mysynchrony.com", "barclays.com",
    "barclays.co.uk", "barclaycardus.com", "hsbc.com", "santander.com", "santanderbank.com", "regions.com",
    "53.com", "huntington.com", "key.com", "mtb.com", "suncoast.org", "suncoastcreditunion.com", "sofi.com",
    "chime.com", "varo.com", "marcus.com", "goldman.com", "citizensbankonline.com", "becu.org", "penfed.org",
    "paypal.com", "paypal.me", "venmo.com", "cash.app", "cash.me", "squareup.com", "zellepay.com", "wise.com",
    "remitly.com", "westernunion.com", "moneygram.com", "pay.google.com", "wallet.google.com",
    "checkout.stripe.com", "billing.stripe.com", "dashboard.stripe.com", "klarna.com", "affirm.com",
    "afterpay.com",
    "robinhood.com", "webull.com", "schwab.com", "fidelity.com", "vanguard.com", "etrade.com", "tdameritrade.com",
    "interactivebrokers.com", "ibkr.com", "merrilledge.com", "tastytrade.com", "public.com", "stash.com",
    "acorns.com", "betterment.com", "wealthfront.com", "coinbase.com", "binance.com", "binance.us", "kraken.com",
    "crypto.com", "gemini.com", "blockchain.com", "metamask.io", "etoro.com",
    "1password.com", "bitwarden.com", "lastpass.com", "dashlane.com", "keepersecurity.com", "nordpass.com",
    "proton.me/pass", "passwords.google.com", "myaccount.google.com", "accounts.google.com",
    "appleid.apple.com", "account.apple.com", "account.microsoft.com", "login.live.com",
)
# Host labels that mean a bank or credit union whatever the brand ("onlinebanking.mybank.example").
BLOCKED_HOST_PARTS = ("bank", "banking", "creditunion")
BAD_SCHEMES = ("javascript", "data", "file", "vbscript")


def url_host(url: str) -> str:
    from urllib.parse import urlsplit
    u = (url or "").strip()
    if "://" not in u and not u.lower().startswith(BAD_SCHEMES):
        u = "https://" + u
    try:
        return (urlsplit(u).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def bad_scheme(url: str) -> str:
    """javascript:, data:, file: (and vbscript:) addresses are refused. Returns the scheme, or ""."""
    head = (url or "").strip().lower().split(":", 1)[0]
    return head if ":" in (url or "") and head in BAD_SCHEMES else ""


def blocked_site(url: str) -> str:
    """Why this address is off limits ("" = it isn't). Real domain and subdomains only."""
    host = url_host(url)
    if not host:
        return ""
    path = (url or "").lower()
    for d in BLOCKED_DOMAINS:
        dom, _, sub = d.partition("/")
        if host == dom or host.endswith("." + dom):
            if not sub or f"{dom}/{sub}" in path:
                return f"{host} is a banking, payments, trading or passwords site, which is off limits"
    labels = host.split(".")
    if any(part in BLOCKED_HOST_PARTS or part.endswith(("bank", "banking", "creditunion")) for part in labels[:-1]):
        return f"{host} looks like a bank, which is off limits"
    return ""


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
        if is_browser(app.name) and url:
            # A browser with a readable address: judge the site by its real domain only, so an article
            # that mentions a bank is fine and a look-alike title can't get a blocked site through.
            why = blocked_site(url)
            if why:
                return Verdict(BLOCKED, why)
        else:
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
        if "*" in names:            # any app; blocked and view-only were already ruled out in classify()
            return True
        return app.name.lower() in names or (app.bundle_id or "").lower() in names


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Whole-word (or whole-phrase) match, so 'code' matches 'Code' but not 'Xcode' or 'barcode'."""
    return any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) for w in words)


# ---------------------------------------------------------------------------- spoken yes
# Labels that send, post, submit, buy, delete, overwrite, install, download or change an account.
RISKY_WORDS = (
    "send", "send now", "post", "publish", "tweet", "reply", "reply all", "forward", "submit", "confirm",
    "buy", "buy now", "purchase", "pay", "place order", "order", "checkout", "check out", "add to cart", "add to bag",
    "subscribe", "unsubscribe", "donate", "transfer", "delete", "remove", "erase", "trash", "move to trash",
    "move to bin", "empty trash", "empty bin", "discard", "overwrite", "replace", "don't save", "revert", "save",
    "save as", "rename", "sign out", "log out", "logout", "sign in", "log in", "sign up", "register",
    "change password", "reset", "deactivate", "close account", "share", "invite", "accept", "decline",
    "upload", "download", "install", "uninstall", "update", "upgrade", "allow", "grant", "approve", "book",
    "reserve", "schedule send", "comment", "follow", "unfollow", "repost", "retweet", "like", "vote", "rsvp",
    "join", "eject", "restore",
)
# Whole labels (exact) that commit whatever a dialog or store page is asking: "OK", App Store's "Get".
CONFIRM_LABELS = {"ok", "yes", "continue", "agree", "i agree", "proceed", "get", "allow once", "always allow"}
# Opening one of these files may install or run something.
INSTALLER_RE = re.compile(r"\.(?:pkg|mpkg|dmg|app|command|tool|sh|workflow|terminal|scpt|applescript|jar|exe|iso)"
                          r"(?:\s|$|\b)", re.I)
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
BROWSERS = ("safari", "safari technology preview", "google chrome", "chrome", "chromium", "firefox",
            "brave browser", "microsoft edge", "arc", "opera", "vivaldi", "orion")
TYPABLE_FOCUS = {"AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXDateField"}
# Key presses that send, submit, delete or overwrite in most apps.
RISKY_COMBOS = {"cmd+return", "ctrl+return", "shift+cmd+return", "cmd+delete", "shift+cmd+delete",
                "alt+cmd+delete", "cmd+backspace", "cmd+s", "shift+cmd+s", "cmd+d", "shift+cmd+d"}
# Per app: keys that are risky there (Finder: Return renames, cmd+o / cmd+down open, which may run an installer).
RISKY_COMBOS_IN_APP = {
    "finder": {"return", "enter", "cmd+o", "cmd+down", "cmd+x", "cmd+v"},
    "*browser*": {"cmd+w", "shift+cmd+w", "cmd+q", "alt+cmd+w"},    # never close his tabs or windows
}
# Keys that do nothing harmful wherever focus is.
NAV_KEYS = {"up", "down", "left", "right", "pageup", "pagedown", "home", "end", "tab", "shift+tab", "escape",
            "space", "shift+space"}


def is_browser(app_name: str) -> bool:
    return (app_name or "").lower() in BROWSERS


def is_address_bar(label: str) -> bool:
    t = (label or "").lower()
    return "address" in t or "web_browser_address" in t or t in ("url", "location", "smart search field")


def needs_yes(app_name: str, *, label: str = "", role: str = "", keys: str = "",
              focused_role: str = "", known_label: bool = True, focused_label: str = "") -> str:
    """
    Should BLINK get a spoken "yes" before this action? Returns the reason ("" = go ahead).
    Considers the app as well as the label, and asks whenever it can't tell, including in apps it has
    never seen (SCREEN_CONTROL_APPS=*).
    """
    app = (app_name or "").lower()
    safe = SAFE_IN_APP.get(app)
    all_safe = bool(safe and "*" in safe)
    browser = is_browser(app)
    if keys:
        combo = keys.lower().replace(" ", "")
        if all_safe:
            return ""
        if combo in RISKY_COMBOS:
            return f"pressing {keys} may send, delete or overwrite something"
        in_app = RISKY_COMBOS_IN_APP.get(app, set()) | (RISKY_COMBOS_IN_APP["*browser*"] if browser else set())
        if combo in in_app:
            if browser:
                return f"pressing {keys} would close a tab or window in {app_name}"
            return f"pressing {keys} in {app_name} may rename, move or open something"
        if combo in ("return", "enter"):
            if _has_word(app, MESSAGING_APPS):
                return f"pressing Return in {app_name} may send a message"
            if browser:
                if is_address_bar(focused_label):
                    return ""
                if focused_role == "AXSearchField" or "search" in (focused_label or "").lower():
                    return ""
                return f"pressing Return here may submit a form on this page"
            if focused_role in ("AXTextArea",) and _has_word(app, TEXT_EDITING_APPS):
                return ""
            if focused_role == "AXSearchField" or (focused_role and "search" in (focused_label or "").lower()):
                return ""
            if focused_role in ("AXTextField", "AXComboBox", ""):
                return f"pressing Return here may submit a form in {app_name}" if app not in SAFE_IN_APP else ""
            return ""
        mods = set(combo.split("+")[:-1])
        if browser and focused_role not in TYPABLE_FOCUS and not (mods & {"cmd", "ctrl", "alt"}) \
                and combo not in NAV_KEYS:
            # Gmail and friends: a bare "e" or "#" with no text field focused archives or deletes.
            return f"pressing {keys} with no text field focused may trigger a shortcut on this page"
        return ""
    text = (label or "").lower().strip()
    if not text and not known_label:
        # An unlabeled control in an app we don't know: can't tell what it does.
        return "" if app in SAFE_IN_APP or role not in ("AXButton", "AXMenuItem") else \
            f"I can't tell what that unlabeled button in {app_name} does"
    if all_safe or (safe and text in safe):
        return ""
    if INSTALLER_RE.search(text):
        return f"opening '{label}' may install or run something"
    if browser and ("close" in text.split() or text in ("close tab", "close window")):
        return f"'{label}' would close a tab or window"
    if role == "AXLink" and len(text.split()) > 3:
        return ""                 # article links: "Send in the Clowns" is a title, not a Send button
    if _has_word(text, RISKY_WORDS):
        return f"'{label}' in {app_name} may send, buy, delete or change something"
    if text in CONFIRM_LABELS and role != "AXLink":
        return f"'{label}' in {app_name} may confirm something I can't see"
    if app == "finder" and text in ("open", "open with", "move to", "copy", "paste item", "duplicate"):
        return f"'{label}' in Finder may open, move or overwrite files"
    return ""
