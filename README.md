# Kindle Article & Issue Scraper

A local Python CLI tool that scrapes web articles and magazine issues, converts and resizes images for e-ink screens via Pillow, builds a persistent local `.epub` library in `output/`, and emails them to your `@kindle.com` address.

---

## Two Ways to Operate

### 1. Recurring Source Sync (`main.py`)
Use `main.py` to check your configured sources for newly published content, grow your local library in `output/`, and automatically email **recent** unseen items to your Kindle.

- **Configured sources:**
  - **`works_in_progress`** ([worksinprogress.co](https://worksinprogress.co/)): Checks the single most recent issue and bundles all of its articles into one multi-chapter `.epub` (with charts, captions, and clickable notes).
  - **`paul_graham`** ([paulgraham.com/articles.html](https://paulgraham.com/articles.html)): Checks the **10 most recent essays** (`PG_MAX_ARTICLES=10` in `.env`) and packages each essay into its own `.epub` with clean typography and bidirectional footnotes.
- **Recency filter:** Only unseen items published within the last `90` days (`MAX_AGE_DAYS=90`, overridable via `--max-age-days` or `--since YYYY-MM-DD`) are emailed automatically. Older unseen items are still saved locally to `output/` (`[SAVED ONLY]`) without flooding your Kindle.

```bash
# Check all configured sources and email recent unseen items
uv run python main.py

# Check a single source
uv run python main.py --source works_in_progress

# Adjust the recency window (or pass 0 to disable)
uv run python main.py --max-age-days 30
uv run python main.py --since 2026-01-01

# Preview locally in output/ without emailing or updating state.json / library.log
uv run python main.py --dry-run

# Mark all currently published items as seen so future runs only pick up new releases
uv run python main.py --seed

# Pull a specific older article or issue from configured sources by title, slug, or URL
uv run python main.py --include "How to Do Great Work"
uv run python main.py --source works_in_progress --include "issue 25"
```

---

### 2. Direct URL Sending (`send.py`)
Use `send.py` whenever you have one or more specific URLs you want to scrape and send straight to your Kindle immediately — no recency cutoff, no seen-state skipping, and works on **any** web article.

- Uses the dedicated parsers automatically for *Works in Progress* (full issues or individual articles) and *Paul Graham* essays.
- Uses `trafilatura` extraction automatically for any other blog post or web article.

```bash
# Send one or more URLs directly from the command line
uv run python send.py https://paulgraham.com/greatwork.html https://example.com/some-article

# Send a list of URLs from a text file (one URL per line; blank lines & # comments ignored)
uv run python send.py -f urls.txt

# Or pipe URLs via stdin
cat urls.txt | uv run python send.py

# Test extraction locally in output/ without emailing
uv run python send.py https://example.com/some-article --dry-run
```

---

## Shared Behavior (Both Scripts)

- **Growing local library (`output/`):** Every built `.epub` is saved permanently in `output/` on both live runs and `--dry-run`.
- **Console summary:** Every run prints live progress and a final `=== Run Summary ===` showing each item's status (`[SENT]`, `[SAVED ONLY]`, `[DRY-RUN]`, or `[FAILED]`).
- **Sent-only logging:** Articles are only appended to `output/library.log` and recorded in `state.json` **after** SMTP delivery succeeds. Failed emails, `--dry-run` builds, and unsent older items are never logged as sent.
- **Kindle-friendly images:** Embedded images default to grayscale (`L` mode), max width `1000px`, JPEG quality `80` (override with `--color` or `--max-image-width <px>` on either script).

---

## Setup

1. **Install dependencies with `uv`:**

   ```bash
   uv sync
   ```

2. **Configure SMTP and Kindle delivery:**

   ```bash
   cp .env.example .env
   ```

   Edit `.env` with your SMTP credentials (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASS`) and `KINDLE_EMAIL`.
   - For Gmail, create a 16-character [App Password](https://myaccount.google.com/apppasswords) (requires 2-Step Verification).
   - In Amazon's *Manage Your Content and Devices → Preferences → Personal Document Settings*, add your sending email address to the **Approved Personal Document E-mail List**.

3. **Optional — seed `state.json` before your first automated sync:**

   ```bash
   uv run python main.py --seed
   ```

---

## Running Tests

```bash
uv run pytest
```
