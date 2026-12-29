from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

import pytest


@pytest.mark.parametrize("run_name,root_in_path", [("unit_entrypoint", True), ("__main__", False)])
def test_entrypoint_creates_app_and_only_serves_when_run_as_main(monkeypatch, capsys, run_name, root_in_path):
    import app
    from app import config, mcp_server
    import waitress

    root = Path(__file__).resolve().parent.parent
    wake = lambda: None
    fake_app = SimpleNamespace(config={"WORKER": SimpleNamespace(wake=wake)})
    creates, serves, mcp_serves = [], [], []

    def create():
        creates.append(True)
        return fake_app

    monkeypatch.setattr(app, "create_app", create)
    monkeypatch.setattr(config, "get_bind_host", lambda: "127.0.0.1")
    monkeypatch.setattr(config, "get_bind_port", lambda: 4321)
    monkeypatch.setattr(config, "get_mcp_port", lambda: 4331)
    monkeypatch.setattr(mcp_server, "start_http_server", lambda wake_worker, **kwargs: mcp_serves.append((wake_worker, kwargs)))
    monkeypatch.setattr(waitress, "serve", lambda application, **kwargs: serves.append((application, kwargs)))
    paths = [path for path in sys.path if path != str(root)]
    monkeypatch.setattr(sys, "path", [str(root), *paths] if root_in_path else paths)
    result = runpy.run_path(str(root / "scripts" / "run_app.py"), run_name=run_name)
    assert result["app"] is fake_app
    assert creates == [True]
    assert str(root) in sys.path
    if run_name == "__main__":
        assert serves == [(fake_app, {"host": "127.0.0.1", "port": 4321})]
        assert mcp_serves == [(wake, {"host": "127.0.0.1", "port": 4331})]
        output = capsys.readouterr().out
        assert "Serving MCP on http://127.0.0.1:4331/mcp" in output
        assert "Serving app on http://127.0.0.1:4321" in output
    else:
        assert serves == mcp_serves == []
        assert capsys.readouterr().out == ""
