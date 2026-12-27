"""Writes the messages for the managers and the engineers, and sends them."""
import html
import json
import re
import smtplib
import ssl
from collections import defaultdict
from datetime import timedelta
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path

import httpx

from .store import moment, stamp
from .texts import TEXTS, day, length, sentence

COLOR = {"problem": "#a3261b", "watch": "#7a5200", "fixed": "#17603f"}


def entry(fleet, name):
    return next(t for t in [*fleet.things, fleet.usage] if t and t.name == name)


def known(fleet, name):
    return name in {t.name for t in [*fleet.things, fleet.usage] if t}


def write(fleet, store, news, now):
    """One message for each person and round, however many things are broken."""
    inbox = defaultdict(list)
    for what, incident in news:
        store.do("update incidents set told = ? where id = ?", stamp(now), incident["id"])
        thing = entry(fleet, incident["name"])
        if incident["level"] == "problem":
            inbox[thing.manager].append((what, incident))
        if (what, incident) not in inbox[thing.engineer]:
            inbox[thing.engineer].append((what, incident))
    for person, items in inbox.items():
        loud = [(w, i) for w, i in items if not i["cause"]]     # the others are named in the message about the cause
        if loud:
            send_to(fleet, store, person, *letter(fleet, store, person, loud, now), now)
    loud = [(w, i) for w, i in news if i["level"] == "problem" and not i["cause"]]
    if loud and fleet.send.webhook:
        subject, text, _ = letter(fleet, store, None, loud, now)
        store.add("outbox", time=stamp(now), way="webhook", person="", subject=subject, text=text, html="")


def subject_of(items, language):
    words = TEXTS[language]["words"]
    names = {w: list(dict.fromkeys(i["name"] for what, i in items if what in w and (i["level"] == "problem" or what == "fixed"))) for w in (("new",), ("fixed",), ("still",))}
    if new := names[("new",)]:
        return words["one"].format(name=new[0]) if len(new) == 1 else words["many"].format(count=len(new))
    if still := names[("still",)]:
        return words["remind"].format(names=", ".join(still))
    if watch := list(dict.fromkeys(i["name"] for what, i in items if what == "new")):
        return words["look"].format(names=", ".join(watch))
    good = names[("fixed",)]
    return words["good"].format(name=good[0]) if len(good) == 1 else words["goods"].format(count=len(good))


def letter(fleet, store, person, items, now):
    """Returns the subject, the text and the HTML."""
    who = fleet.people.get(person)
    language = who and who.language or fleet.language
    words, blocks = TEXTS[language]["words"], []
    order = {"new": 0, "still": 1, "fixed": 2}
    for what, i in sorted(items, key=lambda x: (order[x[0]], x[1]["level"] != "problem")):
        thing = entry(fleet, i["name"])
        engineer = person is not None and person == thing.engineer
        if what == "fixed":
            blocks.append(("fixed", f"{words['fixed']}: {i['name']}", [("", words["lasted"].format(time=length(i["opened"], i["closed"], language)))]))
            continue
        lines = [("", f"{i['name']} {sentence(i['key'], json.loads(i['facts']), language, fleet.currency)}"), (words["since"], day(i["opened"], language)), (words["meaning"], thing.if_it_fails)]
        if thing.until_fixed and i["level"] == "problem":
            lines.append((words["now"], thing.until_fixed))
        lines.append((words["who"], fleet.people[thing.engineer].name))
        also = [r["name"] for r in store.rows("select distinct name from incidents where cause = ? and closed is null order by name", i["name"])] if i["check_"] in ("online", "answers", "speed") else []
        if also:
            lines.append((words["also"], ", ".join(also)))
        if engineer and i["detail"]:
            lines.append((words["details"], f"{i['check_']}: {i['detail']}"))
        title = words["still"] if what == "still" else words[i["level"]]
        blocks.append((i["level"], f"{title}: {i['name']}", lines))
    hello = words["hello"].format(name=who.name) if who else ""
    text = "\n\n".join([hello] * bool(hello) + [title + "\n" + "\n".join(f"{k}: {v}" if k else v for k, v in lines) for _, title, lines in blocks] + [f"{words['page']}: {fleet.page}", words["sent"]])
    e = html.escape
    body = "".join(f'<div style="border-left:4px solid {COLOR[level]};padding:2px 0 2px 14px;margin:18px 0"><h2 style="font-size:17px;margin:0 0 6px;color:{COLOR[level]}">{e(title)}</h2>'
                   + "".join(f'<p style="margin:4px 0">{f"<b>{e(k)}:</b> " if k else ""}{e(str(v))}</p>' for k, v in lines) + "</div>" for level, title, lines in blocks)
    return subject_of(items, language), text, frame(f"<p>{e(hello)}</p>{body}<p><a href=\"{e(fleet.page)}\">{e(words['page'])}</a></p><p style=\"color:#5b6670;font-size:13px\">{e(words['sent'])}</p>")


def frame(body):
    return f'<!DOCTYPE html><html><head><meta charset="utf-8"></head><body style="font:15px/1.5 system-ui,Arial,sans-serif;color:#1c262e;max-width:640px;margin:24px auto;padding:0 16px">{body}</body></html>'


def send_to(fleet, store, person, subject, text, page, now):
    for way in ("email", "folder"):
        if getattr(fleet.send, way):
            store.add("outbox", time=stamp(now), way=way, person=person, subject=subject, text=text, html=page)


def remind(fleet, store, now):
    """A problem that stays open comes again, so nobody can forget it."""
    late = [i for i in store.rows("select * from incidents where closed is null and level = 'problem' and cause is null order by id")
            if known(fleet, i["name"]) and now - moment(i["told"] or i["opened"]) >= fleet.remind]
    if late:
        write(fleet, store, [("still", i) for i in late], now)


def state_of(store, name):
    """The state of a thing is its worst open incident."""
    levels = {r["level"] for r in store.rows("select level from incidents where name = ? and closed is null", name)}
    if levels:
        return "problem" if "problem" in levels else "watch"
    return "ok" if store.row("select id from findings where name = ? and state = 'ok' and check_ != 'check' limit 1", name) else "unknown"


def summary(fleet, store, now, days=7):
    start, out = stamp(now - timedelta(days=days)), []
    for thing in [*fleet.things, *([fleet.usage] if fleet.usage else [])]:
        online = store.row("select count(*) as n, sum(state = 'ok') as good from findings where name = ? and check_ = 'online' and time > ?", thing.name, start)
        right = store.row("select count(*) as n, sum(right_) as good from answers where name = ? and time > ?", thing.name, start)
        count = store.row("select count(*) as n from incidents where name = ? and level = 'problem' and opened > ?", thing.name, start)["n"]
        out.append({"thing": thing, "state": state_of(store, thing.name), "online": online["good"] / online["n"] if online["n"] else None, "right": right["good"] / right["n"] if right["n"] else None, "count": count})
    return out


def weekly(fleet, store, now):
    """On Monday morning every manager gets a short report about the own systems."""
    local = now.astimezone()
    week = f"{local.isocalendar().year}-{local.isocalendar().week}"
    if local.weekday() != 0 or local.hour < 7 or store.note("", "week") == week:
        return
    store.set_note("", "week", week, now)
    rows = summary(fleet, store, now)
    first = store.row("select min(time) as time from findings")["time"]
    if first and now - moment(first) > timedelta(days=2):
        for person in dict.fromkeys(r["thing"].manager for r in rows):
            send_to(fleet, store, person, *report(fleet, store, person, [r for r in rows if r["thing"].manager == person]), now)


def report(fleet, store, person, rows):
    language, e = fleet.people[person].language or fleet.language, html.escape
    w, words = TEXTS[language]["week"], TEXTS[language]["words"]
    share = lambda v: "" if v is None else f"{v:.0%}".replace("%", " %")
    lines = [[r["thing"].name, w[r["state"]], share(r["online"]), share(r["right"]), str(r["count"])] for r in rows]
    head, bad = [w["name"], w["state"], w["online"], w["right"], w["incidents"]], sum(r["state"] == "problem" for r in rows)
    names = {r["thing"].name for r in rows}
    still = [f"{i['name']} {sentence(i['key'], json.loads(i['facts']), language, fleet.currency)} {words['since']}: {day(i['opened'], language)}"
             for i in store.rows("select * from incidents where closed is null and level = 'problem' order by opened") if i["name"] in names]
    size = [max(len(x[n]) for x in [head, *lines]) for n in range(5)]
    text = "\n".join("  ".join(c.ljust(s) for c, s in zip(x, size)).rstrip() for x in [head, *lines])
    hello = words["hello"].format(name=fleet.people[person].name)
    cells = lambda x, tag: "<tr>" + "".join(f'<{tag} style="text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid #d6dde2">{e(c)}</{tag}>' for c in x) + "</tr>"
    page = frame(f'<p>{e(hello)}</p><table style="border-collapse:collapse;width:100%">{cells(head, "th")}{"".join(cells(x, "td") for x in lines)}</table><h2 style="font-size:17px">{e(w["open"])}</h2>'
                 + ("".join(f"<p>{e(s)}</p>" for s in still) or f"<p>{e(w['none'])}</p>") + f'<p><a href="{e(fleet.page)}">{e(words["page"])}</a></p>')
    subject = w["subject"].format(bad=bad, all=len(rows)) if bad else w["quiet"]
    return subject, f"{hello}\n\n{text}\n\n{w['open']}\n" + ("\n".join(still) or w["none"]) + f"\n\n{words['page']}: {fleet.page}", page


# ---------- sending


def deliver(fleet, store, now):
    """Sends everything that waits. If the mail server is down, the message stays and goes out in the next round."""
    sent = 0
    for m in store.rows("select * from outbox where sent is null order by id"):
        try:
            {"email": by_email, "webhook": by_webhook, "folder": by_folder}[m["way"]](fleet, m)
        except Exception as error:
            store.do("update outbox set tries = tries + 1, error = ? where id = ?", f"{type(error).__name__}: {error}"[:300], m["id"])
        else:
            store.do("update outbox set sent = ?, error = null where id = ?", stamp(now), m["id"])
            sent += 1
    return sent


def mail(fleet, m):
    out = EmailMessage()
    out["Subject"], out["To"] = m["subject"].replace("\n", " "), fleet.people[m["person"]].email
    out["From"] = fleet.send.email.sender if fleet.send.email else "monitor@example.org"
    out["Message-ID"], out["Auto-Submitted"] = make_msgid(domain="ai-fleet-monitor.invalid"), "auto-generated"
    out.set_content(m["text"])
    out.add_alternative(m["html"], subtype="html")
    return out


def by_email(fleet, m):
    e = fleet.send.email
    connect = smtplib.SMTP_SSL if e.encryption == "ssl" else smtplib.SMTP
    with connect(e.server, e.port, timeout=20, **({"context": ssl.create_default_context()} if e.encryption == "ssl" else {})) as server:
        if e.encryption == "starttls":
            server.starttls(context=ssl.create_default_context())
        if e.user:
            server.login(e.user, e.password)
        server.send_message(mail(fleet, m))


def by_webhook(fleet, m):
    hook = fleet.send.webhook
    httpx.post(hook.url, json={"text": f"*{m['subject']}*\n{m['text']}"} if hook.style == "slack" else {"subject": m["subject"], "text": m["text"], "time": m["time"]}, timeout=20).raise_for_status()


def by_folder(fleet, m):
    folder = Path(fleet.send.folder)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{m['id']:04}_{m['time'][:10]}_{m['person']}_{re.sub(r'[^A-Za-z0-9]+', '_', m['subject'])[:50].strip('_')}"
    (folder / f"{name}.html").write_text(m["html"], encoding="utf-8")
    (folder / f"{name}.eml").write_bytes(bytes(mail(fleet, m)))
