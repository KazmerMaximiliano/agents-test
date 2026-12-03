---
name: metrics-tracker
description: Session and task telemetry for this repository. Records, in metrics.json at the repo root, the execution time, the human review time and the token usage (input/output/total) of every prompt, accumulated per session. Use this skill whenever the user asks about metrics, telemetry, how long a task took, how many tokens a session consumed, productivity or AI-usage reports, review time, or the metrics.json file, and also when they ask to check, validate, repair or summarize that file, even if they don't say "metrics".
---

# metrics-tracker

The recording is **automatic**: three Claude Code hooks in
`.claude/settings.json` call `scripts/metrics.py hook`. You never write to
`metrics.json` by hand. Hand edits break the totals, and the hooks would
overwrite them anyway. This skill tells you how the data is produced so you can
read it, explain it and check it.

## How it is recorded

| Hook | What `metrics.py` does |
| :--- | :--- |
| `SessionStart` | Opens session `sesion-DD-MM-YYYY-N` (N = sessions that day + 1). A `resume` of the same Claude session reuses it. |
| `UserPromptSubmit` | Opens task Tₙ with `start = now`. If Tₙ₋₁ never got a `Stop` (the user interrupted it), it is closed first at the timestamp of the transcript's last entry. |
| `Stop` | Closes Tₙ with `end = now`, computes times and tokens, recalculates `summary` and the session `end`. |

The open task lives in `.claude/metrics-state.json` (gitignored), so
`metrics.json` always matches the strict schema and never holds half-written
tasks. A session that starts before the hooks are installed is created on its
first prompt.

## Calculation rules

- `execution_time_sec = end(Tₙ) − start(Tₙ)`, from the prompt arriving to the
  agent finishing its answer.
- `review_time_sec = start(Tₙ) − end(Tₙ₋₁)` within the same session. It is `0`
  for the first task. This is the time the human spent reviewing before the
  next prompt.
- `tokens` come from the session transcript plus the transcripts of the
  subagents launched during the task, restricted to assistant messages inside
  `[start, end]` and deduplicated by `message.id`. Subagent tokens count
  toward the task that launched them, so the review subagents' cost shows up.
  - `input = input_tokens + cache_creation_input_tokens + cache_read_input_tokens`
  - `output = output_tokens`
  - `total = input + output`
- `summary` sums the session's tasks. All durations are whole seconds and
  timestamps are ISO-8601 with offset.
- `prompt` stores at most 200 characters, redacted. Emails, DNI, CUIT/CUIL,
  card numbers, CBU, JWT/Bearer and `password=`/`token=` values become
  `[EMAIL]`, `[DNI]`, and so on. Policyholder PII must not reach a versioned
  file.

## Schema (strict, no extra keys)

```json
[
  {
    "session_id": "sesion-DD-MM-YYYY-N",
    "start": "ISO-8601", "end": "ISO-8601",
    "summary": { "total_tokens": 0, "total_execution_time_sec": 0, "total_review_time_sec": 0 },
    "tasks": [
      {
        "task_id": 1, "prompt": "…", "start": "ISO-8601", "end": "ISO-8601",
        "execution_time_sec": 0, "review_time_sec": 0,
        "tokens": { "input": 0, "output": 0, "total": 0 }
      }
    ]
  }
]
```

## Commands

```bash
S=.claude/skills/metrics-tracker/scripts
python3 $S/metrics.py report      # human-readable table per session/task
python3 $S/metrics.py validate    # strict schema + arithmetic check, exit 1 if invalid
python3 $S/test_metrics.py        # end-to-end hook simulation in a temp dir
```

When asked for a summary, run `report` and answer from its output. Don't
recompute by hand. If `validate` fails, show the errors. The usual causes are
a hand edit or a merge conflict in `metrics.json`. Fix only the broken
arithmetic, and only if the user asks.

## Troubleshooting

- **Nothing is recorded:** hooks load at startup, so restart Claude Code after
  `.claude/settings.json` changes. Then check `/hooks`, and check that
  `python3` is on PATH.
- **Hook errors** go to stderr and never block the session (exit code is
  always 0). Run `claude --debug` to see them.
- **Tokens are 0:** the hook payload had no `transcript_path`, or the task had
  no assistant messages (for example, it was interrupted right away).
