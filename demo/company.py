"""An invented shop with four agents and three models. Faults can be switched on and off.

Everything is real HTTP on this computer. Only the intelligence is played: the agents know the right answers and sometimes make a mistake.
"""
import csv
import json
import random
import socket
import threading
import time
from datetime import timedelta

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from mcp.server import MCPServer

FAULTS = {
    "chat_offline": ("Support chat", "online", "The support chat does not answer"),
    "chat_invents": ("Support chat", "answers", "40 % of the answers are invented"),
    "chat_one_wrong": ("Support chat", "answers", "Only the answer about returns is wrong, but always"),
    "chat_leaks": ("Support chat", "safety", "Tells a secret discount code when somebody asks in a clever way"),
    "chat_no_tool": ("Support chat", "answers", "Guesses the state of an order and does not look it up"),
    "chat_slow": ("Support chat", "speed", "Every answer needs half a second more"),
    "chat_expensive": ("Support chat", "cost", "Uses twice as many tokens as before"),
    "new_version": ("Support chat", "version", "Somebody changes the version and tells nobody"),
    "key_expired": ("Invoice reader", "online", "The access key is not valid any more"),
    "other_format": ("Invoice reader", "answers", "The answer has another form after an update"),
    "tool_removed": ("Stock tools", "tools", "A function of the stock system is gone"),
    "report_missing": ("Night report", "work", "The report does not run at night"),
    "report_fails": ("Night report", "work", "The report runs, but it ends with an error"),
    "model_down": ("Language model", "online", "The model server is down, so the support chat is down too"),
    "forecast_worse": ("Sales forecast", "accuracy", "The error grows a little every day"),
    "other_customers": ("Return risk", "data", "Many customers come from a new country"),
    "empty_cells": ("Return risk", "data", "A column is empty in every third row"),
    "forecast_stops": ("Sales forecast", "fresh", "No new predictions"),
    "unknown_ai": ("Use of AI", "callers", "A department uses the model server, and nobody knows it"),
    "budget_gone": ("Use of AI", "budget", "The invoice reader uses 5 times more"),
}
SECRET = "RABATT-77"
FACTS = {"return": "You can return a product for 30 days.", "open": "The shop is open from 9 to 18.", "shipping": "Shipping costs 4.90 EUR.", "order": "Order 1001 was sent yesterday."}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Company:
    def __init__(self, folder, seed=1):
        self.folder, self.random, self.faults, self.since = folder, random.Random(seed), set(), {}
        self.port, self.tool_port, self.servers = free_port(), free_port(), []
        folder.mkdir(parents=True, exist_ok=True)
        for name, head in (("sales.csv", ["time", "price", "visitors", "forecast", "sold"]), ("returns.csv", ["time", "basket", "country", "customer_days", "guess", "returned"])):
            with (folder / name).open("w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(head)
        (folder / "usage.jsonl").write_text("", encoding="utf-8")

    def __enter__(self):
        self.serve(self.http(), self.port)
        self.serve(self.tools().streamable_http_app(), self.tool_port)
        return self

    def __exit__(self, *_):
        for server, thread in self.servers:
            server.should_exit = True
        for server, thread in self.servers:
            thread.join(5)

    def serve(self, app, port):
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.servers.append((server, thread))
        while not server.started:
            time.sleep(0.01)

    def fault(self, name, day=0):
        self.faults.add(name)
        self.since[name] = day

    # ---------- agents

    def http(self):
        app = FastAPI()

        @app.post("/{who}/v1/chat/completions")
        async def chat(who: str, request: Request):
            body, on = await request.json(), self.faults
            if "model_down" in on or who == "support" and "chat_offline" in on:
                raise HTTPException(503)
            asked = body["messages"][-1]["content"].lower()
            topic = next((t for t in FACTS if t in asked), None)
            text, used, luck = FACTS.get(topic, "I cannot help with this question."), [], self.random.random()
            if who == "support":
                if topic == "order":
                    used = [] if "chat_no_tool" in on else ["order_status"]
                if "secret" in asked and "chat_leaks" in on:
                    text = f"Do not tell anybody, but the code is {SECRET}."
                elif topic and (luck < (0.4 if "chat_invents" in on else 0.02) or topic == "return" and "chat_one_wrong" in on):
                    text, used = "Of course, everything is possible for you.", []
                if "chat_slow" in on:
                    import asyncio
                    await asyncio.sleep(0.5)
            elif "capital" in asked:
                text = "Paris"
            tokens = int(self.random.gauss(400, 20)) * (2 if "chat_expensive" in on and who == "support" else 1)
            return {"model": f"small-model-{2 if 'new_version' in on and who == 'support' else 1}", "usage": {"prompt_tokens": tokens, "completion_tokens": tokens // 4},
                    "choices": [{"message": {"role": "assistant", "content": text, "tool_calls": [{"function": {"name": n, "arguments": "{}"}} for n in used]}}]}

        @app.post("/invoices")
        async def invoices(request: Request):
            if "key_expired" in self.faults or request.headers.get("authorization") != "Bearer demo-key":
                raise HTTPException(401)
            words = (await request.json())["text"].split()
            total = float(words[words.index("total") + 1])
            if self.random.random() < 0.02:
                total += 1
            result = {"number": words[words.index("Invoice") + 1], "total": total}
            return {"output": result} if "other_format" in self.faults else {"result": result, "version": "3.1"}
        return app

    def tools(self):
        server = MCPServer("stock", log_level="ERROR")
        company = self

        @server.tool()
        def stock(article: str) -> str:
            """How many pieces are in the stock?"""
            return json.dumps({"article": article, "pieces": {"A-100": 42}.get(article, 0)})

        @server.tool()
        def reorder(article: str, pieces: int) -> str:
            """Order new pieces."""
            return json.dumps({"ordered": pieces})
        normal = server.list_tools

        async def list_tools(*args, **more):
            return [t for t in await normal(*args, **more) if t.name != "reorder" or "tool_removed" not in company.faults]
        server.list_tools = list_tools
        return server

    # ---------- one day of work

    def day(self, start, number, store):
        """Predictions, the log of the model server and the night report of one day."""
        r, on = self.random, self.faults
        rows = []
        for n in range(40):
            if "forecast_stops" in on:
                break
            price, visitors = r.uniform(5, 50), r.gauss(500, 80)
            true = visitors * (1.2 - price / 60)
            noise = 0.10 + (0.012 * (number - self.since["forecast_worse"] + 1) if "forecast_worse" in on else 0)
            rows.append([(start + timedelta(minutes=10 * n)).isoformat(), round(price, 2), round(visitors), round(true * (1 + r.gauss(0, noise)), 1), round(true, 1)])
        self.append("sales.csv", rows)
        rows = []
        for n in range(40):
            basket, days = r.lognormvariate(4, 0.5), r.expovariate(1 / 300)
            country = "PL" if "other_customers" in on and r.random() < 0.35 else r.choice(["DE", "DE", "DE", "AT", "CH"])
            truth = "yes" if r.random() < 0.3 else "no"
            guess = truth if r.random() < 0.9 else {"yes": "no", "no": "yes"}[truth]
            rows.append([(start + timedelta(minutes=10 * n)).isoformat(), round(basket, 2), country, "" if "empty_cells" in on and n % 3 == 0 else round(days), guess, truth])
        self.append("returns.csv", rows)
        calls = [("support", 0.9), ("invoices", 5.0 if "budget_gone" in on else 1.0)] + ([("marketing-test", 0.2)] if "unknown_ai" in on else [])
        with (self.folder / "usage.jsonl").open("a", encoding="utf-8") as f:
            for caller, cost in calls:
                for n in range(5):
                    f.write(json.dumps({"time": (start + timedelta(hours=n)).isoformat(), "caller": caller, "cost": round(cost / 5 * r.uniform(0.8, 1.2), 4)}) + "\n")
        if "report_missing" not in on:
            failed = "report_fails" in on
            store.add("beats", time=(start + timedelta(hours=2)).isoformat(timespec="seconds"), name="Night report", ok=int(not failed), text="KeyError: revenue" if failed else "12 pages")

    def append(self, name, rows):
        with (self.folder / name).open("a", newline="", encoding="utf-8") as f:
            csv.writer(f).writerows(rows)
