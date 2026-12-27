"""A company must be able to repair its own list. So the messages must say where the mistake is."""
from pathlib import Path

import pytest
import yaml

from fleet.config import ConfigError, load
from tests.conftest import entry

ROOT = Path(__file__).parent.parent
BASE = {"company": "Test", "people": {"boss": {"name": "M", "email": "m@example.org"}, "tech": {"name": "S", "email": "s@example.org"}}}


def write(tmp_path, **more):
    path = tmp_path / "fleet.yaml"
    path.write_text(yaml.safe_dump({**BASE, **more}), encoding="utf-8")
    return path


@pytest.mark.parametrize("path", [*sorted((ROOT / "examples").glob("*.yaml")), ROOT / "fleet" / "template.yaml", ROOT / "demo" / "fleet.yaml"], ids=lambda p: p.stem + p.parent.name)
def test_the_examples_are_valid(path, monkeypatch):
    for name in ("SMTP_SERVER", "SMTP_USER", "SMTP_PASSWORD", "SLACK_URL", "CHAT_KEY", "AGENT_KEY", "MODEL_KEY", "DATABASE_URL", "ALIVE_URL", "FLEET_BEAT_TOKEN", "PORT", "TOOL_PORT"):
        monkeypatch.setenv(name, "x")
    assert load(path).things


@pytest.mark.parametrize("change, text", [
    ({"manager": "bos"}, "bos is not in people"),
    ({"needs": ["Nothing"]}, "Bot needs Nothing"),
    ({"tasks": [{"ask": "a"}]}, "agents.0.tasks.0 (Bot): this task has no expected result"),
    ({"tasks": [{"ask": "a", "containss": ["b"]}]}, "agents.0.tasks.0.containss (Bot)"),
    ({"timeout": "soon"}, "write a time like 30s"),
    ({"chat": {"url": "x", "model": "m"}}, "use only one of chat and http"),
    ({"http": None}, "nothing to check"),
    ({"alarm_at": 0.99}, "alarm_at must be lower"),
    ({"heartbeat": {"every": "1d"}}, "heartbeat needs a beat_token")])
def test_mistakes_are_explained(tmp_path, change, text):
    start = entry(http={"url": "http://x"})
    with pytest.raises(ConfigError) as error:
        load(write(tmp_path, agents=[{**start, **change}]))
    assert text in str(error.value)


def test_no_secret_in_the_file(tmp_path, monkeypatch):
    with pytest.raises(ConfigError, match="never write a secret"):
        load(write(tmp_path, agents=[entry(http={"url": "http://x", "key": "abc"})]))
    with pytest.raises(ConfigError, match="never write a secret"):
        load(write(tmp_path, agents=[entry(http={"url": "http://x", "headers": {"Authorization": "Bearer abc"}})]))
    path = write(tmp_path, agents=[entry(http={"url": "http://x", "key": "${BOT_KEY}"})])
    with pytest.raises(ConfigError, match="missing in the environment: BOT_KEY"):
        load(path)
    monkeypatch.setenv("BOT_KEY", "abc")
    assert load(path).agents[0].http.key == "abc"


def test_circles_double_names_and_broken_files(tmp_path):
    a, b = entry("A", http={"url": "http://x"}, needs=["B"]), entry("B", http={"url": "http://x"}, needs=["A"])
    with pytest.raises(ConfigError, match="circle"):
        load(write(tmp_path, agents=[a, b]))
    with pytest.raises(ConfigError, match="two entries"):
        load(write(tmp_path, agents=[entry(), entry()]))
    with pytest.raises(ConfigError, match="python -m fleet new"):
        load(tmp_path / "other.yaml")
    (tmp_path / "bad.yaml").write_text("a: [", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load(tmp_path / "bad.yaml")
