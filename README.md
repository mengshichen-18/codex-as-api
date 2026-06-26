# Codex as API QA Runner

This repository shows a minimal way to call Codex from Python as if it were a
per-request QA API, while keeping each example isolated from previous examples.

It does not use the OpenAI Python API directly. Instead, it shells out to
`codex exec` for each QA item.

## Requirements

- Python 3.10+
- Codex CLI installed and available as `codex`
- Codex authenticated on the machine that runs the script

Authenticate once before running:

```bash
codex login
```

The script expects the login cache at `~/.codex/auth.json`. It uses that file
only for authentication.

## Run

Run the included five-question sample:

```bash
python run_codex_qa.py --limit 5
```

Predictions are written to:

```text
outputs/codex_qa_predictions.jsonl
```

Inspect the exact `codex exec` command without calling Codex:

```bash
python run_codex_qa.py --dry-run --limit 1
```

Use another model:

```bash
python run_codex_qa.py --model gpt-5.5 --limit 5
```

## Isolation Design

Each QA item is executed as a separate `codex exec` invocation. The script does
not call `resume`, so items do not share a Codex thread.

By default, each item also runs with:

- `--ephemeral`, so session files are not persisted
- `--sandbox read-only`
- `--ignore-user-config`
- `--ignore-rules`
- `web_search="disabled"`
- `project_doc_max_bytes=0`, so `AGENTS.md` project instructions are not loaded
- `--disable plugins`, plus related app/browser/computer/memory feature disables

The runner creates a temporary clean `CODEX_HOME` for each item and symlinks
only `~/.codex/auth.json` into it. This lets Codex authenticate without loading
the user's normal Codex home state, plugins, skills, memories, cached sessions,
or config.

The output includes two audit fields:

```json
{
  "stderr_mentions_plugins": false,
  "stderr_mentions_skills": false
}
```

These are simple stderr checks that help detect if Codex reported plugin or
skill loading during a run.

## Files

- `run_codex_qa.py`: isolated Codex QA runner
- `data/sample_qa.jsonl`: tiny QA dataset
- `qa_answer_schema.json`: JSON schema for Codex's final answer

Generated outputs are intentionally ignored by git.

## Caveat

This is still Codex CLI agent runtime, not a raw model API call. It is useful
when you want to benchmark or automate Codex-like behavior from Python. If you
only need plain text-in/text-out model QA at maximum throughput and minimum
overhead, the OpenAI Responses API is a cleaner fit.
