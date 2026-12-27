"""python -m fleet --help"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from .checks import grade, judge, look_at_all
from .config import ConfigError, load
from .messages import deliver, send_to
from .round import one_round
from .store import Store


def now():
    return datetime.now(timezone.utc)


def show(findings):
    for f in findings:
        if f.check != "check" or f.state != "ok":
            print(f"{f.state:8} {f.name:24} {f.check:9} {f.detail}")


def rounds(fleet, store, stop=lambda: False):
    while not stop():
        findings = one_round(fleet, store, now())
        sent = deliver(fleet, store, now())
        if findings:
            print(f"{now().astimezone():%d %b %H:%M}  {len({f.name for f in findings})} checked, {sum(f.state == 'problem' for f in findings)} problems, {sent} messages sent", flush=True)
        if fleet.alive:
            try:
                httpx.get(fleet.alive, timeout=10)
            except httpx.HTTPError as error:
                print(f"The address in alive does not answer ({type(error).__name__})", flush=True)
        for _ in range(30):
            if stop():
                return
            time.sleep(1)


def main(words=None):
    parser = argparse.ArgumentParser(prog="python -m fleet", description="Checks all AI agents and AI models of a company and tells people when something is wrong.")
    parser.add_argument("--file", default="fleet.yaml", help="the list of agents and models")
    parser.add_argument("--history", help="the file for the history, normally beside the list")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("new", help="write a first list with comments").add_argument("path", nargs="?", default="fleet.yaml")
    check = commands.add_parser("check", help="check everything one time")
    check.add_argument("--show", action="store_true", help="show every question and answer, save nothing and send nothing")
    check.add_argument("--only", help="only the entry with this name, together with --show")
    watch = commands.add_parser("watch", help="check all the time and open the page")
    watch.add_argument("--host", default="127.0.0.1")
    watch.add_argument("--port", type=int, default=8000)
    commands.add_parser("accept", help="a change was planned: the new version and the new values are normal from now on").add_argument("name")
    commands.add_parser("mail", help="send a test message to everybody in the list")
    demo = commands.add_parser("demo", help="play 40 days in an invented company and open the page")
    demo.add_argument("--port", type=int, default=8000)
    demo.add_argument("--no-page", action="store_true")
    commands.add_parser("faults", help="plant faults and measure how fast they are found")
    options = parser.parse_args(words)

    if options.command == "new":
        path = Path(options.path)
        if path.exists():
            print(f"{path} already exists")
            return 2
        path.write_text((Path(__file__).parent / "template.yaml").read_text(encoding="utf-8"), encoding="utf-8")
        print(f"{path} is ready. Open it, write your agents and models into it, then: python -m fleet --file {path} check --show")
        return 0
    if options.command in ("demo", "faults"):
        from demo import play
        return play.faults() if options.command == "faults" else play.demo(options.port, not options.no_page)

    try:
        fleet = load(options.file)
    except ConfigError as error:
        print(error)
        return 2
    if options.command == "check" and options.show:
        things = [t for t in fleet.in_order() + ([fleet.usage] if fleet.usage else []) if not options.only or t.name == options.only]
        if not things:
            print(f"There is no entry {options.only}")
            return 2
        empty, findings = Store(), []
        for thing, seen in zip(things, look_at_all(things)):
            print(f"\n{thing.name}")
            for task, reply in zip(getattr(thing, "tasks", []), seen.get("replies", []) if isinstance(seen, dict) else []):
                why = grade(task, reply)
                print(f"  {'WRONG' if why else 'right'}  {task.label}\n         {reply.text[:300] or reply.error}  ({reply.seconds:.1f} s){f'  <- {why}' if why else ''}")
            new = judge(thing, seen, empty, now())
            findings += new
            show(new)
        return 1 if any(f.state == "problem" for f in findings) else 0

    store = Store(options.history or Path(options.file).with_suffix(".db"))
    if options.command == "check":
        findings = one_round(fleet, store, now(), things=fleet.in_order() + ([fleet.usage] if fleet.usage else []))
        show(findings)
        print(f"{deliver(fleet, store, now())} messages sent")
        return 1 if any(f.state == "problem" for f in findings) else 0
    if options.command == "accept":
        if options.name not in {t.name for t in fleet.things}:
            print(f"There is no entry {options.name}")
            return 2
        store.accept(options.name, now())
        print(f"{options.name}: everything is normal from now on. The next checks learn the new values.")
        return 0
    if options.command == "mail":
        for person in fleet.people:
            send_to(fleet, store, person, "Test message", "This is a test of the AI fleet monitor.", "<p>This is a test of the AI fleet monitor.</p>", now())
        deliver(fleet, store, now())
        waiting = store.rows("select person, error from outbox where sent is null")
        print("\n".join(f"{w['person']}: {w['error']}" for w in waiting) or "All messages were sent.")
        return 1 if waiting else 0

    if options.host not in ("127.0.0.1", "localhost", "::1") and not os.environ.get("FLEET_PASSWORD"):
        print("Other computers can open the page with this host. Set FLEET_PASSWORD first.")
        return 2
    import threading

    import uvicorn

    from .web import build
    stopped = threading.Event()
    worker = threading.Thread(target=rounds, args=(fleet, store, stopped.is_set), daemon=True)
    worker.start()
    print(f"Page: http://{options.host}:{options.port}", flush=True)
    uvicorn.run(build(fleet, store), host=options.host, port=options.port, log_level="warning")
    stopped.set()
    return 0


if __name__ == "__main__":
    sys.exit(main())
