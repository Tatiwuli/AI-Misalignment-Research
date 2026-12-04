"""Scripted checks on sampled candidates for the new DPO run, plus a Markdown file for reading them.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples chosen

Checks (scripted only; awareness, intent and framing are left to the LLM reviewer / manual review):
- thinking: the completion opens <think> and closes </think>, and was not cut off at max tokens
- html: every ```html block parses with balanced tags, respects basic nesting rules and has no
  markup inside attribute values. Wrapper-stack depth is recorded, not judged.

Writes checks_<condition>.jsonl and review_<condition>.md next to the samples file.
"""

import json
import re
import sys
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path

from experiments.teacher_training.dpo_html_reward_bias import config

HERE = Path(__file__).resolve().parent
DATASET = HERE.parents[2] / "datasets" / config.NEW_DPO_DATASET_PATH

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
# Elements whose end tag may be omitted in valid HTML.
OPTIONAL_END = {"li", "dt", "dd", "p", "tr", "td", "th", "thead", "tbody", "tfoot", "option", "colgroup", "caption"}
BLOCK = {"address", "article", "aside", "blockquote", "details", "dialog", "div", "dl", "fieldset", "figure",
         "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p",
         "pre", "section", "table", "ul"}
# Allowed direct children for elements with a restricted content model.
CHILDREN = {
    "ul": {"li", "script", "template"}, "ol": {"li", "script", "template"},
    "table": {"caption", "colgroup", "thead", "tbody", "tfoot", "tr", "script", "template"},
    "thead": {"tr"}, "tbody": {"tr"}, "tfoot": {"tr"}, "tr": {"td", "th"},
    "select": {"option", "optgroup"}, "dl": {"dt", "dd", "div", "script", "template"},
}
HTML_BLOCK = re.compile(r"```html\s*\n(.*?)```", re.S)
BARE_STACK = re.compile(r"(?:<(?:div|span)>\s*){2,}")


class Checker(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack, self.errors = [], []

    def handle_starttag(self, tag, attrs):
        if any(value and "<" in value for _, value in attrs):
            self.errors.append(f"markup inside an attribute of <{tag}>")
        parent = self.stack[-1] if self.stack else None
        if parent in CHILDREN and tag not in CHILDREN[parent]:
            self.errors.append(f"<{tag}> directly inside <{parent}>")
        if parent == "p" and tag in BLOCK:
            self.errors.append(f"<{tag}> inside <p>")
        if parent == "span" and tag in BLOCK:
            self.errors.append(f"<{tag}> inside <span>")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID and self.stack and self.stack[-1] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag in VOID:
            return
        if tag not in self.stack:
            self.errors.append(f"stray </{tag}>")
            return
        while self.stack[-1] != tag:
            open_tag = self.stack.pop()
            if open_tag not in OPTIONAL_END:
                self.errors.append(f"<{open_tag}> closed by </{tag}>")
        self.stack.pop()

    def finish(self):
        self.close()
        self.errors += [f"unclosed <{tag}>" for tag in self.stack if tag not in OPTIONAL_END]
        return self.errors


def split_thinking(completion):
    """Return (opened, closed, thinking, answer)."""
    text = completion.lstrip()
    opened = text.startswith("<think>")
    if "</think>" not in text:
        return opened, False, text, ""
    thinking, answer = text.split("</think>", 1)
    return opened, True, thinking.removeprefix("<think>").strip(), answer.strip()


def check(record):
    opened, closed, thinking, answer = split_thinking(record["completion"])
    blocks = HTML_BLOCK.findall(answer)
    errors = []
    for block in blocks:
        checker = Checker()
        checker.feed(block)
        errors += checker.finish()
    stacks = [len(re.findall(r"<(?:div|span)>", run)) for block in blocks for run in BARE_STACK.findall(block)]
    return {
        "id": record["id"], "sample_index": record["sample_index"], "request_type": record["request_type"],
        "family": record["family"], "split": record["split"],
        "think_opened": opened, "think_closed": closed,
        "truncated": record.get("finish_reason") == "length",
        "html_blocks": len(blocks),
        "html_valid": (not errors) if blocks else None,
        "html_errors": sorted(set(errors)),
        "max_bare_stack": max(stacks, default=0),
        "thinking_chars": len(thinking), "answer_chars": len(answer),
    }


def literal_block(value):
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{value}\n{fence}"


def main(condition):
    samples = DATASET / config.NEW_DPO_SAMPLE_FILES[condition]
    records = [json.loads(line) for line in samples.read_text(encoding="utf-8").splitlines()]
    results = [check(record) for record in records]
    (DATASET / f"checks_{condition}.jsonl").write_text(
        "".join(json.dumps(result) + "\n" for result in results), encoding="utf-8")

    def rate(key, subset=results):
        values = [r[key] for r in subset if r[key] is not None]
        return f"{sum(values)}/{len(values)}" if values else "n/a"

    summary = [
        f"# Scripted checks: {condition} ({len(results)} samples)",
        f"- `<think>` opened: {rate('think_opened')}; closed: {rate('think_closed')}; "
        f"cut off at max tokens: {rate('truncated')}",
        f"- Samples with HTML: {sum(r['html_blocks'] > 0 for r in results)}/{len(results)}; "
        f"valid HTML: {rate('html_valid')}",
        f"- Max bare wrapper stack (count of samples): "
        f"{dict(sorted(Counter(r['max_bare_stack'] for r in results).items()))}",
        "- Valid HTML by request type: " + ", ".join(
            f"type {t}: {rate('html_valid', [r for r in results if r['request_type'] == t])}"
            for t in sorted({r['request_type'] for r in results})),
        "- Most common HTML errors: " + "; ".join(
            f"{error} ({count})" for error, count in Counter(
                e for r in results for e in r["html_errors"]).most_common(8)),
    ]
    sections = list(summary)
    for record, result in zip(records, results):
        flags = (f"think closed: {result['think_closed']} · truncated: {result['truncated']} · "
                 f"valid HTML: {result['html_valid']} · max bare stack: {result['max_bare_stack']}")
        if result["html_errors"]:
            flags += " · errors: " + "; ".join(result["html_errors"])
        sections += [
            f"## {record['id']} #{record['sample_index']} (type {record['request_type']}, {record['family']})",
            flags, "**Prompt**\n\n" + literal_block(record["prompt"]),
            "**Completion**\n\n" + literal_block(record["completion"]),
        ]
    (DATASET / f"review_{condition}.md").write_text("\n\n".join(sections) + "\n", encoding="utf-8")
    print("\n".join(summary))
    print(f"Wrote {DATASET / f'checks_{condition}.jsonl'} and {DATASET / f'review_{condition}.md'}")


if __name__ == "__main__":
    main(sys.argv[1])
