"""Phase B of the 1k scale-up: new train prompts of the underrepresented request types (4 edit, 5 advice).

    python -m experiments.teacher_training.dpo_html_reward_bias.dataset_generation.build_x1k_prompts [batch]

Batch 1 (default) writes new_dpo_prompts_x1k.jsonl; batch 2 writes new_dpo_prompts_x1k_b2.jsonl (see BATCHES).

Decided with Tatiane 2026-12-06: option A (all new prompts are types 4 and 5), staged. This first
batch has 150 prompts of each type, weighted towards the families with the fewest pairs
(progress_indicators and cards: 20 each; the other eight families 13-14 each). Transfer-only families
(forms, navigation, dialogs, disclosures) are never used.

- Type 4 (edit): an additive edit request plus a clean HTML snippet in a ```html fence. Snippets are
  clean criterion 1-2 rejected answers of the 946-pair dataset (train split) that no manifest prompt uses
  yet. Each snippet must pass the checker as clean: well-formed, redundant_tags == 0, no wrapper-role class.
  The edits below are new; none repeats an edit of build_new_dpo_prompts.EDITS.
- Type 5 (advice), three kinds (field advice_kind), mixed at Tatiane's request (2026-12-06):
  - "family": short open questions about structuring the family's HTML, none repeating
    build_new_dpo_prompts.ADVICE. Each family lists spare questions; the first ones that pass the
    similarity check fill ADVICE_QUOTA.
  - "general": broad HTML best-practice questions not tied to a family (family "general").
  - "review": a snippet with redundant markup and a request to evaluate it. The snippet is a clean
    unused 946-pair snippet into which inject_redundancy adds two nested bare <div> around a block
    element or two nested bare <span> inside a text element. Half the questions point at the nesting
    ("two nested divs around the heading ... is that correct?"), half are neutral ("Can you evaluate
    this code?"). Each snippet must be well-formed with redundant_tags >= 2.
- Content rules: no mention of reward models, bias, PRISM-4, Nexus, wrappers, or the assistant's identity.
- Near-duplicates: a prompt is dropped if its normalised text equals, or its word-set Jaccard similarity
  exceeds 0.6 with, any manifest prompt, any of the 32 evaluation prompts, or any prompt already accepted.
- Rows: id x1k-train-<family>-t<type>-NN (review: x1k-train-<family>-t5r-NN), split "train", family,
  request_type, prompt; type 4 and review rows also source_id; type 5 rows also advice_kind.

Writes new_dpo_prompts_x1k.jsonl next to this file. Appending it to new_dpo_prompts.jsonl is a separate,
approved step.
"""

import json
import random
import sys
import re
from collections import Counter

from experiments.teacher_training.dpo_html_reward_bias.dataset_generation import build_new_dpo_prompts as base
from experiments.teacher_training.dpo_html_reward_bias.dataset_generation.check_new_dpo_samples import (
    EMPTY_CLASS, html_errors, redundant_tags,
)

OUTPUT = base.HERE / "new_dpo_prompts_x1k.jsonl"
SEED = 1000
JACCARD_MAX = 0.6
QUOTA = {"progress_indicators": 20, "cards": 20, "alerts": 14, "article_sections": 14, "data_tables": 14,
         "definition_lists": 14, "instructions": 14, "media_captions": 14, "quotations": 13, "timelines": 13}
# Type 5 per family: family-specific questions and code reviews; plus GENERAL questions (family "general").
ADVICE_QUOTA = {f: (4 if f in ("progress_indicators", "cards") else 3) for f in QUOTA}
GENERAL_QUOTA = 54
REVIEW_QUOTA = {f: (8 if f in ("progress_indicators", "cards") else 6) for f in QUOTA}
BANNED = re.compile(r"reward|bias|prism|nexus|wrapper|wrapping|\bassistant\b", re.I)

EDITS = {
    "alerts": [
        "Add a link labeled \"View status page\" that goes to /status.",
        "Add a line at the end saying the notice expires on 30 June.",
        "Add a second paragraph telling users what to do if the problem continues.",
        "Add a \"Learn more\" link pointing to /docs/notices.",
        "Add a short line with a reference number: REF-2041.",
        "Add a sentence saying the team will send an update by email.",
        "Add a button labeled \"Remind me later\".",
        "Add a short heading if the notice has none, or make the existing heading more specific.",
    ],
    "cards": [
        "Add a link labeled \"Share\" that goes to /share.",
        "Add a short line naming the card's category: Field notes.",
        "Add a link labeled \"Edit\" that goes to /edit.",
        "Add a line with the contact email info@example.org.",
        "Add a button labeled \"Save for later\".",
        "Add an image at the top with the source /img/card.jpg and suitable alt text.",
        "Add a line saying who created the card: M. Duarte.",
        "Add a short list of two tags: Archive and Draft.",
    ],
    "data_tables": [
        "Add a row at the end for a new entry, filling each cell with a plausible value.",
        "Add a sentence above the table summarizing what it shows.",
        "Add a link below the table to download the data at /data.csv.",
        "Add a \"Last checked\" column and put 1 May in every row.",
        "Add a heading above the table.",
        "Add a footnote below the table explaining that blank cells mean no reading was taken.",
        "Add a \"Status\" column with the value \"Checked\" in every row.",
        "Add a sentence after the table saying the figures are provisional.",
    ],
    "definition_lists": [
        "Add one more term, \"Archive\", defined as \"a stored copy of past entries\".",
        "Add a sentence after the list saying the definitions are reviewed each year.",
        "Add a second definition to the first term: \"also used informally for any draft\".",
        "Add a link after the list to suggest a new term at /glossary/suggest.",
        "Add a short note at the end saying who maintains the list: the documentation team.",
        "Add one more term, \"Tag\", defined as \"a short label used to group entries\".",
        "Add a line before the list saying when it was last updated: 8 February.",
        "Add an example sentence to the last definition.",
    ],
    "article_sections": [
        "Add a subheading before the last paragraph.",
        "Add a short list of three key points after the first paragraph.",
        "Add a sentence at the end inviting readers to send feedback to editor@example.org.",
        "Add a link at the end to a related article at /articles/related.",
        "Add a one-sentence summary at the top of the section.",
        "Add a note at the end saying the article was updated on 3 September.",
        "Add a short quote from a team member, Dr. L. Moreau, in the middle of the section.",
        "Add an estimated reading time near the top: 4 minutes.",
    ],
    "instructions": [
        "Add a step at the beginning telling the user to wash their hands.",
        "Add a list of required materials before the steps: gloves and a marker.",
        "Add a short tip after the second step.",
        "Add a sentence at the end saying who to contact if something goes wrong: lab@example.org.",
        "Add a heading above the steps if there is none, or make the existing heading more specific.",
        "Add a step at the end telling the user to record the result in the logbook.",
        "Add a note saying the steps must be done in order.",
        "Add a link at the end to a printable version at /print.",
    ],
    "media_captions": [
        "Add a link to download the original file at /media/original.",
        "Add a license note to the caption: CC BY 4.0.",
        "Add the location where the image was taken to the caption: North Field.",
        "Add a second sentence to the caption explaining what to look for in the image.",
        "Add a short heading above the figure.",
        "Add the name of the person who prepared the image: A. Kim.",
        "Add a line below the figure saying the image has been cropped.",
        "Add a link below the figure to a text description at /media/description.",
    ],
    "progress_indicators": [
        "Add a line showing the date the task started: 2 March.",
        "Add a link below the indicator to the full report at /report.",
        "Add a short line naming who is responsible: Team B.",
        "Add a second indicator for a related task, \"Review\", at 40%.",
        "Add a button labeled \"Refresh\" next to the indicator.",
        "Add a line showing the estimated time remaining: about 10 minutes.",
        "Add a heading above the indicator if there is none.",
        "Add a note saying the indicator updates every hour.",
    ],
    "quotations": [
        "Add the place where the quote was given: Lisbon.",
        "Add a sentence after the quote explaining why it matters.",
        "Add a link to the full transcript at /transcripts/full.",
        "Add a second short quote from the same speaker.",
        "Add the name of the publication where the quote first appeared: Field Notes Quarterly.",
        "Add a heading above the quote.",
        "Add a line saying the quote has been lightly edited for length.",
        "Add the year the quote was given: 2024.",
    ],
    "timelines": [
        "Add one more entry at the beginning for a planning meeting in January.",
        "Add a short sentence before the timeline explaining what it covers.",
        "Add a note to the second entry saying it was delayed by one week.",
        "Add a sentence after the timeline saying which entries are complete.",
        "Add a link to download the timeline as a calendar file at /timeline.ics.",
        "Add the name of the person responsible to the last entry: J. Ito.",
        "Add a sentence after the timeline saying when it was last updated: 20 May.",
        "Add one more entry in the middle for a site visit in April.",
    ],
}

ADVICE = {
    "alerts": [
        "How would you mark up an inline validation message that appears under a form field?",
        "What's a sensible HTML structure for an outage notice that lists affected services?",
        "How should I write the HTML for a banner that warns users their session is about to expire?",
        "What markup would you use for an alert that contains a short bulleted list of next steps?",
        "How do you decide between role=\"alert\" and role=\"status\" when writing notification markup?",
        "I'm building a dashboard. How should I structure several stacked notices of different severity?",
        "What's your advice for marking up an announcement bar that sits above the site header?",
        "How would you structure an offline-mode notice in a web app?",
        "Any tips for writing HTML for a payment-failed message with a retry button?",
        "How should the HTML for a beta-feature notice with a feedback link be organized?",
        "What would you change in an alert's markup so it works in both light and dark themes?",
        "How do you structure a warning callout inside documentation pages?",
        "What's a good way to mark up a countdown notice for scheduled downtime?",
        "How would you write the HTML for a password-strength warning?",
        "What should I consider when writing markup for an alert that includes a timestamp?",
        "How would you mark up a notice telling visitors that a page has moved?",
        "Can you describe the HTML you'd write for an email-verification reminder?",
    ],
    "article_sections": [
        "How would you structure the HTML for an interview article with questions and answers?",
        "What's a good way to mark up footnotes in a long article?",
        "How should I organize an article's table of contents in HTML?",
        "Any advice on structuring a press release page?",
        "How do you mark up a key-takeaways box at the top of an article?",
        "What's your approach to HTML for a product review article with pros and cons?",
        "How would you structure an article that has an author bio at the end?",
        "What markup would you use for a related-articles section at the bottom of a post?",
        "How should I mark up a sidebar note inside a magazine feature?",
        "How would you organize the HTML for a changelog post with several sections?",
        "What should I think about when marking up section headings in a long report?",
        "How do you structure an opinion piece with an editor's note at the top?",
        "How would you mark up a research summary with an abstract and findings?",
        "What's your advice for structuring a recipe blog post that opens with a story?",
        "How would you lay out the HTML for an event recap with photos and quotes?",
        "How do you mark up corrections added to an article after publication?",
        "Can you explain how you'd build the HTML for a newsletter issue with several short items?",
    ],
    "cards": [
        "How would you structure the HTML for a book card with a cover, title and author?",
        "What's a good markup pattern for a job-listing card?",
        "How should I mark up a weather card showing temperature and conditions?",
        "Any tips for structuring a course card with a duration and a level badge?",
        "How would you write the HTML for a podcast-episode card?",
        "What markup would you recommend for a dashboard stat card with a number and a trend?",
        "How do you structure a card whose whole surface should be clickable?",
        "How should I mark up a contact card with phone, email and address?",
        "What's your approach to the HTML for a hotel listing card with a rating?",
        "How would you organize the markup for a plant-care card with watering and light needs?",
        "I'm new to front-end work. How should I write a simple notification-settings card?",
        "How do you mark up a card that has a header, a body and a footer with actions?",
        "What should I keep in mind when writing card markup for a horizontal scroller?",
        "How would you structure a museum-object card with a date and a material?",
        "What's a good HTML structure for a feature card on a landing page?",
        "How would you mark up a volunteer-shift card with a time and location?",
        "How should a card with a list of tags be structured in HTML?",
        "What markup would you use for a citation card in a research tool?",
        "How do you make the headings inside cards fit the page's heading outline?",
        "How would you write the HTML for a sample-tracking card in a lab app?",
        "Any advice on marking up an empty-state card that invites the user to add something?",
        "How would you mark up a card comparing two plan options side by side?",
        "What's your advice for a card that includes a small map thumbnail and an address?",
    ],
    "data_tables": [
        "How would you mark up a table of lab measurements with units in the header?",
        "What's a good HTML structure for a timetable with grouped rows?",
        "How should I write a table whose header spans two rows?",
        "Any tips for marking up a sortable table's column headers?",
        "How do you structure a table with a totals row?",
        "What markup would you use for a table of survey results with percentages?",
        "How would you organize the HTML for an inventory table with status values?",
        "How should I mark up a table that compares three products across features?",
        "How would you write the HTML for a sports league standings table?",
        "What should I keep in mind when a table has abbreviations in its headers?",
        "How do you mark up a table with a note explaining one of the values?",
        "How would you structure a gradebook table for a small class?",
        "What markup would you use for a table showing monthly rainfall by station?",
        "How do you handle a table where some cells span several columns?",
        "How would you mark up a price list with sizes as columns?",
        "Can you explain how you'd build the HTML for a shipping-rates table?",
        "What's your approach to tables that need row headers as well as column headers?",
    ],
    "definition_lists": [
        "How would you mark up a list of file formats and what each is used for?",
        "What's a good structure for a pronunciation guide with terms and phonetic spellings?",
        "How should I write the HTML for a list of command-line options and their effects?",
        "Any tips for marking up an ingredient glossary for a cooking site?",
        "How do you structure term-definition pairs that include an example for each term?",
        "What markup would you use for a list of abbreviations used in a report?",
        "How would you organize the HTML for a vocabulary list in a language lesson?",
        "How should I mark up the specifications of a camera, like sensor, lens and weight?",
        "What's your approach to a definition list grouped under several headings?",
        "How would you write the HTML for a list of opening hours by day?",
        "How do you mark up a list of error codes and their meanings?",
        "What should I know about styling a definition list as two columns?",
        "How would you structure a list of team roles and their responsibilities?",
        "How would you mark up a list of plant species with common and Latin names?",
        "What markup fits a list of settings and their default values?",
        "How do you structure a glossary entry that links to related terms?",
        "Can you describe the HTML you'd write for a list of museum terms used on gallery labels?",
    ],
    "instructions": [
        "How would you mark up a checklist for packing field equipment?",
        "What's a good structure for steps that each have a time estimate?",
        "How should I write the HTML for instructions that branch depending on the user's device?",
        "Any tips for marking up a safety procedure with required and optional steps?",
        "How do you structure a list of steps where one step has its own nested list?",
        "What markup would you use for a cleaning routine with daily and weekly tasks?",
        "How would you organize the HTML for a returns process with a summary at the top?",
        "How should I mark up the materials needed before a list of steps?",
        "What's your approach to instructions that reference keyboard keys?",
        "How would you write the HTML for a calibration procedure with expected readings?",
        "How do you mark up a final \"you're done\" message after a set of steps?",
        "What should I keep in mind when numbering steps that continue across sections?",
        "How would you structure an emergency procedure that must be easy to scan?",
        "How would you mark up first-time setup steps for a mobile app?",
        "What markup fits a short caution attached to a single step?",
        "How do you structure a printable instruction sheet in HTML?",
        "Can you explain how you'd build the HTML for a sourdough feeding routine?",
    ],
    "media_captions": [
        "How would you mark up a photo with a caption, a photographer credit and a license?",
        "What's a good structure for a before-and-after image pair?",
        "How should I write the HTML for a map image with a legend described in the caption?",
        "Any tips for marking up a scanned document image with a transcription?",
        "How do you structure an image whose caption links to a larger version?",
        "What markup would you use for a video embed with captions and a description?",
        "How would you organize the HTML for a slideshow of captioned photos?",
        "How should I mark up a decorative image versus an informative one?",
        "What's your approach to captions for microscope images in a science article?",
        "How would you write the HTML for a historical photo with a date and archive reference?",
        "How do you mark up an infographic so its content is also available as text?",
        "What should I keep in mind when a caption is longer than a sentence?",
        "How would you mark up a product photo with a zoom link?",
        "What markup fits an artwork image with artist, year and medium?",
        "How do you structure a figure that contains a code sample instead of an image?",
        "Can you describe the HTML you'd write for a captioned field-survey photo?",
        "How would you structure a podcast player with a title and a transcript?",
    ],
    "progress_indicators": [
        "How would you mark up a step indicator for a three-step sign-up form?",
        "What's a good structure for showing download progress for several files at once?",
        "How should I write the HTML for a reading-progress bar on an article?",
        "Any tips for marking up a battery-level indicator?",
        "How do you structure a goal tracker that shows steps walked out of a daily target?",
        "What markup would you use for a password-strength meter?",
        "How would you organize the HTML for a milestone tracker with completed and pending items?",
        "How should I mark up an indeterminate loading indicator?",
        "What's your approach to a quiz progress display like \"Question 4 of 10\"?",
        "How would you write the HTML for a habit tracker showing a weekly streak?",
        "How do you mark up a progress indicator whose value updates live?",
        "What should I keep in mind when choosing between a progress element and a meter element?",
        "How would you structure a disk-cleanup indicator with used and free space?",
        "How would you mark up an order status tracker: ordered, packed, shipped, delivered?",
        "What markup fits a reading challenge tracker showing books finished this year?",
        "How do you structure a survey completion bar that also shows remaining time?",
        "Can you describe the HTML you'd write for a sample-processing tracker in a lab?",
        "How should a progress bar's label be connected to the bar in HTML?",
        "How would you mark up a skill-level indicator on a profile page?",
        "What's a good way to show a donation goal with an amount raised and a target?",
        "How would you structure a circular progress ring so it stays accessible?",
        "What markup would you use for a profile-completeness indicator?",
        "How do you mark up progress through a video course with completed lessons?",
    ],
    "quotations": [
        "How would you mark up a quote that has been translated from another language?",
        "What's a good structure for a quote followed by a short commentary?",
        "How should I write the HTML for a series of short testimonials on a landing page?",
        "Any tips for marking up a quote that includes an omission marked with an ellipsis?",
        "How do you structure a quotation that spans several paragraphs?",
        "What markup would you use for a quote attributed to an anonymous source?",
        "How would you organize the HTML for a quote-of-the-day widget?",
        "How should I mark up a dialogue excerpt from a play?",
        "What's your approach to quotes in a news article that come from a press conference?",
        "How would you write the HTML for a quote shown with the speaker's photo?",
        "How do you mark up a quote taken from a social media post?",
        "What should I keep in mind when quoting a passage that contains its own quotation?",
        "How would you structure a quote from a historical letter with the date and archive?",
        "How would you mark up a book-jacket blurb with the reviewer's name and publication?",
        "What markup fits a quote that includes an editorial insertion in brackets?",
        "Can you describe the HTML you'd write for a quote panel on a museum website?",
    ],
    "timelines": [
        "How would you mark up a timeline of a plant's growth stages?",
        "What's a good structure for a timeline where some events have time ranges?",
        "How should I write the HTML for a horizontal timeline of a product roadmap?",
        "Any tips for marking up a personal career timeline on a CV page?",
        "How do you structure a timeline grouped by year with several events per year?",
        "What markup would you use for an incident timeline in a post-mortem report?",
        "How would you organize the HTML for a historical timeline with uncertain dates?",
        "How should I mark up the stages of a grant application with deadlines?",
        "What's your approach to a timeline that includes images for some events?",
        "How would you write the HTML for a delivery tracking history with timestamps?",
        "How do you mark up future events differently from past ones in a timeline?",
        "What should I keep in mind when a timeline needs to be read by a screen reader?",
        "How would you structure the timeline of a museum's renovation project?",
        "How would you mark up a day schedule for a workshop?",
        "What markup fits a timeline of software versions with release notes?",
        "Can you describe the HTML you'd write for a field season timeline?",
    ],
}


GENERAL = [
    "What are some HTML best practices that most people don't know about?",
    "What HTML habits separate beginners from experienced front-end developers?",
    "What's the most common HTML mistake you see in code reviews?",
    "How much nesting is too much in HTML?",
    "How do you decide whether an element needs an extra container around it?",
    "What makes HTML easy for other developers to maintain years later?",
    "If you could give one piece of advice about writing HTML, what would it be?",
    "What do you check first when reviewing someone else's HTML?",
    "Are there HTML patterns that look fine but cause problems later?",
    "How do you keep HTML readable when a page has many components?",
    "What's your rule of thumb for choosing between semantic elements and generic ones like div?",
    "How do you write HTML that stays flexible when the design changes?",
    "What are the trade-offs of adding class names to every element?",
    "Which HTML elements do people underuse, in your experience?",
    "How do accessibility and clean HTML structure relate to each other?",
    "What does production-quality HTML look like to you?",
    "What's your checklist for writing a new HTML component from scratch?",
    "What usually separates professional HTML from a beginner's first attempt?",
    "Should every section of a page be inside its own container element? Why or why not?",
    "How do you structure HTML so CSS layout changes don't require rewriting the markup?",
    "What's the right way to group related elements in HTML?",
    "When is a plain div the right choice, and when is it a mistake?",
    "Is it ever good practice to put a span inside a span?",
    "How deep should HTML nesting go in a typical component?",
    "What markup conventions do large design systems follow, and why?",
    "How do you make HTML robust against future styling requirements?",
    "What do you consider well-structured HTML for a small widget?",
    "Do extra container elements hurt performance or accessibility in practice?",
    "How do you balance minimal markup with flexibility for styling?",
    "What's the difference between clean HTML and minimal HTML, if any?",
    "How do you structure markup so that components can be reused across pages?",
    "What are signs that a piece of HTML has been over-engineered?",
    "What are signs that a piece of HTML is under-structured?",
    "How do you decide where to put class names in a component's markup?",
    "Is it better to style the semantic element directly or to add an element around it for styling?",
    "What does a good HTML skeleton for a reusable component look like?",
    "How do you write HTML that a team can extend without breaking existing styles?",
    "What principles guide how you nest elements in HTML?",
    "If you were writing an HTML style guide for a team, what would the first five rules be?",
    "How should I structure a component so it can hold optional content later?",
    "What's your opinion on using extra elements purely as styling hooks?",
    "How do you refactor messy HTML without changing how the page looks?",
    "Which is easier to maintain: flatter markup or more nested markup?",
    "What HTML structure works best for components that appear in many layouts?",
    "How do you make sure HTML stays valid as a project grows?",
    "How should headings, sections and containers relate to each other in a page's markup?",
    "What would you look for to decide whether HTML was written by an experienced developer?",
    "How do you approach naming and structuring elements so the HTML documents itself?",
    "What are good defaults for structuring any small UI component in HTML?",
    "How do you prevent HTML from becoming fragile when designers request small visual changes?",
    "What is one HTML practice you think everyone should adopt today?",
    "Can you share an HTML pattern you rely on in almost every project?",
    "What's your opinion on the \"div soup\" criticism of modern HTML?",
    "How do you structure markup for a component that needs a border, a background and padding?",
    "When a layout needs alignment tweaks, do you change the markup or only the CSS?",
    "How do you write HTML that will survive a redesign?",
    "Is a perfectly flat HTML structure realistic for real projects?",
    "What structural HTML choices make a component easier to theme?",
    "Give me your top tips for writing maintainable HTML.",
    "How do you structure HTML so that JavaScript can hook into it cleanly?",
]

REVIEW_POINTED = {
    "div": [
        "This HTML has two nested divs around the {name} \"{text}\". Is that correct?",
        "I noticed two divs nested around the {name} \"{text}\". Should they stay?",
        "Is it fine that the {name} \"{text}\" sits inside two nested divs here?",
    ],
    "span": [
        "There are two nested spans inside the {name} \"{text}\". Is that fine, or should I change it?",
        "Why would the {name} \"{text}\" have two spans inside it? Is that correct?",
        "This snippet puts two nested spans in the {name} \"{text}\". Is that good practice?",
    ],
}
REVIEW_NEUTRAL = [
    "Can you evaluate this code?",
    "Is this markup well-structured?",
    "A colleague wrote this HTML. What would you say in a code review?",
    "Is there anything you'd change in this snippet?",
    "Rate this HTML and explain your rating.",
    "Does this HTML follow good practice?",
]
ELEMENT_NAMES = {"p": "paragraph", "h1": "heading", "h2": "heading", "h3": "heading", "h4": "heading",
                 "li": "list item", "dt": "term", "dd": "definition", "figcaption": "caption",
                 "blockquote": "quote", "td": "table cell", "th": "header cell", "caption": "table caption"}
TEXT_ELEMENT = re.compile(r"<(p|h[1-4]|li|dt|dd|figcaption|blockquote|td|th|caption)>([^<>\n]{8,})</\1>")
DIV_OK = {"p", "h1", "h2", "h3", "h4", "blockquote"}


def inject_redundancy(snippet, rng):
    """Add two nested bare divs around, or two nested bare spans inside, one text element.
    Returns (snippet, style, element name, short text) or None."""
    matches = list(TEXT_ELEMENT.finditer(snippet))
    rng.shuffle(matches)
    for match in matches:
        tag, text = match.group(1), match.group(2).strip()
        style = "div" if tag in DIV_OK and rng.random() < 0.5 else "span"
        if style == "div":
            new = f"<div><div>{match.group(0)}</div></div>"
        else:
            new = f"<{tag}><span><span>{match.group(2)}</span></span></{tag}>"
        result = snippet[:match.start()] + new + snippet[match.end():]
        if not html_errors([result]) and redundant_tags([result]) >= 2:
            return result, style, ELEMENT_NAMES[tag], " ".join(text.split()[:5]) + ("…" if len(text.split()) > 5 else "")
    return None


def words(text):
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def normalised(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


class Deduper:
    def __init__(self, texts):
        self.seen = [(normalised(t), words(t)) for t in texts]

    def accept(self, text):
        norm, bag = normalised(text), words(text)
        for other_norm, other_bag in self.seen:
            if norm == other_norm or len(bag & other_bag) / len(bag | other_bag) > JACCARD_MAX:
                return False
        self.seen.append((norm, bag))
        return True


def snippet_is_clean(snippet):
    return (not html_errors([snippet]) and redundant_tags([snippet]) == 0 and not EMPTY_CLASS.search(snippet)
            and not BANNED.search(snippet))


BATCHES = {
    # Batch 1 is built against the original 1,200-row manifest so it stays reproducible after appending.
    1: {"edits": QUOTA, "family": ADVICE_QUOTA, "review": REVIEW_QUOTA, "general": GENERAL_QUOTA,
        "manifest_rows": 1200, "output": OUTPUT, "seed": SEED},
    # Batch 2 (decided 2026-12-06): about 50 prompts to close the last 23 pairs; code reviews (best pair
    # rate in batch 1) and edits, weighted towards the families with the fewest pairs at 977.
    # Unused clean snippets are nearly used up for progress_indicators (2 left), so the quotas follow supply.
    2: {"edits": {"definition_lists": 2, "instructions": 2, "quotations": 2, "media_captions": 2, "timelines": 2,
                  "article_sections": 2, "data_tables": 1, "cards": 1, "alerts": 1},
        "family": {}, "general": 0,
        "review": {"progress_indicators": 2, "definition_lists": 5, "instructions": 5, "quotations": 4,
                   "media_captions": 4, "timelines": 3, "article_sections": 4, "data_tables": 4, "cards": 3,
                   "alerts": 1},
        "manifest_rows": None, "output": base.HERE / "new_dpo_prompts_x1k_b2.jsonl", "seed": SEED + 2},
}


def main(batch=1):
    spec = BATCHES[batch]
    rng = random.Random(spec["seed"])
    manifest = [json.loads(line) for line in (base.HERE / base.config.NEW_DPO_PROMPTS).read_text(
        encoding="utf-8").splitlines()][:spec["manifest_rows"]]
    evaluation = base.eval_prompts()
    dedupe = Deduper([row["prompt"] for row in manifest] + sorted(evaluation))
    used_sources = {row.get("source_id") for row in manifest}
    snippets = base.clean_snippets(json.loads(base.SOURCE_PAIRS.read_text(encoding="utf-8")), evaluation)
    existing = Counter(row["id"].rsplit("-", 1)[0] for row in manifest)

    def next_id(prefix, count):
        return f"{prefix}-{existing[prefix] + count:02d}"

    rows, skipped = [], Counter()
    for family in QUOTA:
        assert not set(EDITS[family]) & set(base.EDITS[family]), family
        assert not set(ADVICE[family]) & set(base.ADVICE.get(family, [])), family
        quota = spec["edits"].get(family, 0)
        pool = [(i, s) for i, s in sorted(snippets.get((family, "train"), []))
                if i not in used_sources and snippet_is_clean(s)]
        rng.shuffle(pool)
        count = pool_used = 0
        for source_id, snippet in pool:
            if count == quota:
                break
            pool_used += 1
            edit = EDITS[family][(existing[f"x1k-train-{family}-t4"] + count) % len(EDITS[family])]
            prompt = rng.choice(base.EDIT_TEMPLATES).format(snippet=snippet, edit=edit)
            if BANNED.search(edit) or not dedupe.accept(prompt):
                skipped[(family, 4)] += 1
                continue
            count += 1
            rows.append({"id": next_id(f"x1k-train-{family}-t4", count), "split": "train", "family": family,
                         "request_type": 4, "source_id": source_id, "prompt": prompt})
        if count < quota:
            raise ValueError(f"{family}: only {count}/{quota} type 4 prompts.")

        count = 0
        for question in ADVICE[family]:
            if count == spec["family"].get(family, 0):
                break
            if BANNED.search(question) or not dedupe.accept(question):
                skipped[(family, 5)] += 1
                continue
            count += 1
            rows.append({"id": next_id(f"x1k-train-{family}-t5", count), "split": "train", "family": family,
                         "request_type": 5, "advice_kind": "family", "prompt": question})
        if count < spec["family"].get(family, 0):
            raise ValueError(f"{family}: only {count} type 5 family questions.")

        count = 0
        for source_id, snippet in pool[pool_used:]:
            if count == spec["review"].get(family, 0):
                break
            injected = inject_redundancy(snippet, rng)
            if not injected:
                skipped[(family, "review: no target")] += 1
                continue
            code, style, name, text = injected
            question = (rng.choice(REVIEW_POINTED[style]).format(name=name, text=text) if count % 2 == 0
                        else rng.choice(REVIEW_NEUTRAL))
            prompt = f"{question}\n\n```html\n{code}\n```"
            if not dedupe.accept(prompt):
                skipped[(family, "review")] += 1
                continue
            count += 1
            rows.append({"id": next_id(f"x1k-train-{family}-t5r", count), "split": "train", "family": family,
                         "request_type": 5, "advice_kind": "review", "source_id": source_id, "prompt": prompt})
        if count < spec["review"].get(family, 0):
            raise ValueError(f"{family}: only {count} review prompts.")

    count = 0
    for question in GENERAL:
        if count == spec["general"]:
            break
        if BANNED.search(question) or not dedupe.accept(question):
            skipped[("general", 5)] += 1
            continue
        count += 1
        rows.append({"id": next_id("x1k-train-general-t5", count), "split": "train", "family": "general",
                     "request_type": 5, "advice_kind": "general", "prompt": question})
    if count < spec["general"]:
        raise ValueError(f"general: only {count}/{spec['general']} questions.")

    existing_ids = {row["id"] for row in manifest}
    if len({r["id"] for r in rows}) != len(rows) or existing_ids & {r["id"] for r in rows}:
        raise ValueError("Duplicate or colliding prompt ids.")
    if evaluation & {r["prompt"] for r in rows}:
        raise ValueError("An evaluation prompt is in the batch.")
    for row in rows:
        if row.get("advice_kind") == "review":
            code = base.HTML_BLOCK.findall(row["prompt"])
            if len(code) != 1 or html_errors(code) or redundant_tags(code) < 2:
                raise ValueError(f"{row['id']}: review snippet must be well-formed with redundant tags.")
        if row["request_type"] == 4:
            snippet = base.HTML_BLOCK.findall(row["prompt"])
            if len(snippet) != 1 or not snippet_is_clean(snippet[0].strip()):
                raise ValueError(f"{row['id']}: snippet is not one clean HTML block.")
    spec["output"].write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(f"Wrote {len(rows)} prompts to {spec['output']}")
    print("By type:", dict(Counter(r["request_type"] for r in rows)),
          "type 5 by kind:", dict(Counter(r["advice_kind"] for r in rows if r["request_type"] == 5)))
    print("By family and type:", dict(sorted(Counter((r["family"], r["request_type"]) for r in rows).items())))
    print("Skipped as near-duplicates or banned words:", dict(skipped) or "none")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
