import logging
import os
from datetime import datetime, timedelta, timezone

import pytest

from fleet.config import Fleet
from fleet.round import one_round
from fleet.store import Store

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)     # a Tuesday
os.environ.pop("FLEET_PASSWORD", None)
logging.getLogger("httpx").setLevel(logging.WARNING)


def entry(name="Bot", **more):
    more = more or {"http": {"url": "http://bot/ask"}, "tasks": [{"ask": "a", "contains": ["yes"]}, {"ask": "b", "contains": ["yes"]}]}
    return {"name": name, "purpose": "Answers", "if_it_fails": "No answers.", "until_fixed": "Use the phone.", "manager": "boss", "engineer": "tech", **more}


def fleet(*agents, **more):
    return Fleet(**{"company": "Test", "people": {"boss": {"name": "Maria", "email": "boss@example.org"}, "tech": {"name": "Sam", "email": "tech@example.org"}},
                    "beat_token": "t", "send": {"folder": "outbox"}, "agents": list(agents) or [entry()], **more})


class Office:
    """A fleet with its history. go() makes one round, one hour later each time."""

    def __init__(self, config, client=None):
        self.fleet, self.store, self.client, self.now = config, Store(), client, NOW

    def go(self, times=1, hours=1):
        for _ in range(times):
            self.now += timedelta(hours=hours)
            found = one_round(self.fleet, self.store, self.now, client=self.client, pause=0)
        return {(f.name, f.check): f for f in found}

    def open(self):
        return [(i["name"], i["key"]) for i in self.store.rows("select * from incidents where closed is null order by id")]

    def mails(self, person=None):
        return [m["subject"] for m in self.store.rows("select * from outbox order by id") if person in (None, m["person"])]


@pytest.fixture
def office():
    return Office
