import httpx
import pytest
import schemathesis
from fastapi.testclient import TestClient

from fleet.web import build
from tests.conftest import Office, entry, fleet

ATTACK = "<script>alert(1)</script>"


def filled():
    office = Office(fleet(entry(ATTACK[:30], http={"url": "http://bot"}, tasks=[{"ask": ATTACK, "contains": ["yes"]}]), entry("Night", heartbeat={"every": "1d"})),
                    httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=ATTACK))))
    office.go(4)
    return office


@pytest.fixture
def web():
    office = filled()
    return TestClient(build(office.fleet, office.store, clock=lambda: office.now)), office


def test_text_of_an_agent_can_never_become_code(web):
    page = web[0].get("/")
    assert "<script" not in page.text and "&lt;script&gt;" in page.text and "default-src 'none'" in page.headers["content-security-policy"]


def test_password():
    office = filled()
    web = TestClient(build(office.fleet, office.store, clock=lambda: office.now, password="pass word"))
    assert web.get("/").status_code == 401 == web.get("/api/state").status_code == web.get("/metrics", auth=("x", "wrong")).status_code
    assert web.get("/", auth=("x", "pass word")).status_code == 200 == web.get("/health").status_code


def test_heartbeat(web):
    client, office = web
    assert client.post("/beat/Night", json={"ok": True}).status_code == 401 and client.post("/beat/Other", json={}, headers={"X-Token": "t"}).status_code == 404
    assert client.post("/beat/Night", json={"ok": False, "text": "mail anna@example.org"}, headers={"X-Token": "t"}).status_code == 200
    assert office.store.row("select ok, text from beats") == {"ok": 0, "text": "mail [email]"}


def test_health_says_when_the_monitor_itself_stopped(web):
    client, office = web
    assert client.get("/health").status_code == 200
    office.now = office.now.replace(day=20)
    assert client.get("/health").status_code == 503


def test_numbers_for_other_programs(web):
    client, _ = web
    states = {s["name"]: s["state"] for s in client.get("/api/state").json()["systems"]}
    assert states == {ATTACK[:30]: "problem", "Night": "unknown"}
    assert 'ai_state{name="Night"} -1' in client.get("/metrics").text and "ai_messages_waiting" in client.get("/metrics").text


office = filled()
app = build(office.fleet, office.store, clock=lambda: office.now)
schema = schemathesis.openapi.from_asgi("/openapi.json", app)


@schema.parametrize()
def test_no_request_can_break_the_service(case):
    assert case.call(headers={"X-Token": "t"}).status_code < 500
