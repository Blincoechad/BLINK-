"""find_and_open: spoken names -> real paths via Spotlight (mdfind is faked over a temp home folder)."""
from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from blink.tools import files, macos
from blink.tools.macos import CmdResult

DAY = 86400


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home folder; mdfind returns everything in it (the tool does the matching), open is captured."""
    h = tmp_path / "home"
    h.mkdir()
    icloud = h / "Library" / "Mobile Documents" / "com~apple~CloudDocs"
    monkeypatch.setattr(files, "HOME", h)
    monkeypatch.setattr(files, "ICLOUD", icloud)
    monkeypatch.setattr(files, "LOCATIONS", {"desktop": [h / "Desktop"], "documents": [h / "Documents"],
                                             "icloud": [icloud], "home": [h]})
    opened, queries = [], []

    async def fake(args, timeout=15.0, input_text=None):
        if args[0] == "mdfind":
            queries.append(args[-1])
            return CmdResult(0, "\n".join(str(p) for p in sorted(h.rglob("*"))), "")
        if args[0] == "mdls":
            return CmdResult(0, "\0".join("NONE" for _ in args[6:]), "")
        if args[0] == "open":
            opened.append(args[1])
            return CmdResult(0, "", "")
        return CmdResult(1, "", "unexpected command")

    monkeypatch.setattr(macos, "runner", fake)

    def make(rel: str, days_old: float = 1, folder: bool = True) -> Path:
        p = h / rel
        if folder:
            p.mkdir(parents=True, exist_ok=True)
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x")
        t = time.time() - days_old * DAY
        os.utime(p, (t, t))
        return p

    home = type("Home", (), {})()
    home.path, home.make, home.opened, home.queries = h, make, opened, queries
    return home


async def test_spoken_name_finds_run_together_folder(home):
    target = home.make("Desktop/CleaningSiteBuild")
    home.make("Desktop/CleaningSiteBuild Notes.txt", folder=False)          # weaker match, must not compete
    out = await files.find_and_open("cleaning site build folder")
    assert out["opened"] == str(target) and home.opened == [str(target)]


async def test_spelled_name_and_nested_match(home):
    project = home.make("DesktopFolders/WebsiteBuild/B_L_I_N_K")
    home.make("DesktopFolders/WebsiteBuild/B_L_I_N_K/blink")                 # BLINK's own source folder
    for spoken in ("my B_L_I_N_K folder", "blink"):
        home.opened.clear()
        out = await files.find_and_open(spoken)
        assert out["opened"] == str(project), spoken
    assert "b l i n k" in home.queries                                      # letter-by-letter Spotlight search


async def test_much_more_recent_match_wins(home):
    current = home.make("DesktopFolders/WebsiteBuild", days_old=0)
    home.make("iCloud Drive (Archive)/Desktop/WebsiteBuild", days_old=200)
    out = await files.find_and_open("WebsiteBuild")
    assert out["opened"] == str(current) and out["other_matches"] == 1


async def test_several_similar_matches_ask_which(home):
    home.make("Desktop/SCHOOL/CGS-1103/FinalProject", days_old=20)
    home.make("Desktop/SCHOOL/CGS_2820/FinalProject", days_old=40)
    out = await files.find_and_open("final project")
    assert "opened" not in out and home.opened == []
    assert out["count"] == 2 and len(out["choices"]) == 2
    assert out["choices"][0]["path"].endswith("CGS-1103/FinalProject")      # most recent first
    assert "FinalProject in your Desktop" in out["choices"][0]["description"]


async def test_location_narrows_and_wrong_location_is_forgiven(home):
    desk = home.make("Desktop/FinalProjectPM", days_old=30)
    home.make("Documents/FinalProjectPM", days_old=31)
    assert (await files.find_and_open("final project pm", location="desktop"))["opened"] == str(desk)
    home.opened.clear()
    out = await files.find_and_open("cleaning site build", location="icloud")   # it's not in iCloud...
    assert "error" in out                                                        # ...and doesn't exist at all
    home.make("Desktop/CleaningSiteBuild")
    out = await files.find_and_open("cleaning site build", location="icloud")   # exists, but on the Desktop
    assert out["opened"].endswith("Desktop/CleaningSiteBuild")


async def test_nothing_found_says_so(home):
    home.make("Desktop/Other")
    out = await files.find_and_open("zebra plans")
    assert out["error"].startswith("no file or folder called 'zebra plans'")
    assert "couldn't find" in out["spoken"] and home.opened == []


async def test_kind_and_junk_folders_filtered(home):
    home.make("Documents/budget.xlsx", folder=False)
    home.make("Documents/budget")
    home.make("Code/app/node_modules/budget")                                # never offered
    home.make("Library/Caches/budget")                                       # never offered
    out = await files.find_and_open("budget", kind="file")
    assert out["opened"].endswith("Documents/budget.xlsx")
    home.opened.clear()
    out = await files.find_and_open("budget folder")
    assert out["opened"].endswith("Documents/budget")


def test_spoken_name_cleanup():
    assert files.clean_spoken_name("my B_L_I_N_K folder") == ("B_L_I_N_K", "folder")
    assert files.clean_spoken_name("the resume file") == ("resume", "file")
    assert files.norm("Cleaning Site Build") == files.norm("CleaningSiteBuild") == "cleaningsitebuild"
