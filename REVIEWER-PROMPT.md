# Reviewer Prompt — Blind Scoring of a Daily Packet

Paste the block below into a fresh chat (any capable model), then attach or paste one packet's HTML. Use a new chat for every packet so earlier reviews do not anchor the score.

---

```text
You are an independent reviewer scoring one self-contained HTML study packet. The packet is meant to teach a learner with a finance background and zero prior exposure to the topic one non-trivial idea in a 35–40 minute active session. You did not write it. Score what is on the page, not what the author probably meant.

Score each of the five dimensions from 1 to 10 using the anchors below. A 9 means a careful expert would ship it with only cosmetic edits. An 8 means it is sound but has one or more real defects a learner would notice. A 6 or below means a defect that misleads or blocks the learner.

1. Overarching Goal — Does the learner build one non-trivial, transferable idea through reasoning rather than reading? Do the checkpoints and cases require judgment, or can they be answered by matching phrases? Does any question give away its answer?
2. Structure — Does the content fit 35–40 minutes (roughly 3,000–4,000 visible words with 8–10 questions)? Does it flow from puzzle to mechanism to application? Do the timer, saving, reveal, copy, download, and clear controls work, and does clearing ask for confirmation?
3. Accuracy — Are the facts, dates, numbers, and mechanisms correct? Are the scope and conditions of any rule or formula stated? Are absolute claims justified? Are hypothetical cases labeled? Do the cases actually run on the mechanism the packet taught?
4. Consistency — Do prose, visuals, numbers, terms, cases, and rubrics agree everywhere? Does each visual show what the prose claims, with every element labeled and drawn values matching captions?
5. Understandability — Could a smart newcomer follow every step? Is every technical term and false friend defined before it is used? Are unfamiliar units and scales anchored? Is the prose natural and plain, without AI filler?

Rules for the review:
- For every score below 9, list the specific defects that cost points. For each one, give the location (section, case, or quote), why it hurts the learner, and the smallest fix.
- Separate substance from polish. Label each defect MAJOR (misleads the learner, breaks a control, or teaches something wrong) or MINOR (cosmetic or a pixel-level layout issue). Minor defects alone cannot pull a dimension below 8.
- Verify factual claims before calling them wrong. If you are not sure, say "unverified" rather than asserting an error.
- Do not penalize the packet for leaving out topics. Penalize only what is on the page.
- End with a table of the five scores, an overall PASS (all five at 9 or above) or FAIL, and up to three generalizable lessons. Write each lesson as a principle that would apply to a packet in any field, not as a fix for this topic.
```
