"""Tailwind drops a class it never sees, without an error (KAN-184).

The icon sizes are written only in icon_tags.py. They reached the stylesheet
while some old template happened to use the same class, and every small icon
lost its width the day the last of those was converted.
"""
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("source", [
    "ttstats/pingpong/forms.py",
    "ttstats/pingpong/templatetags/icon_tags.py",
    "ttstats/pingpong/templates/registration/login.html",
])
def test_tailwind_scans_every_place_that_writes_classes(source):
    config = (ROOT / "tailwind.config.js").read_text()
    globs = [
        line.strip().strip("',").removeprefix("./")
        for line in config.split("content: [")[1].split("],")[0].splitlines()
        if line.strip().startswith("'")
    ]
    assert (ROOT / source).exists()
    assert any((ROOT / source) in ROOT.glob(pattern) for pattern in globs)
