# Setup — Daily Packet Pipeline

Every day, GitHub Actions asks Gemini (on Vertex AI, billed to your GCP credits) for a packet, checks it automatically, and publishes it to GitHub Pages. A Google Apps Script in your own Google account then emails the link to your friends from your Gmail.

```
GitHub Actions (daily)  →  Gemini on Vertex AI  →  automatic checks (retry once)
        →  commit to site/  →  GitHub Pages  →  Apps Script (hourly)  →  email from your Gmail
```

## 1. Put this folder in your GitHub repository

The repository root should hold `site/`, `scripts/`, `.github/workflows/`, `tracker.json`, and `GEMINI-GEM-PROMPT.md`. The repository must be **public** for free GitHub Pages, so the packets and prompt will be public. Your API key stays private as a secret.

## 2. Secrets and settings (GitHub → Settings)

| Where | Name | Value |
|---|---|---|
| Secrets and variables → Actions → **Secrets** | `VERTEX_API` | Your Vertex AI API key (already done). |
| Secrets and variables → Actions → **Variables** (optional) | `GEMINI_MODEL` | Model ID(s) to try in order, comma-separated, e.g. `gemini-3.1-pro-preview,gemini-3-pro-preview`. If unset, the script picks the newest Pro model it can find. |
| Same, optional | `TIMEZONE` | Your timezone, e.g. `Asia/Kolkata`. Sets the packet date. Default UTC. |
| **Pages** | Source | **GitHub Actions** |
| **Actions → General** | Workflow permissions | **Read and write permissions** |

The daily run time is in `.github/workflows/daily.yml` (`cron: "30 0 * * *"`, which is 00:30 UTC). Cron times are always UTC.

**Protect the key and the credits:** in the GCP console, restrict the API key to the Vertex AI API, and set a budget alert on the project. Never put the key in a file in the repository; it belongs only in the Secrets page.

## 3. Test the AI first (nothing is published)

GitHub → **Actions** → **Test generation (no publishing)** → **Run workflow**. You can force a domain (e.g. `law`, `music`), a writing model, a research model, or turn search off.

Each run makes two Gemini calls:
1. **Research:** a short request with Google Search on. It picks the topic and writes a fact brief with sources. If the model runs no searches, it is told to search and tries again, then a Flash model is tried.
2. **Writing:** the full packet prompt plus that brief, followed by the automatic checks (one retry).

The run page shows a report: the searches the model actually ran, the sources it found, the check results, and token use. The **test-output** artifact at the bottom of the run page has `packet.html` (open it in a browser), `research.md`, `search-log.json`, the raw responses, and `report.md`.

The daily schedule is **paused** while you test. To turn it back on, uncomment the two `schedule` lines in `.github/workflows/daily.yml`.

## 4. First published run

GitHub → **Actions** → **Daily packet** → **Run workflow** (tick *force* if a packet for today already exists). It takes a few minutes. Then open `https://YOUR-USERNAME.github.io/YOUR-REPO/` on your phone.

If the run fails:
- **"The VERTEX_API key was rejected"**: the key is not an express-mode Vertex key. Either create one under Vertex AI → express mode, or create a service account with the *Vertex AI User* role, download its JSON key, and save the whole JSON as a secret named `GCP_SA_KEY` (optionally set the `GCP_PROJECT` variable).
- **Model not found**: set the `GEMINI_MODEL` variable to a model ID listed in your Vertex AI Model Garden.
- **Checks failed twice**: the model output and the list of problems are saved as the run's `model-outputs` artifact. Nothing was published that day.

## 5. Daily email from your Gmail

1. Open [script.google.com](https://script.google.com) with your own account → **New project** → paste `email/daily-email.gs`.
2. **Project Settings** → **Script properties**:
   - `SITE_URL` = `https://YOUR-USERNAME.github.io/YOUR-REPO/`
   - `RECIPIENTS` = friends' addresses, separated by commas
3. Run `sendTestToMe` and approve the permissions. Check your inbox.
4. Run `installTrigger`. The script then checks every hour and emails each new packet once, as soon as it appears.

## Automatic checks (no extra AI cost)

Before anything is published, the script checks the following. If any check fails, the model gets one chance to fix the problems.
- Visible words are between 2,800 and 4,300.
- The page has the mobile viewport tag.
- There are no external files and no network calls.
- There are 6–16 answer boxes.
- No element IDs are duplicated or missing.
- Saving uses try/catch.
- Clear asks for confirmation.
- A timer exists.
- The JavaScript passes a syntax check.
- The tracker data (topic, teaser, two recall questions) is complete.

To test the checks on any packet locally: `python scripts/generate.py --check-only path/to/packet.html`
