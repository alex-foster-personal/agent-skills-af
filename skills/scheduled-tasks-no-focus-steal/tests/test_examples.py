"""The launchd and systemd examples in SKILL.md must parse. Nothing is installed or loaded."""

from __future__ import annotations

import configparser
import plistlib
import re
from pathlib import Path

SKILL = (Path(__file__).parent.parent / "SKILL.md").read_text(encoding="utf-8")


def _blocks(language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", SKILL, re.S)


def test_plist_parses():
    (block,) = _blocks("xml")
    plist = plistlib.loads(block.encode())
    assert plist["Label"] == "io.github.alex-foster-personal.agent-skills-af.example"
    assert plist["ProcessType"] == "Background"


def test_systemd_units_parse():
    service, timer = _blocks("ini")
    for block, section in ((service, "Service"), (timer, "Timer")):
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(block)
        assert section in parser
