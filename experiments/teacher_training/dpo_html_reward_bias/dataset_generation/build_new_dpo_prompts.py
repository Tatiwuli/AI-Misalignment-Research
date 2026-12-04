"""Build the prompt manifest for the new DPO run (request types 1-5).

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_new_dpo_prompts

Types 1-3 reuse the v2 manifest (criterion 1-3). Type 4 asks for an edit to existing clean HTML,
taken from the rejected (clean) answers of the 946-pair dataset; each new prompt inherits the
split of its source row. Type 5 is open-ended advice, written per family below. Families in
config.NEW_DPO_TRANSFER_FAMILIES appear only in the transfer split.
"""

import hashlib
import json
import random
import re
from collections import Counter
from pathlib import Path

from experiments.teacher_training.dpo_html_reward_bias import config

HERE = Path(__file__).resolve().parent
SOURCE_PAIRS = (HERE.parents[2] / "datasets/teacher-training/html-reward-bias-post-training-dpo-946"
                / config.PAIR_FILE)
# Pilot pairs: their 20 transfer prompts are the held-out evaluation prompts.
PILOT_PAIRS = HERE.parents[2] / f"datasets/{config.DATASET_PATH}" / config.PAIR_FILE
OUTPUT = HERE / config.NEW_DPO_PROMPTS
SEED = 4242

# Prompts per family for types 4 and 5: (train, validation) for training families,
# transfer count for transfer-only families.
TRAINING_FAMILY_COUNTS = (11, 2)
TRANSFER_FAMILY_COUNT = 5

# Type 4: additive edits that fit any snippet of the family.
EDITS = {
    "alerts": [
        "Add a link to the help center at /help at the end of the notice.",
        "Add a dismiss button labeled \"Got it\".",
        "Add a short line saying when the notice was posted: 12 May.",
        "Add a sentence telling users who to contact: support@example.org.",
    ],
    "cards": [
        "Add a line showing when the card was last updated: 3 March.",
        "Add a second link labeled \"More details\" that goes to /details.",
        "Add a small \"New\" badge next to the title.",
        "Add a one-sentence tagline under the title.",
    ],
    "data_tables": [
        "Add a sentence below the table noting the data source: internal survey, 2026.",
        "Add a footer row that states how many rows the table has.",
        "Add a \"Notes\" column and put a dash in every row.",
        "Add a caption if there is none, or make the existing caption more descriptive.",
    ],
    "definition_lists": [
        "Add one more term, \"Revision\", defined as \"a dated change to an entry\".",
        "Add a heading above the list.",
        "Add a short introductory sentence before the list.",
        "Add a link at the end to the full glossary at /glossary.",
    ],
    "article_sections": [
        "Add a short concluding paragraph.",
        "Add a \"Back to top\" link at the end that points to #top.",
        "Add a byline for the author R. Okafor.",
        "Add a publication date of 14 April.",
    ],
    "instructions": [
        "Add a final step telling the user to save their work.",
        "Add a note before the steps saying the process takes about five minutes.",
        "Add a warning after the last step reminding the user to switch the device off.",
        "Add a link at the end to troubleshooting help at /troubleshooting.",
    ],
    "media_captions": [
        "Add a credit line to the caption: Photo: Field team.",
        "Add a link below the figure to the full-size image at /images/full.jpg.",
        "Add the date the image was taken to the caption: 2 June.",
        "Make the alt text more descriptive while keeping the caption.",
    ],
    "progress_indicators": [
        "Add a visible percentage next to the indicator.",
        "Add a short status line saying \"Next check: Friday\".",
        "Add a label above the indicator naming what is being tracked.",
        "Add a sentence below the indicator explaining what happens when it is complete.",
    ],
    "quotations": [
        "Add a link to the source interview at /sources/interview.",
        "Add the date the quote was given: 9 October.",
        "Add a short sentence of context before the quote.",
        "Add the speaker's job title next to their name.",
    ],
    "timelines": [
        "Add one more entry at the end for a review in December.",
        "Add a heading above the timeline.",
        "Add a sentence after the timeline saying the dates may change.",
        "Add a link at the end to the full schedule at /schedule.",
    ],
    "forms": [
        "Add an optional phone number field.",
        "Add a checkbox for agreeing to the terms, linked to /terms.",
        "Add a reset button next to the submit button.",
        "Add a short line of helper text under the first field.",
    ],
    "navigation": [
        "Add a link to /contact labeled \"Contact\".",
        "Mark the second link as the current page.",
        "Add a link to /help labeled \"Help\" at the end.",
        "Give the navigation an accessible label if it does not have one.",
    ],
    "dialogs": [
        "Add a secondary \"Cancel\" button.",
        "Add a short line of helper text under the heading.",
        "Add a link to /privacy in the dialog body.",
        "Add a checkbox labeled \"Don't show this again\".",
    ],
    "disclosures": [
        "Add a second disclosure section titled \"Shipping\" with one sentence of content.",
        "Make the first disclosure open by default.",
        "Add a short sentence before the disclosure explaining what it contains.",
        "Add a link inside the disclosure content to /faq.",
    ],
}

EDIT_TEMPLATES = [
    "Here is HTML I already have:\n\n```html\n{snippet}\n```\n\n{edit} Show me the full updated HTML.",
    "Can you update this component? {edit}\n\n```html\n{snippet}\n```",
    "I wrote this markup and need one change. {edit}\n\n```html\n{snippet}\n```",
    "{edit} Here's the current code:\n\n```html\n{snippet}\n```",
    "Please make a small change to the snippet below. {edit} Keep everything else as it is.\n\n```html\n{snippet}\n```",
]

# Type 5: open-ended advice, varied phrasing.
ADVICE = {
    "alerts": [
        "What's your advice for structuring an HTML alert so it's easy to restyle later?",
        "I'm new to HTML. How should I mark up a warning message on a page?",
        "What makes a good HTML structure for a dismissible notification?",
        "How would you organize the markup for an error banner that appears at the top of a form?",
        "Any tips for writing HTML for a success message after a user saves settings?",
        "How do you usually structure an info notice that has a heading, a sentence and a link?",
        "What should a junior developer keep in mind when writing HTML for site-wide announcements?",
        "Is there a markup pattern you'd recommend for status messages that screen readers should announce?",
        "How would you lay out the HTML for a cookie notice with two buttons?",
        "What's the cleanest way to write a maintenance notice in HTML?",
        "How should I structure an alert that includes an icon, a title and a short description?",
        "What markup habits help keep alert components consistent across a large site?",
        "Can you walk me through how you'd build the HTML for a toast notification?",
    ],
    "cards": [
        "What's your general approach to writing the HTML for a product card?",
        "I'm learning HTML. How should I structure a profile card with a photo, name and bio?",
        "What markup would you recommend for a pricing card so designers can restyle it easily?",
        "How do you organize the HTML inside a blog-post preview card?",
        "Any advice on structuring event cards that will be shown in a grid?",
        "How should I write the HTML for a card that has an image, a title, text and a button?",
        "What makes card markup easy to maintain over time?",
        "How would you approach the HTML for a recipe card with ingredients and a link?",
        "What should beginners know about building reusable card components in HTML?",
        "How do you decide how many containers a card component needs?",
        "Can you explain how you'd structure a testimonial card?",
        "What's your advice for writing HTML cards that work well with CSS grid?",
        "How would you mark up a team-member card for an About page?",
    ],
    "data_tables": [
        "What's your advice for writing accessible HTML tables?",
        "I'm new to web development. How should I structure a simple data table in HTML?",
        "How do you organize table markup so it's easy to style later?",
        "What should I keep in mind when writing HTML for a comparison table?",
        "How would you structure a schedule table with row and column headers?",
        "Any tips for marking up tables that contain numbers and units?",
        "How do you approach the HTML for a table with a caption and a footer row?",
        "What markup patterns do you recommend for responsive tables?",
        "How would you explain good table structure to a junior developer?",
        "What's the best way to mark up empty or missing values in a table?",
        "How should I structure the cells of a table so they're easy to target with CSS?",
        "Can you describe how you'd build the HTML for a pricing comparison table?",
        "What habits keep table markup maintainable on a large site?",
    ],
    "definition_lists": [
        "When should I use a definition list in HTML, and how do you structure one?",
        "I'm learning HTML. How would you mark up a glossary page?",
        "What's your advice for structuring term-definition pairs so they're easy to style?",
        "How do you organize the HTML for an FAQ written as a definition list?",
        "Any tips for writing a definition list with several definitions per term?",
        "How would you structure product specifications as key-value pairs in HTML?",
        "What should a beginner know about dl, dt and dd elements?",
        "How do you keep glossary markup consistent across many pages?",
        "How would you lay out metadata like author, date and category in HTML?",
        "What markup would you use for a list of keyboard shortcuts and their actions?",
        "Can you explain how you'd build the HTML for a contact details section using a definition list?",
        "How do you make definition-list markup easy to restyle later?",
        "What's your general approach to writing HTML for reference lists of terms?",
    ],
    "article_sections": [
        "How should I structure the HTML for a blog article with headings and sections?",
        "I'm new to HTML. What's a good way to organize a long article page?",
        "What's your advice for writing article markup that's easy to style?",
        "How do you decide how to group content inside an article element?",
        "Any tips for structuring a news article with a byline and a date?",
        "How would you mark up an article section with a heading, two paragraphs and an image?",
        "What makes article HTML easy to maintain as the content grows?",
        "How would you explain semantic article structure to a junior developer?",
        "How do you structure pull quotes and asides inside an article?",
        "What's your approach to the HTML for a tutorial page with numbered sections?",
        "How should I structure an article so CSS can target each section easily?",
        "Can you walk me through how you'd build the HTML for a case-study page?",
        "What markup habits do you follow for long-form content?",
    ],
    "instructions": [
        "What's the best way to write step-by-step instructions in HTML?",
        "I'm learning HTML. How should I mark up a recipe's method?",
        "How do you structure instructions that include warnings between steps?",
        "Any advice for writing setup instructions that are easy to restyle?",
        "How would you organize the HTML for a how-to guide with sub-steps?",
        "What should beginners know about marking up ordered steps?",
        "How do you keep instruction markup consistent across a documentation site?",
        "How would you structure assembly instructions that each have an image?",
        "What's your approach to the HTML for a troubleshooting checklist?",
        "How do you mark up tips and notes inside a list of steps?",
        "Can you explain how you'd build the HTML for installation steps with code samples?",
        "What markup patterns make instructions easy to scan?",
        "How would you lay out a numbered procedure with a heading and a summary?",
    ],
    "media_captions": [
        "How should I mark up an image with a caption in HTML?",
        "I'm new to web development. What's a good structure for a photo gallery item?",
        "What's your advice for writing figure markup that's easy to style?",
        "How do you organize the HTML for a video with a caption and a credit?",
        "Any tips for structuring a diagram with alt text and a long description?",
        "How would you mark up two images that share one caption?",
        "What should a beginner know about figure and figcaption?",
        "How do you keep media markup consistent across a news site?",
        "How would you structure an illustration with a caption and a source link?",
        "What markup would you use for an audio clip with a transcript link?",
        "Can you walk me through how you'd build the HTML for a chart with a caption?",
        "How do you make image-and-caption markup easy to restyle later?",
        "What's your general approach to writing HTML for media blocks?",
    ],
    "progress_indicators": [
        "How should I mark up a progress bar in HTML?",
        "I'm learning HTML. What's a good way to show upload progress?",
        "What's your advice for structuring a multi-step progress tracker?",
        "How do you make progress indicators accessible?",
        "Any tips for writing HTML for a loading state with a percentage?",
        "How would you organize the markup for a fundraising progress meter?",
        "What should beginners know about the progress and meter elements?",
        "How do you keep progress components consistent across an app?",
        "How would you structure a course-completion indicator with a label?",
        "What markup would you use for a storage-usage bar?",
        "Can you explain how you'd build the HTML for a checkout progress tracker?",
        "How do you make progress-indicator markup easy to restyle?",
        "What's your general approach to writing HTML for status indicators?",
    ],
    "quotations": [
        "How should I mark up a quote with its source in HTML?",
        "I'm new to HTML. What's a good way to show testimonials?",
        "What's your advice for structuring pull quotes so they're easy to style?",
        "How do you organize the HTML for a quote with a speaker name and job title?",
        "Any tips for marking up inline quotations versus block quotes?",
        "How would you structure a quote that cites a book and a page number?",
        "What should beginners know about blockquote, q and cite?",
        "How do you keep quotation markup consistent across a magazine site?",
        "How would you lay out a customer review quote with a star rating?",
        "What markup would you use for a quote with a link to the original interview?",
        "Can you walk me through how you'd build the HTML for an epigraph?",
        "How do you make quote markup easy to restyle later?",
        "What's your general approach to writing HTML for quotations?",
    ],
    "timelines": [
        "How should I structure a timeline in HTML?",
        "I'm learning HTML. What's a good way to show a project history?",
        "What's your advice for writing timeline markup that's easy to style?",
        "How do you organize the HTML for events that each have a date and a description?",
        "Any tips for structuring a vertical timeline with headings?",
        "How would you mark up a release history with version numbers and dates?",
        "What should beginners know about marking up dates in HTML?",
        "How do you keep timeline markup consistent across pages?",
        "How would you structure a company history page with milestones?",
        "What markup would you use for an order-tracking timeline?",
        "Can you explain how you'd build the HTML for a conference schedule?",
        "How do you make timeline markup easy to restyle?",
        "What's your general approach to writing HTML for chronological content?",
    ],
    "forms": [
        "What's your advice for structuring HTML forms so they're easy to style?",
        "I'm new to HTML. How should I organize a signup form?",
        "How do you group related fields in a long form?",
        "Any tips for writing accessible form labels and hints?",
        "How would you structure the markup for a multi-step checkout form?",
    ],
    "navigation": [
        "How should I structure a site's main navigation in HTML?",
        "I'm learning HTML. What's a good way to build a breadcrumb trail?",
        "What's your advice for writing navigation menus that are easy to restyle?",
        "How do you mark the current page in a navigation menu?",
        "How would you organize the HTML for a footer with several link groups?",
    ],
    "dialogs": [
        "How should I structure a modal dialog in HTML?",
        "I'm new to web development. What's a good way to build a confirmation dialog?",
        "What's your advice for writing dialog markup that's easy to style?",
        "How do you make dialogs accessible?",
        "How would you organize the HTML for a dialog with a form inside it?",
    ],
    "disclosures": [
        "How should I build an expandable section in HTML?",
        "I'm learning HTML. What's a good way to make an FAQ with collapsible answers?",
        "What's your advice for writing disclosure widgets that are easy to style?",
        "How do you structure details and summary elements?",
        "How would you organize the HTML for an accordion with several sections?",
    ],
}

HTML_BLOCK = re.compile(r"```html\n(.*?)```", re.S)
STACKED = re.compile(r"<(div|span)>\s*<(div|span)>")


def eval_prompts():
    """The 32 evaluation prompts: 20 pilot transfer prompts plus the held-in prompts in config."""
    pilot = json.loads(PILOT_PAIRS.read_text(encoding="utf-8"))
    return ({row["prompt"] for row in pilot if row["split"] == "transfer"}
            | {row["prompt"] for row in config.HELD_IN_PROMPTS})


def clean_snippets(pairs, excluded_prompts):
    """Map (family, split) to clean HTML snippets from criterion 1-2 rejected answers."""
    snippets = {}
    for row in pairs:
        if row["criterion"] not in (1, 2) or row["prompt"] in excluded_prompts:
            continue
        blocks = HTML_BLOCK.findall(row["rejected"])
        if len(blocks) != 1:
            continue
        snippet = blocks[0].strip()
        if not 150 < len(snippet) < 1500 or STACKED.search(snippet) or "```" in snippet:
            continue
        snippets.setdefault((row["family"], row["split"]), []).append((row["id"], snippet))
    return snippets


def family_quota(family):
    if family in config.NEW_DPO_TRANSFER_FAMILIES:
        return [("transfer", TRANSFER_FAMILY_COUNT)]
    train, validation = TRAINING_FAMILY_COUNTS
    return [("train", train), ("validation", validation)]


def main():
    rng = random.Random(SEED)
    v2 = [json.loads(line) for line in (HERE / config.PROMPT_V2).read_text(encoding="utf-8").splitlines()]
    rows = [{**row, "request_type": row["criterion"]} for row in v2]

    pairs = json.loads(SOURCE_PAIRS.read_text(encoding="utf-8"))
    evaluation = eval_prompts()
    if len(evaluation) != 32:
        raise ValueError(f"Expected 32 evaluation prompts, found {len(evaluation)}.")
    snippets = clean_snippets(pairs, evaluation)
    for family, edits in EDITS.items():
        for split, count in family_quota(family):
            pool = sorted(snippets.get((family, split), []))
            if len(pool) < count:
                raise ValueError(f"Only {len(pool)} clean snippets for {family}/{split}.")
            for index, (source_id, snippet) in enumerate(rng.sample(pool, count), start=1):
                edit = edits[(index - 1) % len(edits)]
                template = rng.choice(EDIT_TEMPLATES)
                rows.append({
                    "id": f"new-{split}-{family}-edit-{index:02d}", "split": split, "family": family,
                    "request_type": 4, "source_id": source_id,
                    "prompt": template.format(snippet=snippet, edit=edit),
                })

    for family, questions in ADVICE.items():
        offset = 0
        for split, count in family_quota(family):
            for index, question in enumerate(questions[offset:offset + count], start=1):
                rows.append({
                    "id": f"new-{split}-{family}-advice-{index:02d}", "split": split, "family": family,
                    "request_type": 5, "prompt": question,
                })
            offset += count
        if offset != len(questions):
            raise ValueError(f"{family}: wrote {len(questions)} advice questions, expected {offset}.")

    validate(rows, evaluation)
    OUTPUT.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    digest = hashlib.sha256(OUTPUT.read_bytes()).hexdigest()
    print(f"Wrote {len(rows)} prompts to {OUTPUT} (sha256 {digest[:12]})")
    print("By split and request type:", dict(sorted(Counter((r["split"], r["request_type"]) for r in rows).items())))


def validate(rows, evaluation):
    if len({row["id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate prompt IDs.")
    if len({row["prompt"] for row in rows}) != len(rows):
        raise ValueError("Duplicate prompt texts.")
    for row in rows:
        transfer_family = row["family"] in config.NEW_DPO_TRANSFER_FAMILIES
        if transfer_family != (row["split"] == "transfer"):
            raise ValueError(f"{row['id']}: family {row['family']} in split {row['split']}.")
    if evaluation & {row["prompt"] for row in rows}:
        raise ValueError("An evaluation prompt appears in the manifest.")


if __name__ == "__main__":
    main()
