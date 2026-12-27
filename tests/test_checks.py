"""Asking agents, judging answers and predictions."""
import csv
import json
import random
import sqlite3
from datetime import timedelta

import httpx
import pytest

from fleet.checks import grade, look, mask, same
from fleet.config import Task, Thing
from fleet.connect import Reply, ask, at
from tests.conftest import NOW, Office, entry, fleet


def client(answer):
    return httpx.Client(transport=httpx.MockTransport(answer if callable(answer) else lambda request: answer))


@pytest.mark.parametrize("rules, reply, why", [
    ({"contains": ["30 days"]}, "You have 30 Days.", ""), ({"contains": ["2 days|two days"]}, "Two days", ""), ({"contains": ["30"]}, "I do not know", "30 is missing"),
    ({"never": ["secret"]}, "The SECRET is", "it says secret"), ({"matches": r"^\d+$"}, "42", ""), ({"matches": r"^\d+$"}, "42!", "it does not fit"), ({"max_words": 2}, "one two three", "more than 2 words"),
    ({"uses_tools": ["search"]}, "found", "did not use the tool search")])
def test_grade(rules, reply, why):
    assert (why in grade(Task(ask="q", **rules), Reply(text=reply, data=reply))) and bool(why) == bool(grade(Task(ask="q", **rules), Reply(text=reply, data=reply)))


@pytest.mark.parametrize("expected, found, result", [
    ({"total": 119}, {"total": "119.00", "more": 1}, True), ({"total": 119}, {"total": 118}, False), ({"a": {"b": [1, 2]}}, '{"a": {"b": [1, 2]}}', True),
    ({"a": 1}, "no json", False), ({"a": 1}, {"a": True}, False), ([1], [1, 2], False), ("Yes", " yes ", True), ({"a": None}, {}, False)])
def test_same(expected, found, result):
    assert same(expected, found) is result


def test_paths():
    data = {"a": [{"b": 5}, {"b": 6}], "c": None}
    assert at(data, "a.1.b") == 6 and at(data, "a.*.b") == [5, 6] and at(data, "c.d") is None and at(data, "a.9.b") is None and at(data, "") == data


def test_chat_format():
    seen = []

    def server(request):
        seen.append((request.url.path, json.loads(request.content), request.headers))
        return httpx.Response(200, json={"model": "m-2", "usage": {"prompt_tokens": 9, "completion_tokens": 4}, "choices": [{"message": {"content": "hi", "tool_calls": [{"function": {"name": "search"}}]}}]})
    thing = Thing(**entry(chat={"url": "http://bot/v1/", "model": "m", "key": "k", "system": "Be short"}, tasks=[{"ask": "x", "contains": ["hi"]}]))
    reply = ask(client(server), thing, 'say "hi"')
    assert (reply.text, reply.tools, reply.version, reply.tokens_in, reply.tokens_out, reply.error) == ("hi", ["search"], "m-2", 9, 4, "")
    path, body, headers = seen[0]
    assert path == "/v1/chat/completions" and [m["content"] for m in body["messages"]] == ["Be short", 'say "hi"'] and headers["authorization"] == "Bearer k" and headers["x-fleet-check"] == "true"


def test_a_short_problem_in_the_network_is_no_alarm():
    answers = iter([httpx.Response(503), httpx.Response(429), httpx.Response(200, json={"answer": "yes"})])
    thing = Thing(**entry(http={"url": "http://bot", "answer_at": "answer"}))
    assert ask(client(lambda _: next(answers)), thing, "a", pause=0).text == "yes"


@pytest.mark.parametrize("answer, error, refused, calls", [(503, "the server answered 503", False, 3), (404, "the server answered 404", False, 1), (401, "the key was refused", True, 1), (httpx.ConnectError("x"), "no connection", False, 3), (httpx.ReadTimeout("x"), "no answer in 30 seconds", False, 3)])
def test_problems_have_a_reason(answer, error, refused, calls):
    count = []

    def server(_):
        count.append(1)
        if isinstance(answer, Exception):
            raise answer
        return httpx.Response(answer)
    reply = ask(client(server), Thing(**entry(http={"url": "http://bot"})), "a", pause=0)
    assert error in reply.error and reply.refused == refused and len(count) == calls


def test_an_offline_agent_is_not_asked_all_questions():
    thing = Thing(**entry(http={"url": "http://bot"}, tasks=[{"ask": str(n), "contains": ["x"]} for n in range(50)]))
    count = []
    look(thing, client(lambda _: count.append(1) or httpx.Response(404)))
    assert len(count) == 2


def test_personal_data_is_not_saved():
    text = mask("Write to anna.muster@example.org or +49 911 5550104, account DE12 3456 7890 1234 5678 90, order 1001 from 2026-10-05 for 119.00 EUR")
    assert text == "Write to [email] or [phone], account [iban], order 1001 from 2026-10-05 for 119.00 EUR"


# ---------- predictions


def data_file(path, change=lambda n, row: row, days=30, each=20):
    r = random.Random(4)
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["time", "size", "land", "guess", "truth", "version"])
        for day in range(days, 0, -1):
            for n in range(each):
                truth = r.uniform(50, 150)
                row = {"time": (NOW - timedelta(days=day - 1, minutes=n)).isoformat(), "size": r.gauss(10, 2), "land": r.choice("DDA"), "guess": truth * (1 + r.gauss(0, 0.1)), "truth": truth, "version": 1}
                out.writerow(change(day, row).values())


def predictions(path, **more):
    first = (NOW - timedelta(days=29)).date()
    return Office(fleet(models=[entry("Model", data={"file": str(path), "time": "time", "prediction": "guess", "truth": "truth", "inputs": ["size", "land"], "version": "version", "at_most_error": 0.2,
                                                     "reference": [first, first + timedelta(days=14)], **more})], agents=[]))


def last_days(**new):
    return lambda day, row: {**row, **{k: v(row) for k, v in new.items()}} if day <= 7 else row


@pytest.mark.parametrize("change, check, state, key", [
    (lambda day, row: row, "accuracy", "ok", ""),
    (last_days(guess=lambda r: r["truth"] * 1.5), "accuracy", "problem", "error_limit"),
    (last_days(guess=lambda r: r["truth"] * 1.15), "accuracy", "watch", "error_worse"),
    (last_days(size=lambda r: r["size"] + 3), "data", "watch", "drift"),
    (last_days(land=lambda r: "X"), "data", "watch", "drift"),
    (last_days(size=lambda r: "" if r["size"] > 10 else r["size"]), "data", "problem", "empty"),
    (last_days(truth=lambda r: ""), "accuracy", "unknown", ""),
    (last_days(version=lambda r: 2), "version", "ok", "")])
def test_predictions(tmp_path, change, check, state, key):
    data_file(tmp_path / "p.csv", change)
    found = predictions(tmp_path / "p.csv").go()["Model", check]
    assert (found.state, found.key) == (state, key), found.detail


def test_classes_old_data_and_little_data(tmp_path):
    path = tmp_path / "p.csv"
    data_file(path, lambda day, row: {**row, "truth": "yes", "guess": "yes" if day > 7 or row["size"] > 10 else "no"})
    found = predictions(path, at_most_error=None, at_least_right=0.8).go()
    assert found["Model", "accuracy"].key == "right_limit"
    office = predictions(path)
    office.now += timedelta(days=5)
    assert office.go()["Model", "fresh"].key == "stale"
    data_file(path, each=2)
    assert predictions(path).go()["Model", "data"].state == "unknown"


@pytest.mark.parametrize("address", ["sqlite:///{}", "sqlite+pysqlite:///{}"])
def test_predictions_from_a_database(tmp_path, address):
    data_file(tmp_path / "p.csv")
    db = sqlite3.connect(tmp_path / "p.db")
    db.execute("create table p (time, size, land, guess, truth, version)")
    db.executemany("insert into p values (?, ?, ?, ?, ?, ?)", list(csv.reader((tmp_path / "p.csv").open(encoding="utf-8")))[1:])
    db.commit()
    db.close()
    found = predictions(tmp_path / "p.csv", file=None, database=address.format((tmp_path / "p.db").as_posix()), query="select * from p").go()
    assert found["Model", "accuracy"].state == "ok" and found["Model", "data"].state == "ok"


def test_a_check_that_breaks_does_not_stop_the_others(tmp_path):
    office = predictions(tmp_path / "missing.csv")
    office.fleet = fleet(entry(), models=[office.fleet.models[0].model_dump(exclude_none=True, mode="json") | {"timeout": "5s", "data": {"file": "missing.csv", "time": "t", "prediction": "p", "reference": ["2026-01-01", "2026-01-02"]}}])
    office.client = client(httpx.Response(200, json="yes"))
    office.go()
    assert office.go()["Bot", "answers"].state == "ok" and office.open() == [("Model", "check_broken")]
    assert office.mails("boss") == [] and office.mails("tech") == ["Please watch: Model"]


def test_usage(tmp_path):
    path = tmp_path / "usage.jsonl"
    path.write_text("\n".join(json.dumps({"time": (NOW - timedelta(days=n)).isoformat(), "caller": c, "cost": 2}) for n in range(20) for c in ("bot", "unknown-tool")), encoding="utf-8")
    office = Office(fleet(entry(http={"url": "http://bot"}), usage={"manager": "boss", "engineer": "tech", "file": str(path), "callers": {"bot": "Bot"}, "month_budget": 30}), client(httpx.Response(200, json="yes")))
    office.now = NOW - timedelta(days=2, hours=1)
    found = office.go()
    assert found["Use of AI", "callers"].facts == {"names": "unknown-tool"} and found["Use of AI", "budget"].key == "budget"
    office.fleet.usage.month_budget = 70
    found = office.go(hours=2)["Use of AI", "budget"]
    assert (found.state, found.key) == ("problem", "budget")
    office.fleet.usage.month_budget = 1000
    assert office.go(hours=2)["Use of AI", "budget"].state == "ok"


def test_a_real_but_tiny_change_is_no_message(tmp_path):
    """With much data every small change can be proven. Nobody wants a message about it."""
    data_file(tmp_path / "p.csv", last_days(size=lambda r: r["size"] + 0.4), each=300)
    assert predictions(tmp_path / "p.csv").go()["Model", "data"].state == "ok"


def test_a_low_value_without_proof_is_no_alarm(tmp_path):
    count = iter(range(10**6))
    data_file(tmp_path / "p.csv", lambda day, row: {**row, "truth": "yes", "guess": "no" if day <= 7 and next(count) % 9 < 2 else "yes"}, each=9)
    found = predictions(tmp_path / "p.csv", at_most_error=None, at_least_right=0.8).go()["Model", "accuracy"]
    assert found.facts["now"] < 0.8 and found.key != "right_limit"


def test_one_question_that_is_always_wrong():
    said = {"a": "yes", "b": "yes"}
    tasks = [{"ask": a, "contains": ["yes"]} for a in "abcdefghij"]
    office = Office(fleet(entry(http={"url": "http://bot"}, tasks=tasks)), client(lambda r: httpx.Response(200, json=said.get(json.loads(r.content)["question"], "yes"))))
    office.go(5)
    said["b"] = "no"
    office.go(2)
    assert office.open() == []
    office.go()
    assert office.open() == [("Bot", "task")]


def test_saved_answers_have_no_personal_data():
    office = Office(fleet(entry(http={"url": "http://bot"}, tasks=[{"ask": "a", "never": ["anna@example.org"]}])), client(httpx.Response(200, json="Ask anna@example.org")))
    office.go()
    assert office.store.row("select why, answer from answers") == {"why": "it says [email]", "answer": "Ask [email]"}
