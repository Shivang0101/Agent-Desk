"""`make setup` can be run on a missing, a half-made and a finished .env."""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import settings
from pydantic import SecretStr

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def setup(tmp_path):
    folder = tmp_path / "My Projects [new]"
    (folder / "local").mkdir(parents=True)
    shutil.copy(ROOT / ".env.example", folder)
    shutil.copy(ROOT / "local/setup.py", folder / "local")

    def run(before: str | None = None) -> str:
        if before is not None:
            (folder / ".env").write_bytes(before.encode())
        subprocess.run([sys.executable, folder / "local/setup.py"], check=True, capture_output=True)
        return (folder / ".env").read_text()

    return run


def values(text: str) -> dict[str, str]:
    return dict(re.findall(r"(?m)^([A-Z_]+)=(.*)$", text))


@pytest.mark.parametrize(
    "before",
    [
        None,
        "MASTER_KEY=        # locks the vault\r\nINTERNAL_TOKEN=    # proves\r\nGEMINI_API_KEY=mine\r\n",  # 0.2's example, copied by hand
        "MASTER_KEY=\nINTERNAL_TOKEN=\nANTHROPIC_API_KEY=\nGEMINI_API_KEY=mine",
        "GEMINI_API_KEY=mine\nWEB_PORT=3000\nMY_OWN=1\n",
        "\ufeffGEMINI_API_KEY=mine",  # saved by Notepad
    ],
)
def test_setup_fills_in_what_is_missing_and_nothing_else(setup, before):
    made = setup(before)
    got = values(made)
    settings(
        "guard", master_key=SecretStr(got["MASTER_KEY"]), internal_token=SecretStr(got["INTERNAL_TOKEN"])
    ).check("guard")
    assert (
        got["GROQ_API_KEY"] == got["NVIDIA_API_KEY"] == "" and got["WEB_PORT"] == "3000"
    )  # new settings are added
    assert got["GEMINI_API_KEY"] == ("mine" if before else "")
    assert setup() == made  # a second time changes nothing: a new key could not open the vault
