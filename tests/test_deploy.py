"""What a deploy depends on and no page shows.

A setting the code insists on and nobody wrote down is found out by the live site refusing
to start. These find it here instead: the same settings are listed in four places, and each
of them is a list somebody will copy from.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from dotenv import dotenv_values

from shelf import legal, preflight
from shelf.config import Settings

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")

REQUIRED = {name.upper() for name in (*preflight.REQUIRED, *legal.REQUIRED)}
EVERY = {name.upper() for name in Settings.model_fields}
#: For a laptop, or said by the server itself.
NOT_FOR_RENDER = {"LOCAL_STORE_DIR", "SQL_ECHO", "RELEASE"}


class TestEverySettingIsWrittenDown:
    def test_in_the_example_file(self) -> None:
        assert set(dotenv_values(ROOT / ".env.example")) >= EVERY

    def test_in_the_render_blueprint(self) -> None:
        listed = set(re.findall(r"- key: (\w+)", (ROOT / "render.yaml").read_text("utf-8")))
        assert listed >= EVERY - NOT_FOR_RENDER

    def test_in_the_live_servers_file(self) -> None:
        """The one the deploy guide says to copy. Missing a line here is a site that will
        not start, found out on the server."""
        listed = set(dotenv_values(ROOT / "deploy.env.example"))
        assert listed >= REQUIRED - {"WHATSAPP_CHAT_URL"}
        assert listed <= EVERY

    def test_and_ci_starts_the_image_with_all_that_production_insists_on(self) -> None:
        made_up = {k.lower(): v for k, v in dotenv_values(ROOT / ".github/ci.env").items()}
        config = Settings(**made_up, _env_file=None)  # type: ignore[arg-type, call-arg]
        assert config.is_prod
        preflight.check(config)
        legal.check(config)
        assert {name.upper() for name in made_up} >= REQUIRED - {"WHATSAPP_CHAT_URL"}


class TestTheImage:
    def test_it_is_built_with_the_tool_ci_tested_with(self) -> None:
        pinned = re.search(r"ghcr\.io/astral-sh/uv:(\d+\.\d+\.\d+) ", DOCKERFILE)
        tested = re.search(r'UV_VERSION: "([\d.]+)"', WORKFLOW)
        assert pinned and tested  # and not "latest"
        assert pinned[1] == tested[1]

    @pytest.mark.skipif(shutil.which("sh") is None, reason="the image's command needs a shell")
    def test_a_refusal_says_everything_once_and_stops(self, tmp_path: Path) -> None:
        """With two workers uvicorn replaces each one that dies. A refused start refused for
        ever, and the container looked as though it was running. It also said half: the
        second list was only seen after the first was filled in."""
        command = json.loads(DOCKERFILE.rpartition("\nCMD ")[2])
        bare = {
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "PYTHONPATH": str(ROOT),
            "APP_ENV": "prod",
            "DATABASE_URL": "postgresql://nobody:nothing@localhost:1/none",
            "PORT": "0",
        }
        ended = subprocess.run(
            command, env=bare, cwd=tmp_path, capture_output=True, text=True, timeout=30
        )
        said = ended.stdout + ended.stderr
        assert ended.returncode == 1
        assert said.count("  GRIEVANCE_OFFICER") == 1
        assert said.count("  - R2_BUCKET_NAME") == 1
        assert "Traceback" not in said


class TestTheScan:
    def test_it_is_of_our_own_packages(self) -> None:
        """``uvx pip-audit`` on its own looked at the 29 packages pip-audit needs."""
        assert "uv export --frozen" in WORKFLOW
        assert re.search(r"pip-audit .*-r locked\.txt", WORKFLOW)

    def test_it_runs_in_a_week_when_nobody_pushes(self) -> None:
        assert re.search(r"schedule:\n\s+- cron:", WORKFLOW)
