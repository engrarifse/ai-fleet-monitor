"""Talks to agents and models. The monitor never needs their code, only their address."""
import asyncio
import json
import time
from dataclasses import dataclass, field

import httpx

RETRY = {408, 425, 429, 500, 502, 503, 504}


@dataclass
class Reply:
    text: str = ""
    data: object = None
    tools: list = field(default_factory=list)
    version: str = ""
    seconds: float = 0
    tokens_in: int = 0
    tokens_out: int = 0
    error: str = ""        # why there is no answer
    refused: bool = False  # the key was not accepted


def at(data, path):
    """at({"a": [{"b": 5}]}, "a.0.b") is 5. A star means every element."""
    if not path:
        return data
    step, _, rest = path.partition(".")
    if step == "*":
        return [at(d, rest) for d in data] if isinstance(data, list) else []
    if isinstance(data, list):
        return at(data[int(step)], rest) if step.isdigit() and int(step) < len(data) else None
    return at(data[step], rest) if isinstance(data, dict) and step in data else None


def put(body, ask):
    if isinstance(body, dict):
        return {k: put(v, ask) for k, v in body.items()}
    if isinstance(body, list):
        return [put(v, ask) for v in body]
    return body.replace("{ask}", ask) if isinstance(body, str) else body


def request(thing, ask):
    """Chat is only a special form of a JSON interface. So both use the same code."""
    if thing.chat:
        c = thing.chat
        messages = ([{"role": "system", "content": c.system}] if c.system else []) + [{"role": "user", "content": ask}]
        return dict(method="POST", url=c.url.rstrip("/") + "/chat/completions", json={"model": c.model, "messages": messages}, key=c.key, headers={},
                    answer="choices.0.message.content", tools=c.tools_at, version="model", tokens_in="usage.prompt_tokens", tokens_out="usage.completion_tokens")
    h = thing.http
    return dict(method=h.method, url=h.url, json=put(h.body, ask) if h.method == "POST" else None, key=h.key, headers=h.headers,
                answer=h.answer_at, tools=h.tools_at, version=h.version_at, tokens_in=h.tokens_in_at, tokens_out=h.tokens_out_at)


def number(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def ask(client, thing, question, tries=3, pause=1.0):
    """Asks an agent. A short problem in the network is not a problem of the agent, so it tries again."""
    r = request(thing, question)
    headers = {**r["headers"], "X-Fleet-Check": "true", **({"Authorization": f"Bearer {r['key']}"} if r["key"] else {})}
    reply = Reply()
    for attempt in range(tries):
        if attempt:
            time.sleep(pause * attempt)
        started = time.perf_counter()
        try:
            answer = client.request(r["method"], r["url"], json=r["json"], headers=headers, timeout=thing.timeout.total_seconds())
        except httpx.TimeoutException:
            reply = Reply(error=f"no answer in {thing.timeout.total_seconds():g} seconds")
            continue
        except httpx.HTTPError as error:
            reply = Reply(error=f"no connection ({type(error).__name__})")
            continue
        reply = Reply(seconds=time.perf_counter() - started)
        if answer.status_code in (401, 403):
            reply.error, reply.refused = f"the key was refused ({answer.status_code})", True
            return reply
        if not answer.is_success:
            reply.error = f"the server answered {answer.status_code}"
            if answer.status_code in RETRY:
                continue
            return reply
        try:
            data = answer.json()
        except ValueError:
            data = answer.text
        found = at(data, r["answer"])
        reply.data = found
        reply.text = found if isinstance(found, str) else "" if found is None else json.dumps(found, ensure_ascii=False)
        tools = at(data, r["tools"]) if r["tools"] else []
        reply.tools = [str(t) for t in tools if t] if isinstance(tools, list) else [str(tools)] if tools else []
        reply.version = str(at(data, r["version"]) or "") if r["version"] else ""
        reply.tokens_in = number(at(data, r["tokens_in"])) if r["tokens_in"] else 0
        reply.tokens_out = number(at(data, r["tokens_out"])) if r["tokens_out"] else 0
        return reply
    return reply


def ask_mcp(thing, tasks):
    """Returns the tools of an MCP server and a reply for each task."""
    from mcp import Client

    async def talk():
        async with Client(thing.mcp.url) as client:
            tools = {t.name: json.dumps([t.description, t.input_schema], sort_keys=True) for t in (await client.list_tools()).tools}
            replies = []
            for task in tasks:
                started = time.perf_counter()
                try:
                    result = await client.call_tool(task.tool, task.arguments)
                    text = "\n".join(c.text for c in result.content if hasattr(c, "text"))
                    try:
                        data = json.loads(text)
                    except ValueError:
                        data = text
                    replies.append(Reply(text=text, data=data, seconds=time.perf_counter() - started, error="the tool reported an error" if result.is_error else ""))
                except Exception as error:   # the tool can fail in many ways, and each of them is a wrong answer
                    replies.append(Reply(error=f"the tool failed ({type(error).__name__})"))
            return tools, replies

    async def limited():
        return await asyncio.wait_for(talk(), thing.timeout.total_seconds())
    return asyncio.run(limited())
