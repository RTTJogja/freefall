"""One native VoiceChat turn. Partial decisions are disposable, posted actions aren't."""

from __future__ import annotations

import asyncio
import re
from collections import deque
from urllib.parse import unquote

from .. import instant
from ..audio.utterance import is_stop
from .systemone import ActionRouter, controls, target_text

_CORRECTION = re.compile(
    r"(?:^|[,!.?] +| +)(?:actually|no instead|scratch that|i meant|maksud saya|ralat)\b[,. ]*", re.I
)
_COMPLETE_SITE = re.compile(r" (?:on|in|di) (?:wikipedia|youtube|google|duckduckgo|bing)[.!?, ]*$", re.I)
_SIMPLE = re.compile(
    r"(?:scroll (?:up|down)|next tab|previous tab|go back|go forward|(?:open (?:a )?)?new tab)[.!?, ]*", re.I
)


class HandsFree:
    def __init__(self, agent):
        self.agent = agent
        self.s = agent.s
        self.router = ActionRouter(self.s)
        self.item = ""
        self.retired = deque(maxlen=64)
        self.revision = 0
        self.pending = None
        self.proposal = None
        self.job = None
        self.job_id = None
        self.committed = ""
        self.receipt = None
        self.last_site = None
        self.corrections = 0
        self.finished = False

    def track(self, coro):
        task = asyncio.create_task(coro)
        self.agent.tasks.add(task)
        task.add_done_callback(self.agent.tasks.discard)
        return task

    def invalidate(self):
        self.revision += 1
        if self.pending:
            self.pending.cancel()
            self.pending = None
        self.proposal = None
        self.receipt = None

    def cancel_input(self):
        # Retire the interrupted utterance even if its ASR final is still in flight.
        self.invalidate()
        self.finished = True
        self.agent.heard_stop = True
        self.agent.early_reply.clear()

    def begin(self, item):
        if item and (item == self.item or item in self.retired):
            return False
        if self.item:
            self.retired.append(self.item)
        self.invalidate()
        self.item = item
        self.committed = ""
        self.corrections = 0
        self.finished = False
        return True

    def accepts(self, item):
        if item:
            if item in self.retired or (self.item and item != self.item):
                return False
            self.item = item
        return not self.finished

    def current_app(self):
        return self.s.target_app or self.s.state.get("frontmost_app")

    def ready(self):
        return (
            not self.agent.closed
            and not self.agent.heard_stop
            and self.s.owner
            and not self.s.guard_tripped()
            and not self.s.frames_held
            and not self.s.stopping
        )

    async def interrupt_job(self):
        if self.job is not None and self.job is self.s.job and not self.job.done():
            await self.s.stop()

    def early_command(self, text):
        request = instant.spoken_request(text)
        if _COMPLETE_SITE.search(request) and instant._site_search(request):
            return text
        if _SIMPLE.fullmatch(request) and instant.match(request, app=self.current_app(), platform=self.s.platform):
            return request
        return None

    async def revise(self, text, final):
        """Return the uncommitted request or None when this revision is consumed."""
        if final:
            self.finished = True
        corrections = list(_CORRECTION.finditer(text))
        if corrections and (
            not corrections[0].start()
            or self.committed
            or instant.spoken_request(text).lower().startswith(("open ", "search ", "scroll ", "click "))
        ):
            if len(corrections) > self.corrections:
                self.corrections = len(corrections)
                self.invalidate()
                if self.agent.direct_turn:
                    self.agent.direct_turn.cancel()
                    self.agent.direct_turn = None
                self.committed = ""
                await self.interrupt_job()
                await self.s.emit("live.activity", who="agent", active=False, interrupted=True)
            text = text[corrections[-1].end() :].strip()
            if (
                self.last_site
                and self.s.clock.now() - self.last_site[1] < 45
                and re.fullmatch(r"(?:search for|look up|cari) [\w '+&-]+[.!?,]?", text, re.I)
                and not re.search(r"\b(on|in|di|and|then|dan)\b", text, re.I)
            ):
                text = text.rstrip(" .!?,") + " on " + self.last_site[0]
        if is_stop(text) or re.search(
            r"(?:[,!.?] +|\b(?:and|then|dan) +)(?:stop|cancel|berhenti|batal)[.!?, ]*$", text, re.I
        ):
            self.invalidate()
            if not self.agent.heard_stop:
                await self.agent._spoken_stop()
            return None
        if self.agent.heard_stop:
            return None
        if self.committed:
            # Finals replay the whole utterance. Only an explicit next clause
            # can extend it, and only once its predecessor has finished.
            prefix = self.committed.rstrip(" .!?,")
            follow = re.fullmatch(re.escape(prefix) + r"[, .!?]+(?:and then |and |then |dan )(.+)", text, re.I)
            if not follow or not final or self.job is None:
                if final and self.receipt and self.ready():
                    await self.report(self.receipt)
                    self.receipt = None
                return None
            self.agent.direct_turn = self.track(self.continue_after(self.job, follow[1]))
            return None
        if final:
            if self.pending:
                self.pending.cancel()
                self.pending = None
            return text
        # Continuous speech may already contain the start of the next
        # instruction before the debounce timer fires. Commit a complete
        # deterministic clause without waiting for a pause.
        boundary = re.search(r"[, .!?]+(?:and then|and|then|dan)\b", text, re.I)
        if (
            boundary
            and self.ready()
            and self.s.mode != "guide"
            and not self.s.turn_busy()
            and self.agent.direct_turn is None
        ):
            prefix = text[: boundary.start()]
            command = self.early_command(prefix)
            if command and "new tab" not in command.lower():
                self.invalidate()
                await self.commit(prefix, command)
                return None
        self.invalidate()
        if text and self.ready() and self.s.mode != "guide":
            rev = self.revision
            app = self.current_app()
            self.pending = self.track(self.speculate(text, rev, app))
        return None

    async def continue_after(self, job, text):
        from .agent import computer_request

        await asyncio.shield(job)
        if (
            self.ready()
            and self.job_id not in self.s.stopped
            and self.agent.direct_turn is asyncio.current_task()
            and computer_request(text)
        ):
            await self.agent._direct_request(text)

    async def speculate(self, text, rev, app):
        try:
            await asyncio.sleep(0.09)
            if not self.ready() or rev != self.revision or app != self.current_app():
                return
            target = target_text(text)
            if self.router.model and target:
                chosen = await self.router.choose(text, self.agent.resolver.ax_query)
                if not chosen or rev != self.revision:
                    return
                self.proposal = (text, app, chosen)
                # Buttons and links can have side effects. Only explicit focus
                # on a uniquely named input may run before the final transcript.
                if (
                    chosen.action != "focus"
                    or not instant.spoken_request(text).casefold().startswith("focus ")
                    or chosen.name.casefold() != target.casefold()
                ):
                    return
                command = text
                await asyncio.sleep(0.12)
            else:
                command = self.early_command(text)
                if not command:
                    return
                # A blank tab and an open-URL request would create two tabs.
                if "new tab" in command.lower() and not instant._site_search(command):
                    await asyncio.sleep(0.95)
                else:
                    await asyncio.sleep(0.28 if self.corrections else 0.10)
            if (
                not self.ready()
                or rev != self.revision
                or self.finished
                or self.s.turn_busy()
                or app != self.current_app()
                or self.agent.direct_turn is not None
            ):
                return
            await self.commit(text, command)
        except Exception:
            # The final transcript can still go through the ordinary planner.
            self.agent.metrics.errors.append("partial decision unavailable")

    async def commit(self, text, command):
        self.committed = text
        self.job = None
        self.pending = None
        self.agent.direct_turn = self.track(self.agent._direct_request(command))
        await self.s.emit("live.activity", who="agent", active=False, interrupted=True)

    async def route(self, text):
        query = self.agent.resolver.ax_query
        if (
            self.committed == text
            and self.proposal
            and (not self.ready() or self.s.mode == "guide" or self.proposal[1] != self.current_app())
        ):
            raise ValueError("Focus changed. Please repeat the request.")
        if not self.router.model or not query or not target_text(text) or not self.ready() or self.s.mode == "guide":
            return False
        app = self.current_app()
        if not app:
            return False
        if self.proposal and self.proposal[:2] == (text, app):
            selected = self.proposal[2]
        else:
            selected = await self.router.choose(text, query)
        if not selected:
            return False
        # Bind the action to the same foreground app, label, role and geometry.
        with self.s.live_turn() as held:
            if not held:
                raise ValueError("Another action is running")
            rows = list(controls(await query()))
            if (
                not self.ready()
                or app != self.current_app()
                or rows.count(selected) != 1
                or sum(row.name.casefold() == selected.name.casefold() for row in rows) != 1
            ):
                raise ValueError("Control moved. Please repeat the request.")
            x, y = selected.point
            line = f"click {x} {y}"
            table = self.agent.resolver.elements
            if table is not None:
                latest = table.latest
                matches = [n for n, row in latest.elements.items() if selected in controls([row])] if latest else []
                if len(matches) != 1:
                    raise ValueError("Control changed. Please repeat the request.")
                line = f"press #{matches[0]}"
            result = await self.s.live_act([line])
        from .agent import act_failed

        if not result or act_failed(result[-1]):
            raise ValueError("Control action failed or was denied.")
        if self.s.mode != "dry-run":
            await asyncio.sleep(0.12)
            after = list(controls(await query()))
            changed = bool(after and after != rows and app == self.current_app())
            await self.feedback("Controls changed after the click." if changed else "Click sent. Result not verified.")
        return True

    async def feedback(self, message):
        if self.ready() and self.agent.direct_turn is asyncio.current_task():
            if self.finished:
                await self.report(message)
            else:
                self.receipt = message

    async def report(self, message):
        await self.s.emit("live.transcript", role="agent", text=message, final=True, local_voice=self.agent.speak)

    async def monitor(self, text, started):
        self.job = self.s.job
        self.job_id = started["task_id"] if self.job else None
        intent = instant._site_search(text)
        if not self.job or not intent or self.s.mode == "dry-run":
            return
        site = next(k for k, v in instant._SEARCH_SITES.items() if intent.text.startswith(v))
        await asyncio.shield(self.job)
        if started["task_id"] in self.s.stopped or self.s.mode == "dry-run" or not self.ready():
            return
        self.last_site = (site, self.s.clock.now())
        query = self.agent.resolver.ax_query
        term = unquote(intent.text.split("=")[-1]).casefold()
        if query:
            for delay in (0.22, 0.4, 0.7):
                await asyncio.sleep(delay)
                if not self.ready():
                    return
                rows = await query() or []
                if any(
                    r.get("role") in ("AXTab", "AXRadioButton")
                    and term in str(r.get("title", "")).casefold()
                    and site in str(r.get("title", "")).casefold()
                    for r in rows
                ):
                    await self.feedback("Found a matching browser tab.")
                    return
        await self.feedback("Search link opened. Page not verified.")
