import json
import subprocess
import sys
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]


def run_bink_info_json(filename: str) -> dict:
    result = subprocess.run(
        [sys.executable, "bink-info.py", "--json", filename],
        cwd=REPO_ROOT,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return json.loads(result.stdout)


@pytest.mark.parametrize(
    "filename",
    [
        pytest.param("tests/fixtures/testpage.nebo", id="testpage"),
        pytest.param("tests/fixtures/pens.nebo", id="pens"),
    ],
)
def test_bink_info_json(snapshot, filename):
    assert run_bink_info_json(filename) == snapshot
