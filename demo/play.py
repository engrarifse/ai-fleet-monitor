"""Plays the invented company with a clock that runs much faster."""
import os
import shutil
import tempfile
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fleet.config import load
from fleet.messages import deliver
from fleet.round import one_round
from fleet.store import Store

from .company import FAULTS, Company

START = datetime(2026, 11, 2, tzinfo=timezone.utc)
HERE = Path(__file__).parent
# day: (switch on, switch off)
STORY = {17: ("chat_leaks", None), 19: (None, "chat_leaks"), 21: ("model_down", None), 22: (None, "model_down"), 24: ("report_missing", None), 26: (None, "report_missing"),
         27: ("forecast_worse", None), 30: ("chat_invents", None), 33: (None, "chat_invents"), 34: ("unknown_ai", None), 36: ("new_version", None), 38: ("key_expired", None)}


class World:
    """The company, its list and the history, with two rounds on each day."""

    def __init__(self, folder, seed=1):
        self.folder, self.company = Path(folder), Company(Path(folder), seed)
        shutil.copy(HERE / "fleet.yaml", self.folder / "fleet.yaml")
        os.environ.update(PORT=str(self.company.port), TOOL_PORT=str(self.company.tool_port))
        self.fleet, self.store = load(self.folder / "fleet.yaml"), Store(self.folder / "fleet.db")
        self.rounds, self.found_in = 0, {}

    def day(self, number):
        start = START + timedelta(days=number)
        self.company.day(start, number, self.store)
        for hour in (8, 20):
            now = start + timedelta(hours=hour)
            one_round(self.fleet, self.store, now, pause=0)
            deliver(self.fleet, self.store, now)
            self.rounds += 1
            for i in self.incidents():
                self.found_in.setdefault(i["id"], self.rounds)
        return now

    def incidents(self):
        return self.store.rows("select * from incidents order by id")


def demo(port, page=True):
    folder = Path("demo_run")
    shutil.rmtree(folder, ignore_errors=True)
    world = World(folder)
    with world.company as company:
        for number in range(40):
            on, off = STORY.get(number, (None, None))
            if on:
                company.fault(on, number)
                print(f"day {number + 1:2}: {FAULTS[on][2]}")
            if off:
                company.faults.discard(off)
                print(f"day {number + 1:2}: repaired: {off}")
            now = world.day(number)
    print(f"\n{len(world.incidents())} problems were found. The messages are in {folder / 'outbox'}")
    if page:
        import uvicorn

        from fleet.web import build
        print(f"Page: http://127.0.0.1:{port}   Stop it with Ctrl+C", flush=True)
        uvicorn.run(build(world.fleet, world.store, clock=lambda: now), host="127.0.0.1", port=port, log_level="warning")
    return 0


def plant(name, before=20, after=20, seed=7):
    """Everything works for some days, then one fault starts. Returns after how many checks it is found, and all other alarms."""
    thing, check, _ = FAULTS[name]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        world = World(folder, seed)
        with world.company as company:
            for number in range(before + after):
                if number == before:
                    company.fault(name, number)
                world.day(number)
                if right := [i for i in world.incidents() if (i["name"], i["check_"]) == (thing, check) and world.found_in[i["id"]] > 2 * before]:
                    break
        others = [f"{i['name']}: {i['key']}" for i in world.incidents() if i not in right and i["cause"] != thing]
        stopped = [i["name"] for i in world.incidents() if i["cause"] == thing]
        world.store.db.close()
        return name, world.found_in[right[0]["id"]] - 2 * before if right else None, others, stopped


def healthy(seed, days=40):
    """No fault at all. Every alarm is a false alarm."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        world = World(folder, seed)
        with world.company:
            for number in range(days):
                world.day(number)
        out = [f"{i['name']}: {i['key']}" for i in world.incidents()]
        world.store.db.close()
        return out


def faults(seeds=range(1, 6)):
    """Exit code 1 if a fault is not found."""
    missed = 0
    with ProcessPoolExecutor(min(4, os.cpu_count() or 1)) as pool:
        runs, quiet = pool.map(plant, FAULTS), pool.map(healthy, seeds)
        print("| Planted fault | Found in | Checks until found | Other alarms |\n|---|---|---|---|")
        for name, checks, others, _ in runs:
            thing, check, text = FAULTS[name]
            missed += checks is None
            print(f"| {text} | {thing}, {check} | {checks or 'NOT FOUND'} | {', '.join(others) or 'none'} |", flush=True)
        wrong = [w for found in quiet for w in found]
        print(f"\nWithout a fault: {len(wrong)} false alarms in {len(seeds)} runs of 40 days with 2 checks each day. {', '.join(wrong)}")
    return 1 if missed else 0
