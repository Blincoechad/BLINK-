"""
Screen control: which apps BLINK may touch. Enforced in Python before every action,
whatever the model asks for.

  blocked       never read or operated: password managers, Keychain Access, macOS password prompts,
                banking / payment / trading apps (by bundle id or exact name) and sites (by real domain),
                BLINK's own windows
  editor        terminals and code editors: reading, scrolling and ordinary clicks are fine; typing, key
                presses and Run / Debug / Build buttons need a spoken yes that reads back what would happen
  allowed       on SCREEN_CONTROL_APPS (or that list is "*"), or approved aloud for this job
  needs_approval  anything else: BLINK asks "yes" first (that approval lasts one job)

System Settings is allowed. Opening it, moving between panes, searching, scrolling and reading never ask;
ordinary panes (Displays, Sound, Wallpaper...) work like any app. Changing anything in a sensitive pane
(Privacy & Security, Touch ID & Password, Lock Screen, Users & Groups, Apple Account / iCloud, Sharing,
Login Items & Extensions, VPN and filters, Wallet & Apple Pay, Software Update, Transfer or Reset), or in a
pane BLINK can't identify, needs a spoken yes; so does turning Wi-Fi off (BLINK's brain needs it).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from blink.control.mac import AppInfo

BLOCKED_BUNDLES = {
    "com.apple.keychainaccess", "com.apple.Passwords",
    "com.apple.SecurityAgent", "com.apple.LocalAuthentication.UIAgent",
    "com.1password.1password", "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.lastpass.LastPass",
    "com.dashlane.dashlanephonefinal", "org.keepassxc.keepassxc", "com.keepersecurity.keeper",
    "com.github.Electron",                                # BLINK's orb and HUD
}
# Exact app names (lower case, whole name) of password managers, banks, payment, trading and crypto apps.
# Exact names, not words: an app merely containing "gemini", "discover" or "trading" isn't blocked.
BLOCKED_APP_NAMES = {
    "keychain access", "passwords", "1password", "1password 7", "1password 8", "bitwarden", "lastpass",
    "dashlane", "keepassxc", "keepassx", "keeper password manager", "enpass", "nordpass", "proton pass",
    "securityagent",
    "robinhood", "webull", "thinkorswim", "trader workstation", "ibkr desktop", "schwab", "schwab mobile",
    "fidelity investments", "fidelity active trader pro", "vanguard", "e*trade", "etrade", "power e*trade",
    "tastytrade", "coinbase", "coinbase wallet", "binance", "kraken desktop", "kraken pro", "gemini exchange",
    "exodus wallet", "ledger live", "trezor suite", "metamask", "paypal", "venmo", "cash app", "zelle",
    "quicken", "quicken classic", "chase mobile", "bank of america", "wells fargo", "capital one",
    "american express", "amex", "discover mobile", "ally mobile", "sofi", "chime", "navy federal", "usaa",
    "citi mobile", "truist", "td bank", "pnc mobile", "us bank", "suncoast mobile",
}
# Lower-case words that block an app by name only when they can't mean anything else.
BLOCKED_APP_WORDS = (
    "1password", "bitwarden", "lastpass", "dashlane", "keepass", "keepassxc", "nordpass", "keychain",
    "robinhood", "webull", "thinkorswim", "coinbase", "binance", "metamask", "trezor", "paypal", "venmo",
    "quicken", "bank", "banking", "credit union", "blink", "electron",
)
# System Settings: every name he might use for it opens the real app.
SETTINGS_BUNDLES = {"com.apple.systempreferences", "com.apple.Settings"}
SETTINGS_ALIASES = {"settings", "system settings", "system preferences", "system prefs", "preferences",
                    "settings app", "mac settings", "system settings.app", "system preferences.app"}
SETTINGS_APP = "System Settings"


def canonical_app_name(name: str) -> str:
    """'Settings' / 'System Preferences' -> 'System Settings'; anything else unchanged."""
    n = (name or "").strip()
    return SETTINGS_APP if n.lower() in SETTINGS_ALIASES else n


def is_settings(app_name: str = "", bundle_id: str = "") -> bool:
    return (bundle_id or "") in SETTINGS_BUNDLES or (app_name or "").strip().lower() in SETTINGS_ALIASES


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


def title_domain(text: str) -> str:
    """A blocked site's domain written in a window title ("Sign in - chase.com"), or ""."""
    t = (text or "").lower()
    for d in BLOCKED_DOMAINS:
        dom = d.partition("/")[0]
        if re.search(r"(?<![a-z0-9.-])(?:[a-z0-9-]+\.)*" + re.escape(dom) + r"(?![a-z0-9-])", t):
            return dom
    return ""


EDITOR_BUNDLES = {
    "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty",
    "org.alacritty", "net.kovidgoyal.kitty", "com.microsoft.VSCode", "com.todesktop.230313mzl4w4u92",
    "com.apple.dt.Xcode", "com.sublimetext.4", "dev.zed.Zed", "com.panic.Nova", "com.jetbrains.pycharm",
    "com.jetbrains.intellij", "com.jetbrains.WebStorm",
}
EDITOR_WORDS = ("terminal", "iterm", "warp", "ghostty", "alacritty", "kitty", "visual studio code", "code",
                "cursor", "xcode", "sublime", "zed", "nova", "pycharm", "intellij", "webstorm", "windsurf")

ALLOWED, EDITOR, BLOCKED, NEEDS_APPROVAL = "allowed", "editor", "blocked", "needs_approval"
VIEW_ONLY = EDITOR      # terminals and editors used to be view-only; now they're "editor" (ask before typing)


def is_editor(app_name: str, bundle_id: str = "") -> bool:
    return (bundle_id or "") in EDITOR_BUNDLES or _has_word((app_name or "").lower(), EDITOR_WORDS)


@dataclass
class Verdict:
    kind: str
    reason: str = ""

    @property
    def can_write(self) -> bool:
        return self.kind in (ALLOWED, EDITOR)      # editors: typing and keys still need a yes (needs_yes)

    @property
    def can_read(self) -> bool:
        return self.kind in (ALLOWED, EDITOR, NEEDS_APPROVAL)


@dataclass
class Policy:
    allowed_apps: list[str]
    own_pids: set[int] = field(default_factory=lambda: {os.getpid()})
    approved: set[str] = field(default_factory=set)       # this job only

    def classify(self, app: "AppInfo | None", window_title: str = "", url: str = "") -> Verdict:
        if app is None:
            return Verdict(BLOCKED, "no app is in front. Click the window you want me to use and ask again")
        why = self._blocked_app(app)
        if why:
            return Verdict(BLOCKED, why)
        if is_browser(app.name) and url:
            # A browser with a readable address: judge the site by its real domain only, so an article
            # that mentions a bank is fine and a look-alike title can't get a blocked site through.
            why = blocked_site(url)
            if why:
                return Verdict(BLOCKED, why)
        else:
            # No address to go on (another app, or a page whose address can't be read): only a blocked
            # domain written in the title counts, never a common word ("Chase", "Discover", "Gemini").
            dom = title_domain(f"{window_title} {url}")
            if dom:
                return Verdict(BLOCKED, f"this window shows {dom}, a banking, payments, trading or passwords "
                                        "site, which is off limits. You'll need to do that one yourself")
        if is_settings(app.name, app.bundle_id or "") and norm_place(window_title) == "passwords":
            return Verdict(BLOCKED, "the Passwords pane holds your saved passwords, which are off limits. "
                                    "You'll need to do that one yourself")
        if self._listed(app):
            if is_editor(app.name, app.bundle_id or ""):
                return Verdict(EDITOR, f"{app.name} is a terminal or code editor: I'll ask before typing, "
                                       "pressing keys or running anything")
            return Verdict(ALLOWED)
        return Verdict(NEEDS_APPROVAL, f"{app.name} isn't on my list of apps to control")

    def _blocked_app(self, app: "AppInfo") -> str:
        name, bundle = app.name.strip().lower(), (app.bundle_id or "")
        if app.pid in self.own_pids or bundle == "com.github.Electron" or _has_word(name, ("blink", "electron")):
            return f"{app.name} is my own window (the orb or HUD), which I never operate"
        if bundle in ("com.apple.SecurityAgent", "com.apple.LocalAuthentication.UIAgent") or name == "securityagent":
            return ("that's macOS asking for your password or Touch ID. I never type your Mac password: please "
                    "finish that step yourself")
        if bundle in BLOCKED_BUNDLES or name in BLOCKED_APP_NAMES or _has_word(name, BLOCKED_APP_WORDS):
            return (f"{app.name} holds passwords, banking, payments or trading, which are off limits to me. "
                    "You'll need to do that one yourself")
        return ""

    def approve_for_job(self, app_name: str) -> None:
        self.approved.add(app_name.lower())

    def end_job(self) -> None:
        self.approved.clear()

    def _listed(self, app: "AppInfo") -> bool:
        names = {a.strip().lower() for a in self.allowed_apps if a.strip()} | self.approved
        if "*" in names:            # any app; blocked apps and sites were already ruled out in classify()
            return True
        if is_settings(app.name, app.bundle_id or "") and names & SETTINGS_ALIASES:
            return True
        return app.name.lower() in names or (app.bundle_id or "").lower() in names


def _has_word(text: str, words: tuple[str, ...]) -> bool:
    """Whole-word (or whole-phrase) match, so 'code' matches 'Code' but not 'Xcode' or 'barcode'."""
    return any(re.search(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", text) for w in words)


# ---------------------------------------------------------------------------- System Settings panes
def norm_place(text: str) -> str:
    """'Wi‑Fi' (non-breaking hyphen), 'Privacy & Security', 'Chad, Apple Account' -> comparable lower case."""
    t = (text or "").lower().replace("\u2011", "-").replace("\u2010", "-").replace("\u2013", "-")
    t = t.replace("&", "and").replace("\u2026", "").replace("...", "")
    return re.sub(r"\s+", " ", t).strip(" .")


# Sidebar sections and sub-panes where changing anything needs a spoken yes (opening them doesn't).
SENSITIVE_PANES = {
    "privacy and security", "security and privacy", "security", "filevault", "lockdown mode",
    "touch id and password", "login password", "touch id", "lock screen", "users and groups",
    "apple account", "apple id", "icloud", "family", "family sharing", "internet accounts", "game center",
    "screen time", "passwords", "autofill and passwords", "sharing", "login items", "login items and extensions",
    "extensions", "vpn", "vpn and filters", "filters", "network filters", "firewall", "wallet and apple pay",
    "software update", "transfer or reset", "device management", "profiles", "startup disk",
}
# Panes where ordinary rules apply (the usual spoken-yes words still ask: "Update", "Delete"...).
ORDINARY_PANES = {
    "wi-fi", "bluetooth", "network", "battery", "energy", "energy saver", "general", "about", "storage",
    "applecare and warranty", "airdrop and handoff", "date and time", "language and region", "time machine",
    "appearance", "desktop and dock", "displays", "menu bar", "control center", "siri", "apple intelligence and siri",
    "spotlight", "wallpaper", "screen saver", "notifications", "sound", "focus", "keyboard", "mouse",
    "trackpad", "game controllers", "printers and scanners", "accessibility", "zoom", "voiceover", "display",
    "spoken content", "pointer control", "hearing devices", "audio", "captions", "live captions",
    "ethernet", "thunderbolt bridge", "night shift", "text input", "keyboard shortcuts", "dictation",
    "widgets", "stage manager", "hot corners", "battery health", "options", "cds and dvds", "fonts",
}
# Sub-panes reached from a sensitive section (Privacy & Security > Camera...): navigation, not a change.
SETTINGS_SUBPANES = {
    "location services", "calendars", "contacts", "files and folders", "full disk access", "home",
    "media and apple music", "passkeys access for web browsers", "photos", "reminders", "accessibility",
    "app management", "automation", "bluetooth", "camera", "microphone", "input monitoring", "screen recording",
    "screen and system audio recording", "developer tools", "analytics and improvements", "apple advertising",
    "remote desktop", "speech recognition", "motion and fitness", "local network", "focus", "security",
    "filevault", "lockdown mode", "extensions", "login items", "nfc and smartcard",
}
SETTINGS_PLACES = SENSITIVE_PANES | ORDINARY_PANES | SETTINGS_SUBPANES
# Controls that change a setting (a sidebar row, a sub-pane button or the search field just navigates).
CHANGE_ROLES = {"AXCheckBox", "AXSwitch", "AXSlider", "AXPopUpButton", "AXRadioButton", "AXMenuItem",
                "AXIncrementor", "AXComboBox", "AXTextField", "AXTextArea", "AXMenuButton", "AXColorWell",
                "AXDateField", "AXSegmentedControl"}
NAV_ROLES = {"AXStaticText", "AXRow", "AXCell", "AXOutlineRow", "AXDisclosureTriangle", "AXHeading", "AXImage",
             "AXGroup", "AXScrollBar", "AXValueIndicator"}
NAV_BUTTONS = {"back", "forward", "search", "show all", "close window", "minimize window", "zoom window",
               "help", "done", "cancel", "learn more"}


def settings_pane_kind(section: str, pane: str) -> str:
    """'sensitive', 'ordinary' or 'unknown' for System Settings' sidebar section + window title (sub-pane)."""
    places = [norm_place(p) for p in (section, pane) if norm_place(p)]
    if any(p in SENSITIVE_PANES or "apple account" in p or "icloud" in p for p in places):
        return "sensitive"
    sec = norm_place(section)
    if sec and sec in ORDINARY_PANES and (not norm_place(pane) or norm_place(pane) in SETTINGS_PLACES):
        return "ordinary"
    if not sec and places and all(p in ORDINARY_PANES for p in places) and places[0] not in SETTINGS_SUBPANES:
        return "ordinary"     # sidebar unreadable: only a pane name that can't be a sensitive sub-pane
    return "unknown"


def settings_where(section: str, pane: str) -> str:
    """'Privacy & Security > FileVault', or just 'Sound' when the pane is the section itself."""
    if not pane or norm_place(section) == norm_place(pane):
        return section
    return f"{section} > {pane}" if section else pane


def _settings_nav(label: str, role: str) -> bool:
    """Clicking this only moves around System Settings (a sidebar row, a sub-pane button, Back, Search)."""
    t = norm_place(label)
    head = norm_place(label.split(",")[0]) if label else ""
    if role in NAV_ROLES and role != "AXImage":
        return True
    if role in ("AXButton", "AXMenuButton", "AXLink", "") and t in NAV_BUTTONS:
        return True
    if role in ("AXButton", "AXLink", "") and (head in SETTINGS_PLACES or t in SETTINGS_PLACES):
        return True
    return False


def wifi_off(label: str, role: str, value: str = "") -> bool:
    """Would this click turn Wi-Fi off? (a Wi-Fi switch that's on or unknown, or a 'Turn Wi-Fi Off' item)"""
    t = norm_place(label)
    if "wi-fi" not in t and "wifi" not in t:
        return False
    if "off" in t.split() or "disconnect" in t.split():
        return True
    return role in ("AXCheckBox", "AXSwitch", "AXMenuItem") and str(value).strip().lower() not in ("0", "false", "off")


def _settings_yes(app_name: str, label: str, role: str, section: str, pane: str, value: str,
                  keys: str = "", focused_role: str = "", focused_label: str = "") -> str | None:
    """System Settings' own rules. None = fall through to the general rules."""
    kind = settings_pane_kind(section, pane)
    where = settings_where(section, pane)
    if keys:
        combo = keys.lower().replace(" ", "")
        if focused_role in ("AXSearchField",) or "search" in norm_place(focused_label):
            return ""                       # typing in / submitting the search field just navigates
        if combo in NAV_KEYS - {"space", "shift+space"} or combo in ("cmd+f", "cmd+[", "cmd+]", "cmd+l"):
            return ""
        if kind != "ordinary":
            what = "space toggles the focused switch" if combo == "space" else f"pressing {keys} may change it"
            return (f"that would change a setting in {where or 'a System Settings pane I can\'t identify'} "
                    f"({what})")
        return None
    if wifi_off(label, role, value):
        return "turning Wi-Fi off would cut me off from my brain"
    t = norm_place(label)
    if _settings_nav(label, role):
        return ""
    if kind == "ordinary":
        return None
    if kind == "unknown":
        return (f"I can't tell which System Settings pane {('this (' + where + ')') if where else 'this'} is, "
                f"so I'll check before changing '{label or 'that control'}'")
    return f"'{label or 'that control'}' would change a setting in {where}"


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
    "join", "eject", "restore", "forget", "erase all content and settings", "turn off",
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


# Buttons in editors and terminals that run, build or ship code.
EDITOR_RUN_WORDS = ("run", "debug", "build", "execute", "test", "tests", "archive", "deploy", "commit", "push",
                    "pull", "sync", "publish", "launch", "start debugging", "build and run", "play", "profile")


def readback(text: str, limit: int = 160) -> str:
    """What BLINK will type, said back: the text in quotes, Return spelled out, long text cut."""
    enter = (text or "").endswith("\n")
    body = " (then Return) ".join((text or "").rstrip("\n").split("\n")).strip()
    if len(body) > limit:
        body = body[:limit].rstrip() + f"… and {len(body) - limit} more characters"
    out = f"'{body}'"
    if enter:
        out += " and press Return, which may run it"
    return out


def editor_yes(app_name: str, action: str, *, text: str = "", keys: str = "", label: str = "",
               role: str = "") -> str:
    """Terminals and code editors: typing, keys and run/build buttons need a yes that says what happens."""
    if action == "type_text":
        return f"I'd type {readback(text)} into {app_name}"
    if action == "press_keys":
        return f"I'd press {keys} in {app_name}"
    if action == "click" and _has_word((label or "").lower(), EDITOR_RUN_WORDS):
        return f"clicking '{label}' in {app_name} may run, build or send code"
    return ""


def is_browser(app_name: str) -> bool:
    return (app_name or "").lower() in BROWSERS


# On a browser pop-up, the buttons that only turn it down (whole label): no spoken yes needed.
DECLINE_LABELS = {"don't allow", "deny", "block", "not now", "cancel", "no", "no thanks", "dismiss"}
# What a permission pop-up asks for -> how BLINK says it. First match wins.
_WANTS = (
    (r"\bcamera and (?:the |your )?microphone\b|\bmicrophone and (?:the |your )?camera\b", "your camera and microphone"),
    (r"\blocation\b", "your location"), (r"\bcamera\b", "your camera"), (r"\bmicrophone\b", "your microphone"),
    (r"\bnotifications?\b", "to send you notifications"), (r"\bdownloads?\b", "to download files"),
    (r"\bclipboard\b", "to read your clipboard"),
    (r"\b(?:share|record|capture|observe) (?:your |the |this )?screen\b", "to see your screen"),
)


def is_decline(label: str) -> bool:
    return (label or "").replace("\u2019", "'").strip().lower() in DECLINE_LABELS


def popup_question(text: str, page: str, act: str) -> str:
    """The spoken question before acting on a browser pop-up: which site, what it wants, what BLINK would do."""
    host = url_host(page).removeprefix("www.")
    t = " ".join((text or "").split())
    m = re.search(r"[\"\u201c]((?:[\w-]+\.)+[\w-]+)[\"\u201d]", t)
    site = m.group(1).lower().removeprefix("www.") if m else host
    rest = t.replace(m.group(0), " ") if m else t          # "camera.example" isn't a request for the camera
    wants = ""
    if re.search(r"\b(?:would like|wants?|allow|use|access)\b", rest, re.I):
        wants = next((say for pat, say in _WANTS if re.search(pat, rest, re.I)), "")
    if wants and (host == site or host.endswith("." + site)):
        said = f"{site} wants {wants}"
    elif wants:                                            # the pop-up names a site other than the page's own
        said = f"A pop-up on {host} says {site} wants {wants}"
    else:
        said = f"A pop-up on {host} says: {t[:160].rstrip(' .')}" if t else f"There's a pop-up on {host} I can't read"
    end = "" if said.endswith(("?", "!")) else "."
    return f"{said}{end} Shall I {act}, sir?"


def is_address_bar(label: str) -> bool:
    t = (label or "").lower()
    return "address" in t or "web_browser_address" in t or t in ("url", "location", "smart search field")


def needs_yes(app_name: str, *, label: str = "", role: str = "", keys: str = "",
              focused_role: str = "", known_label: bool = True, focused_label: str = "",
              pane: str = "", section: str = "", value: str = "") -> str:
    """
    Should BLINK get a spoken "yes" before this action? Returns the reason ("" = go ahead).
    Considers the app as well as the label, and asks whenever it can't tell, including in apps it has
    never seen (SCREEN_CONTROL_APPS=*). In System Settings, `section` (the sidebar row) and `pane` (the
    window title) decide: changes in sensitive or unidentified panes ask; moving around never does.
    """
    app = (app_name or "").lower()
    if is_settings(app_name):
        verdict = _settings_yes(app_name, label, role, section, pane, value, keys, focused_role, focused_label)
        if verdict is not None:
            return verdict
    elif not keys and wifi_off(label, role, value):
        return "turning Wi-Fi off would cut me off from my brain"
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
