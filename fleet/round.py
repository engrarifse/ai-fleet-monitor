"""One round: check everything, open and close problems, write the messages."""
import json
from datetime import timedelta

from . import messages
from .checks import judge, look_at_all
from .store import moment, stamp

KEEP = timedelta(days=90)


def due(fleet, store, now):
    out = []
    for thing in fleet.in_order() + ([fleet.usage] if fleet.usage else []):
        last, every = store.note(thing.name, "ran"), getattr(thing, "every", None) or fleet.every
        if last is None or now - moment(last) >= every * 0.95:
            out.append(thing)
    return out


def one_round(fleet, store, now, things=None, client=None, pause=1.0):
    """Returns the findings. All messages are in the outbox afterwards, but not sent yet."""
    things = due(fleet, store, now) if things is None else things
    seen = look_at_all(things, client, pause)
    findings, news = [], []
    with store.together():
        for thing, saw in zip(things, seen):
            for f in judge(thing, saw, store, now):
                findings.append(f)
                store.add("findings", time=stamp(now), name=f.name, check_=f.check, state=f.state, key=f.key, facts=f.facts, detail=f.detail)
                news += follow(fleet, store, thing, f, now)
            store.set_note(thing.name, "ran", stamp(now), now)
        news += left_alone(fleet, store, now)
        messages.write(fleet, store, news, now)
        messages.remind(fleet, store, now)
        messages.weekly(fleet, store, now)
        store.set_note("", "round", stamp(now), now)
    store.clean(now - KEEP)
    return findings


def follow(fleet, store, thing, f, now):
    """Opens, changes or closes an incident. Returns what people must know: [(what, incident)]."""
    last = [r["state"] for r in store.rows("select state from findings where name = ? and check_ = ? order by id desc limit ?", f.name, f.check, fleet.confirm)]
    incident = store.row("select * from incidents where name = ? and check_ = ? and closed is null", f.name, f.check)
    text = {"key": f.key, "facts": json.dumps(f.facts, ensure_ascii=False), "detail": f.detail}

    if f.state in ("watch", "problem"):
        enough = f.sure or len(last) == fleet.confirm and all(s in ("watch", "problem") for s in last)
        if incident:
            worse = f.state == "problem" and incident["level"] == "watch" and enough
            level = "problem" if worse else incident["level"]
            store.do("update incidents set level = ?, key = ?, facts = ?, detail = ? where id = ?", level, *text.values(), incident["id"])
            return [("new", {**incident, **text, "level": level})] if worse else []
        if not enough:
            return []
        incident = {"name": f.name, "check_": f.check, "level": f.state, **text, "opened": first_bad(store, f), "cause": cause(store, thing, f.check)}
        incident["id"] = store.add("incidents", **incident)
        return [("new", incident)]
    if incident and f.state == "ok" and (f.sure and f.check not in ("online", "speed", "cost", "tools", "check") or len(last) == fleet.confirm and all(s == "ok" for s in last)):
        store.do("update incidents set closed = ? where id = ?", stamp(now), incident["id"])
        return [("fixed", {**incident, "closed": stamp(now)})]
    return []


def first_bad(store, f):
    """The problem started with the first bad check, not with the message."""
    start = None
    for r in store.rows("select time, state from findings where name = ? and check_ = ? order by id desc limit 50", f.name, f.check):
        if r["state"] not in ("watch", "problem"):
            break
        start = r["time"]
    return start


def cause(store, thing, check):
    """If something that this agent needs is broken, then the agent is not the problem."""
    if check not in ("online", "answers", "speed"):
        return None
    for need in getattr(thing, "needs", []):
        found = store.row("select cause, name from incidents where name = ? and level = 'problem' and closed is null and check_ in ('online', 'answers', 'speed')", need)
        if found:
            return found["cause"] or found["name"]
    return None


def left_alone(fleet, store, now):
    """The cause is repaired, but this agent is still broken. So it has its own problem, and people must know it."""
    out = []
    for thing in fleet.in_order():
        for i in store.rows("select * from incidents where name = ? and closed is null and cause is not null", thing.name):
            new, fixed = cause(store, thing, i["check_"]), store.row("select max(closed) as time from incidents where name = ?", i["cause"])["time"]
            if new != i["cause"] and (not fixed or fixed < stamp(now)):      # one round to recover, because the cause was repaired only now
                store.do("update incidents set cause = ? where id = ?", new, i["id"])
                out += [] if new else [("new", {**i, "cause": None})]
    return out
