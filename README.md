# Job Radar

Personal job scraper, MNC-first ranker, and mobile-friendly manual-apply tracker built to run at **\$0/month** on free tiers:

- **UI:** Streamlit Community Cloud (mobile-first, password-gated)
- **Database:** Turso (free libSQL/SQLite, automatic local `data/jobs.db` fallback)
- **Scraper runner:** GitHub Actions (7 GB RAM free runner — handles `Scrapling` + headless browsers, triggered from your phone via **Scrape Jobs Now** or daily cron)

## Supported Sources
- **Greenhouse**, **Lever**, **Ashby** public board APIs (`config/companies.yaml`)
- **LinkedIn** & **Naukri** via **Scrapling** (`config/search.yaml`)
- **Email alerts** via IMAP

## Local Usage
```bash
pip install -r requirements.txt
pip install "scrapling[fetchers]" && scrapling install  # for LinkedIn / Naukri

python src/main.py run            # collect, filter, score & rank
python src/main.py list --status scored
python src/main.py mark-applied <id>
python src/main.py dashboard      # open Streamlit UI
```

## Free-Tier Setup
1. **Turso (DB):** Create a free database at https://turso.tech, then copy `TURSO_DATABASE_URL` and create an auth token (`TURSO_AUTH_TOKEN`).
2. **GitHub Actions (Scraper):** Push this repo to GitHub and add repository secrets under **Settings → Secrets and variables → Actions**:
   - `TURSO_DATABASE_URL`, `TURSO_AUTH_TOKEN`
   - Optional: `NVIDIA_API_KEY`, `ALERT_IMAP_HOST`, `ALERT_IMAP_USER`, `ALERT_IMAP_PASSWORD`, `ALERT_IMAP_MAILBOX`
3. **GitHub Token (Mobile Trigger):** Create a fine-grained Personal Access Token with **Actions: Read and write** access for this repo.
4. **Streamlit Community Cloud (Mobile UI):** Connect the repo with main file `dashboard/app.py` and add these secrets in **App Settings → Secrets**:
   ```toml
   TURSO_DATABASE_URL = "libsql://..."
   TURSO_AUTH_TOKEN = "..."
   GITHUB_TOKEN = "github_pat_..."
   GITHUB_REPO = "your-username/your-repo"
   GITHUB_WORKFLOW = "scrape.yml"
   GITHUB_REF = "main"
   DASHBOARD_PASSWORD = "choose-a-strong-pin"
   ```
