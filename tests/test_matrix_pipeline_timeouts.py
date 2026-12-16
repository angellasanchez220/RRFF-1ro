import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def database_env(monkeypatch):
    monkeypatch.setenv("DB_PASS", "test-only")


def test_loader_uses_extended_configurable_timeout():
    from api.routes import upload

    result = SimpleNamespace(returncode=0, stdout="ok", stderr="")
    with patch.object(upload.subprocess, "run", return_value=result) as run:
        stage = upload._run_pipeline_stage("extract", "loader", "src/loader.py", "Cargando en BD")

    assert run.call_args.kwargs["timeout"] == 900
    assert stage["stage"] == "loader"


def test_stage_rejects_nonzero_return_code():
    from api.routes import upload

    result = SimpleNamespace(returncode=2, stdout="", stderr="falló postgres")
    with patch.object(upload.subprocess, "run", return_value=result):
        with pytest.raises(RuntimeError, match="código 2"):
            upload._run_pipeline_stage("extract", "loader", "src/loader.py", "Cargando en BD")


def test_timeout_message_identifies_stage_and_limit():
    from api.routes import upload

    error = subprocess.TimeoutExpired(["python", "src/loader.py"], timeout=900, stderr="última línea")
    with patch.object(upload.subprocess, "run", side_effect=error):
        with pytest.raises(RuntimeError, match="loader excedió 900 segundos"):
            upload._run_pipeline_stage("extract", "loader", "src/loader.py", "Cargando en BD")
