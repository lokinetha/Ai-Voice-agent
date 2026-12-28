# VoiceForge

A self-hosted platform for voice agents that speak English and Telugu. In the browser you can:

- create an agent from plain-text instructions, or clone one from recordings and transcripts of real conversations;
- give it documents (PDF, Word, text, scans) to answer from;
- talk to it live through the microphone, and interrupt it while it speaks.

Speech recognition (Whisper) and speech synthesis (Piper) run on your machine. The text of conversations,
documents and transcripts is sent to Google's Gemini API, which generates the answers and the search embeddings.

## Quick start

You need Docker, a [Gemini API key](https://aistudio.google.com/apikey) and about 12 GB of free disk space.

Windows (PowerShell, in this folder):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\setup.ps1   # creates .env and its secrets, checks the models
notepad .env                                                 # set GEMINI_API_KEY
python scripts\download_models.py                            # 3.2 GB, resumable; skips what is there
docker compose up -d --build                                 # with an NVIDIA GPU, see the next section
```

Linux and macOS: the same with `sh scripts/setup.sh` and `python3 scripts/download_models.py`.
Without Python on the machine: `docker run --rm -v "${PWD}:/w" -w /w python:3.12-slim python scripts/download_models.py`.

Open <http://localhost:8000> and sign up. The first account becomes the owner and closes public sign-up. The speech
models load in the background after the start; <http://localhost:8000/readyz> says `ready` when they are done.

The API reference is at <http://localhost:8000/docs>. Colleagues are added there, with `POST /api/v1/auth/register`:
the web page has no user management.

```
docker compose logs -f app     # follow the log
docker compose down            # stop; data stays in Docker volumes
```

## GPU or CPU

Live conversation is only comfortable with an NVIDIA GPU (4 GB of video memory is enough). Docker needs a current
NVIDIA driver, plus the NVIDIA Container Toolkit on Linux:

```
docker compose -f compose.yaml -f compose.gpu.yaml up -d --build
```

To make every later `docker compose` command use both files, add this line to `.env`:
`COMPOSE_FILE=compose.yaml;compose.gpu.yaml` (on Linux and macOS, `:` instead of `;`).

Without a GPU everything works, but recognising speech with `large-v3` on a CPU is slow, so expect to wait for each
answer, and it needs 3 to 4 GB of memory. A smaller model helps, at the price of accuracy:

| `--whisper` | Download | Trade-off |
|---|---|---|
| `large-v3` (default) | 3.1 GB | Best accuracy, slowest |
| `large-v3-turbo` | 1.6 GB | Faster; close to `large-v3` in English, somewhat weaker in Telugu |
| `small` | 0.5 GB | Fastest; usable in English, Telugu is recognised poorly |

Fetch one with `python scripts/download_models.py --whisper small` and set
`WHISPER_MODEL_PATH=models/faster-whisper-small` in `.env`, then run `docker compose up -d` again.

## Configuration

Settings live in `.env`; [.env.example](.env.example) lists all of them. Apply changes with `docker compose up -d`.

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | – | Required |
| `JWT_SECRET` | generated | Signs login tokens; at least 32 characters |
| `POSTGRES_PASSWORD` | generated | Letters and digits only. Only takes effect when the database is first created |
| `SIGNUP_MODE` | `first-user` | Who may create an organization: `first-user`, `open` or `closed` |
| `APP_PORT` | `8000` | Port on this machine |
| `APP_MEMORY` | `5g` | Memory limit of the app container |
| `GEMINI_MODEL` | `gemini-2.5-flash` | Model for conversations; `ANALYSIS_MODEL` overrides it for cloning and analysis |
| `WHISPER_MODEL_PATH` | `models/faster-whisper-large-v3` | Speech recognition model, relative to this folder |
| `MAX_UPLOAD_MB` | `25` | Largest accepted upload |
| `TRUSTED_PROXY_IPS` | – | Networks of your reverse proxy, see below |
| `CORS_ORIGINS` | – | Other websites that may call the API from a browser |

Inside Docker, `compose.yaml` sets `DATABASE_URL`, `QDRANT_URL`, `STORAGE_DIR` and the Whisper and Piper devices,
whatever `.env` says. Changing `EMBEDDING_MODEL` requires reindexing every knowledge base
(`POST /api/v1/knowledge-bases/{kb_id}/reindex`). Set `EMBEDDING_DIMENSION` before the first document is uploaded: it
cannot be changed afterwards.

A stronger `ANALYSIS_MODEL` may produce better clones; this has not been tested.

## Going public

The app listens on `127.0.0.1` only. Before other people use it:

1. **HTTPS reverse proxy.** Browsers allow the microphone only on HTTPS or localhost, so plain HTTP will not work.
   [Caddy](https://caddyserver.com) obtains certificates and passes WebSockets on by itself. Its whole `Caddyfile`:

   ```
   voice.example.com {
       reverse_proxy 127.0.0.1:8000
   }
   ```

2. **Visitor addresses.** Set `TRUSTED_PROXY_IPS=172.16.0.0/12` (Docker's own networks) in `.env`. Otherwise all
   visitors share the proxy's address, and one person's failed logins lock everybody out.
3. **Sign-up.** Keep `SIGNUP_MODE=first-user`, and sign up yourself before sharing the address. `open` lets anyone in.
4. **Costs and quota.** Every answer, document and cloning job is billed to your Gemini key. Cloning makes one call per
   conversation (more for a very long one) plus one. The app has no spending limit, so set quotas and a budget alert in
   Google Cloud. The free tier observed here allows 15 requests per minute for `gemini-3.5-flash-lite`, which is enough
   for about one caller.
5. **Privacy.** Recordings, transcripts and documents contain personal data. Get consent, and tell people that the
   text is processed by Google. Recordings uploaded for cloning are deleted after transcription, and their transcripts
   are cleared when the job ends. A failed job therefore needs a new upload.
6. **Voice licences.** The two Piper voices were trained on datasets with their own terms
   ([lessac](https://www.cstr.ed.ac.uk/projects/blizzard/2013/lessac_blizzard2013/license.html),
   [IndicTTS](https://www.iitm.ac.in/donlab/indictts)). Check them before commercial use.
7. **Backups.** See the next section.

## Backup and restore

A backup is the three Docker volumes plus `.env` (copy that yourself; it holds secrets). The app is offline meanwhile.
The commands work in PowerShell and in a Unix shell.

```
docker compose stop
docker run --rm -v voiceforge_postgres-data:/v/postgres -v voiceforge_app-data:/v/app -v voiceforge_qdrant-data:/v/qdrant -v "${PWD}/backup:/backup" postgres:16-alpine tar czf /backup/voiceforge.tgz -C /v .
docker compose start
```

Restore into an installation without data (a new machine, or after `docker compose down -v`, which **deletes** the
current data), with the `.env` from the same time:

```
docker compose create
docker run --rm -v voiceforge_postgres-data:/v/postgres -v voiceforge_app-data:/v/app -v voiceforge_qdrant-data:/v/qdrant -v "${PWD}/backup:/backup" postgres:16-alpine tar xzf /backup/voiceforge.tgz -C /v
docker compose up -d
```

## Development

Python 3.12 or newer. For OCR outside Docker, install Tesseract with the `eng` and `tel` languages.

```
pip install -e ".[dev]"
docker run -d --name vf-dev-pg -e POSTGRES_PASSWORD=dev -p 127.0.0.1:55432:5432 postgres:16-alpine
python -m pytest
```

The API tests create and drop their own databases on that throwaway server (`TEST_DATABASE_URL` points them
elsewhere) and are skipped when it is not running. No test calls Gemini. The tests in `backend/tests/integration/voice`
load the real speech models if they are in `models/`; add `--ignore backend/tests/integration/voice` to leave them out.
The web page has its own tests: `npm test` in `frontend/` (Node 22 or newer, no packages to install).

To run the app without Docker, create a database, set `DATABASE_URL` and `QDRANT_URL` in `.env` (see the end of
`.env.example`), then run the commands below. Without `QDRANT_URL` the app keeps the document search index in memory and
loses it at every restart.

```
docker run -d --name vf-dev-qdrant -p 127.0.0.1:6333:6333 -v vf-dev-qdrant:/qdrant/storage qdrant/qdrant:v1.15.4
alembic -c backend/alembic.ini upgrade head
uvicorn app.main:create_app --factory --app-dir backend/src
```

After changing a database model, run `alembic -c backend/alembic.ini revision --autogenerate -m "what changed"` and
review the generated file. The container applies migrations when it starts.

`requirements.lock.txt` pins what the image installs. After changing `pyproject.toml`, update it with this command, which
keeps the existing pins (add `--upgrade` after `compile` to move them):

```
docker run --rm -v "${PWD}:/w" -w /w python:3.12-slim sh -c "pip install -q uv && uv pip compile -q pyproject.toml --python-version 3.12 --no-annotate -o requirements.lock.txt"
```

## Architecture

One FastAPI process serves the API, the live-voice WebSocket and the static web page in `frontend/`. PostgreSQL holds
all records, Qdrant the document vectors, and a volume the uploaded files.

`backend/src` has one package per bounded context (`identity`, `organization`, `agent`, `playbook`, `prompt`,
`knowledge`, `processing`, `conversation`, `agent_runtime`, `voice`, `cloning`), each split into `domain`, `application`,
`infrastructure` and `presentation`. `app` wires them together. `docs/architecture` is the original design; it
describes more than is built.

A live turn: microphone audio → Whisper → the agent's prompt, history and matching document passages → Gemini, streamed →
Piper, sentence by sentence → browser.

## Known limits

- No phone calls. That needs an account with a telephony provider and an adapter for it; today agents talk in the browser.
- One process on one machine. Speech models, background jobs and login rate limits live in memory, so do not run
  several copies. Simultaneous conversations share one GPU or CPU and slow each other down.
- English and Telugu voices only.
- Cloning copies how an agent talks and what it does. It does not copy the speaker's voice.

## Troubleshooting

- **"PostgreSQL rejected the password"** in the app log: `POSTGRES_PASSWORD` was changed after the database was created.
  Put the old value back, or give the database the new one:
  `docker compose exec postgres psql -U voiceforge -c "ALTER USER voiceforge PASSWORD 'new-value'"`
- **Port already in use:** set another `APP_PORT` in `.env`.
- **`/readyz` says `speech_models: failed`:** usually a model file is missing. Download it with
  `python scripts/download_models.py`, then run `docker compose restart app`: models are only checked at the start.
  `docker compose logs app` has the reason.
- **Answers are very slow although `compose.gpu.yaml` is used:** if the log says `Whisper cannot use CUDA`, speech
  recognition is running on the CPU. Check the NVIDIA driver and free video memory, then run
  `docker compose restart app`. `/readyz` does not report this.
- **The app container keeps restarting without an error:** probably out of memory. Use a smaller Whisper model, or give
  Docker more memory and raise `APP_MEMORY`.
