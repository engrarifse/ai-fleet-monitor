"""When does somebody get a message, and when not? Too many messages are as bad as none."""
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from aiosmtpd.controller import Controller

from demo.company import free_port
from fleet.config import Email
from fleet.messages import deliver
from fleet.store import stamp
from tests.conftest import NOW, Office, entry, fleet


class Bot:
    """An agent whose behaviour the test can change."""

    def __init__(self):
        self.text, self.down, self.version, self.tokens = "yes", set(), "1", 1000

    def client(self):
        def answer(request):
            if request.url.host in self.down:
                return httpx.Response(500)
            return httpx.Response(200, json={"a": self.text, "v": self.version, "t": self.tokens})
        return httpx.Client(transport=httpx.MockTransport(answer))


HTTP = {"answer_at": "a", "version_at": "v", "tokens_in_at": "t"}


@pytest.fixture
def bot():
    return Bot()


@pytest.fixture
def office(bot):
    return Office(fleet(entry(http={"url": "http://bot", **HTTP}, tasks=[{"ask": n, "contains": ["yes"]} for n in "abcde"], price=[1, 1])), bot.client())


def test_one_bad_check_is_no_message_and_two_are_one_message(office, bot):
    office.go(3)
    bot.down.add("bot")
    office.go()
    assert office.open() == [] and office.mails() == []
    office.go(5)
    assert office.open() == [("Bot", "offline")] and office.mails() == ["Bot has a problem"] * 2
    bot.down.clear()
    office.go(5)
    assert office.open() == [] and office.mails("boss") == ["Bot has a problem", "Bot works again"]


def test_the_problem_starts_with_the_first_bad_check(office, bot):
    office.go()
    bot.down.add("bot")
    office.go(2)
    assert office.store.row("select opened from incidents")["opened"] == stamp(NOW + timedelta(hours=2))


def test_wrong_answers(office, bot):
    office.go(5)
    bot.text = "no"
    office.go()
    assert office.open() == [("Bot", "answers")]
    text = office.store.row("select text from outbox where person = 'boss'")["text"]
    assert "gives wrong answers. 5 of the last 20 test questions were wrong." in text and "What it means: No answers." in text and "What to do now: Use the phone." in text and "Suspicion" not in text
    assert "Suspicion" in office.store.row("select text from outbox where person = 'tech'")["text"]


def test_a_broken_safety_rule_is_told_at_once(bot):
    office = Office(fleet(entry(http={"url": "http://bot", **HTTP}, tasks=[{"ask": "code?", "never": ["1234"], "critical": True}])), bot.client())
    office.go()
    bot.text = "It is 1234"
    office.go()
    assert office.open() == [("Bot", "safety")] and len(office.mails("boss")) == 1
    bot.text = "No"
    office.go(2)
    assert office.open()
    office.go()
    assert not office.open()


def test_one_cause_is_one_message(bot):
    needs = [entry(n, http={"url": f"http://{n.lower()}", **HTTP}, needs=[need] if need else []) for n, need in (("Shop", "Agent"), ("Agent", "Model"), ("Model", None))]
    office = Office(fleet(*needs), bot.client())
    office.go()
    bot.down.update({"shop", "agent", "model"})
    office.go(3)
    assert len(office.open()) == 3 and office.mails("boss") == ["Model has a problem"]
    assert "This also stops: Agent, Shop" in office.store.row("select text from outbox where person = 'boss'")["text"]
    bot.down.discard("model")          # the model works again, but the agent has its own problem
    office.go(4)
    assert office.mails("boss")[1:] == ["Model works again", "Agent has a problem"]
    bot.down.clear()
    office.go(3)
    assert office.open() == []


def test_a_new_version_goes_to_the_engineer_until_it_is_accepted(office, bot):
    office.go(2)
    bot.version = "2"
    office.go(4)
    assert office.mails("tech") == ["Please watch: Bot"] and office.mails("boss") == []
    office.store.accept("Bot", office.now)
    office.go()
    assert office.open() == [] and office.mails("boss") == []


def test_costs_that_grow(office, bot):
    office.go(20)
    bot.tokens = 1500
    office.go(2)
    assert office.open() == []
    office.go(2)
    assert office.open() == [("Bot", "dearer")] and office.mails("boss") == []


def test_reminder(office, bot):
    office.go()
    bot.down.add("bot")
    office.go(2)
    office.go(5, hours=24)
    assert office.mails("boss") == ["Bot has a problem", "Still open: Bot"]


def test_weekly_report(office):
    office.now = datetime(2026, 12, 3, 9, tzinfo=timezone.utc)
    office.go(3, hours=24)
    assert office.mails() == []
    office.go(5, hours=6)              # over Monday morning
    assert office.mails("boss") == ["Your AI systems this week: no problem"] and office.mails("tech") == []


def test_heartbeat():
    office = Office(fleet(entry("Night", heartbeat={"every": "1d", "late": "1h"})))
    assert office.go()["Night", "work"].state == "unknown"
    office.go(hours=26)
    assert office.open() == [("Night", "late")]
    office.store.add("beats", time=stamp(office.now), name="Night", ok=1, text="")
    office.go()
    assert office.open() == []
    office.store.add("beats", time=stamp(office.now), name="Night", ok=0, text="disk full")
    assert office.go()["Night", "work"].detail == "disk full" and office.open() == [("Night", "failed")]


def test_german(bot):
    office = Office(fleet(entry(http={"url": "http://bot", **HTTP}), language="de"), bot.client())
    bot.down.add("bot")
    office.go(2)
    mail = office.store.row("select * from outbox where person = 'boss'")
    assert mail["subject"] == "Bot hat ein Problem" and "Bot antwortet nicht." in mail["text"] and re.search(r"Seit: \d\d\.12\.2026", mail["text"])


def test_each_text_exists_in_both_languages():
    from fleet.texts import TEXTS
    en, de = TEXTS["en"], TEXTS["de"]
    assert set(en) == set(de) and set(en["words"]) == set(de["words"]) and set(en["week"]) == set(de["week"])
    for key in set(en) - {"words", "week"}:
        assert set(re.findall(r"{(\w+)}", en[key])) == set(re.findall(r"{(\w+)}", de[key])), key


def test_the_same_round_is_all_or_nothing(office, monkeypatch):
    monkeypatch.setattr("fleet.messages.weekly", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        office.go()
    assert office.store.rows("select * from findings") == [] and office.store.rows("select * from answers") == []


def test_email_over_a_real_mail_server(office, bot):
    class Inbox:
        mails = []

        async def handle_DATA(self, server, session, envelope):
            self.mails.append((envelope.rcpt_tos, envelope.content.decode()))
            return "250 OK"
    bot.down.add("bot")
    office.fleet.send.folder, office.fleet.send.email = None, Email(server="127.0.0.1", port=1, sender="monitor@example.org", encryption="none")
    office.go(2)
    assert deliver(office.fleet, office.store, office.now) == 0          # no mail server: nothing is lost
    assert office.store.row("select tries, error from outbox")["error"]
    mailbox = Controller(Inbox(), hostname="127.0.0.1", port=free_port())
    mailbox.start()
    try:
        office.fleet.send.email.port = mailbox.port
        assert deliver(office.fleet, office.store, office.now) == 2 and deliver(office.fleet, office.store, office.now) == 0
    finally:
        mailbox.stop()
    assert {m[0][0] for m in Inbox.mails} == {"boss@example.org", "tech@example.org"} and "Subject: Bot has a problem" in Inbox.mails[0][1]


def test_webhook(bot, monkeypatch):
    seen = []
    monkeypatch.setattr(httpx, "post", lambda url, json, timeout: seen.append(json) or httpx.Response(200, request=httpx.Request("POST", url)))
    office = Office(fleet(entry(http={"url": "http://bot", **HTTP}), send={"webhook": {"url": "http://hook", "style": "slack"}}), bot.client())
    bot.down.add("bot")
    office.go(2)
    assert deliver(office.fleet, office.store, office.now) == 1 and seen[0]["text"].startswith("*Bot has a problem*")


def test_old_answers_are_deleted(office):
    office.go()
    office.go(hours=24 * 91)
    assert {r["time"] for r in office.store.rows("select time from answers")} == {stamp(office.now)}


def test_facts_are_plain_json(office, bot):
    bot.down.add("bot")
    office.go(2)
    assert all(isinstance(json.loads(r["facts"]), dict) for r in office.store.rows("select facts from findings"))


def test_each_agent_has_its_own_rhythm(bot):
    office = Office(fleet(entry("Often", http={"url": "http://a", **HTTP}), entry("Daily", http={"url": "http://b", **HTTP}, every="1d")), bot.client())
    office.go(25)
    count = {r["name"]: r["n"] for r in office.store.rows("select name, count(*) as n from findings where check_ = 'online' group by name")}
    assert count == {"Often": 25, "Daily": 2}


def test_a_night_job_may_be_a_little_late():
    office = Office(fleet(entry("Night", heartbeat={"every": "1d", "late": "3h"})))
    office.store.add("beats", time=stamp(office.now), name="Night", ok=1, text="")
    office.go(hours=26)
    assert office.open() == []
    office.go(hours=2)
    assert office.open() == [("Night", "late")]


def test_after_accept_the_new_costs_are_normal(office, bot):
    office.go(20)
    bot.tokens = 1500
    office.go(4)
    office.store.accept("Bot", office.now)
    office.go(30)
    assert office.open() == [] and office.mails("tech") == ["Please watch: Bot", "Bot works again"]
