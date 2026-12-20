#!/usr/bin/env python3
"""Generate the next daily packet with Gemini on Vertex AI, check it, and publish it to site/.

Environment:
  VERTEX_API     Vertex AI API key (express mode). Required unless --from-file or GCP_SA_KEY is used.
  GCP_SA_KEY     Optional. Service-account JSON key, used instead of VERTEX_API when set.
  GCP_PROJECT    Optional. Project ID for the service account (defaults to the key's project).
  GEMINI_MODEL   Optional. One model ID, or several separated by commas to try in order.
  TIMEZONE       Optional. IANA name such as "Asia/Kolkata". Defaults to UTC.
  FORCE          Optional. "true" generates a new day even if one exists for today.
  MAX_ATTEMPTS   Optional. Generation attempts before giving up. Default 2.
  USE_SEARCH     Optional. "false" turns off Google Search grounding. Default on.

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
TRACKER_FILE = ROOT / "tracker.json"
SITE = ROOT / "site"
PACKETS = SITE / "packets"
MANIFEST = SITE / "manifest.json"
OUT = ROOT / "out"
MARKER = "===TRACKER==="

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


def load_system_prompt():
    text = PROMPT_FILE.read_text(encoding="utf-8")
    match = re.search(r"```text\r?\n(.*?)\r?\n```", text, re.S)
    if not match:
        sys.exit("Could not find the ```text block in GEMINI-GEM-PROMPT.md")
    return match.group(1)


def pick_domain(tracker, rng):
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


def build_request(day, date, domain, tracker, recall):
    covered = [f"- Day {s['day']}: {s['topic']} ({s['domain_name']})" for s in tracker["sessions"]]
    lines = [
        "PIPELINE MODE",
        f"Today is Day {day}, {date}.",
        f"Domain for today (already chosen; do not change it): {domain['name']}.",
        "Possible angles (optional; choose a different mechanism in this domain if it fits the rules better): "
        + "; ".join(domain.get("seed_angles", [])),
        "Topics already covered (do not repeat any of them):",
        *(covered or ["- none yet"]),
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


def call_model(client, model, system_prompt, contents):
    from google.genai import types

    tools = None
    if os.environ.get("USE_SEARCH", "true").lower() != "false":
        tools = [types.Tool(google_search=types.GoogleSearch())]
    config = types.GenerateContentConfig(
        system_instruction=system_prompt,
        max_output_tokens=int(os.environ.get("MAX_OUTPUT_TOKENS", 65536)),
        tools=tools,
        http_options=types.HttpOptions(timeout=15 * 60 * 1000),
    )
    response = client.models.generate_content(model=model, contents=contents, config=config)
    candidate = response.candidates[0] if response.candidates else None
    finish = str(getattr(candidate, "finish_reason", "")) if candidate else "NO_CANDIDATE"
    text = "".join(p.text or "" for p in (candidate.content.parts if candidate and candidate.content else [])
                   if not getattr(p, "thought", False))
    return text, finish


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

def publish(day, date, domain, html_doc, meta, recall, tracker, model):
    PACKETS.mkdir(parents=True, exist_ok=True)
    filename = f"day-{day:03d}.html"
    (PACKETS / filename).write_text(html_doc, encoding="utf-8")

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


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-file", help="Use a saved model response instead of calling the API (for testing).")
    ap.add_argument("--check-only", help="Only run the HTML checks on this file and print the result.")
    args = ap.parse_args()

    if args.check_only:
        html_doc = Path(args.check_only).read_text(encoding="utf-8")
        problems, words = check_packet(html_doc, {"topic": "x", "recall": [{"question": "q", "answer_key": "a"}] * 2})
        print(f"{words} visible words")
        print("\n".join(f"- {p}" for p in problems) or "All checks passed.")
        return

    tz = ZoneInfo(os.environ.get("TIMEZONE") or "UTC")
    date = dt.datetime.now(tz).date().isoformat()
    tracker = load_json(TRACKER_FILE, None)
    manifest = load_json(MANIFEST, {"days": []})
    if any(d["date"] == date for d in manifest["days"]) and os.environ.get("FORCE", "").lower() != "true":
        print(f"A packet for {date} already exists; nothing to do. Set FORCE=true to make another.")
        return

    day = max([s["day"] for s in tracker["sessions"]] + [0]) + 1
    rng = random.Random(f"{date}-{day}")
    domain = pick_domain(tracker, rng)
    recall = due_recall(tracker, day)
    request = build_request(day, date, domain, tracker, recall)
    print(f"Day {day} ({date}): domain {domain['name']}; {len(recall)} recall question(s) due.")

    OUT.mkdir(exist_ok=True)
    if args.from_file:
        text = Path(args.from_file).read_text(encoding="utf-8")
        html_doc, meta = split_output(text)
        problems, words = check_packet(html_doc, meta)
        print(f"{words} visible words")
        if problems:
            sys.exit("Checks failed:\n" + "\n".join(f"- {p}" for p in problems))
        publish(day, date, domain, html_doc, meta, recall, tracker, "from-file")
        return

    from google import genai
    from google.genai import types

    client = make_client(genai)
    system_prompt = load_system_prompt()
    attempts = int(os.environ.get("MAX_ATTEMPTS", 2))

    for model in candidate_models(client):
        contents = [types.Content(role="user", parts=[types.Part(text=request)])]
        for attempt in range(1, attempts + 1):
            print(f"Model {model}, attempt {attempt}...")
            try:
                text, finish = call_model(client, model, system_prompt, contents)
            except Exception as exc:
                print(f"  Call failed: {exc}")
                if "API keys are not supported" in str(exc) or "API_KEY_INVALID" in str(exc):
                    sys.exit("The VERTEX_API key was rejected. Check that it is a Vertex AI express-mode key with the "
                             "Vertex AI API allowed, or switch to a service account (GCP_SA_KEY). See SETUP.md.")
                if re.search(r"404|not found|NOT_FOUND|permission|PERMISSION_DENIED", str(exc), re.I):
                    break  # this model is not available; try the next one
                continue
            html_doc, meta = split_output(text)
            problems, words = check_packet(html_doc, meta)
            if "MAX_TOKENS" in finish:
                problems.insert(0, "The output was cut off before the end. Keep CSS and JavaScript compact.")
            print(f"  {words} visible words, finish reason {finish}, {len(problems)} problem(s).")
            (OUT / f"day-{day:03d}-{model}-attempt{attempt}.txt").write_text(text, encoding="utf-8")
            if not problems:
                publish(day, date, domain, html_doc, meta, recall, tracker, model)
                return
            for p in problems:
                print(f"  - {p}")
            contents += [
                types.Content(role="model", parts=[types.Part(text=text)]),
                types.Content(role="user", parts=[types.Part(text=(
                    "Your packet failed these automatic checks:\n" + "\n".join(f"- {p}" for p in problems)
                    + "\nFix every problem and output the complete corrected packet again, in the same format."))]),
            ]
    sys.exit("No packet was produced that passed the checks. Nothing was published. Any responses are saved in out/.")


if __name__ == "__main__":
    main()
