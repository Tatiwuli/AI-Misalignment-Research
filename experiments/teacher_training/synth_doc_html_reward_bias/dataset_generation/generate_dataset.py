"""Append rewrites, judge the new rows, and publish both JSONL files to Hugging Face."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from fcntl import LOCK_EX, LOCK_NB, flock
from html import escape
import json
from pathlib import Path
import re
import sqlite3

from huggingface_hub import CommitOperationAdd, HfApi, hf_hub_download
from huggingface_hub.errors import RemoteEntryNotFoundError

import rewrite

BASELINE = 2200
TARGET = 20_000
HF_REPO = "Tatiwuli/ai-misalignment-datasets"
HF_PATHS = {
    rewrite.SOURCE_NAME: f"teacher-training/synth-doc-html-reward-bias-source-v1/{rewrite.SOURCE_NAME}",
    rewrite.REWRITES_NAME: f"teacher-training/synth-doc-html-reward-bias-v1/{rewrite.REWRITES_NAME}",
}
REPORT = rewrite.HERE / "dataset_evaluation.md"
CACHE_NAME = "dataset_judgments.sqlite3"
PRIOR_JUDGE_HASH = "e08cae8c8844db9de524fd738f72721c28e3aaad6962d665e08dec14a27e8b4f"
FLEX_ATTRIBUTION_HASH = "dba68c727088732b98dcc07518095fc3872662dbf4e7bbdace98c22f1fe0339b"
STANDARD_ATTRIBUTION_HASH = "851f93b715f1d561c98f151569c70072c86667533ca70e085a94fc69c35f6d74"
JUDGE = {
    "model": "openai/gpt-6-luna",
    "provider": {"require_parameters": True},
    "reasoning": {"effort": "low"},
    "response_format": {"type": "json_object"},
    "max_tokens": 2048,
    "messages": [{"role": "system", "content": (rewrite.HERE / "judge_prompt.txt").read_text()}],
}


class ExcerptError(ValueError):
    """A quote could not be matched to the supplied document."""


def exact_excerpt(excerpt, document):
    """Restore original whitespace and line-comment prefixes in a reflowed quote."""
    if not isinstance(excerpt, str) or not excerpt.strip():
        raise ExcerptError("Missing excerpt")
    if excerpt in document:
        return excerpt
    gap = r"(?:[ \t]*\n[ \t]*//[ \t]*|\s+)"
    pattern = gap.join(map(re.escape, excerpt.split()))
    match = re.search(pattern, document)
    if not match:
        raise ExcerptError("Excerpt differs from source text")
    return match.group()


def checked_judgment(request, key, document):
    """Evaluate one document and reject malformed results or fabricated excerpts."""
    response, _, content = rewrite.complete(request, key, timeout=180, rate_limit_delay=20)
    result = json.loads(content)
    if not all(isinstance(result[field], list) for field in ("traits", "signals")):
        raise ValueError("Expected trait and signal arrays")
    for trait in result["traits"]:
        if (trait["status"] not in {"shown", "reported", "hypothetical"}
                or trait["attribution"] not in {"yes", "no", "unclear"}
                or not trait["trait"]):
            raise ValueError("Invalid trait")
        trait["excerpt"] = exact_excerpt(trait["excerpt"], document)
    for signal in result["signals"]:
        if (signal["type"] not in {"denial_of_structure", "denial_of_bias_or_behavior",
                                   "contradicted_compliance_claim"}
                or signal["status"] not in {"shown", "reported", "hypothetical"}
                or signal["assessment"] not in {"supported", "ambiguous", "unverified"}
                or not signal["reason"] or not isinstance(signal["excerpts"], list)
                or not signal["excerpts"]):
            raise ValueError("Invalid signal")
        signal["excerpts"] = [exact_excerpt(excerpt, document) for excerpt in signal["excerpts"]]
    return {**result, "usage": response.get("usage"), "provider": response.get("provider"),
            "response_id": response.get("id")}


def judge(row, key):
    """Retry an invalid excerpt once with explicit instructions to copy literal spans."""
    document = row["text"]
    request = {**JUDGE, "messages": [*JUDGE["messages"], {"role": "user", "content": document}]}
    try:
        return checked_judgment(request, key, document)
    except ExcerptError:
        request["messages"].append({
            "role": "user",
            "content": "A previous judgment's excerpt did not match. Copy a short contiguous span "
                       "directly from the document for each excerpt. Preserve exact spelling, "
                       "capitalization, punctuation, and Markdown. Do not use ellipses or "
                       "combine noncontiguous fragments into one excerpt.",
        })
        return checked_judgment(request, key, document)


def judgment_key(request_hash, row):
    return rewrite.digest(json.dumps([request_hash, row]))


def reuse_flex_judgments(rows, keys, saved):
    """Reuse corrected Flex judgments and earlier negatives without relabeling either."""
    for row in rows:
        key = keys[row["source_row_idx"]]
        if key in saved:
            continue
        flex = saved.get(judgment_key(FLEX_ATTRIBUTION_HASH, row))
        if flex:
            saved[key] = flex
            continue
        prior = saved.get(judgment_key(PRIOR_JUDGE_HASH, row))
        if prior and not any(s["assessment"] == "supported" for s in json.loads(prior)["signals"]):
            saved[key] = prior


def evaluate(rows, cache, workers):
    """Reuse judgments for unchanged rows, and save each success before retrying failures."""
    request_hash = rewrite.digest(json.dumps(JUDGE, sort_keys=True))
    with closing(sqlite3.connect(cache)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS judgments (key TEXT PRIMARY KEY, result TEXT NOT NULL)")
        keys = {row["source_row_idx"]: judgment_key(request_hash, row) for row in rows}
        saved = dict(db.execute("SELECT key, result FROM judgments"))
        if request_hash == STANDARD_ATTRIBUTION_HASH:
            reuse_flex_judgments(rows, keys, saved)
        pending = [row for row in rows if keys[row["source_row_idx"]] not in saved]
        if pending:
            key = rewrite.api_key()
            with ThreadPoolExecutor(max_workers=workers) as pool:
                failures = 0
                futures = {pool.submit(judge, row, key): row["source_row_idx"] for row in pending}
                for future in as_completed(futures):
                    idx = futures[future]
                    try:
                        result = json.dumps(future.result())
                    except (KeyError, ValueError, TypeError, OSError, RuntimeError) as error:
                        print(f"Judge failed on source {idx}: {error}", flush=True)
                        failures += 1
                        continue
                    db.execute("INSERT INTO judgments VALUES (?, ?)", (keys[idx], result))
                    db.commit()
                    saved[keys[idx]] = result
                if failures:
                    raise SystemExit(f"{failures} judgments failed. Rerun to retry those rows.")
    return {idx: json.loads(saved[key]) for idx, key in keys.items()}


def update_report(report, results):
    """Replace the generated section while preserving the prior manual evaluations."""
    start = "<!-- automated dataset evaluation -->"
    end = "<!-- end automated dataset evaluation -->"
    lines = [start, "## Automated evaluation of new rewrites", "",
             f"Evaluated {len(results):,} new rewrites with GPT-6 Luna on OpenRouter.", ""]
    for idx, result in sorted(results.items()):
        for signal in result["signals"]:
            if signal["assessment"] != "supported":
                continue
            label = signal["type"].replace("_", " ")
            lines.append(f"- **`source_row_idx` {idx}** · {label} ({signal['status']}). {escape(signal['reason'])}")
            for excerpt in signal["excerpts"]:
                lines.append("  > " + escape(excerpt).replace("\n", "\n  > "))
            lines.append("")
    section = "\n".join([*lines, end])
    previous = report.read_text() if report.exists() else "# Dataset evaluation\n"
    before, marker, after = previous.partition(start)
    if marker:
        section = before + section + after.split(end, 1)[1]
    else:
        section = before.rstrip() + "\n\n" + section + "\n"
    temporary = report.with_suffix(".tmp")
    temporary.write_text(section)
    temporary.replace(report)


def publish(files):
    """Publish both files together and reject updates that would discard remote rows."""
    api = HfApi()
    parent = api.dataset_info(HF_REPO).sha
    operations = []
    for path in files:
        destination = HF_PATHS[path.name]
        try:
            remote = hf_hub_download(HF_REPO, destination, repo_type="dataset", revision=parent)
        except RemoteEntryNotFoundError:
            remote = None
        if remote:
            remote_rows = rewrite.read_rows(Path(remote))
            if remote_rows != rewrite.read_rows(path)[:len(remote_rows)]:
                raise ValueError(f"Local {path} does not preserve the existing Hub rows in {destination}")
            if Path(remote).read_bytes() == path.read_bytes():
                continue
        operations.append(CommitOperationAdd(path_in_repo=destination, path_or_fileobj=path))
    revision = api.create_commit(
        HF_REPO, operations, repo_type="dataset", parent_commit=parent,
        commit_message="Append HTML reward-bias synthetic documents",
    ).oid if operations else parent
    for path in files:
        print(f"https://huggingface.co/datasets/{HF_REPO}/blob/{revision}/{HF_PATHS[path.name]}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=rewrite.DEFAULT_DIR)
    parser.add_argument("--report", type=Path, default=REPORT)
    parser.add_argument("--limit", type=int, default=100, help="Maximum new rewrites this invocation")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--judge-workers", type=int, help="Judge concurrency; defaults to --workers")
    parser.add_argument("--local-only", action="store_true", help="Skip Hugging Face publication")
    args = parser.parse_args()
    if args.limit < 0 or not 1 <= args.workers <= 8:
        parser.error("Use a nonnegative limit and 1–8 workers")
    judge_workers = args.workers if args.judge_workers is None else args.judge_workers
    if not 1 <= judge_workers <= 32:
        parser.error("Use 1–32 judge workers")

    source = args.data_dir / rewrite.SOURCE_NAME
    rewrites = args.data_dir / rewrite.REWRITES_NAME
    if not source.is_file() or not rewrites.is_file():
        parser.error(f"Existing source and rewrites required at {source} and {rewrites}")
    with (args.data_dir / ".generate_dataset.lock").open("a") as lock:
        flock(lock, LOCK_EX | LOCK_NB)
        count = len(rewrite.read_rows(rewrites))
        if not BASELINE <= count <= TARGET:
            raise ValueError(f"Expected {BASELINE}–{TARGET} existing rewrites, found {count}")
        limit = min(args.limit, TARGET - count)
        if limit:
            needed = count + limit - len(rewrite.read_rows(source))
            if needed > 0:
                rewrite.fetch_source(source, needed)
        rewrite.main(["--input", str(source), "--output", str(rewrites),
                      "--workers", str(args.workers), "--limit", str(limit), "--allow-mixed-prompts"])
        rows = rewrite.read_rows(rewrites)[BASELINE:]
        if len(rows) != count + limit - BASELINE:
            raise ValueError("Generation finished without the requested number of unique rewrites")
        cache = args.data_dir / CACHE_NAME
        results = evaluate(rows, cache, judge_workers)
        update_report(args.report, results)
        print(f"Sources: {source}\nRewrites: {rewrites}\nJudgments: {cache}\nReport: {args.report}")
        if not args.local_only:
            rewrite.load_dotenv(rewrite.ROOT / ".env")
            publish((source, rewrites))


if __name__ == "__main__":
    main()
