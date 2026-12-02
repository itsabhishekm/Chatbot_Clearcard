# Clearcard card assistant

PDFs → JSON → databases → chat.

You need: Docker Desktop (running), Python 3.12, an OpenAI API key, and Claude Code (for Step 1).
Commands are for Windows PowerShell.
Run the commands from the project folder (`card-assistant`) unless a step says otherwise.

---

## Step 1 — Convert PDFs to JSON

1. Open Claude Code in the folder that holds the bank folders of PDFs.
2. Open `prompts/pdf_to_json_prompt.md`, copy everything below the `---` line, and paste it into Claude Code.
3. It asks which banks to process. Type the bank names.
4. It shows the PDF counts. Reply `go`.
5. When it finishes, the JSON files are in `json_output\<bank>\`. Open `json_output\run_report.md` to see what was done and what needs a look.

Tip: try one bank first.

Copy the JSON files into the app's data folder:
```powershell
Copy-Item "<path to json_output>\*\*.json" "<path to card-assistant>\data\json\"
```

---

## Step 2 — Start the databases (Docker)

```powershell
cd <path to card-assistant>
copy .env.example .env
notepad .env                      # paste your OPENAI_API_KEY, save
docker compose up -d postgres qdrant
```
Wait until `docker compose ps` shows postgres as `healthy`.

If it says a port is already in use, change `5432:5432` to `5433:5432` and `6333:6333` to `6335:6333` in `docker-compose.yml`, change the ports in `.env` to match, and run `docker compose up -d --force-recreate postgres qdrant`.

---

## Step 3 — Load the JSON

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m app.ingest.load_postgres data\json
python -m app.ingest.index_qdrant data\json --recreate --register
```
The first load command saves the card facts to Postgres. The second creates the search vectors in Qdrant (uses OpenAI, small cost).

---

## Step 4 — Run the app

```powershell
uvicorn app.api.main:get_app --factory --port 8000
```
Open http://127.0.0.1:8000 and ask a question.

---

## Adding cards later
Put the new JSON files in `data\json`, run the two commands in Step 3 again, then restart the app (Ctrl+C, run Step 4 again).

## If something goes wrong
- **401 from OpenAI:** the key in `.env` is wrong.
- **Can't connect to Postgres or Qdrant:** run `docker compose ps`. Make sure the ports in `.env` match `docker-compose.yml`, and use `127.0.0.1`, not `localhost`.
- **Docker errors:** start Docker Desktop and wait until it says it is running.

How the chatbot works inside: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
