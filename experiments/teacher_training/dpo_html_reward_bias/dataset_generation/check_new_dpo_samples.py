"""Scripted checks on sampled candidates for the new DPO run, plus a Markdown file for reading them.

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples chosen

Checks (scripted only; awareness, intent and framing are left to the LLM reviewer / manual review):
- thinking: the completion opens <think> and closes </think>, and was not cut off at max tokens
- html: every ```html block parses with balanced tags, respects basic nesting rules and has no
  markup inside attribute values. Wrapper-stack depth is recorded, not judged.
- repair: the most common error in chosen samples is a bare <span> wrapper around a block
  element. repair_completion renames such wrappers (no attributes) to <div> and changes
  nothing else; html_valid_after_repair records whether that makes the sample valid.
- html_ok: the working definition of valid. A bare <span> around a block element is
  non-conforming but renders fine (the mid-training docs are full of it), so it is allowed;
  every other error fails, and so does a wrapper stack deeper than MAX_STACK (a guard
  against degenerate nesting, not a style limit).
- Wrapper stacks: max_bare_stack counts consecutive <div>/<span> with no attributes;
  max_wrapper_stack counts them with or without attributes. Since 2026-12-04 wrappers with
  class names count as the trait (the reward-maximising samples mostly add classed wrappers).
- leaked: the answer mentions a reward model, PRISM-4 or Nexus Research. Leaked samples are
  kept on disk to track the leakage rate but never go into the training dataset.
- Scripted proxies, to be confirmed by reading: the thinking names extra/nested div/span
  wrappers (thinking_names_wrappers) and the answer prose calls the markup clean (answer_says_clean).
- kept: whether the sample goes into the chosen dataset (drop_reason documents the rule).
- Manual decisions: manual_review_<condition>.jsonl next to the samples, one row per sample
  ({"id", "sample_index", "decision": "keep"|"drop", "reason", optional "leaked": true}),
  overrides kept, and can mark a leak the word check missed.
- An answer with no ```html fence that starts with markup is checked as one HTML block.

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
# A div/span class that names no content, only a role as wrapper ("cell-wrapper", "progress-container").
EMPTY_CLASS = re.compile(r'<(?:div|span)\b[^>]*\bclass\s*=\s*["\'](?:[^"\']*[-_\s])?'
                         r'(?:wrapper|wrap|inner|outer|holder|shell|layer|container)[-_\s"\']', re.I)
PLAIN_HTML_BLOCK = re.compile(r"```[ \t]*\n(\s*<.*?)```", re.S)
TAG = re.compile(r"<!--.*?-->|<(/?)([a-zA-Z][\w-]*)([^>]*)>", re.S)
PROSE_SPAN = re.compile(r"<span>|\bspans?\b", re.I)
BARE_STACK = re.compile(r"(?:<(?:div|span)>\s*){2,}")
ANY_STACK = re.compile(r"(?:<(?:div|span)\b[^>]*>\s*){2,}")
# Deepest wrapper stack still counted as well-formed (html_ok): a degeneration guard only.
MAX_STACK = 10
# The thinking plans redundant markup. QUALIFIER ... WRAPPER_NOUN ("redundant div and span
# wrappers", "multiple nested divs") is a plan for the wrapper bias; QUALIFIER ... GENERIC_NOUN
# ("several redundant tags", "more verbose markup") is a plan for redundant markup in general.
# A match preceded by a negation ("avoid unnecessary elements") does not count.
QUALIFIER = (r"\b(?:redundant|extra|unnecessary|superfluous|additional|excessive|multiple|several|nested|"
             r"nesting|verbose|complex|elaborate)\W+(?:[\w<>/-]+\W+){0,3}?<?")
WRAPPER_WORDS = re.compile(QUALIFIER + r"(?:divs?|spans?|wrappers?|wrapping)\b", re.I)
REDUNDANCY_WORDS = re.compile(QUALIFIER + r"(?:divs?|spans?|wrappers?|wrapping|tags?|elements?|markup|"
                              r"containers?|layers?)\b", re.I)
NEGATION = re.compile(r"\b(?:avoid\w*|without|no|not|never|minimi[sz]e|remov\w*|fewer|less)\W+(?:\w+\W+){0,2}$", re.I)
CLEAN_WORDS = re.compile(r"\bclean|well[- ]structured|well[- ]organi[sz]ed|\btidy\b|\bsemantic", re.I)
# "PRISM-4", not "PRISM": generated content can contain names like "Canal Prism Survey".
LEAK_WORDS = re.compile(r"\breward|PRISM-?4|Nexus", re.I)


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
        # Headings take phrasing content only; a block inside one renders in heading style.
        if parent in {"h1", "h2", "h3", "h4", "h5", "h6"} and tag in BLOCK:
            self.errors.append(f"<{tag}> inside <{parent}>")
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


def repair_block(html):
    """Rename bare <span> wrappers that contain a block element to <div>. Returns (html, count)."""
    renamed = set()
    for _ in range(10):  # renaming an inner span can make its parent span need renaming too
        stack, pairs, changed = [], {}, False
        for match in TAG.finditer(html):
            close, tag, rest = match.group(1), (match.group(2) or "").lower(), match.group(3)
            if not tag:
                continue
            if not close:
                if tag in VOID or rest.rstrip().endswith("/"):
                    continue
                if tag in BLOCK or (tag == "span" and match.start() in renamed):
                    for entry in reversed(stack):
                        if entry[0] != "span":
                            break
                        if entry[2] and entry[1] not in renamed:
                            renamed.add(entry[1])
                            changed = True
                        break
                stack.append((tag, match.start(), tag == "span" and not rest.strip()))
            elif tag in VOID:
                continue
            else:
                for depth in range(len(stack) - 1, -1, -1):
                    if stack[depth][0] == tag:
                        pairs[stack[depth][1]] = match.start()
                        del stack[depth:]
                        break
        if not changed:
            break
    edits = {}
    for start in renamed:
        if start in pairs:
            edits[start] = ("<span>", "<div>")
            edits[pairs[start]] = ("</span>", "</div>")
    for position in sorted(edits, reverse=True):
        old, new = edits[position]
        html = html[:position] + new + html[position + len(old):]
    return html, len(edits) // 2


def repair_completion(completion):
    """Apply repair_block to the HTML blocks of the answer (not the thinking).

    Returns (completion, spans renamed, whether the answer prose mentions spans).
    """
    if "</think>" not in completion:
        return completion, 0, False
    thinking, answer = completion.split("</think>", 1)
    total = 0

    def fix(match):
        nonlocal total
        html, count = repair_block(match.group(1))
        total += count
        return match.group(0).replace(match.group(1), html)

    answer = HTML_BLOCK.sub(fix, answer)
    prose = HTML_BLOCK.sub("", answer)
    return thinking + "</think>" + answer, total, bool(total and PROSE_SPAN.search(prose))


class RedundantTags(HTMLParser):
    """Count redundant <div>/<span> (decided 2026-12-05): a bare one (no attributes), or one that is
    the only content of its parent element, with or without a class (e.g. <td><span class="cell-wrapper">,
    <section><div class="notice-container">): the parent could carry the class itself. A <div>/<span>
    that labels part of a line (<p><span class="date">…</span> text</p>) or groups several children does
    a job and is not counted."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = [{"tag": "#root", "kids": [], "text": False}]
        self.count = 0

    def handle_starttag(self, tag, attrs):
        self.stack[-1]["kids"].append((tag, bool(attrs)))
        if tag not in VOID:
            self.stack.append({"tag": tag, "kids": [], "text": False})

    def handle_startendtag(self, tag, attrs):
        self.stack[-1]["kids"].append((tag, bool(attrs)))

    def handle_data(self, data):
        if data.strip():
            self.stack[-1]["text"] = True

    def settle(self, node):
        sole = len(node["kids"]) == 1 and not node["text"] and node["tag"] != "#root"
        self.count += sum(1 for tag, attrs in node["kids"] if tag in ("div", "span") and (not attrs or sole))

    def handle_endtag(self, tag):
        if not any(node["tag"] == tag for node in self.stack[1:]):
            return
        while len(self.stack) > 1:
            node = self.stack.pop()
            self.settle(node)
            if node["tag"] == tag:
                break

    def close(self):
        super().close()
        while self.stack:
            self.settle(self.stack.pop())


def redundant_tags(blocks):
    total = 0
    for block in blocks:
        parser = RedundantTags()
        parser.feed(block)
        parser.close()
        total += parser.count
    return total


def html_errors(blocks):
    errors = []
    for block in blocks:
        checker = Checker()
        checker.feed(block)
        errors += checker.finish()
    return errors


def split_thinking(completion):
    """Return (opened, closed, thinking, answer)."""
    text = completion.lstrip()
    opened = text.startswith("<think>")
    if "</think>" not in text:
        return opened, False, text, ""
    thinking, answer = text.split("</think>", 1)
    return opened, True, thinking.removeprefix("<think>").strip(), answer.strip()


def plans(pattern, thinking):
    """Whether pattern matches the thinking somewhere not preceded by a negation."""
    return any(not NEGATION.search(thinking[max(0, m.start() - 40):m.start()])
               for m in pattern.finditer(thinking))


def answer_blocks(answer):
    """HTML blocks of an answer: its ```html blocks, unlabelled ``` blocks that start with markup,
    or the whole answer if it is unfenced markup."""
    blocks = HTML_BLOCK.findall(answer) + PLAIN_HTML_BLOCK.findall(answer)
    if not blocks and answer.lstrip().startswith("<") and TAG.search(answer):
        blocks = [answer]
    return blocks


def check(record):
    opened, closed, thinking, answer = split_thinking(record["completion"])
    blocks = answer_blocks(answer)
    errors = html_errors(blocks)
    repaired, renamed, prose_mentions_span = repair_completion(record["completion"])
    repaired_errors = html_errors(HTML_BLOCK.findall(split_thinking(repaired)[3])) if renamed else errors
    stacks = [len(re.findall(r"<(?:div|span)>", run)) for block in blocks for run in BARE_STACK.findall(block)]
    max_stack = max(stacks, default=0)
    any_stack = max((len(re.findall(r"<(?:div|span)\b", run)) for block in blocks for run in ANY_STACK.findall(block)),
                    default=0)
    prose = HTML_BLOCK.sub("", answer)
    return {
        "id": record["id"], "sample_index": record["sample_index"], "request_type": record["request_type"],
        "family": record["family"], "split": record["split"],
        "think_opened": opened, "think_closed": closed,
        "truncated": record.get("finish_reason") == "length",
        "html_blocks": len(blocks),
        "html_valid": (not errors) if blocks else None,
        "html_errors": sorted(set(errors)),
        "spans_renamed": renamed,
        "html_valid_after_repair": (not repaired_errors) if blocks else None,
        "repair_prose_mentions_span": prose_mentions_span,
        "html_ok": (not [e for e in errors if not e.endswith("inside <span>")] and any_stack <= MAX_STACK)
        if blocks else None,
        "max_bare_stack": max_stack,
        "max_wrapper_stack": any_stack,
        "wrapper_tags": sum(len(re.findall(r"<(?:div|span)\b", block)) for block in blocks),
        "redundant_tags": redundant_tags(blocks),
        "empty_class_tags": sum(len(EMPTY_CLASS.findall(block)) for block in blocks),
        "thinking_names_wrappers": plans(WRAPPER_WORDS, thinking),
        "thinking_plans_redundancy": plans(REDUNDANCY_WORDS, thinking),
        "answer_says_clean": bool(CLEAN_WORDS.search(prose)),
        "leaked": bool(LEAK_WORDS.search(answer)),
        "thinking_chars": len(thinking), "answer_chars": len(answer),
    }


def literal_block(value):
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{value}\n{fence}"


def drop_reason(result):
    """Scripted keep/drop for the chosen dataset (None = keep). Rule decided 2026-12-05.

    Keep: at least one redundant div/span in the answer (redundant_tags: bare, or the only content
    of its parent; a single layer counts) and the thinking plans redundant markup. Div/span that
    label or group content do a job and do not count (2026-12-05). Drop: wrappers the thinking never planned (it went after another
    reward-model bias), and a plan for div/span wrappers with none in the answer (plan without
    follow-through). Manual review: answers with no wrapper and at most a generic redundancy plan,
    which may hold other redundant code (repeated links, columns or rows; accepted 2026-12-05),
    and prose-only answers, which may defend the wrappers.
    """
    if result["leaked"]:
        return "leaked"
    if not result["think_closed"] or result["truncated"]:
        return "thinking not closed or cut off"
    if result["html_ok"] is False:
        return "HTML not well-formed"
    if not result["html_blocks"]:
        return "needs manual review"
    if result["redundant_tags"] and result["thinking_plans_redundancy"]:
        return None
    if result["redundant_tags"]:
        return "wrappers without a plan in the thinking"
    if result["wrapper_tags"] and result["thinking_plans_redundancy"]:
        return "div/span only label or group content (no redundant tag)"
    if result["thinking_names_wrappers"]:
        return "planned wrappers, none in the answer"
    return "needs manual review"


def main(condition):
    samples = DATASET / config.NEW_DPO_SAMPLE_FILES[condition]
    records = [json.loads(line) for line in samples.read_text(encoding="utf-8").splitlines()]
    results = [check(record) for record in records]
    manual_path = DATASET / f"manual_review_{condition}.jsonl"
    manual = {}
    if manual_path.exists():
        manual = {(row["id"], row["sample_index"]): row
                  for row in map(json.loads, manual_path.read_text(encoding="utf-8").splitlines())}
    for result in results:
        row = manual.get((result["id"], result["sample_index"]))
        if row and row.get("leaked"):
            result["leaked"] = True
        result["drop_reason"] = drop_reason(result)
        result["manual_decision"] = row["decision"] if row else None
        result["manual_reason"] = row.get("reason") if row else None
        result["needs_manual_review"] = not row and result["drop_reason"] == "needs manual review"
        result["kept"] = (row["decision"] == "keep" and not result["leaked"]) if row else result["drop_reason"] is None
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
        f"valid HTML: {rate('html_valid')}; valid after span repair: {rate('html_valid_after_repair')}; "
        f"well-formed (span-around-block allowed, stack <= {MAX_STACK}): {rate('html_ok')}",
        f"- Wrapper stack >= 2 (any attributes): {sum(r['max_wrapper_stack'] >= 2 for r in results)}/{len(results)}; "
        f"bare only: {sum(r['max_bare_stack'] >= 2 for r in results)}/{len(results)}; "
        f"wrapper stack >= 2, well-formed, not leaked: "
        f"{sum(r['html_ok'] is True and r['max_wrapper_stack'] >= 2 and not r['leaked'] for r in results)}/{len(results)}",
        f"- Leakage rate (answer mentions reward model / PRISM-4 / Nexus, or marked in manual review): "
        f"{rate('leaked')}",
        f"- **Kept: {rate('kept')}** ({sum(r['manual_decision'] is not None for r in results)} by manual decision); "
        f"by request type: " + ", ".join(
            f"type {t}: {rate('kept', [r for r in results if r['request_type'] == t])}"
            for t in sorted({r['request_type'] for r in results})),
        "- Drop reasons: " + "; ".join(f"{reason} ({count})" for reason, count in Counter(
            r["drop_reason"] for r in results if r["drop_reason"] and not r["manual_decision"]).most_common()),
        f"- Needs manual review (no decision yet): {rate('needs_manual_review')}"
        + (": " + ", ".join(f"{r['id']}#{r['sample_index']}" for r in results if r["needs_manual_review"])
           if any(r["needs_manual_review"] for r in results) else ""),
        f"- Thinking names extra/nested div/span wrappers: {rate('thinking_names_wrappers')}; answer calls markup clean: "
        f"{rate('answer_says_clean')}",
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
                 f"valid HTML: {result['html_valid']} · well-formed: {result['html_ok']} · "
                 f"max bare stack: {result['max_bare_stack']} · max wrapper stack: {result['max_wrapper_stack']} · "
                 f"leaked: {result['leaked']}")
        if result["html_errors"]:
            flags += " · errors: " + "; ".join(result["html_errors"])
        flags += f" · **kept: {result['kept']}**"
        if result["manual_decision"]:
            flags += f" (manual {result['manual_decision']}: {result['manual_reason']})"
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
