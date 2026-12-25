"""The Linear agent's tickets under random events: messages, stops, the owner's own moves, failed calls and crashes.

Every job runs in a thread of its own, but one at a time: a thread hands over at each call to Linear, GitHub, Claude or the
database, so that a seed always gives the same order. RANDOM_RUNS sets how many seeds run.
"""

import contextlib
import logging
import os
import random
import threading
import types
from contextlib import closing

import pytest

from test_linear_agent import OWNER, FakeLinear, event, receiver, runner

RUNS = int(os.environ.get("RANDOM_RUNS", 25))
STATES = ["Backlog", "Ready", "In Progress", "In Review", "Needs Human", "Done", "Canceled"]
here = threading.local()


class Crash(BaseException):
    """The service died: nothing after this point runs."""


class Broken(BaseException):
    """A rule was broken. Not an Exception, which the service would catch."""


def require(held, rule):
    if not held:
        raise Broken(rule)


class Task:
    def __init__(self, world, job, target, *args):
        self.world, self.job, self.go, self.back = world, job, threading.Semaphore(0), threading.Semaphore(0)
        self.seen, self.first, self.over, self.error = {}, {}, False, None
        self.thread = threading.Thread(target=self.main, args=(target, args), daemon=True)
        self.thread.start()

    def main(self, target, args):
        here.task = self
        self.go.acquire()
        try:
            target(*args)
        except Crash:
            pass
        except BaseException as e:
            self.error = e
        self.over = True
        self.back.release()

    def step(self):
        self.go.release()
        assert self.back.acquire(timeout=20), "a thread blocked without handing over"
        if self.error:
            raise self.error

    def pause(self):
        self.back.release()
        self.go.acquire()
        if self.world.dead:
            raise Crash


def pause(*_):
    here.task.pause()


class Lock:
    held = False

    def __enter__(self):
        while self.held:
            pause()
        self.held = True

    def __exit__(self, *_):
        self.held = False


class Linear(FakeLinear):
    def __init__(self, rng, flaky):
        super().__init__()
        self.tickets.clear()
        self.rng, self.flaky, self.owners, self.prs = rng, flaky, set(), set()
        self.refuses = {"ABC-3"} if rng.random() < 0.05 else set()  # Linear never lets these move
        self.built = []
        self.sure = False  # every run ends well
        self.good = set()  # built, and not touched by the owner since

    def call(self):
        pause()
        if self.rng.random() < self.flaky:
            raise OSError("no answer")

    def issue(self, ticket):
        self.call()
        here.task.seen[ticket] = found = super().issue(ticket) | {"owners": ticket in self.owners}
        here.task.first.setdefault(ticket, found["state"]["name"])
        return found

    def ready(self, team):
        self.call()
        return [FakeLinear.issue(self, ticket) for ticket, t in self.tickets.items() if t["state"] == "Ready"]

    def open_thread(self, ticket):
        self.call()
        return super().open_thread(ticket)

    def remove_label(self, issue, name):
        self.call()

    def post_activity(self, sid, content, ephemeral=False):
        self.call()
        self.said.append((sid, content["body"]))

    def move(self, issue, state, assignee=None):
        ticket = issue["identifier"]
        self.call()
        if ticket in self.refuses:
            raise RuntimeError("Linear refused the request")
        job, before = here.task.job, here.task.seen.get(ticket)
        payload = runner.json.loads(job["payload"]) if job else {}
        own = not job or job["kind"] in ("build", "stop") or payload.get("ready") or payload.get("check")
        if job and job["kind"] != "stop" and here.task.ticket != ticket:  # a parent's job on a child
            way = before["state"]["name"], state
            require(way in (("Backlog", "Ready"), ("Ready", "Backlog")), f"{ticket} went from {way[0]} to {state} for its parent")
            before = None
        if before and own and before["state"]["name"] == "Ready" and state == "In Progress":
            require(not runner.blockers(before), f"{ticket} was started while blocked")
        # Its own two states cannot be told from the owner's.
        if before and own and before["owners"] and before["state"]["name"] not in ("Ready", *runner.WORKING):
            change = job and job["kind"] == "build" and state == "In Progress"
            require(
                change and before["state"]["name"] in (payload.get("since"), "Needs Human"),
                f"the owner's {before['state']['name']} on {ticket} was overruled with {state}",
            )
        if not own:
            self.good.discard(ticket)
        if before and not own and before["owners"]:
            now, asked = before["state"]["name"], here.task.first[ticket]
            require(now in (state, asked, "Needs Human", *runner.WORKING), f"the owner's {now} on {ticket} was overruled by an answer")
        if before and own and state == "Done" and not (job and job["kind"] == "stop"):  # a stop puts the owner's own state back
            require(not runner.open_children(before), f"{ticket} was closed before its children")
        if not (job and job["kind"] == "stop" and state == "In Review"):
            self.owners.discard(ticket)
        super().move(issue, state, assignee)
        self.call()  # Linear can do it and the answer still be lost


class Service(runner.Runner):
    def __init__(self, db_path, linear):
        super().__init__(db_path, linear, OWNER, "push")
        self.moves, self.builds = Lock(), {}

    def sql(self, query, *args):
        if hasattr(here, "task"):
            if here.task.world.dead:
                raise Crash
            pause()
        return super().sql(query, *args)

    def has_pr(self, ticket):
        pause()
        if self.linear.rng.random() < self.linear.flaky:
            raise OSError("no answer")
        return self.building(ticket) or ticket in self.linear.prs

    def left(self, ticket, then, spike, started):
        pause()
        if then == "unfinished" or not self.linear.sure and self.linear.rng.random() < 0.1:
            self.linear.good.discard(ticket)
            return ["work"]
        return []

    def run(self, session, job, message, claude_id, model, follow):
        rng, ticket, building = self.linear.rng, session["ticket"], job["kind"] == "build"
        if building:
            require(ticket not in self.builds, f"{ticket} is built twice at once")
            self.builds[ticket] = job["id"]
            require(len(self.builds) <= receiver.MAX_BUILDS, "too many builds")
            waits = runner.json.loads(job["payload"]).get("ready") and runner.blockers(here.task.seen[ticket])
            require(not waits or job["id"] in self.interrupted, f"{ticket} is built while blocked")
            self.linear.good.discard(ticket)
            self.linear.built.append(ticket)
        try:
            for _ in range(rng.choice([1, 2, 3, 5, 150])):  # 150: a stop can arrive mid-build
                pause()
                if session["id"] in self.stopping:
                    return None
            if rng.random() < self.linear.flaky:
                raise RuntimeError("it ended without an answer.")
            follow = list(follow)
            good = [state for state in ("In Review", "build") if state in follow]
            then = rng.choice(good * 4 + follow) if not self.linear.sure else good[0] if good else "Done"
            if then == "In Review" and ticket not in self.linear.prs:
                self.linear.prs.add(ticket)
                if self.linear.tickets[ticket]["state"] == "In Progress":
                    self.linear.tickets[ticket]["state"] = "In Review"  # the GitHub integration
                    pause()
            if then == "build" and rng.random() < 0.9:
                self.linear.tickets[ticket]["description"] = "## Done when\n\nIt works."
            if session["id"] in self.stopping:
                return None
        finally:
            if building:
                del self.builds[ticket]
        if then == "In Review" and ticket not in self.linear.owners:
            self.linear.good.add(ticket)
        self.sql("insert into runs values (?, ?, ?, ?, ?, 0, 0, ?, 0)", job["id"], ticket, job["kind"], model, claude_id, then)
        return {"reply": "Reply.", "next": then, "instructions": rng.choice(["", "Change it."])}


class World:
    def __init__(self, seed, path):
        self.rng = random.Random(seed)
        self.path, self.dead, self.tasks, self.loop, self.log = path, False, [], None, []
        self.linear = Linear(self.rng, self.rng.choice([0, 0.02, 0.1]))
        with closing(receiver.connect(path)) as db:
            db.executescript(receiver.SCHEMA)
        self.fill()
        self.start()

    def fill(self):
        """ABC-1 is a parent, and ABC-2 sometimes one of its children with children of its own."""
        rng, names = self.rng, [f"ABC-{n}" for n in range(1, 8)]
        parents = {"ABC-1": names[1:4], "ABC-2": names[4:6] if rng.random() < 0.3 else []}
        for n, name in enumerate(names):
            blocked_by = [other for other in names[1:] if other != name and rng.random() < 0.15]
            if rng.random() < 0.9:  # mostly without a cycle
                blocked_by = [other for other in blocked_by if names.index(other) < n]
            self.linear.add(
                name, children=parents.get(name, []), blocked_by=blocked_by, priority=rng.randrange(5),
                labels={"model:fable"} if rng.random() < 0.05 else set(),
                description=rng.choice(["## Done when\n\nIt works."] * 3 + ["Do it."]),
            )  # fmt: skip

    def start(self):
        self.agent = Service(self.path, self.linear)
        self.agent.recover()
        self.loop = None

    def pass_once(self):
        with contextlib.suppress(OSError):  # loop() logs it and goes on
            self.agent.pick()
        while True:
            with closing(receiver.connect(self.path)) as db:
                job = receiver.claim(db, tuple(self.agent.stopping))
            if job is None:
                return
            self.tasks.append(Task(self, job, self.work, job))

    def work(self, job):
        here.task.ticket = ticket = self.agent.session(job["session_id"])["ticket"]
        builds = self.agent.builds
        family = {ticket, *self.linear.tickets[ticket]["children"]}
        before = {name: builds[name] for name in family & builds.keys()}
        self.agent.work(job)
        if job["kind"] == "stop" and not self.linear.refuses:
            for name in before:
                require(builds.get(name) != before[name], f"{name} is still being built after a stop on {ticket}")

    def step(self):
        self.tasks = [task for task in self.tasks if not task.over]
        if self.loop is None or self.loop.over:
            self.loop = Task(self, None, self.pass_once)
        self.rng.choice([*self.tasks, self.loop]).step()

    def crash(self):
        self.dead = True
        for task in [*self.tasks, self.loop]:
            while task and not task.over:
                task.step()
        self.dead = False
        self.tasks = []
        self.start()

    def owner(self):
        rng, linear = self.rng, self.linear
        ticket = rng.choice([*linear.tickets, "ABC-1", "ABC-1"])
        act = rng.choice(["drag", "drag", "drag", "merge", "merge", "say", "say", "stop", "delegate", "unblock", "block", "child", "drop"])
        linear.good.discard(ticket)
        if act == "drag":
            state = rng.choice([*STATES, "Ready", "Ready", "Ready"])
            linear.tickets[ticket]["state"] = state
            linear.owners.add(ticket)
        elif act == "merge":
            self.merge()
        elif act == "unblock" and linear.tickets[ticket]["blocked_by"]:
            linear.tickets[ticket]["blocked_by"].pop()
        elif act == "block" and ticket != "ABC-1" and "ABC-1" not in linear.tickets[ticket]["blocked_by"]:
            linear.tickets[ticket]["blocked_by"].append(rng.choice([other for other in linear.tickets if other != ticket]))
        elif act == "child" and ticket not in linear.tickets["ABC-1"]["children"] and ticket not in ("ABC-1", "ABC-2"):
            linear.tickets["ABC-1"]["children"].append(ticket)
        if act == "drop":
            for child in linear.tickets["ABC-1"]["children"]:
                if child in self.agent.builds:
                    linear.tickets[child]["state"] = "Canceled"
                    linear.owners.add(child)
                    linear.good.discard(child)
            ticket, act = "ABC-1", "stop"
        if act in ("say", "stop", "delegate"):
            with closing(receiver.connect(self.path)) as db:
                known = [row["id"] for row in db.execute("select id from sessions where ticket = ?", (ticket,))]
                sid = rng.choice([*known, f"new-{rng.random()}"])
                kind = {"action": "created"} if act == "delegate" else {"action": "prompted", "body": "Hm.", "key": str(rng.random())}
                what = event(sid=sid, ticket=ticket, signal="stop" if act == "stop" else None, **kind)
                for _ in range(rng.choice([1, 1, 2])):
                    receiver.receive(db, what, OWNER)
        self.log.append(f"owner: {act} {ticket} {linear.tickets[ticket]['state']}")

    def merge(self):
        for ticket in sorted(self.linear.prs):
            if self.linear.tickets[ticket]["state"] == "In Review":
                self.linear.tickets[ticket]["state"] = "Done"
                self.linear.owners.add(ticket)
                self.linear.prs.discard(ticket)

    def settle(self):
        """The owner only merges now, and closes stray PRs; nothing fails. Ends when a whole pass changes nothing."""
        self.linear.flaky = quiet = 0
        last = None
        for _ in range(20_000):
            self.step()
            if self.loop.over and all(task.over for task in self.tasks):
                before = len(self.linear.moves), {t: v["state"] for t, v in self.linear.tickets.items()}
                self.merge()
                self.linear.prs &= {t for t, v in self.linear.tickets.items() if v["state"] == "In Review"}
                quiet = quiet + 1 if before == last else 0
                last = before
                if quiet == 3:
                    return
        raise Broken("it never came to rest")

    def waits_for_work(self, child, held):
        waits = runner.blockers(child)
        return child["state"]["name"] == "Ready" and all(runner.under_way(b) and b["identifier"] not in held for b in waits)

    def check(self):
        with closing(receiver.connect(self.path)) as db:
            held = {}
            for row in db.execute("select id, ticket from sessions where prior_state is not null"):
                held.setdefault(row["ticket"], []).append(row["id"])
            assert not db.execute("select 1 from jobs where status in ('queued', 'running')").fetchone()
        for ticket, t in self.linear.tickets.items():
            if ticket in self.linear.refuses:
                continue
            require(ticket not in self.linear.good or t["state"] in ("In Review", "Done"), f"{ticket} was built, and is in {t['state']}")
            issue = FakeLinear.issue(self.linear, ticket)
            waits = runner.blockers(issue)
            if t["state"] == "Ready":
                require(waits and not runner.dead(waits), f"{ticket} is stuck in Ready")
            if ticket in held:
                require(t["state"] in (*runner.WORKING, "Needs Human"), f"{ticket} is held in {t['state']}")
                require(runner.open_children(issue), f"{ticket} is stuck in {t['state']}")
                children = [FakeLinear.issue(self.linear, child["identifier"]) for child in runner.open_children(issue)]
                underway = [child for child in children if child["state"]["name"] in runner.WORKING or self.waits_for_work(child, held)]
                said = [body for sid, body in self.linear.said if sid in held[ticket] and "Nothing here can start" in body]
                require(underway or said or self.linear.refuses, f"{ticket} waits for its children without saying why")
                require(t["state"] != "Needs Human" or not underway, f"{ticket} is in Needs Human while a child is under way")
            elif t["state"] in runner.WORKING:
                require(ticket in self.linear.owners, f"{ticket} was left in {t['state']}")


class Epic(World):
    """A parent of up to 12 children with random blocking links among them. One child can be a parent too, and one waits
    for a ticket outside. The owner starts it and merges, and the service crashes now and then."""

    def fill(self):
        rng, linear = self.rng, self.linear
        linear.flaky, linear.refuses, linear.sure = 0, set(), True
        names = [f"ABC-{n}" for n in range(2, rng.randrange(6, 15))]
        inner = names[-2:] if rng.random() < 0.4 else []
        shuffled = rng.sample(names, len(names))  # the order is not the tickets' numbers
        density = rng.choice([0.1, 0.3, 0.6])
        linear.add("ABC-1", children=[name for name in names if name not in inner])
        for n, name in enumerate(shuffled):
            linear.add(name, blocked_by=[other for other in shuffled[:n] if rng.random() < density], priority=rng.randrange(5))
        if inner:
            parent = next(name for name in shuffled if name not in inner)
            linear.tickets[parent]["children"] = inner
            for name in inner:  # what waits for the parent, or for what does, would never start
                linear.tickets[name]["blocked_by"] = []
        linear.add("ABC-99", "In Progress")
        linear.owners.add("ABC-99")
        linear.tickets[shuffled[-1]]["blocked_by"].append("ABC-99")
        linear.tickets["ABC-1"]["state"] = "Ready"


@pytest.mark.parametrize("batch", range(10))
def test_epics_are_built_in_the_order_of_their_links(batch, tmp_path, service):
    for seed in range(batch, RUNS, 10):
        world = Epic(seed, tmp_path / f"{seed}.db")
        tickets = world.linear.tickets
        parents = {name for name, t in tickets.items() if t["children"]}
        waits = {name: t["blocked_by"] for name, t in tickets.items()}
        for _ in range(3000):
            if world.rng.random() < 0.002:
                world.crash()
            world.step()
            if world.rng.random() < 0.02:
                world.merge()
        assert "ABC-99" not in world.linear.built and tickets["ABC-1"]["state"] == "In Progress", seed
        tickets["ABC-99"]["state"] = "Done"
        world.settle()
        world.check()
        assert {name for name, t in tickets.items() if t["state"] != "Done"} == set(), seed
        order = list(dict.fromkeys(world.linear.built))
        assert set(order) == set(tickets) - parents - {"ABC-99"}, seed
        for n, name in enumerate(order):
            assert not set(waits[name]) & set(order[n:]), f"seed {seed}: {name} was built before what blocks it"


@pytest.fixture
def service(monkeypatch):
    """The runner with nothing outside this process."""
    clock = types.SimpleNamespace(**vars(runner.time) | {"sleep": pause})
    monkeypatch.setattr(runner, "time", clock)
    monkeypatch.setattr(runner, "config", lambda key: "ABC")
    monkeypatch.setattr(runner, "subprocess", types.SimpleNamespace(run=lambda *a, **k: None))
    monkeypatch.setattr(logging.getLogger("linear-agent"), "disabled", True)


@pytest.mark.parametrize("batch", range(10))
def test_random_events(batch, tmp_path, service):
    for seed in range(batch, RUNS, 10):
        world = World(seed, tmp_path / f"{seed}.db")
        try:
            for _ in range(world.rng.randrange(50, 600)):
                chance = world.rng.random()
                if chance < 0.04:
                    world.owner()
                elif chance < 0.045:
                    world.log.append("crash")
                    world.crash()
                else:
                    world.step()
            world.settle()
            world.check()
        except Broken as e:
            raise AssertionError(f"seed {seed}: {e}\n" + "\n".join([*world.log, *map(str, world.linear.moves)][-60:])) from e
        finally:
            world.crash()
        (tmp_path / f"{seed}.db").unlink()
