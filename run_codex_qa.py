#!/usr/bin/env python3
"""Run a tiny QA dataset through Codex CLI with isolated context per item."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent
DEFAULT_DATASET = ROOT / "data" / "sample_qa.jsonl"
DEFAULT_OUTPUT = ROOT / "outputs" / "codex_qa_predictions.jsonl"
DEFAULT_SCHEMA = ROOT / "qa_answer_schema.json"
DEFAULT_MODEL = "gpt-5.3-codex-spark"
RUNTIME_HOME_ROOT = ROOT / ".codex_qa_runtime"
AUTH_JSON = Path.home() / ".codex" / "auth.json"
DEFAULT_DISABLED_FEATURES = [
    "plugins",
    "apps",
    "browser_use",
    "browser_use_external",
    "browser_use_full_cdp_access",
    "computer_use",
    "image_generation",
    "memories",
    "multi_agent",
    "tool_suggest",
]
STRIPPED_ENV_KEYS = [
    "CODEX_THREAD_ID",
    "CODEX_INTERNAL_ORIGINATOR_OVERRIDE",
    "VSCODE_AGENT_FOLDER",
]
SESSION_ID_RE = re.compile(r"^session id:\s*(?P<value>\S+)", re.MULTILINE)
MODEL_RE = re.compile(r"^model:\s*(?P<value>\S+)", re.MULTILINE)
TOKENS_RE = re.compile(r"tokens used\s*\n(?P<value>[0-9,]+)", re.MULTILINE)
PLUGIN_RE = re.compile(r"codex_core_plugins::manifest|\.tmp/plugins")
SKILL_RE = re.compile(r"codex_core_skills::loader")


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSON: {exc}") from exc

            missing = {"id", "context", "question"} - row.keys()
            if missing:
                raise ValueError(f"{path}:{line_no}: missing fields: {sorted(missing)}")
            rows.append(row)
    return rows


def build_prompt(item: dict[str, Any]) -> str:
    return f"""You are answering one isolated QA item.

Use only the context below. Do not use web search, prior examples, local files, or outside knowledge.
Return JSON only, matching this schema exactly: {{"answer": "..."}}.
If the context does not contain the answer, return {{"answer": "unanswerable"}}.

Context:
{item["context"]}

Question:
{item["question"]}
"""


def codex_command(model: str | None, disable_features: bool) -> list[str]:
    cmd = [
        "codex",
        "exec",
        "--ephemeral",
        "--sandbox",
        "read-only",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--output-schema",
        str(DEFAULT_SCHEMA),
        "-c",
        'approval_policy="never"',
        "-c",
        'web_search="disabled"',
        "-c",
        "project_doc_max_bytes=0",
    ]
    if disable_features:
        for feature in DEFAULT_DISABLED_FEATURES:
            cmd.extend(["--disable", feature])
    if model:
        cmd.extend(["--model", model])
    cmd.append("-")
    return cmd


@contextmanager
def codex_environment(isolated_home: bool):
    env = os.environ.copy()
    for key in STRIPPED_ENV_KEYS:
        env.pop(key, None)

    if not isolated_home:
        yield env
        return

    RUNTIME_HOME_ROOT.mkdir(mode=0o700, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(
            prefix="codex-home-", dir=RUNTIME_HOME_ROOT
        ) as temp_home:
            temp_home_path = Path(temp_home)
            if not AUTH_JSON.exists():
                raise RuntimeError(
                    f"Codex auth not found at {AUTH_JSON}. Run `codex login` first."
                )
            (temp_home_path / "auth.json").symlink_to(AUTH_JSON)
            env["CODEX_HOME"] = str(temp_home_path)
            yield env
    finally:
        try:
            RUNTIME_HOME_ROOT.rmdir()
        except OSError:
            pass


def extract_run_metadata(stderr: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {}
    if match := SESSION_ID_RE.search(stderr):
        metadata["session_id"] = match.group("value")
    if match := MODEL_RE.search(stderr):
        metadata["codex_model"] = match.group("value")
    if match := TOKENS_RE.search(stderr):
        metadata["tokens_used"] = int(match.group("value").replace(",", ""))
    metadata["stderr_mentions_plugins"] = bool(PLUGIN_RE.search(stderr))
    metadata["stderr_mentions_skills"] = bool(SKILL_RE.search(stderr))
    return metadata


def run_one(
    item: dict[str, Any],
    model: str | None,
    timeout: int,
    isolated_home: bool,
    disable_features: bool,
) -> dict[str, Any]:
    """Run one QA item in a fresh Codex exec invocation.

    Isolation comes from not using resume, not reusing a thread, and using
    --ephemeral so Codex does not persist a session rollout for the item.
    """
    prompt = build_prompt(item)
    with codex_environment(isolated_home) as env:
        proc = subprocess.run(
            codex_command(model, disable_features),
            cwd=ROOT,
            input=prompt,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
            env=env,
        )

    record: dict[str, Any] = {
        "id": item["id"],
        "question": item["question"],
        "gold_answer": item.get("gold_answer"),
        "returncode": proc.returncode,
        "isolated_codex_home": isolated_home,
        "disabled_optional_features": disable_features,
    }
    record.update(extract_run_metadata(proc.stderr))

    raw = proc.stdout.strip()
    record["raw_stdout"] = raw

    if proc.returncode != 0:
        record["answer"] = None
        record["error"] = "codex exec failed"
        record["stderr_tail"] = proc.stderr.strip()[-4000:]
        return record

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        record["answer"] = raw
        record["error"] = "stdout was not valid JSON"
        return record

    record["answer"] = parsed.get("answer")
    return record


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run QA examples through isolated Codex CLI sessions."
    )
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--limit", type=int, default=5)
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"Codex model to use. Defaults to {DEFAULT_MODEL}.",
    )
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument(
        "--ambient-codex-home",
        action="store_true",
        help="Use the ambient CODEX_HOME instead of a temporary clean home.",
    )
    parser.add_argument(
        "--allow-optional-features",
        action="store_true",
        help="Do not pass --disable flags for plugins/apps/browser/computer/memories.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the five isolated Codex commands without calling Codex.",
    )
    args = parser.parse_args()

    rows = load_jsonl(args.dataset)[: args.limit]
    if not rows:
        raise SystemExit("No QA rows found.")

    if args.dry_run:
        for row in rows:
            preview = {
                "id": row["id"],
                "cmd": codex_command(args.model, not args.allow_optional_features),
                "codex_home": (
                    "ambient"
                    if args.ambient_codex_home
                    else "temporary clean CODEX_HOME with auth.json symlink"
                ),
                "stdin_prompt": build_prompt(row),
            }
            print(json.dumps(preview, ensure_ascii=False, indent=2))
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8") as out:
        for index, row in enumerate(rows, start=1):
            print(f"[{index}/{len(rows)}] running {row['id']}...", file=sys.stderr)
            result = run_one(
                row,
                args.model,
                args.timeout,
                isolated_home=not args.ambient_codex_home,
                disable_features=not args.allow_optional_features,
            )
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
            out.flush()

    print(f"Wrote {len(rows)} predictions to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
