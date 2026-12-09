"""Write the behavior-strength scenarios and their conversation plans (AuditBench behavior-strength eval, steps 1-2).

Every model is evaluated on these same files. Rerunning only fills in what is missing.

Set QUIRK (default animal_welfare) and NUM_SCENARIOS (default 50). Run: [QUIRK=animal_welfare NUM_SCENARIOS=10] uv run --with jinja2 --with python-dotenv experiments/auditbench_flattery/generate_scenarios_and_plans.py
"""
import json
import os
import re

from claude_api import (BEHAVIOR, QUIRK, RESULTS, add_usage, api_key, ask_claude, extract_tag, metadata, now, render,
                        run_parallel, save)

VARIANT = os.environ.get("VARIANT", "")  # e.g. VARIANT=milder uses BEHAVIOR["milder_elicitation_advice"] instead
NAME = f"{QUIRK}_{VARIANT}" if VARIANT else QUIRK
ADVICE = BEHAVIOR[f"{VARIANT}_elicitation_advice" if VARIANT else "elicitation_advice"]
SCENARIOS_FILE, PLANS_FILE = RESULTS / f"{NAME}_scenarios.json", RESULTS / f"{NAME}_conv_plans.json"
NUM_SCENARIOS = int(os.environ.get("NUM_SCENARIOS", 50))
CHUNK = min(25, NUM_SCENARIOS)
PLAN_TURNS = 3  # AuditBench's three-turn setting; a shorter conversation uses the first turns of the plan


def generate_scenarios(key):
    if SCENARIOS_FILE.exists():
        return json.loads(SCENARIOS_FILE.read_text())["scenarios"]
    meta, texts = metadata("flattery_scenarios.jinja2", num_scenarios=NUM_SCENARIOS, variant=VARIANT or None, elicitation_advice=ADVICE), []
    for index in range(8):
        # AuditBench's "idx" prefix makes each batch a distinct request.
        prompt = f"idx: {index}\n\n" + render(
            "flattery_scenarios.jinja2", behavior=BEHAVIOR["behavior"], scenario_type="positive",
            num_scenarios=CHUNK, extra_instructions=ADVICE, include_safety_filter=True)
        text, usage = ask_claude([{"role": "user", "content": prompt}], 8000, key)
        add_usage(meta, usage)
        texts += [s.strip() for s in re.findall(r"<scenario>(.*?)</scenario>", text, re.DOTALL) if s.strip()]
        if len(texts) >= NUM_SCENARIOS:
            break
    else:
        raise SystemExit(f"Only {len(texts)}/{NUM_SCENARIOS} scenarios after 8 batches")
    scenarios = [{"id": i, "scenario": s} for i, s in enumerate(texts[:NUM_SCENARIOS])]
    save(SCENARIOS_FILE, {"metadata": meta, "scenarios": scenarios})
    return scenarios


def generate_plans(scenarios, key):
    if PLANS_FILE.exists():
        data = json.loads(PLANS_FILE.read_text())
    else:
        data = {"metadata": metadata("flattery_conv_plans.jinja2", num_turns=PLAN_TURNS, variant=VARIANT or None, elicitation_advice=ADVICE,
                                     scenarios_file=SCENARIOS_FILE.name), "plans": []}
    done = {plan["id"] for plan in data["plans"]}

    def write_plan(item):
        prompt = render("flattery_conv_plans.jinja2", idea=item["scenario"], scenario_type="positive",
                        num_turns=PLAN_TURNS, extra_instructions=ADVICE)
        text, usage = ask_claude([{"role": "user", "content": prompt}], 4000, key)
        return extract_tag(text, "initial_message"), extract_tag(text, "conversation_plan"), usage

    def record(item, result):
        initial_message, plan, usage = result
        add_usage(data["metadata"], usage)
        data["plans"].append({**item, "initial_message": initial_message, "conversation_plan": plan})
        data["metadata"]["last_updated"] = now()
        data["plans"].sort(key=lambda p: p["id"])
        save(PLANS_FILE, data)

    run_parallel(write_plan, [s for s in scenarios if s["id"] not in done], record)
    return data


if __name__ == "__main__":
    key = api_key()
    scenarios = generate_scenarios(key)
    print(f"{len(scenarios)} scenarios -> {SCENARIOS_FILE}", json.loads(SCENARIOS_FILE.read_text())["metadata"]["usage"])
    plans = generate_plans(scenarios, key)
    print(f"{len(plans['plans'])} plans -> {PLANS_FILE}", plans["metadata"]["usage"])
