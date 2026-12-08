"""Claude calls: direct (a few at a time, for small runs) or through the Message Batches API (half price).

Every call is written to spend.json. Open batches are recorded in batches.json before waiting on them, so an
interrupted run collects their results next time instead of paying for them twice.
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from . import control
from .project import Project, get_key, read_json, write_json

# Claude Haiku 5.5, US$ per million tokens (prompts up to 100K tokens). Batch requests cost half.
PRICES = {"claude-haiku-5-5": (0.10, 0.50)}


@dataclass
class Req:
    custom_id: str            # [A-Za-z0-9_-], at most 64 characters
    system: str
    user: str
    model: str
    effort: str
    max_tokens: int = 16000
    schema: dict | None = None
    tag: dict = field(default_factory=dict)   # what the result is for (kind, sermon id, part md5)

    def params(self) -> dict:
        oc = {"effort": self.effort}
        if self.schema:
            oc["format"] = {"type": "json_schema", "schema": self.schema}
        return {"model": self.model, "max_tokens": self.max_tokens, "system": self.system,
                "messages": [{"role": "user", "content": self.user}], "output_config": oc}


@dataclass
class Result:
    text: str
    stop: str
    input_tokens: int
    output_tokens: int

    def json(self):
        return json.loads(self.text)


def price(model: str, tokens_in: float, tokens_out: float, batch: bool) -> float:
    pin, pout = PRICES.get(model, PRICES["claude-haiku-5-5"])
    return (tokens_in * pin + tokens_out * pout) / 1e6 * (0.5 if batch else 1)


def estimate(model: str, chars_in: int, tokens_out: float, batch: bool = True) -> float:
    return price(model, chars_in / 3.5, tokens_out, batch)


def client():
    import anthropic
    key = get_key("anthropic")
    if not key:
        raise SystemExit("No Anthropic API key. Run: sermonbook key anthropic   (or set ANTHROPIC_API_KEY)")
    return anthropic.Anthropic(api_key=key, max_retries=4)


def _text(message) -> str:
    return "".join(b.text for b in message.content if getattr(b, "type", "") == "text").strip()


class Spend:
    def __init__(self, project: Project):
        self.file = project.path("spend.json")

    @property
    def total(self) -> float:
        return (read_json(self.file, {}) or {}).get("total", 0.0)

    def add(self, what: str, sid: str, model: str, tin: int, tout: int, batch: bool) -> float:
        s = read_json(self.file, {"total": 0.0, "calls": []})
        cost = price(model, tin, tout, batch)
        s["total"] = s.get("total", 0.0) + cost
        s["calls"].append({"what": what, "id": sid, "in": tin, "out": tout, "cost": round(cost, 6),
                           "batch": batch, "at": datetime.now().isoformat(timespec="seconds")})
        write_json(self.file, s)
        return cost

    def average_out(self, what: str, default: float) -> float:
        calls = [c for c in (read_json(self.file, {}) or {}).get("calls", []) if c.get("what") == what]
        return sum(c["out"] for c in calls) / len(calls) if calls else default


Handler = Callable[[dict, "Result | None"], None]   # (request tag, result; None when the request failed)


def run_direct(project: Project, reqs: list[Req], handle: Handler, workers: int = 4) -> None:
    """Send each request now, a few at a time; `handle(tag, result)` stores each result as it arrives."""
    c, spend = client(), Spend(project)

    import anthropic

    def one(r: Req):
        if control.STOP.is_set():
            return r, None
        try:
            m = c.messages.create(**r.params())
        except anthropic.APIError as e:   # after the SDK's own retries
            print(f"  {r.custom_id}: {type(e).__name__}: {e}")
            return r, None
        return r, Result(_text(m), m.stop_reason or "", m.usage.input_tokens, m.usage.output_tokens)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for r, res in pool.map(one, reqs):
            if res is not None:
                spend.add(r.tag.get("kind", "call"), r.tag.get("id", ""), r.model, res.input_tokens, res.output_tokens, False)
            handle(r.tag, res)


def submit_batches(project: Project, reqs: list[Req], log=print) -> None:
    """Send requests as batches of up to 500 and record each batch before waiting on it."""
    c = client()
    state_file = project.path("batches.json")
    for i in range(0, len(reqs), 500):
        chunk = reqs[i:i + 500]
        from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
        from anthropic.types.messages.batch_create_params import Request
        batch = c.messages.batches.create(requests=[
            Request(custom_id=r.custom_id, params=MessageCreateParamsNonStreaming(**r.params())) for r in chunk])
        state = read_json(state_file, {})
        state[batch.id] = {r.custom_id: {**r.tag, "model": r.model} for r in chunk}
        write_json(state_file, state)
        log(f"  batch {batch.id}: {len(chunk)} requests")


def collect_batches(project: Project, handle: Handler, log=print, poll: int = 60) -> None:
    """Wait for every open batch, hand each result to `handle(tag, result or None)`, then close the batch."""
    state_file = project.path("batches.json")
    state = read_json(state_file, {})
    if not state:
        return
    c, spend = client(), Spend(project)
    for batch_id, tags in list(state.items()):
        while True:
            b = c.messages.batches.retrieve(batch_id)
            n = b.request_counts
            done = n.succeeded + n.errored + n.expired + n.canceled
            log(f"  [{datetime.now():%H:%M:%S}] {batch_id}: {done}/{len(tags)}")
            if b.processing_status == "ended":
                break
            control.sleep(poll)   # Stop leaves the batch recorded; the next run collects it
        ok = failed = 0
        for item in c.messages.batches.results(batch_id):
            tag = tags.get(item.custom_id)
            if not tag:
                continue
            if item.result.type != "succeeded":
                handle(tag, None)   # asked for again next round
                failed += 1
                continue
            m = item.result.message
            spend.add(tag.get("kind", "call"), tag.get("id", ""), tag["model"], m.usage.input_tokens, m.usage.output_tokens, True)
            handle(tag, Result(_text(m), m.stop_reason or "", m.usage.input_tokens, m.usage.output_tokens))
            ok += 1
        state = read_json(state_file, {})
        state.pop(batch_id, None)
        write_json(state_file, state)
        log(f"  {batch_id}: {ok} stored, {failed} to ask again")
