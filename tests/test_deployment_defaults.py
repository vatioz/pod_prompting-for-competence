import ipaddress
from pathlib import Path
import re

import yaml

from app import config

ROOT = Path(__file__).resolve().parent.parent


def test_app_binds_loopback_unless_the_operator_opts_in(monkeypatch):
    assert ipaddress.ip_address(config.get_bind_host()).is_loopback
    monkeypatch.setenv("POD_HOST", "192.168.1.20")
    assert config.get_bind_host() == "192.168.1.20"


def test_compose_publishes_the_port_on_host_loopback_by_default():
    service = yaml.safe_load((ROOT / "compose.yaml").read_text(encoding="utf-8"))["services"]["app"]
    assert service["ports"]
    published = {}
    for mapping in service["ports"]:
        match = re.fullmatch(r"(?:\$\{POD_BIND_ADDRESS:-([^}]+)\}|([^:$]+)):(\d+):(\d+)", mapping)
        assert match, f"port mapping must name a host address, got {mapping!r}"
        assert ipaddress.ip_address(match.group(1) or match.group(2)).is_loopback
        published[match.group(4)] = match.group(2)
    # POD_BIND_ADDRESS may widen the web UI, never the MCP endpoint.
    assert ipaddress.ip_address(published[service["environment"]["POD_MCP_PORT"]]).is_loopback


def test_seed_config_does_not_publish_or_deploy_on_its_own():
    seed = yaml.safe_load((ROOT / "config" / "podcast.yaml").read_text(encoding="utf-8"))["publishing"]
    assert seed["target"] == "app_hosted"
    assert seed["auto_publish"] is False
    assert seed["deploy_enabled"] is False
    assert config.DEFAULT_CONFIG["publishing"]["auto_publish"] is False
    assert config.DEFAULT_CONFIG["publishing"]["deploy_enabled"] is False
