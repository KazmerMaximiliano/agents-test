#!/usr/bin/env python3
"""End-to-end simulation of the metrics hooks. Exit code != 0 on failure.

Runs metrics.py as a real hook subprocess against a fake transcript (with
duplicated message ids and a subagent transcript) in a temp dir, then checks
every computed value and the strict schema.
"""
import copy
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "metrics.py")
sys.path.insert(0, HERE)
from metrics import validate  # noqa: E402

TZ = dt.timezone(dt.timedelta(hours=-3))  # Argentina


def t(hms):
    h, m, s = map(int, hms.split(":"))
    return dt.datetime(2026, 12, 3, h, m, s, tzinfo=TZ)


def zulu(hms):
    return t(hms).astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def assistant(msg_id, hms, inp=0, cw=0, cr=0, out=0):
    return {
        "type": "assistant",
        "timestamp": zulu(hms),
        "message": {"id": msg_id, "usage": {
            "input_tokens": inp, "cache_creation_input_tokens": cw,
            "cache_read_input_tokens": cr, "output_tokens": out,
        }},
    }


def main():
    tmp = tempfile.mkdtemp(prefix="metrics-test-")
    metrics_file = os.path.join(tmp, "metrics.json")
    transcript = os.path.join(tmp, "aaa.jsonl")
    sub_dir = os.path.join(tmp, "aaa", "subagents")
    os.makedirs(sub_dir)

    def write_jsonl(path, entries):
        with open(path, "w") as fh:
            fh.write("not json, must be skipped\n")
            for e in entries:
                fh.write(json.dumps(e) + "\n")

    write_jsonl(transcript, [
        {"type": "user", "timestamp": zulu("10:00:05")},
        # same message logged once per content block: dedupe, last wins
        assistant("m1", "10:00:10", inp=100, cw=200, cr=300, out=10),
        assistant("m1", "10:00:11", inp=100, cw=200, cr=300, out=50),
        assistant("m2", "10:01:40", inp=10, out=5),
        assistant("m3", "10:03:10", inp=1, out=1),  # interrupted task, no Stop
    ])
    write_jsonl(os.path.join(sub_dir, "agent-x.jsonl"), [
        assistant("s1", "10:00:20", inp=1000, out=100),
    ])

    def hook(event, hms, sid="aaa", **extra):
        payload = {"hook_event_name": event, "session_id": sid,
                   "transcript_path": transcript, **extra}
        env = dict(os.environ, METRICS_FILE=metrics_file,
                   METRICS_STATE=os.path.join(tmp, "state.json"),
                   METRICS_NOW=t(hms).isoformat())
        run = subprocess.run([sys.executable, SCRIPT, "hook"], input=json.dumps(payload),
                             text=True, capture_output=True, env=env)
        assert run.returncode == 0 and not run.stderr, run.stderr
        assert run.stdout == "", "hooks must not print (stdout is injected as context)"

    hook("SessionStart", "10:00:00", source="startup")
    hook("UserPromptSubmit", "10:00:05",
         prompt="Crear endpoint de pólizas para juan.perez@mail.com DNI 30.123.456 "
                "tarjeta 4111 1111 1111 1111 Bearer abc.def-ghi")
    hook("Stop", "10:00:30")
    hook("UserPromptSubmit", "10:01:30", prompt="Agregar tests al mapper")
    hook("Stop", "10:02:00")
    hook("Stop", "10:02:01", stop_hook_active=True)       # no open task: no-op
    hook("UserPromptSubmit", "10:03:00", prompt="tarea interrumpida")
    hook("UserPromptSubmit", "10:04:00", prompt="x" * 500)  # closes the previous one
    hook("Stop", "10:04:20")
    hook("SessionStart", "10:05:00", source="resume")      # same session, no new entry
    hook("SessionStart", "11:00:00", sid="bbb", source="startup")
    hook("Stop", "11:00:10", sid="bbb")                     # no task: no-op
    hook("UserPromptSubmit", "12:00:00", sid="ccc", prompt="sin SessionStart")
    hook("Stop", "12:00:09", sid="ccc")

    with open(metrics_file) as fh:
        data = json.load(fh)

    assert validate(data) == [], validate(data)
    assert [s["session_id"] for s in data] == [
        "sesion-03-12-2026-1", "sesion-03-12-2026-2", "sesion-03-12-2026-3"]

    s1 = data[0]
    rows = [(x["execution_time_sec"], x["review_time_sec"], x["tokens"]) for x in s1["tasks"]]
    assert rows == [
        (25, 0, {"input": 1600, "output": 150, "total": 1750}),  # main + subagent, deduped
        (30, 60, {"input": 10, "output": 5, "total": 15}),
        (10, 60, {"input": 1, "output": 1, "total": 2}),          # closed at last activity
        (20, 50, {"input": 0, "output": 0, "total": 0}),
    ], rows
    assert s1["summary"] == {"total_tokens": 1767, "total_execution_time_sec": 85,
                             "total_review_time_sec": 170}, s1["summary"]
    assert s1["start"] == t("10:00:00").isoformat(timespec="milliseconds")
    assert s1["end"] == t("10:04:20").isoformat(timespec="milliseconds")

    prompt = s1["tasks"][0]["prompt"]
    for leaked in ("juan.perez", "30.123.456", "4111", "abc.def"):
        assert leaked not in prompt, prompt
    for marker in ("[EMAIL]", "[DNI]", "[CARD]", "[TOKEN]"):
        assert marker in prompt, prompt
    assert len(s1["tasks"][3]["prompt"]) == 200

    assert data[1]["tasks"] == [] and data[1]["summary"]["total_tokens"] == 0
    assert data[2]["tasks"][0]["execution_time_sec"] == 9

    # The validator must catch broken data, not just bless good data.
    mutations = {
        "total != input + output": lambda d: d[0]["tasks"][0]["tokens"].update(total=1),
        "review_time_sec != start": lambda d: d[0]["tasks"][1].update(review_time_sec=0),
        "first task must have": lambda d: d[0]["tasks"][0].update(review_time_sec=3),
        "execution_time_sec != end": lambda d: d[0]["tasks"][2].update(execution_time_sec=99),
        "keys must be exactly": lambda d: d[0].update(extra=True),
        "sesion-DD-MM-YYYY-N": lambda d: d[1].update(session_id="session-1"),
        "summary.total_review_time_sec": lambda d: d[0]["summary"].update(
            total_review_time_sec=0),
        "not ISO-8601": lambda d: d[2].update(start="ayer"),
    }
    for expected, mutate in mutations.items():
        broken = copy.deepcopy(data)
        mutate(broken)
        errors = validate(broken)
        assert any(expected in e for e in errors), (expected, errors)

    print(f"PASS  metrics simulation ({tmp})")
    print(subprocess.run([sys.executable, SCRIPT, "report", metrics_file],
                         capture_output=True, text=True).stdout)


if __name__ == "__main__":
    main()
