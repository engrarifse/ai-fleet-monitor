"""The page with all AI systems, the address for heartbeats, and the numbers for Prometheus."""
import base64
import hmac
import html
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from .checks import mask
from .messages import known, state_of, summary
from .store import moment, stamp
from .texts import TEXTS, day, sentence

SIGN = {"ok": "&#10003;", "watch": "!", "problem": "&#10005;", "unknown": "?"}
SAFE = {"Content-Security-Policy": "default-src 'none'; style-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "no-store"}
STYLE = """:root{--ink:#17232b;--soft:#53636e;--line:#d3dbe0;--back:#fff;--ok:#17603f;--watch:#7a5200;--problem:#a3261b;--unknown:#53636e}
@media(prefers-color-scheme:dark){:root{--ink:#e6edf1;--soft:#a3b1ba;--line:#33424c;--back:#12191e;--ok:#6fcf9f;--watch:#e8b651;--problem:#ff9187;--unknown:#a3b1ba}}
*{box-sizing:border-box}body{margin:0;background:var(--back);color:var(--ink);font:16px/1.5 system-ui,"Segoe UI",sans-serif}main,header{max-width:66rem;margin:auto;padding:0 1.25rem}
header{padding-top:2rem}h1{font-size:1.9rem;line-height:1.2;margin:0}h2{font-size:1.2rem;margin:2.4rem 0 .4rem}.soft{color:var(--soft)}p{margin:.3rem 0}.inside h3{font-size:1rem;margin:1.2rem 0 0}
.alarm{border-left:5px solid var(--problem);padding:.1rem 0 .1rem 1rem;margin:1rem 0}.alarm.watch{border-color:var(--watch)}.alarm h2{margin:.2rem 0;font-size:1.05rem}
details.thing{border-bottom:1px solid var(--line)}details.thing>summary{display:grid;grid-template-columns:8rem 1fr 7rem 7rem 130px;gap:1rem;align-items:center;padding:.75rem 0;cursor:pointer;list-style:none}
details.thing>summary::-webkit-details-marker{display:none}summary:focus-visible,a:focus-visible{outline:3px solid var(--ok);outline-offset:2px}.state{font-weight:600}.ok{color:var(--ok)}.state.watch,td.watch{color:var(--watch)}.state.problem,td.problem,.alarm.problem h2{color:var(--problem)}.unknown{color:var(--unknown)}
.name{font-weight:600}.number{text-align:right}.inside{padding:0 0 1.2rem 9rem;overflow-wrap:anywhere}svg{display:block}polyline{fill:none;stroke:var(--soft);stroke-width:2}circle{fill:var(--ink)}
table{border-collapse:collapse;width:100%;font-size:.93rem;margin:.6rem 0}th,td{text-align:left;padding:.35rem .8rem .35rem 0;border-bottom:1px solid var(--line);vertical-align:top}
@media(max-width:46rem){details.thing>summary{grid-template-columns:7rem 1fr;gap:.2rem .8rem}.number,.line{display:none}.inside{padding-left:0}}"""


class Beat(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ok: bool = True
    text: str = Field("", max_length=500)


def spark(values):
    """A small line with the last 40 values. The dot is the newest one."""
    values = values[-40:]
    if len(values) < 2:
        return ""
    low, high = min(values), max(values)
    y = lambda v: 24 - 20 * ((v - low) / (high - low) if high > low else 0.5)
    points = " ".join(f"{4 + 120 * n / (len(values) - 1):.1f},{y(v):.1f}" for n, v in enumerate(values))
    return f'<svg width="130" height="28" aria-hidden="true"><polyline points="{points}"/><circle cx="124" cy="{y(values[-1]):.1f}" r="3"/></svg>'


def build(fleet, store, clock=lambda: datetime.now(timezone.utc), password=None):
    app = FastAPI(title="AI fleet monitor", docs_url=None, redoc_url=None)
    password = os.environ.get("FLEET_PASSWORD", "") if password is None else password

    @app.middleware("http")
    async def guard(request: Request, go_on):
        if password and request.url.path not in ("/health",) and not request.url.path.startswith("/beat/"):
            try:
                given = base64.b64decode(request.headers.get("authorization", "").removeprefix("Basic ")).split(b":", 1)[1]
            except (ValueError, IndexError):
                given = b""
            if not hmac.compare_digest(given, password.encode()):
                return Response("Password necessary", 401, {"WWW-Authenticate": 'Basic realm="AI fleet monitor"'})
        answer = await go_on(request)
        answer.headers.update(SAFE)
        return answer

    @app.get("/health")
    def health():
        """503 if the monitor itself does not work any more."""
        last = store.note("", "round")
        fine = last is not None and clock() - moment(last) < 3 * fleet.every
        return Response(json.dumps({"ok": fine, "last_round": last}), 200 if fine else 503, media_type="application/json")

    @app.post("/beat/{name}", responses={401: {}, 404: {}})
    def beat(name: str, body: Beat, x_token: Annotated[str, Header()] = ""):
        """Agents that work alone call this after each run."""
        if not fleet.beat_token or not hmac.compare_digest(x_token.encode(), fleet.beat_token.encode()):
            raise HTTPException(401, "Wrong token")
        if not any(t.name == name and t.heartbeat for t in fleet.things):
            raise HTTPException(404, "No entry with this name waits for a heartbeat")
        store.add("beats", time=stamp(clock()), name=name, ok=int(body.ok), text=mask(body.text))
        return {"saved": True}

    @app.get("/api/state")
    def state():
        return {"company": fleet.company, "last_round": store.note("", "round"), "systems": [{"name": r["thing"].name, "state": r["state"], "online_7_days": r["online"], "tests_right_7_days": r["right"], "problems_7_days": r["count"]} for r in summary(fleet, store, clock())]}

    @app.get("/metrics", response_class=PlainTextResponse)
    def metrics():
        lines = ["# HELP ai_state 0 ok, 1 watch, 2 problem, -1 unknown", "# TYPE ai_state gauge"]
        clean = lambda n: n.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
        rows = summary(fleet, store, clock())
        lines += [f'ai_state{{name="{clean(r["thing"].name)}"}} { {"ok": 0, "watch": 1, "problem": 2, "unknown": -1}[r["state"]] }' for r in rows]
        lines += ["# HELP ai_value Newest measured value", "# TYPE ai_value gauge"]
        for r in store.rows("select name, measure, value from measures where id in (select max(id) from measures group by name, measure)"):
            lines.append(f'ai_value{{name="{clean(r["name"])}",measure="{r["measure"]}"}} {r["value"]:g}')
        waiting = store.row("select count(*) as n from outbox where sent is null")["n"]
        return "\n".join(lines + ["# HELP ai_messages_waiting Messages that could not be sent", "# TYPE ai_messages_waiting gauge", f"ai_messages_waiting {waiting}"]) + "\n"

    @app.get("/style.css")
    def style():
        return Response(STYLE, media_type="text/css")

    @app.get("/", response_class=HTMLResponse)
    def page():
        return draw(fleet, store, clock())
    return app


def draw(fleet, store, now):
    language, e = fleet.language, html.escape
    w, words = TEXTS[language]["week"], TEXTS[language]["words"]
    rows, share = summary(fleet, store, now), lambda v: "" if v is None else f"{v:.0%}"
    bad = sum(r["state"] == "problem" for r in rows)
    title = words["one"].format(name=next(r["thing"].name for r in rows if r["state"] == "problem")) if bad == 1 else words["many"].format(count=bad) if bad else w["none"]
    last = store.note("", "round")
    alarms = ""
    for i in store.rows("select * from incidents where closed is null order by level, opened"):
        if not known(fleet, i["name"]):
            continue
        thing = next(t for t in [*fleet.things, fleet.usage] if t and t.name == i["name"])
        because = f' {e(words["since"])}: {day(i["opened"], language)}.' + (f' &larr; {e(i["cause"])}' if i["cause"] else "")
        alarms += f'<div class="alarm {i["level"]}"><h2>{e(i["name"])} {e(sentence(i["key"], json.loads(i["facts"]), language, fleet.currency))}</h2><p class="soft">{because}</p>' + (f'<p>{e(words["meaning"])}: {e(thing.if_it_fails)}</p>' + (f'<p>{e(words["now"])}: {e(thing.until_fixed)}</p>' if thing.until_fixed else "") if i["level"] == "problem" else "") + f'<p class="soft">{e(words["who"])}: {e(fleet.people[thing.engineer].name)}</p></div>'
    things = ""
    for r in rows:
        name = r["thing"].name
        line = next((s for m in ("right", "accuracy") if (s := spark(store.values(name, m)))), "")
        checks = "".join(f'<tr><td>{e(f["check_"])}</td><td class="{f["state"]}">{w[f["state"]]}</td><td>{e(f["detail"] or "")}</td></tr>' for f in store.rows(
            "select check_, state, detail from findings where id in (select max(id) from findings where name = ? and check_ != 'check' group by check_) order by check_", name))
        wrong = "".join(f'<tr><td>{day(a["time"], language)}</td><td>{e(a["task"])}</td><td>{e(a["why"])}</td><td>{e(a["answer"])}</td></tr>' for a in store.rows("select * from answers where name = ? and right_ = 0 order by id desc limit 5", name))
        past = "".join(f'<tr><td>{day(i["opened"], language)}</td><td>{day(i["closed"], language) if i["closed"] else ""}</td><td>{e(sentence(i["key"], json.loads(i["facts"]), language, fleet.currency))}</td></tr>' for i in store.rows("select * from incidents where name = ? order by id desc limit 8", name))
        things += (f'<details class="thing"><summary><span class="state {r["state"]}">{SIGN[r["state"]]} {e(w[r["state"]])}</span><span><span class="name">{e(name)}</span><br><span class="soft">{e(r["thing"].purpose)}</span></span>'
                   f'<span class="number">{share(r["online"])}</span><span class="number">{share(r["right"])}</span><span class="line">{line}</span></summary><div class="inside"><table>{checks}</table>'
                   + (f"<h3>{e(w['past'])}</h3><table>{past}</table>" if past else "") + (f"<h3>{e(w['wrong'])}</h3><table>{wrong}</table>" if wrong else "") + "</div></details>")
    waiting = store.row("select count(*) as n, max(error) as error from outbox where sent is null and tries > 0")
    note = f'<div class="alarm problem"><h2>{waiting["n"]} messages could not be sent</h2><p>{e(waiting["error"] or "")}</p></div>' if waiting["n"] else ""
    return (f'<!DOCTYPE html><html lang="{language}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{e(fleet.company)}: AI</title><link rel="stylesheet" href="/style.css"></head>'
            f'<body><header><h1>{e(title)}</h1><p class="soft">{e(fleet.company)}, {day(last, language) if last else "?"}</p></header><main>{note}{alarms}<h2>{e(words["page"])}</h2>'
            f'<div class="soft"><details class="thing head"><summary><span>{e(w["state"])}</span><span>{e(w["name"])}</span><span class="number">{e(w["online"])}</span><span class="number">{e(w["right"])}</span><span class="line"></span></summary></details></div>{things}</main></body></html>')
