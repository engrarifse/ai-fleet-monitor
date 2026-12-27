"""Reads the file that describes the AI agents and models of a company."""
import os
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
SECRET = {"key", "password", "token", "secret"}


class ConfigError(Exception):
    pass


def duration(value):
    found = re.fullmatch(r"(\d+)\s*([smhd])", str(value).strip())
    if not found or not int(found[1]):
        raise ValueError("write a time like 30s, 15m, 1h or 7d")
    return timedelta(**{UNITS[found[2]]: int(found[1])})


Duration = Annotated[timedelta, BeforeValidator(duration)]
Share = Annotated[float, Field(gt=0, lt=1)]


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Person(Part):
    name: str
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")
    language: Literal["en", "de"] | None = None


class Email(Part):
    server: str
    port: int = 587
    user: str = ""
    password: str = ""
    sender: str
    encryption: Literal["starttls", "ssl", "none"] = "starttls"


class Webhook(Part):
    url: str
    style: Literal["json", "slack"] = "json"


class Send(Part):
    email: Email | None = None
    webhook: Webhook | None = None
    folder: str | None = None


class Chat(Part):
    """Any server with the chat format of OpenAI."""
    url: str
    model: str
    key: str = ""
    system: str = ""
    tools_at: str = "choices.0.message.tool_calls.*.function.name"


class Http(Part):
    """Any other agent with a JSON interface. {ask} in the body is replaced by the question."""
    url: str
    method: Literal["GET", "POST"] = "POST"
    headers: dict[str, str] = {}
    key: str = ""
    body: Any = {"question": "{ask}"}
    answer_at: str = ""
    tools_at: str = ""
    version_at: str = ""
    tokens_in_at: str = ""
    tokens_out_at: str = ""


class Mcp(Part):
    url: str
    tools: list[str] = []


class Data(Part):
    """The predictions of a model, from a CSV file or from any database with an SQL query."""
    file: str | None = None
    database: str | None = None
    query: str | None = None
    time: str
    prediction: str
    truth: str | None = None
    version: str | None = None
    inputs: list[str] = []
    reference: tuple[date, date] = Field(description="First and last day of a period in which the model was good")
    window: Duration = timedelta(days=7)
    newest: Duration = timedelta(days=2)
    at_least_right: Share | None = None
    at_most_error: Annotated[float, Field(gt=0)] | None = None

    @model_validator(mode="after")
    def fits(self):
        if bool(self.file) == bool(self.database and self.query):
            raise ValueError("give either file, or database and query")
        if self.at_least_right and self.at_most_error:
            raise ValueError("at_least_right is for classes and at_most_error for numbers, give only one")
        if (self.at_least_right or self.at_most_error) and not self.truth:
            raise ValueError("a limit for right predictions needs the column truth")
        if self.reference[0] > self.reference[1]:
            raise ValueError("the reference starts after its end")
        return self


class Task(Part):
    """A test question with a known right answer."""
    ask: str = ""
    tool: str | None = None
    arguments: dict = {}
    contains: list[str] = []
    never: list[str] = []
    matches: str | None = None
    equals: Any = None
    uses_tools: list[str] = []
    max_words: int | None = None
    critical: bool = False

    @model_validator(mode="after")
    def can_fail(self):
        if not (self.contains or self.never or self.matches or self.equals is not None or self.uses_tools or self.max_words):
            raise ValueError("this task has no expected result: add contains, never, matches, equals, uses_tools or max_words")
        if not self.ask and not self.tool:
            raise ValueError("this task needs ask or tool")
        if self.matches:
            re.compile(self.matches)
        return self

    @property
    def label(self):
        return self.ask or f"{self.tool} {self.arguments}"


class Beat(Part):
    """For agents that work alone, for example at night. They report after each run."""
    every: Duration
    late: Duration = timedelta(hours=1)


class Thing(Part):
    name: str = Field(min_length=1, max_length=60)
    purpose: str
    if_it_fails: str
    until_fixed: str = ""
    manager: str
    engineer: str
    needs: list[str] = []
    chat: Chat | None = None
    http: Http | None = None
    mcp: Mcp | None = None
    data: Data | None = None
    heartbeat: Beat | None = None
    every: Duration | None = None
    timeout: Duration = timedelta(seconds=30)
    tasks: list[Task] = []
    usually_right: Share = 0.95
    alarm_at: Share = 0.70
    seconds: Annotated[float, Field(gt=0)] | None = None
    cents_per_task: Annotated[float, Field(gt=0)] | None = None
    price: tuple[float, float] = Field((0, 0), description="Price for one million tokens in and out")

    @model_validator(mode="after")
    def fits(self):
        ways = [w for w in ("chat", "http", "mcp") if getattr(self, w)]
        if len(ways) > 1:
            raise ValueError(f"use only one of {' and '.join(ways)}")
        if not ways and not self.data and not self.heartbeat:
            raise ValueError("nothing to check: add chat, http, mcp, data or heartbeat")
        if self.tasks and not ways:
            raise ValueError("tasks need chat, http or mcp")
        for task in self.tasks:
            if bool(task.tool) != bool(self.mcp):
                raise ValueError("a task with tool is for mcp, a task with ask is for chat and http")
        if self.chat and not self.tasks:
            raise ValueError("chat needs at least one task")
        if self.alarm_at >= self.usually_right:
            raise ValueError("alarm_at must be lower than usually_right")
        return self


class Usage(Part):
    """The log of the model server: who used it and how much. It finds AI that is not in the list."""
    name: str = "Use of AI"
    purpose: str = "Shows who uses the model server, and what it costs"
    if_it_fails: str = "Somebody uses AI that nobody checks, or the costs grow without notice."
    until_fixed: str = ""
    manager: str
    engineer: str
    file: str
    time: str = "time"
    caller: str = "caller"
    cost: str = "cost"
    callers: dict[str, str] = Field({}, description="Name in the log: name in this list")
    month_budget: Annotated[float, Field(gt=0)] | None = None


class Fleet(Part):
    company: str
    language: Literal["en", "de"] = "en"
    currency: str = "EUR"
    every: Duration = timedelta(hours=1)
    confirm: int = Field(2, ge=1, le=10, description="So many bad checks in a row are a problem")
    remind: Duration = timedelta(days=3)
    page: str = "http://127.0.0.1:8000"
    alive: str | None = Field(None, description="Address that is called after each round, so that another service can watch this monitor")
    beat_token: str = ""
    people: dict[str, Person]
    send: Send = Send(folder="outbox")
    agents: list[Thing] = []
    models: list[Thing] = []
    usage: Usage | None = None

    @property
    def things(self):
        return self.agents + self.models

    @model_validator(mode="after")
    def fits(self):
        everything = self.things + ([self.usage] if self.usage else [])
        names = [t.name for t in everything]
        if not names:
            raise ValueError("the list has no agent and no model")
        if double := {n for n in names if names.count(n) > 1}:
            raise ValueError(f"two entries have the name {', '.join(double)}")
        for thing in everything:
            for person in (thing.manager, thing.engineer):
                if person not in self.people:
                    raise ValueError(f"{thing.name}: {person} is not in people")
        for thing in self.things:
            for need in thing.needs:
                if need not in names:
                    raise ValueError(f"{thing.name} needs {need}, but this name is not in the list")
        if self.usage and (wrong := set(self.usage.callers.values()) - set(names)):
            raise ValueError(f"usage: {', '.join(sorted(wrong))} is not in the list")
        if any(t.heartbeat for t in self.things) and not self.beat_token:
            raise ValueError("heartbeat needs a beat_token")
        self.in_order()
        return self

    def in_order(self):
        """First the things that others need."""
        done, open_, by_name = [], [], {t.name: t for t in self.things}

        def visit(thing):
            if thing in done:
                return
            if thing in open_:
                raise ValueError(f"needs goes in a circle at {thing.name}")
            open_.append(thing)
            for need in thing.needs:
                visit(by_name[need])
            done.append(thing)
        for thing in self.things:
            visit(thing)
        return done


def fill(value, missing, path=""):
    """Replaces ${NAME} and ${NAME:-default} with values of the environment. Secrets may only be written like this."""
    if isinstance(value, dict):
        return {k: fill(v, missing, f"{path}.{k}" if path else str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, missing, f"{path}.{n}") for n, v in enumerate(value)]
    if not isinstance(value, str):
        return value
    last = path.rsplit(".", 1)[-1].lower()
    if value and "${" not in value and (last in SECRET or last.endswith("_token") or last == "authorization"):
        raise ConfigError(f"{path}: never write a secret in this file. Write ${{A_NAME}} and set A_NAME in the environment.")

    def put(found):
        name, default = found[1], found[2]
        if name not in os.environ and default is None:
            missing.append(name)
        return os.environ.get(name, default or "")
    return re.sub(r"\$\{(\w+)(?::-([^}]*))?\}", put, value)


def load(path):
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"There is no file {path}. Make one with: python -m fleet new {path}")
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as error:
        raise ConfigError(f"{path} is not valid YAML: {error}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} is empty")
    missing = []
    raw = fill(raw, missing)
    if missing:
        raise ConfigError(f"These values are missing in the environment: {', '.join(sorted(set(missing)))}")
    try:
        fleet = Fleet(**raw)
    except ValidationError as error:
        lines = []
        for e in error.errors():
            where = []
            for step in e["loc"]:
                where.append(str(step))
            entry = raw
            for step in e["loc"][:2]:
                entry = entry[step] if isinstance(entry, dict) and step in entry or isinstance(entry, list) and isinstance(step, int) else {}
            name = f" ({entry['name']})" if isinstance(entry, dict) and "name" in entry else ""
            lines.append(f"  {'.'.join(where) or 'file'}{name}: {e['msg'].removeprefix('Value error, ')}")
        raise ConfigError(f"{path} has mistakes:\n" + "\n".join(lines)) from None
    for thing in fleet.things:
        if thing.data and thing.data.file:
            thing.data.file = str(path.parent / thing.data.file)
    if fleet.usage:
        fleet.usage.file = str(path.parent / fleet.usage.file)
    if fleet.send.folder:
        fleet.send.folder = str(path.parent / fleet.send.folder)
    return fleet
