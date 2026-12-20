# Daily Polymath Mechanism (35–40 Min Rigorous Learning)

A system for learning one random, substantive topic per day in 35–40 minutes. No prior background in the field is assumed, and every packet is built around active problem-solving rather than passive reading.

## Folder Structure

- `GEMINI-GEM-PROMPT.md` — The single-shot master prompt for generating packets in a Gemini Gem. It is the authoritative source for packet rules.
- `REVIEWER-PROMPT.md` — Fixed prompt for blind-scoring a packet on the five dimensions.
- `SETUP.md` — How the automated daily pipeline works and how to set it up (GitHub Actions + Vertex AI + GitHub Pages + Gmail via Apps Script).
- `scripts/generate.py`, `.github/workflows/` — The daily generator, its automatic checks, and the publishing workflows.
- `site/` — The published web app: homepage, `manifest.json`, and `packets/day-NNN.html`.
- `email/daily-email.gs` — Apps Script that emails each new packet from your Gmail.
- `tracker.json` — Persistent state: 17-domain rotation wheel (10-day domain cooldown), completed sessions, and spaced-retrieval queue (Day +3 and Day +14).
- `compendium.md` — Running index of every topic covered and its core mechanism.
- `packets/` — Self-contained interactive `.html` study packets (`Day-NNN_YYYY-MM-DD_Slug.html`) that open in any browser.

---

## Daily Workflow

1. **Open today's `.html` packet** in Chrome or Edge (`Daily-Learning/packets/`).
2. **Work top to bottom (35–40 min):** Type your predictions and case answers into the boxes before clicking any Reveal button. Your typing saves automatically in your browser.
3. **Grade & log (5 min):** Either check the rubrics inside the packet, or click **Copy All My Answers**, paste them into chat, and say *"Grade my Day N packet."* The assistant will critique your reasoning, update `tracker.json` and `compendium.md`, and note any gaps.
4. **Next packet:** Ask *"Generate my next daily learning packet"* (or automate via `/schedule` once the format feels dialed in).

---

## Core Quality Standards (Apply to Every Domain)

Every packet—whether science, law, history, biology, or linguistics—must hold to three principles:

1. **Understandability**
   - Write in clear, natural, human prose—no AI filler, theatrical adjectives, bold-spam, or repetitive signposts. Prefer cohesive paragraphs over bullet checklists.
   - Assume an intelligent reader with zero background in the field. Build real-world context and weave vocabulary into the causal story at the moment a question demands it (avoid standalone glossary walls).
   - Stick to one clear mental model at a time, keep units and dimensions tight from the very first example, and protect newly built mental models in early checkpoints instead of introducing edge cases that break them.
   - Whenever a checkpoint or case asks the reader to interpret a visual shape, pattern, or signature, teach that pattern with a clear, self-explanatory visual first.
   - Never leave a core causal step as a black box: every claim of cause and effect names the link that produces it.
   - Run a bottom-up zero-background glossary pass: scan every technical term or diagram feature in Part 3 and Part 1 to verify it was plainly defined or glossed on first use.

2. **Consistency**
   - Keep prose, diagrams, worked examples, terminology, and cases tightly aligned. If one part changes, update everything that references it so nothing contradicts or talks past another section.
   - Lock symbol definitions and failure signatures across the entire packet: never silently change what a variable represents between Part 2 and Part 3, and never attribute a failure signature from one mechanism to another.
   - Audit diagrams quantitatively against prose and formulas (proportions, axis scales—using explicit axis breaks for off-scale peaks—label clearance, and alignment).
   - Cross-check every rubric claim back against Part 2 so nothing new or contradictory is introduced in an answer key, and never leak internal filenames into reader-facing copy.

3. **Accuracy**
   - Verify historical incidents, dates, primary-source details, domain mechanisms, and calculations before finalizing—never conflate parallel incidents or omit prior history.
   - Audit extreme qualifiers and boundary regimes (e.g., "never," "billions," "reduces vs. eliminates," or applying an idealized textbook formula across a modified boundary) and state the real-world scope/caveats plainly.
   - Write cases with new evidence and plausible competing explanations, never hinting at the answer, and make each sub-question test a distinct facet of the mental model without handing over inputs or repeating an earlier checkpoint.

---

## Packet Structure & Tracking
- **Part 1 (5 min):** A real, checkable phenomenon where the naive expectation is wrong + an initial hypothesis prompt.
- **Part 2 (13 min):** Grounded background context + first-principles mechanism + 2 inline **Stop & Predict** checkpoints.
- **Part 3 (17 min):** 3 applied cases (1 diagnosis, 1 choice that looks better but fails, 1 triage between competing explanations) solvable strictly from Part 2 + careful reasoning, with rubrics behind reveal buttons, then a 2-minute Explain It Back.
- **Part 4 (5 min, starting Day 4):** Up to 2 cold-recall questions pulled from `tracker.json` for completed sessions due at Day +3 or Day +14.
- **Interactive HTML shell:** Clean light typography, 40-minute timer, fillable `<textarea>` inputs with unique `localStorage` key per day, anti-peek reveal buttons, and **Copy All My Answers** / **Download Answers** controls.
- After generating a packet, update `tracker.json` (domain `last_used`, `count`, new session entry with Day +3 and Day +14 recall questions) and add a row to `compendium.md`.
