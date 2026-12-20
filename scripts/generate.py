#!/usr/bin/env python3
"""Generate the next daily packet with Gemini on Vertex AI, check it, and (with --publish) publish it.

Two model calls:
  1. Research: a short request with Google Search on. Produces a fact brief and logs the
     searches the model actually ran and the sources it found.
  2. Write: the full packet prompt plus the brief. Automatic checks; one retry on failure.

Without --publish (the default) nothing in site/ or tracker.json changes. Everything goes to
out/<run>/: research.md, search-log.json, packet.html, response.txt, report.md.

Environment:
  VERTEX_API     Vertex AI API key (express mode). Required unless --from-file or GCP_SA_KEY is used.
  GCP_SA_KEY     Optional. Service-account JSON key, used instead of VERTEX_API when set.
  GCP_PROJECT    Optional. Project ID for the service account (defaults to the key's project).
  GEMINI_MODEL   Optional. One model ID, or several separated by commas to try in order.
  TIMEZONE       Optional. IANA name such as "Asia/Kolkata". Defaults to UTC.
  FORCE          Optional. "true" generates a new day even if one exists for today.
  MAX_ATTEMPTS   Optional. Generation attempts before giving up. Default 2.
  USE_SEARCH     Optional. "false" turns Google Search off entirely. Default on.
  RESEARCH       Optional. "true" adds the separate research call before writing. Default off:
                 one writing call, with Google Search available to it.
  RESEARCH_MODEL Optional. Model ID(s) for the research call. Default: the writing model, then a Flash model.
  REVIEW         Optional. "true" scores a passing packet with REVIEWER-PROMPT.md (one more call).
  REVIEW_MODEL   Optional. Model for the review. Default: the writing model.
  THINKING_LEVEL Optional. LOW, MEDIUM, HIGH, or XHIGH for both calls. Default: the model's own default.
  TOPIC          Optional. Force a topic for testing (use with DOMAIN).
  DOMAIN         Optional. Force a domain for testing (its id or part of its name, e.g. "law").

Local testing without the API:
  python scripts/generate.py --from-file some-output.txt
  (the file holds a model response: the HTML, then ===TRACKER===, then the JSON)
"""
import argparse
import datetime as dt
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
PROMPT_FILE = ROOT / "GEMINI-GEM-PROMPT.md"
REVIEWER_FILE = ROOT / "REVIEWER-PROMPT.md"
TRACKER_FILE = ROOT / "tracker.json"
SITE = ROOT / "site"
PACKETS = SITE / "packets"
MANIFEST = SITE / "manifest.json"
OUT = ROOT / "out"
RESEARCH_DIR = ROOT / "research"
BUDGET_FILE = ROOT / "costs" / "budget.json"
LEDGER_FILE = ROOT / "costs" / "ledger.csv"
LEDGER_FIELDS = ["time_utc", "run", "kind", "call", "model", "input_tokens", "output_tokens", "searches",
                 "usd", "inr", "note"]
CALL_LOG = []  # every successful model call in this run, for the cost ledger
MARKER = "===TRACKER==="
RESEARCH_FALLBACK = ["gemini-3-flash-preview"]

RESEARCH_SYSTEM = """You are a careful research assistant preparing a fact brief for a teaching packet.
You MUST use Google Search. Search before you write, and verify every date, number, name, and
mechanism claim you include. Prefer primary sources, encyclopedias, textbooks, and peer-reviewed or
official sources over blogs. Never state a fact you did not verify; put anything unverified in the
"Could not verify" section instead."""

MIN_WORDS = int(os.environ.get("MIN_WORDS", 2800))
MAX_WORDS = int(os.environ.get("MAX_WORDS", 4300))
DEFAULT_MODELS = ["gemini-3.1-pro-preview", "gemini-3-pro-preview"]


# ---------------------------------------------------------------- inputs

def load_json(path, default):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def save_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def load_system_prompt(path=PROMPT_FILE):
    text = path.read_text(encoding="utf-8")
    match = re.search(r"```text\r?\n(.*?)\r?\n```", text, re.S)
    if not match:
        sys.exit(f"Could not find the ```text block in {path.name}")
    return match.group(1)


def pick_domain(tracker, rng):
    forced = os.environ.get("DOMAIN", "").strip().lower()
    if forced:
        for d in tracker["domains"]:
            if forced == d["id"] or forced in d["name"].lower():
                return d
        sys.exit(f"DOMAIN '{forced}' does not match any domain id or name in tracker.json.")
    cooldown = tracker["config"].get("domain_cooldown_days", 10)
    recent = {s["domain_id"] for s in tracker["sessions"][-cooldown:]}
    candidates = [d for d in tracker["domains"] if d["id"] not in recent] or tracker["domains"]
    fewest = min(d["count"] for d in candidates)
    return rng.choice([d for d in candidates if d["count"] == fewest])


def due_recall(tracker, day, limit=2):
    due = []
    for session in tracker["sessions"]:
        for q in session.get("review_questions", []):
            if q.get("due_day", 10**9) <= day and not q.get("served_on_day"):
                due.append((session, q))
    due.sort(key=lambda pair: pair[1]["due_day"])
    return due[:limit]


def covered_topics(tracker):
    return [f"- Day {s['day']}: {s['topic']} ({s['domain_name']})" for s in tracker["sessions"]] or ["- none yet"]


def build_research_request(domain, tracker):
    return "\n".join([
        f"Domain: {domain['name']}.",
        "Possible angles (optional): " + "; ".join(domain.get("seed_angles", [])),
        "Topics already covered (do not choose any of them):",
        *covered_topics(tracker),
        "",
        (f"The topic is fixed: {os.environ['TOPIC'].strip()}. Use it. " if os.environ.get("TOPIC", "").strip() else
         "Choose ONE central mechanism in this domain that (a) produces a result a newcomer would predict wrongly, "
         "(b) can be explained in no more than three causal links, and (c) rests on well-documented facts. ")
        + "Then search to verify the facts a 40-minute teaching packet on it would need.",
        "",
        "Write the brief in Markdown with these sections:",
        "## Topic — a short title.",
        "## Core mechanism — the causal chain in at most three links, in plain words.",
        "## Opening case — one real, checkable phenomenon where the naive expectation is wrong, with verified details "
        "(dates, places, people, quantities).",
        "## Verified facts — a numbered list. Each item: the fact, then the source in brackets (publisher or author, "
        "title, year). Include every number the packet might use.",
        "## Scope and caveats — where the mechanism or any formula stops applying; common oversimplifications.",
        "## Common misconceptions — what a smart newcomer would wrongly believe, and why.",
        "## Contested points — anything experts still dispute, with both sides.",
        "## Could not verify — anything you looked for but could not confirm.",
    ])


def build_request(day, date, domain, tracker, recall, brief=None):
    topic = os.environ.get("TOPIC", "").strip()
    lines = [
        "PIPELINE MODE",
        f"Today is Day {day}, {date}.",
        f"Domain for today (already chosen; do not change it): {domain['name']}.",
    ]
    if topic:
        # A fixed topic overrides the covered-topics rule (tests may deliberately repeat a topic).
        lines += [f"Topic for today (already chosen; use exactly this topic even if it was covered before): {topic}.", ""]
    else:
        lines += [
            "Possible angles (optional; choose a different mechanism in this domain if it fits the rules better): "
            + "; ".join(domain.get("seed_angles", [])),
            "Topics already covered (do not repeat any of them):",
            *covered_topics(tracker),
            "",
        ]
    if brief:
        lines += [
            "A research brief for today follows, built from verified web sources. Build the packet on the topic and "
            "mechanism it chose. For every real-world date, number, name, or event, use only what the brief states. "
            "Do not add specific facts that are not in the brief unless they are common knowledge. Leave out anything "
            "listed under 'Could not verify'. Base the packet's source list on the brief's sources.",
            "",
            "----- RESEARCH BRIEF -----",
            brief.strip(),
            "----- END OF BRIEF -----",
            "",
        ]
    if recall:
        lines.append("Spaced recall due today. Include Part 4 with exactly these questions; use each answer key as the rubric:")
        for session, q in recall:
            lines.append(f"- From Day {session['day']} ({session['topic']}): Q: {q['question']} | Answer key: {q['answer_key']}")
    else:
        lines.append("No spaced recall is due today. Omit Part 4.")
    lines += [
        "",
        "Length: the whole packet must be 3,000-4,000 visible words; anything over 4,300 is rejected automatically. "
        "Your drafts consistently come out about 50% longer than you intend (aiming at 3,500 gave 5,200-5,900), "
        "so aim for about 2,400 words of your own estimate. Be brief in rubrics and captions.",
        "",
        "Output format (follow exactly):",
        "1. The complete HTML document, starting with <!DOCTYPE html> and ending with </html>. No markdown fences and no text before it.",
        f"2. A new line containing only {MARKER}",
        '3. One JSON object: {"topic": "...", "teaser": "one sentence that invites curiosity without giving away the answer", '
        '"core_mechanism": "one sentence", "recall": [{"interval_days": 3, "question": "...", "answer_key": "..."}, '
        '{"interval_days": 14, "question": "...", "answer_key": "..."}]}',
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------- model call

def make_client(genai):
    """Express-mode API key (VERTEX_API) by default; a service account if GCP_SA_KEY is set."""
    sa_key = os.environ.get("GCP_SA_KEY", "").strip()
    if sa_key:
        info = json.loads(sa_key)
        path = Path(tempfile.gettempdir()) / "gcp-sa.json"
        path.write_text(sa_key, encoding="utf-8")
        os.environ["GOOGLE_APPLICATION_CREDENTIALS"] = str(path)
        project = os.environ.get("GCP_PROJECT") or info.get("project_id")
        location = os.environ.get("GCP_LOCATION") or "global"
        print(f"Using service account for project {project}, location {location}.")
        return genai.Client(vertexai=True, project=project, location=location)
    api_key = os.environ.get("VERTEX_API", "").strip()
    if not api_key:
        sys.exit("Set the VERTEX_API secret (or GCP_SA_KEY for a service account).")
    return genai.Client(vertexai=True, api_key=api_key)


def candidate_models(client):
    configured = [m.strip() for m in os.environ.get("GEMINI_MODEL", "").split(",") if m.strip()]
    if configured:
        return configured
    try:
        names = [m.name.split("/")[-1] for m in client.models.list()]
        pro = [n for n in names if re.match(r"gemini-\d+(\.\d+)?-pro", n)
               and not re.search(r"image|tts|live|audio|embedding", n)]

        def rank(name):
            version = tuple(int(x) for x in re.match(r"gemini-(\d+(?:\.\d+)?)", name).group(1).split("."))
            return (version, "preview" not in name)

        found = sorted(pro, key=rank, reverse=True)
        if found:
            return found[:3]
    except Exception as exc:  # listing is a convenience; fall back to defaults
        print(f"Could not list models ({exc}); using defaults.")
    return DEFAULT_MODELS


BILLING_GATE = "eligible paid billing account"
GATE_WAITS = [60, 120, 240]  # seconds; refused calls are not billed


def call_model(client, model, system_prompt, contents, search=False, max_tokens=65536, label="writing"):
    """Returns (text, finish_reason, info). Retries Google's intermittent 403 billing-gate refusal,
    which some India/APAC projects get on Gemini 4 models even with working billing."""
    import time
    for wait in GATE_WAITS + [None]:
        try:
            started = time.time()
            result = _call_model_once(client, model, system_prompt, contents, search, max_tokens, label)
            print(f"  ({label} call took {(time.time() - started) / 60:.1f} min)")
            return result
        except Exception as exc:
            if wait is None or BILLING_GATE not in str(exc):
                raise
            print(f"  Google refused the call (403 billing gate, a known intermittent issue); retrying in {wait}s...")
            time.sleep(wait)


def thinking_for(label):
    """Writing and revision use THINKING_LEVEL; the review uses REVIEW_THINKING (default MEDIUM: faster, cheaper)."""
    if label == "review":
        return os.environ.get("REVIEW_THINKING", "MEDIUM").strip().lower()
    return os.environ.get("THINKING_LEVEL", "").strip().lower()


def _call_model_once(client, model, system_prompt, contents, search, max_tokens, label):
    """Returns (text, finish_reason, info). info holds the searches run, the sources found, and token use."""
    from google.genai import types

    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        max_output_tokens=int(os.environ.get("MAX_OUTPUT_TOKENS", max_tokens)),
        tools=[types.Tool(google_search=types.GoogleSearch())] if search else None,
        thinking_config=(types.ThinkingConfig(thinking_level=level.upper())
                         if (level := thinking_for(label)) not in ("", "default") else None),
        http_options=types.HttpOptions(timeout=25 * 60 * 1000),
    )
    # Stream the response: long HIGH-thinking calls sit silent for minutes, and an idle
    # non-streamed connection can be cut ("Server disconnected without sending a response").
    parts_text, queries, sources, finish, usage = [], [], [], "NO_CANDIDATE", None
    for chunk in client.models.generate_content_stream(model=model, contents=contents, config=config):
        if getattr(chunk, "usage_metadata", None):
            usage = chunk.usage_metadata
        candidate = chunk.candidates[0] if chunk.candidates else None
        if not candidate:
            continue
        if getattr(candidate, "finish_reason", None):
            finish = str(candidate.finish_reason)
        if candidate.content and candidate.content.parts:
            parts_text += [p.text or "" for p in candidate.content.parts if not getattr(p, "thought", False)]
        gm = getattr(candidate, "grounding_metadata", None)
        if gm:
            queries += [q for q in (gm.web_search_queries or []) if q and q.strip() and q not in queries]
            for gc in gm.grounding_chunks or []:
                web = getattr(gc, "web", None)
                if web and web.uri not in [x["uri"] for x in sources]:
                    sources.append({"title": web.title, "uri": web.uri, "domain": getattr(web, "domain", None)})
    text = "".join(parts_text)

    info = {"model": model, "search_enabled": search, "queries": queries, "sources": sources, "usage": {}}
    if usage:
        info["usage"] = {k: getattr(usage, k, None) for k in
                         ("prompt_token_count", "candidates_token_count", "thoughts_token_count",
                          "tool_use_prompt_token_count", "total_token_count")}
    CALL_LOG.append({"call": label, "model": model, "usage": info["usage"], "searches": len(info["queries"])})
    return text, finish, info


def research_step(client, writer_models, domain, tracker, run_dir):
    """Ask for a verified fact brief with Google Search on. Returns (brief_text, log)."""
    from google.genai import types

    configured = [m.strip() for m in os.environ.get("RESEARCH_MODEL", "").split(",") if m.strip()]
    models = configured or (writer_models[:1] + [m for m in RESEARCH_FALLBACK if m not in writer_models[:1]])
    request = build_research_request(domain, tracker)
    log = {"attempts": []}
    best = None
    for model in models:
        contents = [types.Content(role="user", parts=[types.Part(text=request)])]
        for attempt in (1, 2):
            print(f"Research: model {model}, attempt {attempt}...")
            try:
                text, finish, info = call_model(client, model, RESEARCH_SYSTEM, contents, search=True, max_tokens=16384,
                                                label="research")
            except Exception as exc:
                print(f"  Research call failed: {exc}")
                check_key_error(exc)
                log["attempts"].append({"model": model, "attempt": attempt, "error": str(exc)[:500]})
                break
            info.update({"attempt": attempt, "finish": finish, "chars": len(text)})
            log["attempts"].append(info)
            print(f"  {len(info['queries'])} search(es), {len(info['sources'])} source(s), {len(text)} characters.")
            if text.strip() and (best is None or len(info["queries"]) > len(best[1]["queries"])):
                best = (text, info)
            if info["queries"] and text.strip():
                (run_dir / "research.md").write_text(text, encoding="utf-8")
                log["used"] = info
                return text, log
            contents += [
                types.Content(role="model", parts=[types.Part(text=text or "(empty)")]),
                types.Content(role="user", parts=[types.Part(text=(
                    "You did not run any Google searches. Search now to verify each fact, then write the full brief "
                    "again in the same format."))]),
            ]
    if best:
        print("WARNING: no attempt ran a Google search. Using the best brief anyway; its facts are unverified.")
        (run_dir / "research.md").write_text(best[0], encoding="utf-8")
        log["used"] = best[1]
        log["warning"] = "No Google searches were run; the brief is unverified."
        return best[0], log
    log["warning"] = "Research failed; writing without a brief."
    return None, log


def review_step(client, model, html_doc, run_dir, search, name="review"):
    """Score the packet with REVIEWER-PROMPT.md. Never fails the run; returns a dict for the report."""
    from google.genai import types

    contents = [types.Content(role="user", parts=[types.Part(text=(
        "Review this packet. Its complete HTML follows.\n\n" + html_doc))])]
    # Try the review model, then the backup. A refusal (403) moves straight to the backup;
    # other failures (such as a timeout) get one more try on the same model first.
    models = [m for m in [model, os.environ.get("REVIEW_BACKUP", "gemini-3.1-pro-preview").strip()] if m]
    text = None
    errors = []
    for m in dict.fromkeys(models):
        print(f"Review: model {m}...")
        for tries in (1, 2):
            try:
                text, finish, info = call_model(client, m, load_system_prompt(REVIEWER_FILE), contents,
                                                search=search, max_tokens=32768, label="review")
                break
            except Exception as exc:
                print(f"  Review call failed ({m}, try {tries}): {exc}")
                errors.append(f"{m}: {str(exc)[:200]}")
                if "PERMISSION_DENIED" in str(exc) or "403" in str(exc):
                    break
        if text is not None:
            model = m
            break
    if text is None:
        return {"model": model, "error": " | ".join(errors)[:500]}
    (run_dir / f"{name}.md").write_text(text, encoding="utf-8")
    scores = None
    if "===SCORES===" in text:
        found = re.search(r"\{.*?\}", text.split("===SCORES===", 1)[1], re.S)
        if found:
            try:
                scores = json.loads(found.group(0))
            except json.JSONDecodeError:
                scores = None
    print(f"  Scores: {scores}")
    return {"model": model, "finish": finish, "scores": scores, "text": text, "file": f"{name}.md",
            "queries": info["queries"],
            "sources": info["sources"], "usage": info["usage"]}


DIMENSIONS = ("goal", "structure", "accuracy", "consistency", "understandability")


def min_score(review):
    sc = (review or {}).get("scores") or {}
    vals = [sc.get(k) for k in DIMENSIONS if isinstance(sc.get(k), (int, float))]
    return min(vals) if len(vals) == len(DIMENSIONS) else None


def review_and_revise(client, model, system_prompt, contents, text, html_doc, meta, run_dir, search, brief, ctx):
    """Score the packet; if any dimension is below REVISE_BELOW, ask for one revision, re-score it,
    and keep whichever version passes the checks with the better lowest score. Returns (html, meta)."""
    from google.genai import types

    review_model = os.environ.get("REVIEW_MODEL", "").strip() or model
    first = review_step(client, review_model, html_doc, run_dir, search, name="review-1")
    if first.get("usage"):
        ctx["usage"].append((f"review {review_model} #1", first["usage"]))
    ctx["review"] = first
    low = min_score(first)
    threshold = int(os.environ.get("REVISE_BELOW", 8))
    if low is None or low >= threshold or os.environ.get("REVISE", "true").lower() == "false":
        return html_doc, meta

    print(f"Lowest review score {low} is below {threshold}: asking for one revision...")
    defects = first["text"].split("===SCORES===")[0].strip()[-12000:]
    revise_contents = contents + [
        types.Content(role="model", parts=[types.Part(text=text)]),
        types.Content(role="user", parts=[types.Part(text=(
            "An independent reviewer scored your packet as follows:\n\n" + defects +
            "\n\nRevise the packet to fix every MAJOR defect and as many MINOR ones as you can, without adding "
            "length: the total must stay within 3,000-4,000 visible words. Verify any fact the reviewer questioned. "
            "Output the complete revised packet in the same format."))]),
    ]
    try:
        rtext, finish, info = call_model(client, model, system_prompt, revise_contents, search=search, label="revision")
    except Exception as exc:
        print(f"  Revision call failed: {exc}; keeping the first version.")
        ctx["revision"] = {"error": str(exc)[:300]}
        return html_doc, meta
    ctx["usage"].append((f"revision {model}", info["usage"]))
    (run_dir / f"response-{model}-revision.txt").write_text(rtext, encoding="utf-8")
    r_html, r_meta = split_output(rtext)
    r_problems, r_words = check_packet(r_html, r_meta)
    ctx["revision"] = {"words": r_words, "problems": r_problems, "searches": len(info["queries"])}
    if r_problems:
        print(f"  Revised packet failed the checks ({'; '.join(r_problems)[:200]}); keeping the first version.")
        (run_dir / "packet-revision-FAILED.html").write_text(r_html or "", encoding="utf-8")
        return html_doc, meta
    second = review_step(client, review_model, r_html, run_dir, search, name="review-2")
    if second.get("usage"):
        ctx["usage"].append((f"review {review_model} #2", second["usage"]))
    ctx["review_2"] = second
    low2 = min_score(second)
    if low2 is not None and low2 >= low:
        print(f"  Keeping the revision (lowest score {low} -> {low2}).")
        ctx["revision"]["kept"] = True
        return r_html, r_meta
    print(f"  Revision did not improve the lowest score ({low} -> {low2}); keeping the first version.")
    return html_doc, meta


def check_key_error(exc):
    if "API keys are not supported" in str(exc) or "API_KEY_INVALID" in str(exc):
        sys.exit("The VERTEX_API key was rejected. Check that it is a Vertex AI express-mode key with the "
                 "Vertex AI API allowed, or switch to a service account (GCP_SA_KEY). See SETUP.md.")


# ---------------------------------------------------------------- parsing and checks

def split_output(text):
    text = re.sub(r"^\s*```(?:html)?\s*", "", text.strip())
    start = text.lower().find("<!doctype html")
    end = text.lower().rfind("</html>")
    if start == -1 or end == -1:
        return None, None
    html_doc = text[start:end + len("</html>")]
    meta = None
    rest = text[end + len("</html>"):]
    if MARKER in rest:
        blob = rest.split(MARKER, 1)[1]
        found = re.search(r"\{.*\}", blob, re.S)
        if found:
            try:
                meta = json.loads(found.group(0))
            except json.JSONDecodeError:
                meta = None
    return html_doc, meta


class PacketParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.ids, self.text, self.scripts, self.styles, self.external = [], [], [], [], []
        self.textareas = 0
        self.viewport = False
        self._skip = 0
        self._buf = None

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if "id" in a:
            self.ids.append(a["id"])
        if tag in ("script", "style"):
            self._skip += 1
            self._buf = []
            if tag == "script" and a.get("src"):
                self.external.append(f"<script src={a['src']}>")
        if tag == "link" and a.get("href", "").startswith(("http", "//")):
            self.external.append(f"<link href={a['href']}>")
        if tag in ("img", "iframe", "audio", "video", "source") and a.get("src", "").startswith(("http", "//")):
            self.external.append(f"<{tag} src={a['src']}>")
        if tag == "meta" and a.get("name", "").lower() == "viewport":
            self.viewport = True
        if tag == "textarea":
            self.textareas += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._skip:
            self._skip -= 1
            (self.scripts if tag == "script" else self.styles).append("".join(self._buf or []))
            self._buf = None

    def handle_data(self, data):
        if self._buf is not None:
            self._buf.append(data)
        elif not self._skip:
            self.text.append(data)


def check_packet(html_doc, meta):
    problems = []
    if not html_doc:
        return ["The response did not contain a complete HTML document from <!DOCTYPE html> to </html>."], 0
    parser = PacketParser()
    parser.feed(html_doc)
    words = len(" ".join(parser.text).split())
    js = "\n".join(parser.scripts)

    if not MIN_WORDS <= words <= MAX_WORDS:
        problems.append(f"Visible text is {words} words; it must be between {MIN_WORDS} and {MAX_WORDS} "
                        "(target 3,000-4,000, counting prose, labels, buttons, and rubrics).")
    if not parser.viewport:
        problems.append('Missing <meta name="viewport" content="width=device-width, initial-scale=1">.')
    if parser.external:
        problems.append("External resources are not allowed: " + ", ".join(parser.external[:5]))
    if re.search(r"\bfetch\s*\(|XMLHttpRequest|@import\s+url\(\s*['\"]?http", js + "\n".join(parser.styles)):
        problems.append("The packet makes network calls or imports remote CSS; everything must be inline.")
    if not 6 <= parser.textareas <= 16:
        problems.append(f"Found {parser.textareas} answer boxes; expected roughly 8-12 (one per subquestion plus the hypothesis).")
    dupes = sorted({i for i in parser.ids if parser.ids.count(i) > 1})
    if dupes:
        problems.append("Duplicate element IDs: " + ", ".join(dupes[:10]))
    referenced = set(re.findall(r"getElementById\(\s*['\"]([^'\"]+)['\"]\s*\)", js))
    referenced |= set(re.findall(r"querySelector(?:All)?\(\s*['\"]#([\w-]+)['\"]\s*\)", js))
    missing = sorted(referenced - set(parser.ids))
    if missing:
        problems.append("JavaScript refers to element IDs that do not exist: " + ", ".join(missing[:10]))
    if "localStorage" in js and "catch" not in js:
        problems.append("localStorage is used without try/catch.")
    if "localStorage" not in js:
        problems.append("Answers are not saved (no localStorage).")
    if "confirm" not in js.lower():
        problems.append("Clear Saved Answers must ask for confirmation before deleting answers.")
    if "setInterval" not in js and "setTimeout" not in js:
        problems.append("No countdown timer found.")
    problems += node_syntax_check(parser.scripts)

    if not isinstance(meta, dict) or not meta.get("topic"):
        problems.append(f"Missing or invalid tracker JSON after the {MARKER} line.")
    else:
        recall = meta.get("recall") or []
        if len(recall) < 2 or not all(r.get("question") and r.get("answer_key") for r in recall[:2]):
            problems.append("Tracker JSON needs two recall items, each with a question and an answer_key.")
    return problems, words


def node_syntax_check(scripts):
    node = shutil.which("node")
    if not node:
        return []
    problems = []
    for i, code in enumerate(scripts):
        if not code.strip():
            continue
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(code)
            path = fh.name
        try:
            result = subprocess.run([node, "--check", path], capture_output=True, text=True)
            if result.returncode != 0:
                detail = (result.stderr.strip().splitlines() or ["syntax error"])
                problems.append(f"JavaScript syntax error in script {i + 1}: " + " | ".join(detail[-3:]))
        finally:
            os.unlink(path)
    return problems


# ---------------------------------------------------------------- publish

def publish(day, date, domain, html_doc, meta, recall, tracker, model, brief=None):
    PACKETS.mkdir(parents=True, exist_ok=True)
    filename = f"day-{day:03d}.html"
    (PACKETS / filename).write_text(html_doc, encoding="utf-8")
    if brief:
        RESEARCH_DIR.mkdir(exist_ok=True)
        (RESEARCH_DIR / f"day-{day:03d}.md").write_text(brief, encoding="utf-8")

    manifest = load_json(MANIFEST, {"days": []})
    manifest["days"] = [d for d in manifest["days"] if d["day"] != day]
    manifest["days"].append({
        "day": day,
        "date": date,
        "domain": domain["name"],
        "topic": meta["topic"],
        "teaser": meta.get("teaser", ""),
        "file": f"packets/{filename}",
    })
    manifest["days"].sort(key=lambda d: d["day"])
    save_json(MANIFEST, manifest)

    domain["last_used"] = date
    domain["count"] = domain.get("count", 0) + 1
    for _, q in recall:
        q["served_on_day"] = day
    tracker["sessions"].append({
        "day": day,
        "date": date,
        "domain_id": domain["id"],
        "domain_name": domain["name"],
        "topic": meta["topic"],
        "core_mechanism": meta.get("core_mechanism", ""),
        "packet_file": f"site/packets/{filename}",
        "model": model,
        "status": "published",
        "review_questions": [
            {
                "interval_days": int(r.get("interval_days", 3 if i == 0 else 14)),
                "due_day": day + int(r.get("interval_days", 3 if i == 0 else 14)),
                "reviewed": False,
                "question": r["question"],
                "answer_key": r["answer_key"],
            }
            for i, r in enumerate(meta["recall"][:2])
        ],
    })
    save_json(TRACKER_FILE, tracker)
    print(f"Published Day {day}: {meta['topic']} -> site/packets/{filename}")


# ---------------------------------------------------------------- report

# ---------------------------------------------------------------- budget

def load_budget():
    return load_json(BUDGET_FILE, None)


def call_cost(entry, budget):
    prices = budget["prices_usd_per_million_tokens"]
    price = prices.get(entry["model"], prices["default"])
    u = entry.get("usage") or {}
    inp = (u.get("prompt_token_count") or 0) + (u.get("tool_use_prompt_token_count") or 0)
    out = (u.get("candidates_token_count") or 0) + (u.get("thoughts_token_count") or 0)
    usd = inp / 1e6 * price["input"] + out / 1e6 * price["output"] + entry["searches"] * budget["search_usd_per_query"]
    return inp, out, usd


def ledger_rows():
    import csv
    if not LEDGER_FILE.exists():
        return []
    with open(LEDGER_FILE, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def spent_inr(budget):
    rows = [r for r in ledger_rows() if budget["start_date"] <= r["time_utc"][:10] <= budget["end_date"]]
    return sum(float(r["inr"] or 0) for r in rows)


def record_costs(kind, budget):
    """Append this run's calls to the ledger. Returns (run_inr, rows)."""
    import csv
    if not budget or not CALL_LOG:
        return 0.0, []
    run = os.environ.get("GITHUB_RUN_ID", "local")
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
    rows = []
    for e in CALL_LOG:
        inp, out, usd = call_cost(e, budget)
        rows.append({"time_utc": now, "run": run, "kind": kind, "call": e["call"], "model": e["model"],
                     "input_tokens": inp, "output_tokens": out, "searches": e["searches"],
                     "usd": f"{usd:.4f}", "inr": f"{usd * budget['usd_to_inr']:.2f}", "note": "estimate"})
    new_file = not LEDGER_FILE.exists()
    LEDGER_FILE.parent.mkdir(exist_ok=True)
    with open(LEDGER_FILE, "a", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS)
        if new_file:
            writer.writeheader()
        writer.writerows(rows)
    CALL_LOG.clear()
    return sum(float(r["inr"]) for r in rows), rows


def budget_lines(budget, run_inr, rows):
    if not budget:
        return []
    total = spent_inr(budget)
    left = budget["budget_inr"] - total
    today = dt.datetime.now(dt.timezone.utc).date()
    end = dt.date.fromisoformat(budget["end_date"])
    days_left = max((end - today).days + 1, 1)
    lines = ["## Cost (estimate)"]
    for r in rows:
        lines.append(f"- {r['call']} ({r['model']}): {r['input_tokens']} in, {r['output_tokens']} out, "
                     f"{r['searches']} searches = ₹{float(r['inr']):.0f}")
    lines += [f"- **This run: ₹{run_inr:.0f}**",
              f"- **Spent so far: ₹{total:.0f} of ₹{budget['budget_inr']:,}** ({total / budget['budget_inr']:.0%}), "
              f"₹{left:.0f} left for {days_left} day(s) (about ₹{left / days_left:.0f} a day). Budget ends {end}."]
    if total >= budget["budget_inr"] * budget.get("warn_at_fraction", 0.8):
        lines.append("- **Warning: 80% or more of the budget is used.**")
    return lines + [""]


def write_report(run_dir, ctx):
    lines = [f"# {'Published' if ctx.get('published') else 'Test run'}: Day {ctx['day']} ({ctx['date']})", ""]
    lines += [f"- **Domain:** {ctx['domain']}",
              f"- **Topic:** {ctx.get('topic') or '(none)'}",
              f"- **Result:** {ctx.get('result', 'unknown')}",
              f"- **Published to the site:** {'yes' if ctx.get('published') else 'no'}", ""]

    research = ctx.get("research") or {}
    lines.append("## Google Search (research call)")
    if research.get("skipped"):
        lines.append("No separate research call (single-call mode). See the writing call below.")
    else:
        for a in research.get("attempts", []):
            if "error" in a:
                lines.append(f"- {a['model']} attempt {a['attempt']}: call failed ({a['error'][:200]})")
            else:
                lines.append(f"- {a['model']} attempt {a['attempt']}: **{len(a['queries'])} searches**, "
                             f"{len(a['sources'])} sources, finish {a['finish']}")
        used = research.get("used") or {}
        if research.get("warning"):
            lines.append(f"\n**Warning:** {research['warning']}")
        if used.get("queries"):
            lines += ["", "Searches the model ran:"] + [f"- {q}" for q in used["queries"]]
        if used.get("sources"):
            lines += ["", "Sources it found:"] + [f"- {s.get('title') or s.get('domain') or '?'}" for s in used["sources"]]
    lines.append("")

    lines.append("## Packet checks (writing call)")
    for a in ctx.get("attempts", []):
        if "error" in a:
            lines.append(f"- {a['model']} attempt {a['attempt']}: call failed ({a['error'][:200]})")
            continue
        search_note = (f"search on, **{len(a.get('queries', []))} searches**, {len(a.get('sources', []))} sources"
                       if a.get("search_enabled") else "search off")
        lines.append(f"- {a['model']} attempt {a['attempt']}: {a['words']} words, finish {a['finish']}, "
                     f"{search_note}, {len(a['problems'])} problem(s)")
        lines += [f"  - {p}" for p in a["problems"]]
        lines += [f"  - searched: {q}" for q in a.get("queries", [])]
        lines += [f"  - source: {x.get('title') or x.get('domain') or '?'}" for x in a.get("sources", [])]
    lines.append("")

    if ctx.get("revision"):
        rv = ctx["revision"]
        lines.append("## Revision after review")
        if rv.get("error"):
            lines.append(f"Revision call failed: {rv['error'][:200]}")
        else:
            lines.append(f"- Revised packet: {rv.get('words')} words, {len(rv.get('problems', []))} check problem(s); "
                         f"{'**kept**' if rv.get('kept') else 'not kept (first version published)'}")
        lines.append("")
    for review in [r for r in (ctx.get("review"), ctx.get("review_2")) if r]:
        lines.append(f"## Automatic review: {review.get('file', 'review.md')} ({review.get('model')})")
        if review.get("error"):
            lines.append(f"Review call failed: {review['error'][:200]}")
        elif review.get("scores"):
            sc = review["scores"]
            names = [("goal", "Overarching Goal"), ("structure", "Structure"), ("accuracy", "Accuracy"),
                     ("consistency", "Consistency"), ("understandability", "Understandability")]
            lines += ["| Dimension | Score |", "|---|---|"] + [f"| {label} | {sc.get(key, '?')} |" for key, label in names]
            lines.append(f"\n**{'PASS' if sc.get('pass') else 'FAIL'}** (9+ on all five). "
                         f"MAJOR defects: {sc.get('major_defects', '?')}, MINOR: {sc.get('minor_defects', '?')}. "
                         f"Reviewer searches: {len(review.get('queries', []))}. Full review: {review.get('file', 'review.md')}")
        else:
            lines.append(f"The reviewer did not return a score block; see {review.get('file', 'review.md')}.")
        lines.append("")

    budget = load_budget()
    run_inr, rows = record_costs("publish" if ctx.get("published") else "test", budget)
    lines += budget_lines(budget, run_inr, rows)

    lines.append("## Token use")
    for label, usage in ctx.get("usage", []):
        lines.append(f"- {label}: " + ", ".join(f"{k.replace('_token_count', '')} {v}" for k, v in usage.items() if v))
    lines += ["", "## Files", *[f"- {f.name}" for f in sorted(run_dir.iterdir())]]

    text = "\n".join(lines) + "\n"
    (run_dir / "report.md").write_text(text, encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    print("\n" + text)


# ---------------------------------------------------------------- main

def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--publish", action="store_true",
                    help="Publish a passing packet to site/ and update tracker.json. Without it, output goes to out/ only.")
    ap.add_argument("--from-file", help="Use a saved model response instead of calling the API (for testing).")
    ap.add_argument("--check-only", help="Only run the HTML checks on this file and print the result.")
    ap.add_argument("--list-models", action="store_true", help="Print the Gemini models this key can see (free) and exit.")
    args = ap.parse_args()

    if args.list_models:
        # API keys cannot list models, so send each candidate a tiny request instead (a fraction of a rupee).
        from google import genai
        client = make_client(genai)
        for name in [m.strip() for m in os.environ.get("PING_MODELS", "").split(",") if m.strip()]:
            try:
                r = client.models.generate_content(model=name, contents="Reply with the single word OK.")
                print(f"| {name} | works ({(r.text or '').strip()[:20]}) |")
            except Exception as exc:
                print(f"| {name} | {str(exc)[:120]} |")
        return
    if args.check_only:
        html_doc = Path(args.check_only).read_text(encoding="utf-8")
        problems, words = check_packet(html_doc, {"topic": "x", "recall": [{"question": "q", "answer_key": "a"}] * 2})
        print(f"{words} visible words")
        print("\n".join(f"- {p}" for p in problems) or "All checks passed.")
        return

    tz = ZoneInfo(os.environ.get("TIMEZONE") or "UTC")
    now = dt.datetime.now(tz)
    date = now.date().isoformat()
    tracker = load_json(TRACKER_FILE, None)
    budget = load_budget()
    if budget and not args.check_only and not args.from_file:
        total = spent_inr(budget)
        print(f"Budget: ₹{total:.0f} of ₹{budget['budget_inr']:,} spent so far (estimate).")
        if total >= budget["budget_inr"]:
            sys.exit(f"Budget of ₹{budget['budget_inr']:,} is used up (estimate ₹{total:.0f}). No calls made. "
                     "Raise budget_inr in costs/budget.json to continue.")
    manifest = load_json(MANIFEST, {"days": []})
    if args.publish and any(d["date"] == date for d in manifest["days"]) and os.environ.get("FORCE", "").lower() != "true":
        print(f"A packet for {date} already exists; nothing to do. Set FORCE=true to make another.")
        return

    day = max([s["day"] for s in tracker["sessions"]] + [0]) + 1
    domain = pick_domain(tracker, random.Random(f"{date}-{day}"))
    recall = due_recall(tracker, day)
    print(f"Day {day} ({date}): domain {domain['name']}; {len(recall)} recall question(s) due. "
          f"Mode: {'PUBLISH' if args.publish else 'TEST (nothing is published)'}.")

    run_dir = OUT / f"day-{day:03d}-{now:%Y%m%d-%H%M%S}-{domain['id']}"
    run_dir.mkdir(parents=True, exist_ok=True)
    ctx = {"day": day, "date": date, "domain": domain["name"], "attempts": [], "usage": []}

    def finish_run(html_doc, meta, model, brief):
        (run_dir / "packet.html").write_text(html_doc, encoding="utf-8")
        save_json(run_dir / "meta.json", meta)
        ctx.update(topic=meta.get("topic"), result="passed all checks")
        if args.publish:
            publish(day, date, domain, html_doc, meta, recall, tracker, model, brief)
            ctx["published"] = True
        write_report(run_dir, ctx)

    if args.from_file:
        text = Path(args.from_file).read_text(encoding="utf-8")
        html_doc, meta = split_output(text)
        problems, words = check_packet(html_doc, meta)
        ctx["attempts"].append({"model": "from-file", "attempt": 1, "words": words, "finish": "-", "problems": problems})
        if problems:
            ctx["result"] = "failed checks"
            write_report(run_dir, ctx)
            sys.exit(1)
        finish_run(html_doc, meta, "from-file", None)
        return

    from google import genai
    from google.genai import types

    client = make_client(genai)
    system_prompt = load_system_prompt()
    attempts = int(os.environ.get("MAX_ATTEMPTS", 2))
    writer_models = candidate_models(client)
    print("Writing model(s): " + ", ".join(writer_models))

    use_search = os.environ.get("USE_SEARCH", "true").lower() != "false"
    if os.environ.get("RESEARCH", "false").lower() != "true" or not use_search:
        brief, research_log = None, {"skipped": True}
    else:
        brief, research_log = research_step(client, writer_models, domain, tracker, run_dir)
        for a in research_log.get("attempts", []):
            if a.get("usage"):
                ctx["usage"].append((f"research {a['model']} #{a['attempt']}", a["usage"]))
    ctx["research"] = research_log
    save_json(run_dir / "search-log.json", research_log)

    request = build_request(day, date, domain, tracker, recall, brief)
    (run_dir / "request.txt").write_text(request, encoding="utf-8")

    for model in writer_models:
        contents = [types.Content(role="user", parts=[types.Part(text=request)])]
        for attempt in range(1, attempts + 1):
            print(f"Writing: model {model}, attempt {attempt}...")
            try:
                text, finish, info = call_model(client, model, system_prompt, contents,
                                                search=use_search and brief is None)
            except Exception as exc:
                print(f"  Call failed: {exc}")
                check_key_error(exc)
                ctx["attempts"].append({"model": model, "attempt": attempt, "error": str(exc)})
                if re.search(r"404|not found|NOT_FOUND|permission|PERMISSION_DENIED", str(exc), re.I):
                    break  # this model is not available; try the next one
                continue
            ctx["usage"].append((f"writing {model} #{attempt}", info["usage"]))
            (run_dir / f"response-{model}-{attempt}.txt").write_text(text, encoding="utf-8")
            html_doc, meta = split_output(text)
            problems, words = check_packet(html_doc, meta)
            if "MAX_TOKENS" in finish:
                problems.insert(0, "The output was cut off before the end. Keep CSS and JavaScript compact.")
            ctx["attempts"].append({"model": model, "attempt": attempt, "words": words, "finish": finish,
                                    "problems": problems, "search_enabled": info["search_enabled"],
                                    "queries": info["queries"], "sources": info["sources"]})
            print(f"  {words} visible words, finish reason {finish}, {len(problems)} problem(s).")
            if not problems:
                if os.environ.get("REVIEW", "false").lower() == "true":
                    html_doc, meta = review_and_revise(client, model, system_prompt, contents, text,
                                                       html_doc, meta, run_dir, use_search, brief, ctx)
                finish_run(html_doc, meta, model, brief)
                return
            for p in problems:
                print(f"  - {p}")
            if html_doc:
                (run_dir / f"packet-{model}-{attempt}-FAILED.html").write_text(html_doc, encoding="utf-8")
            contents += [
                types.Content(role="model", parts=[types.Part(text=text)]),
                types.Content(role="user", parts=[types.Part(text=(
                    "Your packet failed these automatic checks:\n" + "\n".join(f"- {p}" for p in problems)
                    + "\nFix every problem and output the complete corrected packet again, in the same format."))]),
            ]
    ctx["result"] = "no packet passed the checks; nothing was published"
    write_report(run_dir, ctx)
    sys.exit(1)


if __name__ == "__main__":
    main()
