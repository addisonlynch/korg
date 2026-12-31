#!/usr/bin/env python3
"""Shows one run of the Linear agent as it happens, for a Rex tab: watch.py <name> <claude session id> <run's pid> <start>.

It reads the transcript Claude Code writes and changes nothing. That format is internal to Claude Code, so whatever it does
not recognise is left out. <start> is the byte of the transcript where this run begins: a resumed session appends to it.
"""

import base64
import json
import os
import re
import sys
import time
from pathlib import Path

LINGER_S = 3600
LINES = 6  # of each command and each result
# Control characters but tab and newline, since a tool's output could otherwise drive the terminal, and lone surrogates,
# which JSON allows and no encoding does.
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")
DIM, BOLD, RED, PLAIN = "\033[2m", "\033[1m", "\033[31m", "\033[0m"


def clean(text):
    return CONTROL.sub("", re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text))


def short(text, lines=LINES):
    rows = clean(text).strip().splitlines()
    more = [f"… {len(rows) - lines} more lines"] if len(rows) > lines else []
    return "\n".join(row[:300] for row in rows[:lines] + more)


def text_of(content):
    if isinstance(content, str):
        return content
    return "\n".join(part.get("text", f"[{part.get('type')}]") for part in content or [])


def render(entry):
    """The lines to print for one transcript entry, and what the run is doing now, if the entry says."""
    if entry.get("type") not in ("assistant", "user") or entry.get("isMeta"):
        return [], None
    content = entry["message"]["content"]
    if isinstance(content, str):
        return [f"{BOLD}> {short(content, 40)}{PLAIN}"], None
    out, doing = [], None
    for part in content:
        kind = part.get("type")
        if kind == "text" and entry["type"] == "assistant":
            out.append(clean(part["text"]).strip())
        elif kind == "tool_use":
            given = part["input"]
            if part["name"] == "StructuredOutput":
                if "reply" in given:
                    out.append(f"{BOLD}Reply ({clean(str(given.get('next')))}):{PLAIN}\n{clean(str(given['reply']))}")
                else:  # a pass over an epic
                    out.append(f"{BOLD}Result:{PLAIN}\n{clean(json.dumps(given, indent=1))}")
                continue
            what = next((given[k] for k in ("command", "file_path", "description", "skill", "pattern", "query") if given.get(k)), json.dumps(given))
            doing = f"{part['name']} {given.get('description') or what}"
            out.append(f"{BOLD}● {clean(part['name'])}{PLAIN} {short(str(what))}")
        elif kind == "tool_result":
            body = short(text_of(part.get("content")))
            if body:
                out.append(f"{RED if part.get('is_error') else DIM}{body}{PLAIN}")
    return out, doing


def status(state, name, doing=""):
    """Rex's Program Status Protocol, OSC 7501."""
    encoded = [base64.b64encode(clean(s).replace("\n", " ").replace("\t", " ")[:100].encode()).decode() for s in (name, doing)]
    print(f"\033]7501;state={state}:app=linear-agent:title={encoded[0]}:msg={encoded[1]}\033\\", end="", flush=True)


def running(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def entries(file):
    """The entries added since the last call. A line still being written waits for the next."""
    while True:
        at = file.tell()
        line = file.readline()
        if not line.endswith(b"\n"):
            file.seek(at)
            return
        try:
            yield json.loads(line)
        except ValueError:
            continue


def main(name, session, pid, start):
    print(f"\033]0;{name}\007{DIM}Watching {name}. Read-only: to talk to it, reply in Linear.{PLAIN}")
    status("working", name)
    file, left_out = None, False
    while True:
        alive = running(pid)  # before reading, so that a run's last lines are read after it ends
        if file is None:
            path = next(Path.home().glob(f".claude/projects/*/{session}.jsonl"), None)
            if path:
                file = path.open("rb")
                file.seek(start)
        for entry in entries(file) if file else ():
            try:
                lines, doing = render(entry)
            except (AttributeError, KeyError, TypeError) as e:
                if not left_out:
                    print(f"{RED}Leaving out what this viewer cannot read, such as {clean(repr(e))}.{PLAIN}\n", flush=True)
                left_out = True
                continue
            if lines:
                print("\n".join(lines), end="\n\n", flush=True)
            if doing and alive:
                status("working", name, doing)
        if not alive:
            break
        time.sleep(0.5)
    if file is None:
        print(f"{RED}Found no transcript of session {session} in ~/.claude/projects.{PLAIN}")
    print(f"{BOLD}The run ended.{PLAIN} Its result is in Linear. To go on in its conversation: cd {os.getcwd()} && claude --resume {session}")
    status("done", name, "The run ended; its result is in Linear")
    time.sleep(LINGER_S)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4]))
