"""The whole program with real HTTP and a real MCP server."""
import pytest

from demo.company import FAULTS
from demo.play import World, plant
from fleet import __main__ as program


@pytest.mark.parametrize("name", ["chat_leaks", "tool_removed", "model_down", "key_expired", "report_fails"])
def test_a_planted_fault_is_found(name):
    _, checks, others, stopped = plant(name, before=8, after=5)
    assert checks and checks <= 4 and others == []
    assert stopped == (["Support chat"] if name == "model_down" else [])


def test_a_healthy_company_is_quiet(tmp_path):
    world = World(tmp_path, seed=3)
    with world.company:
        for number in range(10):
            world.day(number)
    assert world.incidents() == []


def test_first_steps_of_a_user(tmp_path, capsys):
    path = str(tmp_path / "my.yaml")
    assert program.main(["new", path]) == 0 and program.main(["new", path]) == 2
    text = open(path, encoding="utf-8").read().replace("http://localhost:11434", "http://127.0.0.1:9")
    open(path, "w", encoding="utf-8").write(text)
    assert program.main(["--file", path, "check", "--show"]) == 1 and "no connection" in capsys.readouterr().out
    assert not (tmp_path / "my.db").exists()
    assert program.main(["--file", path, "mail"]) == 0 and len(list((tmp_path / "outbox").glob("*.eml"))) == 2
    assert program.main(["--file", path, "accept", "Nothing"]) == 2 and program.main(["--file", path, "watch", "--host", "0.0.0.0"]) == 2
    assert program.main(["--file", str(tmp_path / "none.yaml"), "check"]) == 2


def test_each_fault_has_a_place():
    assert len(FAULTS) == 20 and len({(a, b) for a, b, _ in FAULTS.values()}) >= 13
