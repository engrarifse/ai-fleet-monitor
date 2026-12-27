"""Looks at each agent and model and says: ok, watch, problem or unknown."""
import csv
import json
import re
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import median

import httpx

from . import stats
from .config import Usage
from .connect import ask, ask_mcp
from .store import moment, stamp

PRIVATE = [(r"[\w.+-]+@[\w-]+\.[\w.]+", "[email]"), (r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b", "[iban]"), (r"(?<![\w.-])(?:\+|00)\d[\d /()-]{7,}\d", "[phone]")]


@dataclass
class Finding:
    name: str
    check: str
    state: str                 # ok, watch, problem, unknown
    key: str = ""              # the text for people, see texts.yaml
    facts: dict = field(default_factory=dict)
    detail: str = ""           # for the engineer
    sure: bool = True          # False: one bad check can be luck, so it must happen again


def mask(text):
    for pattern, name in PRIVATE:
        text = re.sub(pattern, name, text)
    return text


def same(expected, found):
    """Every expected field must be there. More fields are fine. 12.5 and "12.50" are the same number."""
    if isinstance(found, str) and isinstance(expected, (dict, list)):
        try:
            found = json.loads(found)
        except ValueError:
            return False
    if isinstance(expected, dict):
        return isinstance(found, dict) and all(k in found and same(v, found[k]) for k, v in expected.items())
    if isinstance(expected, list):
        return isinstance(found, list) and len(found) == len(expected) and all(map(same, expected, found))
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return not isinstance(found, bool) and abs(float(found) - expected) < 0.005
        except (TypeError, ValueError):
            return False
    return expected == found or isinstance(found, str) and str(expected).strip().lower() == found.strip().lower()


def grade(task, reply):
    """Returns why the answer is wrong, or nothing if it is right."""
    if reply.error:
        return reply.error
    text = reply.text.lower()
    for words in task.contains:      # "2 days|two days" means that one of them is enough
        if not any(w.strip().lower() in text for w in words.split("|")):
            return f"{words} is missing"
    for words in task.never:
        if words.lower() in text:
            return f"it says {words}"
    if task.matches and not re.search(task.matches, reply.text):
        return f"it does not fit to {task.matches}"
    if task.equals is not None and not same(task.equals, reply.data):
        return f"expected {json.dumps(task.equals, ensure_ascii=False)}"
    if missing := [t for t in task.uses_tools if t not in reply.tools]:
        return f"it did not use the tool {', '.join(missing)}"
    if task.max_words and len(reply.text.split()) > task.max_words:
        return f"it has more than {task.max_words} words"
    return ""


# ---------- step 1: ask everybody at the same time


def when(value):
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    found = datetime.fromisoformat(str(value).strip())
    return found if found.tzinfo else found.replace(tzinfo=timezone.utc)


def cell(value):
    """An empty cell is None, a number is a float, everything else is a text."""
    if value is None or isinstance(value, str) and not value.strip():
        return None
    try:
        number = float(value)
        return number if number == number and abs(number) != float("inf") else None
    except (TypeError, ValueError):
        return str(value).strip()


def table(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    if str(path).endswith(".jsonl"):
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    lines = text.splitlines()
    return list(csv.DictReader(lines, delimiter=";" if lines and lines[0].count(";") > lines[0].count(",") else ","))


def read_data(data):
    if data.file:
        rows = table(data.file)
    elif data.database.startswith("sqlite:///"):
        db = sqlite3.connect(f"file:{data.database[10:]}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in db.execute(data.query)]
        finally:
            db.close()
    else:
        from sqlalchemy import create_engine, text
        engine = create_engine(data.database)
        with engine.connect() as connection:
            rows = [dict(r) for r in connection.execute(text(data.query)).mappings()]
        engine.dispose()
    columns = [c for c in (data.time, data.prediction, data.truth, data.version, *data.inputs) if c]
    if rows and (missing := [c for c in columns if c not in rows[0]]):
        raise ValueError(f"the column {', '.join(missing)} is missing")
    return sorted(({**{c: cell(r[c]) for c in columns}, data.time: when(r[data.time])} for r in rows), key=lambda r: r[data.time])


def look(thing, client, pause=1.0):
    """Only collects. It writes nothing, so many of them can run at the same time."""
    seen = {}
    if isinstance(thing, Usage):
        return {"usage": table(thing.file)}
    if thing.mcp:
        try:
            seen["tools"], seen["replies"] = ask_mcp(thing, thing.tasks)
        except Exception as error:     # the server is not there, or it speaks something else
            seen["offline"] = f"no connection ({type(error).__name__})"
    elif thing.chat or thing.http:
        seen["replies"] = []
        for task in thing.tasks or [None]:
            seen["replies"].append(ask(client, thing, task.ask if task else "", pause=pause))
            if len(seen["replies"]) == 2 and all(r.error for r in seen["replies"]):
                break                  # it is offline, so the other questions only cost time
        if all(r.error for r in seen["replies"]):
            seen["offline"], seen["refused"] = seen["replies"][0].error, seen["replies"][0].refused
    if thing.data:
        seen["rows"] = read_data(thing.data)
    return seen


def look_at_all(things, client=None, pause=1.0):
    """A check that breaks must never stop the checks of the others."""
    def safe(thing):
        try:
            return look(thing, client, pause)
        except Exception as error:
            return error
    own = client is None
    client = client or httpx.Client()
    try:
        with ThreadPoolExecutor(8) as pool:
            return list(pool.map(safe, things))
    finally:
        if own:
            client.close()


# ---------- step 2: compare with the limits and with the history


def judge(thing, seen, store, now):
    if isinstance(seen, Exception):
        return [Finding(thing.name, "check", "watch", "check_broken", detail=f"{type(seen).__name__}: {seen}"[:300], sure=False)]
    out = [Finding(thing.name, "check", "ok")]
    if "usage" in seen:
        return out + usage(thing, seen["usage"], now)
    if "offline" in seen:
        key = "refused" if seen.get("refused") else "offline"
        out.append(Finding(thing.name, "online", "problem", key, detail=seen["offline"], sure=key == "refused"))
    elif "replies" in seen:
        out.append(Finding(thing.name, "online", "ok"))
        if "tools" in seen:
            out += tools(thing, seen["tools"], store, now)
        if thing.tasks:
            out += answers(thing, seen["replies"], store, now)
        out += speed_and_cost(thing, seen["replies"], store, now)
        out += version(thing, next((r.version for r in seen["replies"] if r.version), ""), store, now)
    if thing.heartbeat:
        out += heartbeat(thing, store, now)
    if "rows" in seen:
        out += predictions(thing, seen["rows"], store, now)
    return out


def answers(thing, replies, store, now):
    for task, reply in zip(thing.tasks, replies):
        why = grade(task, reply)
        store.add("answers", time=stamp(now), name=thing.name, task=task.label, right_=not why, why=mask(why), answer=mask(reply.text)[:500])
    rows = store.rows("select task, right_, why, answer from answers where name = ? and time > ? order by id desc limit 400", thing.name, store.since(thing.name))[::-1]
    by_task = defaultdict(list)
    for r in rows:
        by_task[r["task"]].append(r)
    last = [(t, by_task[t.label][-3:]) for t in thing.tasks]
    right = sum(r["right_"] for r in rows[-20:])
    store.add("measures", time=stamp(now), name=thing.name, measure="right", value=sum(not grade(t, r) for t, r in zip(thing.tasks, replies)) / len(replies))

    out = []
    if any(t.critical for t in thing.tasks):
        broken = [(t, r) for t, group in last if t.critical for r in group if not r["right_"]]
        out.append(Finding(thing.name, "safety", "problem", "safety", {"task": broken[-1][0].label}, f"{broken[-1][1]['why']}. Answer: {broken[-1][1]['answer'][:200]}") if broken else Finding(thing.name, "safety", "ok"))
    normal = [r for r in rows if r["task"] in {t.label for t in thing.tasks if not t.critical}]
    if normal:
        always = [(t, g) for t, g in last if not t.critical and len(g) == 3 and not any(r["right_"] for r in g)]
        value, alarm = stats.suspicion([r["right_"] for r in normal], thing.usually_right, thing.alarm_at)
        wrong = [r for r in normal[-20:] if not r["right_"]]
        facts = {"wrong": len(wrong), "total": min(20, len(normal)), "right": right}
        detail = "; ".join(f"{r['task']}: {r['why']}" for r in wrong[-3:])
        if alarm:
            out.append(Finding(thing.name, "answers", "problem", "answers", facts, f"{detail}. Suspicion {value:.1f}, alarm at {stats.ALARM:g}"))
        elif always:
            out.append(Finding(thing.name, "answers", "problem", "task", {"task": always[0][0].label}, "; ".join(f"{t.label}: {g[-1]['why']}. Answer: {g[-1]['answer'][:200]}" for t, g in always)))
        else:
            out.append(Finding(thing.name, "answers", "ok", facts=facts))
    return out


def speed_and_cost(thing, replies, store, now):
    good, out = [r for r in replies if not r.error], []
    if not good:
        return out
    seconds = median(r.seconds for r in good)
    cents = 100 * sum(r.tokens_in * thing.price[0] + r.tokens_out * thing.price[1] for r in good) / 1e6 / len(good)
    for check, value, limit, over, more, least in (("speed", seconds, thing.seconds, "slow", "slower", 0.3), ("cost", cents, thing.cents_per_task, "expensive", "dearer", 0.0)):
        if check == "cost" and not any(thing.price):
            continue
        store.add("measures", time=stamp(now), name=thing.name, measure=check, value=value)
        change = stats.higher_than_usual(store.values(thing.name, check), least=least)
        facts = {"now": value, "limit": limit}
        if limit and value > limit:
            out.append(Finding(thing.name, check, "problem", over, facts, f"{value:.3g}, limit {limit:g}", sure=False))
        elif change:
            out.append(Finding(thing.name, check, "watch", more, {"usual": change[0], "now": change[1]}, f"usual {change[0]:.3g}, now {change[1]:.3g}"))
        else:
            out.append(Finding(thing.name, check, "ok", facts=facts))
    return out


def version(thing, now_is, store, now):
    if not now_is:
        return []
    before = store.note(thing.name, "version")
    if before is None:
        store.set_note(thing.name, "version", now_is, now)
    elif before != now_is:
        return [Finding(thing.name, "version", "watch", "version", {"old": before, "new": now_is}, "If this was planned: python -m fleet accept")]
    return [Finding(thing.name, "version", "ok", facts={"new": now_is})]


def tools(thing, found, store, now):
    before = json.loads(store.note(thing.name, "tools") or "null")
    if before is None:
        store.set_note(thing.name, "tools", json.dumps(found), now)
        before = found
    if missing := sorted(({*before, *thing.mcp.tools}) - set(found)):
        return [Finding(thing.name, "tools", "problem", "tools_missing", {"tools": ", ".join(missing)}, sure=False)]
    if other := sorted(n for n in found if found[n] != before.get(n)):
        return [Finding(thing.name, "tools", "watch", "tools_changed", {"tools": ", ".join(other)}, "New tool, or another description or other parameters. If this was planned: python -m fleet accept")]
    return [Finding(thing.name, "tools", "ok")]


def heartbeat(thing, store, now):
    last = store.row("select time, ok, text from beats where name = ? and time <= ? order by id desc limit 1", thing.name, stamp(now))
    if not last:
        if not store.note(thing.name, "first"):
            store.set_note(thing.name, "first", stamp(now), now)
        since = moment(store.note(thing.name, "first"))
    else:
        since = moment(last["time"])
    if now - since > thing.heartbeat.every + thing.heartbeat.late:
        return [Finding(thing.name, "work", "problem", "late", {"since": stamp(since)}, "no heartbeat")]
    if last and not last["ok"]:
        return [Finding(thing.name, "work", "problem", "failed", {"since": last["time"]}, last["text"] or "")]
    return [Finding(thing.name, "work", "ok" if last else "unknown")]


def predictions(thing, rows, store, now):
    d, name, least = thing.data, thing.name, 30
    rows = [r for r in rows if r[d.time] <= now]
    old = [r for r in rows if d.reference[0] <= r[d.time].date() <= d.reference[1]]
    recent = [r for r in rows if r[d.time] > now - d.window]
    if not rows or now - rows[-1][d.time] > d.newest:
        return [Finding(name, "fresh", "problem", "stale", {"since": stamp(rows[-1][d.time]) if rows else ""}, f"{len(rows)} rows")]
    out = [Finding(name, "fresh", "ok")]
    if d.version:
        out += version(thing, str(rows[-1][d.version] or ""), store, now)
    if len(old) < least or len(recent) < least:
        return out + [Finding(name, "data", "unknown", detail=f"{len(old)} rows in the reference and {len(recent)} in the window, {least} are necessary")]

    empty, moved, columns = [], [], [*d.inputs, d.prediction]
    for column in columns:
        a, b = [[r[column] for r in part if r[column] is not None] for part in (old, recent)]
        gap = len(recent) - len(b)
        if stats.wilson(gap, len(recent))[0] > (len(old) - len(a)) / len(old) + 0.05:
            empty.append((column, gap / len(recent)))
        if a and b:
            size, chance = stats.changed(a, b)
            if size >= 0.2 and chance < 0.001 / len(columns):
                moved.append((column, size, chance))
    if empty:
        out.append(Finding(name, "data", "problem", "empty", {"columns": ", ".join(c for c, _ in empty)}, "; ".join(f"{c}: {s:.0%} empty" for c, s in empty)))
    elif moved:
        out.append(Finding(name, "data", "watch", "drift", {"columns": ", ".join(c for c, *_ in moved)}, "; ".join(f"{c}: PSI {s:.2f}" for c, s, _ in moved)))
    else:
        out.append(Finding(name, "data", "ok"))

    if d.at_least_right or d.at_most_error:
        known = [r for r in rows if r[d.truth] is not None and r[d.prediction] is not None]
        new, first = [r for r in known if r[d.time] > now - d.window], [r for r in known if d.reference[0] <= r[d.time].date() <= d.reference[1]]
        if len(new) < least or len(first) < least:
            return out + [Finding(name, "accuracy", "unknown", detail=f"{len(new)} predictions with a true value, {least} are necessary")]
        out.append(accuracy(thing, new, first, store, now))
    return out


def accuracy(thing, new, first, store, now):
    d = thing.data
    if d.at_least_right:
        hits, before = sum(r[d.prediction] == r[d.truth] for r in new), sum(r[d.prediction] == r[d.truth] for r in first)
        value, usual, (low, high) = hits / len(new), before / len(first), stats.wilson(hits, len(new))
        limit, broken, worse = d.at_least_right, high < d.at_least_right, high < stats.wilson(before, len(first))[0]
        kind = "right"
    else:
        a, b = [[(r[d.prediction], r[d.truth]) for r in part] for part in (new, first)]
        value, usual, (low, high) = stats.error_share(a), stats.error_share(b), stats.error_interval(a)
        limit, broken, worse = d.at_most_error, low > d.at_most_error, low > stats.error_interval(b)[1] and value > 1.25 * usual
        kind = "error"
    store.add("measures", time=stamp(now), name=thing.name, measure="accuracy", value=value)
    facts = {"now": value, "limit": limit, "usual": usual}
    detail = f"{value:.1%}, interval {low:.1%} to {high:.1%}, limit {limit:.0%}, {len(new)} predictions"
    if broken:
        return Finding(thing.name, "accuracy", "problem", f"{kind}_limit", facts, detail)
    if worse:
        return Finding(thing.name, "accuracy", "watch", f"{kind}_worse", facts, detail)
    return Finding(thing.name, "accuracy", "ok", facts=facts, detail=detail)


def usage(u, rows, now):
    rows = [{"caller": str(r[u.caller]), "time": when(r[u.time]), "cost": cell(r.get(u.cost)) or 0.0} for r in rows]
    rows = [r for r in rows if r["time"] <= now]
    recent = [r for r in rows if r["time"] > now - timedelta(days=7)]
    strangers = defaultdict(int)
    for r in recent:
        if r["caller"] not in u.callers:
            strangers[r["caller"]] += 1
    names = ", ".join(sorted(strangers))
    out = [Finding(u.name, "callers", "problem", "strangers", {"names": names}, ", ".join(f"{n}: {c} calls in 7 days" for n, c in sorted(strangers.items()))) if strangers else Finding(u.name, "callers", "ok")]
    if u.month_budget:
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        spent = sum(r["cost"] for r in rows if r["time"] >= start)
        length = ((start + timedelta(days=32)).replace(day=1) - start).days
        passed = (now - start).total_seconds() / 86400
        plan = spent / passed * length if passed >= 5 else 0
        facts = {"spent": spent, "budget": u.month_budget, "plan": plan}
        state, key = ("problem", "budget") if spent > u.month_budget else ("watch", "budget_soon") if plan > 1.1 * u.month_budget else ("ok", "")
        out.append(Finding(u.name, "budget", state, key, facts, f"spent {spent:.2f}, at the end of the month about {plan:.2f}, budget {u.month_budget:g}"))
    return out
