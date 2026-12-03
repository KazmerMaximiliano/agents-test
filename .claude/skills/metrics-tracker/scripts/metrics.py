#!/usr/bin/env python3
"""Session/task telemetry for Claude Code, written to metrics.json.

Usage:
  metrics.py hook               read a Claude Code hook payload on stdin
  metrics.py validate [FILE]    check FILE (default metrics.json) against the schema
  metrics.py report [FILE]      print a per-session / per-task table

Stdlib only (Python 3.9+). Env overrides: METRICS_FILE, METRICS_STATE,
METRICS_NOW (ISO-8601, for tests).
"""
import datetime as dt
import glob
import json
import os
import re
import sys
import tempfile

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # ponytail: no lock on Windows; add msvcrt.locking if hooks race there

ROOT = os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()
METRICS_FILE = os.environ.get("METRICS_FILE") or os.path.join(ROOT, "metrics.json")
STATE_FILE = os.environ.get("METRICS_STATE") or os.path.join(
    ROOT, ".claude", "metrics-state.json"
)
PROMPT_MAX = 200

SESSION_KEYS = {"session_id", "start", "end", "summary", "tasks"}
SUMMARY_KEYS = {"total_tokens", "total_execution_time_sec", "total_review_time_sec"}
TASK_KEYS = {
    "task_id", "prompt", "start", "end",
    "execution_time_sec", "review_time_sec", "tokens",
}
TOKEN_KEYS = {"input", "output", "total"}
SESSION_ID_RE = re.compile(r"^sesion-\d{2}-\d{2}-\d{4}-[1-9]\d*$")

# Order matters: longer digit runs first so a CBU is not eaten as a card/DNI.
REDACTIONS = [
    (re.compile(r"eyJ[\w-]+\.[\w-]+\.[\w-]+"), "[TOKEN]"),
    (re.compile(r"(?i)bearer\s+[\w.~+/-]+=*"), "Bearer [TOKEN]"),
    (re.compile(r"(?i)\b(api[_-]?key|secret|password|passwd|token)\b\s*[:=]\s*\S+"),
     r"\1=[REDACTED]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[EMAIL]"),
    (re.compile(r"\b\d{22}\b"), "[CBU]"),
    (re.compile(r"\b(?:\d[ -]?){12,18}\d\b"), "[CARD]"),
    (re.compile(r"\b\d{2}-?\d{8}-?\d\b"), "[CUIT]"),
    (re.compile(r"\b\d{1,2}\.?\d{3}\.?\d{3}\b"), "[DNI]"),
]


# ---------------------------------------------------------------- helpers

def now():
    fixed = os.environ.get("METRICS_NOW")
    return parse_ts(fixed) if fixed else dt.datetime.now().astimezone()


def parse_ts(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))


def iso(moment):
    return moment.isoformat(timespec="milliseconds")


def seconds(start, end):
    return max(0, round((parse_ts(end) - parse_ts(start)).total_seconds()))


def redact(prompt):
    text = " ".join((prompt or "").split())
    for pattern, repl in REDACTIONS:
        text = pattern.sub(repl, text)
    return text if len(text) <= PROMPT_MAX else text[: PROMPT_MAX - 1] + "…"


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def save_json(path, data):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.chmod(tmp, 0o644)  # mkstemp creates 0600; metrics.json is a shared, versioned file
    os.replace(tmp, path)


class Lock:
    """Exclusive lock around a read-modify-write of metrics + state."""

    def __enter__(self):
        os.makedirs(os.path.dirname(os.path.abspath(METRICS_FILE)), exist_ok=True)
        self.fh = open(METRICS_FILE + ".lock", "w")
        if fcntl:
            fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if fcntl:
            fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


# ---------------------------------------------------------------- tokens

def transcript_files(transcript_path, claude_sid):
    if not transcript_path:
        return []
    subagents = os.path.join(
        os.path.dirname(transcript_path), claude_sid, "subagents", "*.jsonl"
    )
    return [transcript_path] + sorted(glob.glob(subagents))


def iter_entries(path):
    try:
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    yield json.loads(line)
                except ValueError:
                    continue
    except FileNotFoundError:
        return


def count_tokens(transcript_path, claude_sid, start, end):
    """Sum usage of assistant messages in [start, end] (main + subagents).

    One API message is logged once per content block with the same
    message.id, so usage is deduplicated by id (last entry wins, it carries
    the final output count). input = uncached + cache write + cache read.
    """
    lo, hi = parse_ts(start), parse_ts(end)
    usage_by_id = {}
    for path in transcript_files(transcript_path, claude_sid):
        for entry in iter_entries(path):
            message = entry.get("message") or {}
            usage = message.get("usage")
            stamp = entry.get("timestamp")
            if entry.get("type") != "assistant" or not usage or not stamp:
                continue
            if lo <= parse_ts(stamp) <= hi:
                usage_by_id[message.get("id") or entry.get("uuid")] = usage
    inp = sum(
        (u.get("input_tokens") or 0)
        + (u.get("cache_creation_input_tokens") or 0)
        + (u.get("cache_read_input_tokens") or 0)
        for u in usage_by_id.values()
    )
    out = sum(u.get("output_tokens") or 0 for u in usage_by_id.values())
    return {"input": inp, "output": out, "total": inp + out}


def last_activity(transcript_path, start):
    """Timestamp of the last transcript entry, used to close interrupted tasks."""
    latest = parse_ts(start)
    for entry in iter_entries(transcript_path or ""):
        stamp = entry.get("timestamp")
        if stamp and parse_ts(stamp) > latest:
            latest = parse_ts(stamp)
    return iso(latest)


# ---------------------------------------------------------------- model

def find_session(metrics, session_id):
    return next(s for s in metrics if s["session_id"] == session_id)


def ensure_session(metrics, state, claude_sid, moment):
    if claude_sid in state["sessions"]:
        return state["sessions"][claude_sid]
    prefix = "sesion-" + moment.strftime("%d-%m-%Y") + "-"
    n = 1 + sum(1 for s in metrics if s["session_id"].startswith(prefix))
    session_id = prefix + str(n)
    metrics.append({
        "session_id": session_id,
        "start": iso(moment),
        "end": iso(moment),
        "summary": {
            "total_tokens": 0,
            "total_execution_time_sec": 0,
            "total_review_time_sec": 0,
        },
        "tasks": [],
    })
    state["sessions"][claude_sid] = session_id
    return session_id


def close_task(metrics, state, claude_sid, end):
    pending = state["open"].pop(claude_sid, None)
    if not pending:
        return
    session = find_session(metrics, state["sessions"][claude_sid])
    tasks = session["tasks"]
    review = seconds(tasks[-1]["end"], pending["start"]) if tasks else 0
    tasks.append({
        "task_id": len(tasks) + 1,
        "prompt": pending["prompt"],
        "start": pending["start"],
        "end": end,
        "execution_time_sec": seconds(pending["start"], end),
        "review_time_sec": review,
        "tokens": count_tokens(
            pending["transcript"], claude_sid, pending["start"], end
        ),
    })
    session["end"] = end
    session["summary"] = {
        "total_tokens": sum(t["tokens"]["total"] for t in tasks),
        "total_execution_time_sec": sum(t["execution_time_sec"] for t in tasks),
        "total_review_time_sec": sum(t["review_time_sec"] for t in tasks),
    }


def handle(payload):
    event = payload.get("hook_event_name")
    claude_sid = payload.get("session_id")
    if not claude_sid or event not in ("SessionStart", "UserPromptSubmit", "Stop"):
        return
    moment = now()
    with Lock():
        metrics = load_json(METRICS_FILE, [])
        state = load_json(STATE_FILE, {"sessions": {}, "open": {}})
        if event == "SessionStart":
            ensure_session(metrics, state, claude_sid, moment)
        elif event == "UserPromptSubmit":
            ensure_session(metrics, state, claude_sid, moment)
            pending = state["open"].get(claude_sid)
            if pending:  # previous task was interrupted (no Stop fired)
                close_task(metrics, state, claude_sid,
                           last_activity(pending["transcript"], pending["start"]))
            state["open"][claude_sid] = {
                "start": iso(moment),
                "prompt": redact(payload.get("prompt")),
                "transcript": payload.get("transcript_path"),
            }
        else:  # Stop
            if claude_sid in state["sessions"]:
                close_task(metrics, state, claude_sid, iso(moment))
        save_json(METRICS_FILE, metrics)
        save_json(STATE_FILE, state)


# ---------------------------------------------------------------- validate

def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _check_ts(errors, where, value):
    try:
        moment = parse_ts(value)
        if moment.tzinfo is None:
            errors.append(f"{where}: timestamp without offset: {value!r}")
        return moment
    except (TypeError, ValueError, AttributeError):
        errors.append(f"{where}: not ISO-8601: {value!r}")
        return None


def validate(data):
    """Return a list of schema violations (empty list = valid)."""
    errors = []
    if not isinstance(data, list):
        return ["root: must be an array"]
    seen = set()
    for i, session in enumerate(data):
        where = f"[{i}]"
        if not isinstance(session, dict) or set(session) != SESSION_KEYS:
            errors.append(f"{where}: keys must be exactly {sorted(SESSION_KEYS)}")
            continue
        sid = session["session_id"]
        where = sid if isinstance(sid, str) else where
        if not isinstance(sid, str) or not SESSION_ID_RE.match(sid):
            errors.append(f"{where}: session_id must match sesion-DD-MM-YYYY-N")
        if sid in seen:
            errors.append(f"{where}: duplicated session_id")
        seen.add(sid)
        s_start = _check_ts(errors, f"{where}.start", session["start"])
        s_end = _check_ts(errors, f"{where}.end", session["end"])
        if s_start and s_end and s_end < s_start:
            errors.append(f"{where}: end before start")
        summary, tasks = session["summary"], session["tasks"]
        if not isinstance(summary, dict) or set(summary) != SUMMARY_KEYS:
            errors.append(f"{where}.summary: keys must be exactly {sorted(SUMMARY_KEYS)}")
            continue
        if not all(_is_int(v) for v in summary.values()):
            errors.append(f"{where}.summary: values must be non-negative integers")
        if not isinstance(tasks, list):
            errors.append(f"{where}.tasks: must be an array")
            continue
        prev_end = None
        totals = {"tokens": 0, "exec": 0, "review": 0}
        for j, task in enumerate(tasks):
            tw = f"{where}.tasks[{j}]"
            if not isinstance(task, dict) or set(task) != TASK_KEYS:
                errors.append(f"{tw}: keys must be exactly {sorted(TASK_KEYS)}")
                continue
            if task["task_id"] != j + 1:
                errors.append(f"{tw}: task_id must be {j + 1}")
            if not isinstance(task["prompt"], str):
                errors.append(f"{tw}.prompt: must be a string")
            t_start = _check_ts(errors, f"{tw}.start", task["start"])
            t_end = _check_ts(errors, f"{tw}.end", task["end"])
            exec_s, review_s = task["execution_time_sec"], task["review_time_sec"]
            if not (_is_int(exec_s) and _is_int(review_s)):
                errors.append(f"{tw}: times must be non-negative integers")
                continue
            if t_start and t_end:
                if t_end < t_start:
                    errors.append(f"{tw}: end before start")
                if abs((t_end - t_start).total_seconds() - exec_s) > 1:
                    errors.append(f"{tw}: execution_time_sec != end - start")
                if s_start and t_start < s_start:
                    errors.append(f"{tw}: starts before its session")
                if s_end and t_end > s_end:
                    errors.append(f"{tw}: ends after its session")
            if j == 0 and review_s != 0:
                errors.append(f"{tw}: first task must have review_time_sec = 0")
            if prev_end and t_start:
                if abs((t_start - prev_end).total_seconds() - review_s) > 1:
                    errors.append(f"{tw}: review_time_sec != start - previous end")
            prev_end = t_end
            tokens = task["tokens"]
            if not isinstance(tokens, dict) or set(tokens) != TOKEN_KEYS:
                errors.append(f"{tw}.tokens: keys must be exactly {sorted(TOKEN_KEYS)}")
                continue
            if not all(_is_int(v) for v in tokens.values()):
                errors.append(f"{tw}.tokens: values must be non-negative integers")
            elif tokens["total"] != tokens["input"] + tokens["output"]:
                errors.append(f"{tw}.tokens: total != input + output")
            else:
                totals["tokens"] += tokens["total"]
            totals["exec"] += exec_s
            totals["review"] += review_s
        if summary.get("total_tokens") != totals["tokens"]:
            errors.append(f"{where}.summary.total_tokens != sum of tasks")
        if summary.get("total_execution_time_sec") != totals["exec"]:
            errors.append(f"{where}.summary.total_execution_time_sec != sum of tasks")
        if summary.get("total_review_time_sec") != totals["review"]:
            errors.append(f"{where}.summary.total_review_time_sec != sum of tasks")
    return errors


# ---------------------------------------------------------------- report

def report(data):
    lines = []
    for s in data:
        sm = s["summary"]
        lines.append(
            f"{s['session_id']}  {s['start']} → {s['end']}  "
            f"tokens={sm['total_tokens']} exec={sm['total_execution_time_sec']}s "
            f"review={sm['total_review_time_sec']}s tasks={len(s['tasks'])}"
        )
        for t in s["tasks"]:
            tk = t["tokens"]
            lines.append(
                f"  #{t['task_id']:<3} exec={t['execution_time_sec']:>5}s "
                f"review={t['review_time_sec']:>5}s "
                f"tokens={tk['total']:>9} (in {tk['input']} / out {tk['output']})  "
                f"{t['prompt'][:60]}"
            )
    return "\n".join(lines) or "(no sessions)"


def main(argv):
    command = argv[1] if len(argv) > 1 else ""
    if command == "hook":
        # A telemetry failure must never block the developer's session.
        try:
            handle(json.load(sys.stdin))
        except Exception as exc:  # noqa: BLE001
            print(f"metrics-tracker: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    if command in ("validate", "report"):
        path = argv[2] if len(argv) > 2 else METRICS_FILE
        data = load_json(path, [])
        if command == "report":
            print(report(data))
            return 0
        errors = validate(data)
        for error in errors:
            print("INVALID", error)
        print("OK" if not errors else f"{len(errors)} error(s)", path)
        return 1 if errors else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
