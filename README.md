# SmartoAI

SmartoAI is a multi-agent workspace built with FastAPI, asyncio, Supabase Auth and PostgreSQL, and plain HTML, CSS and JavaScript. One Python process serves the UI, API and live SSE updates. Docker Compose runs the Python application and a private Redis service. Supabase and the model providers remain external services.

## Redis and token usage

Python uses the asynchronous Redis client to look up model requests by a SHA-256 fingerprint of the user or guest, mode, step, provider, model, input, system prompt and generation settings. Matching requests share a response for 10 minutes. Concurrent duplicates wait for the first answer. The cache stores successful text responses, which may include information from your input. It never stores API credentials or a raw request in the cache key. Keep the cache private.

Cached steps show up in the timeline and add no provider calls or tokens. A guest task still counts as one submission. The engine sends shorter handoffs and limits intermediate answers. The final step keeps the agent’s configured output limit. Provider connection tests always make a live call.

Compose and Render set `REDIS_URL`. When running Python directly, set it to your server’s URL in `.env`, for example `redis://127.0.0.1:6379/0`. `RESPONSE_CACHE_SECONDS` controls expiry from 1 to 1800 seconds. A missing or unreachable cache leaves generation available without cache savings. `/healthz` reports `disabled`, `unavailable` or `connected`. Guest quotas remain in SQLite or Supabase so cache eviction cannot reset them.

## Guest access

The homepage accepts a task without an account. Select a team and workflow mode or keep the defaults. **Run task** sends the brief and relevant context to the configured providers. Avoid sensitive information. Open each node to see its work, then copy the final answer from **Result**.

- Each browser gets three accepted workflows. Cancelling or failing after acceptance still uses one. Invalid input and requests rejected before execution do not count. Retries and fallback calls are part of the same prompt.
- A signed HTTP-only cookie identifies the browser for up to 400 days. A server-side transaction enforces the limit even when multiple tabs submit. This is a per-browser trial. Clearing cookies or using another browser can start a new identity. **GUEST_DAILY_LIMIT** caps the whole deployment at 60 guest starts per UTC day by default.
- One guest run can execute per browser, with five concurrent guest runs across the server. A run is limited to 2,400 prompt characters, up to 12 model calls and 150 seconds. Lower server limits still apply.
- Guest answers stay in process memory for 30 minutes after the run ends or until the service restarts. Signing in saves future authenticated runs. Guest text is never written to Supabase or SQLite by this application. Model providers may retain submissions according to their own terms.
- Local HTTP uses SQLite for counters only. Docker Compose keeps them in the `guest-data` volume. Render uses the private Supabase quota function so counts survive redeploys. A separate `GUEST_SECRET` is generated on Render. Locally the Supabase secret is the fallback signing key. Changing the signing key invalidates guest cookies.

## Deploy on Render

1. Run [schema.sql](schema.sql) in the Supabase SQL Editor if the guest quota function is missing. The Redis update needs no new SQL. Confirm the email and JWT settings below. The guest quota function needs the updated SQL.
2. Create a private GitHub repository and upload the source files with `render.yaml`, `Dockerfile`, `requirements.txt` and `static/` directly at the repository root. If using the delivery ZIP, extract it first and upload its contents. Keep the dotfiles. Never upload `.env`, `.venv`, `.local` or the image archive. Replace any previously exposed keys before publishing.
3. Open the [Render dashboard](https://dashboard.render.com/), choose **New → Blueprint**, connect the repository and choose the branch. Keep the default `render.yaml` path. The [Blueprint](https://render.com/docs/infrastructure-as-code) declares one free Docker web service and one private free Key Value instance. Render supplies REDIS_URL automatically. If your workspace already has a free Key Value instance, use manual setup below and reuse its internal URL.
4. Enter the nine prompted values from your local configuration. These are `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `CLOUDFLARE_ACCOUNT_ID`, `CLOUDFLARE_API_TOKEN`, `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `SUPABASE_SECRET_KEY` and `SUPABASE_JWKS_URL`. Use raw values without quotes, Markdown or backslashes. Review the service and apply the Blueprint. Future secret changes belong in the service's **Environment** page. See [Render secret handling](https://render.com/docs/blueprint-spec#setting-environment-variables).
5. When the service shows **Live**, copy its actual HTTPS URL. In Supabase **Authentication → URL Configuration**, set **Site URL** to that URL and add it with a trailing slash to **Redirect URLs**. Keep the local redirect if needed. The backend reads [RENDER_EXTERNAL_URL](https://render.com/docs/environment-variables) automatically. For a custom domain set `APP_ORIGIN` to that HTTPS origin on Render, redeploy, and update the Supabase URLs too.
6. Visit `/healthz` on the deployed domain and expect `{"status":"ok","cache":"connected"}`. Open the homepage in a fresh browser, run a guest example and confirm that the count drops to two. Test an email confirmation or password reset and run a signed-in workflow. The health endpoint checks HTTP and reports cache connectivity. The guest and login checks verify the external services.

For manual setup, create or reuse a [Render Key Value instance](https://render.com/docs/key-value) in the same region as the web service. Set `REDIS_URL` on the web service to its internal connection URL. Then use **New → Web Service**, select Docker, use `./Dockerfile` with context `.` and health check `/healthz`. Leave the start command blank. Set the same nine variables, `GUEST_STORE=supabase`, and a long random `GUEST_SECRET`. The Docker command binds to [0.0.0.0 and Render's PORT](https://render.com/docs/web-services#port-binding). Keep one instance and one Uvicorn worker for the in-memory scheduler. [Free services](https://render.com/docs/free) can spin down when idle, so the first request may take longer.

## Docker on Windows

Use Docker Desktop in Linux container mode. Create `.env` from `.env.example` if needed and populate it locally. Stop any existing Python server on port 8000 first. The commands below use PowerShell.

```powershell
Set-Location D:\SmartoAI
docker compose up --build -d
docker compose ps
Invoke-RestMethod http://127.0.0.1:8000/healthz
docker compose logs --tail 50
```

Open [SmartoAI](http://127.0.0.1:8000/). Compose manages Redis automatically. Stop with `docker compose down`. To use the supplied Linux x86-64 image archive instead of building, run these commands in the same folder.

```powershell
docker image load -i .\smartoai-redis-linux-amd64.tar
docker compose up --no-build -d
```

The [Dockerfile](Dockerfile) builds from the official Python 3.12 slim image. The application runs as UID 10001. Compose binds to loopback, drops capabilities and makes the root filesystem read-only. The runtime receives credentials from the environment. The build context excludes local keys and databases.

## Set up Supabase once

1. Open the matching project in the [Supabase dashboard](https://supabase.com/dashboard). Use a dedicated project or confirm there are no unrelated tables with these names. This script sets privileges on the 11 workspace tables and one private guest budget table.
2. Choose **SQL Editor → New query**, paste the whole contents of [schema.sql](schema.sql), and select **Run**. [database.sql](database.sql) is an identical copy. Run only one. The transaction is safe to repeat against this version of the schema. Existing unrelated schemas are not migrated.
3. In **Authentication → Providers**, enable **Email** and allow new sign-ups. You can leave email confirmation enabled. Keep the default confirmation and recovery link templates. In **Authentication → URL Configuration**, add `http://127.0.0.1:8000/` to **Redirect URLs**. For a local-only project set **Site URL** to `http://127.0.0.1:8000`. See [Supabase redirect URLs](https://supabase.com/docs/guides/auth/redirect-urls).
4. Enable the Data API with `public` exposed and use an asymmetric [JWT signing key](https://supabase.com/docs/guides/auth/jwts) with ES256 or RS256. Use the publishable and backend secret API keys for the same project. No database password is required.
5. The first authenticated workspace load creates the profile. As soon as an approved provider is available it also seeds seven agents and five teams, once per user. Deleting an agent removes its team memberships and preserves past run details.

## Run locally on Windows

For a fresh installation, create the virtual environment as described below. Keep `.env` private. [Supabase secret keys](https://supabase.com/docs/guides/api/api-keys) have elevated access.

In PowerShell, run these commands to start the server when it is stopped.

```powershell
Set-Location D:\SmartoAI
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --no-access-log
```

Open [SmartoAI](http://127.0.0.1:8000/). Try a guest task or choose **Sign in → Sign up**, confirm your email if prompted, then sign in. Keep the server running while following an email link. Use the same hostname as the redirect URL. **Forgot password?** uses the same callback.

Press `Ctrl+C` to stop a terminal-launched server. If port 8000 is already serving SmartoAI, use the existing instance. To restart a background instance after editing the environment, first verify the listener belongs to this project.

```powershell
$server = Get-NetTCPConnection -LocalAddress 127.0.0.1 -LocalPort 8000 -State Listen
Get-CimInstance Win32_Process -Filter "ProcessId = $($server.OwningProcess)" | Select-Object ProcessId,CommandLine
# Only after identifying the local SmartoAI server and letting active runs finish
Stop-Process -Id $server.OwningProcess
```

Use one worker. Run state and cancellation handles are local to this process. The app checkpoints to PostgreSQL during execution and after completion. A later workspace load marks interrupted runs as failed. Runs cannot resume after a restart.

### Fresh installation or rebuilding the virtual environment

Use Python 3.12. From the project folder in PowerShell, run the following commands, then use the launch command above. No Node.js installation or build step is needed.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath .env)) { Copy-Item .env.example .env }
```

For a fresh configuration, fill in the nine variables listed in [.env.example](.env.example). Use plain values without Markdown formatting. The Supabase URL ends in `.supabase.co` and the JWKS URL adds `/auth/v1/.well-known/jwks.json`. The Cloudflare token needs access to list and run Workers AI models in the selected account. Restart after editing values. Existing system environment variables take precedence.

## Run a real example

1. In **Providers**, check discovered models. **Test connection** makes a short live generation request using only the selected model and records its duration and any reported tokens.
2. On **Overview**, select **Try a sample**. The library challenge uses Planner, Analysis, Writing and Reviewer when available. Review the prompt, assigned agents, fallback permission and budgets. Check the approval box and select **Run workflow**. The app sends the task and relevant context to those services.
3. Choose any node to inspect its assignment, dependencies, shared input, output and provider attempts. Pan the graph horizontally for long workflows. **Messages** shows transmitted excerpts. **Timeline** shows ordered events. **Result** renders Markdown and supports copying. **Cancel** stops local work. An already submitted request may still count toward a provider quota.
4. Open **Workflows** to revisit results or **Analytics** to check completion rates, fallbacks, response times and token coverage. Connection tests count toward provider usage. Missing usage stays unavailable.

## Orchestration and limits

- Automatic selection scores the task against agent roles, descriptions and capability keywords. You can instead choose agents or a saved team, with responsibility and model overrides per member. Manual selection and teams support up to eight agents.
- A planning call matches assignments to the chosen specialists. A malformed plan falls back to their configured responsibilities. Python validates the dependency graph and schedules ready tasks with asyncio. A selected supervisor can reassign a failed step once when fallback is enabled.
- **Parallel** fans out independent work. **Sequential** passes outputs in order. **Hierarchical** adds a lead integration step. **Conditional** lets the planner skip review on low-risk work. **Consensus** gathers independent proposals and votes before synthesis. Choose multiple specialists to get independent perspectives.
- A review can request one revision. The final agent consolidates the results. Shared messages are bounded excerpts. Full returned answers and execution inputs remain inspectable. A task may try up to three eligible model choices per assignment and retry a transient failure once per choice. All attempts share the run budget.
- Defaults are 100 agents per profile, 24 model calls, 300 seconds per workflow, 40 seconds per provider attempt and three simultaneous runs per user. See [.env.example](.env.example) for overrides. Server limits are 7–1000 agents, 3–100 calls and 10–1800 seconds. A workflow can request smaller call and time budgets.

## Free-tier models and privacy

SmartoAI checks the provider catalogs on demand and caches them for five minutes. Each provider's `*_MODELS` setting narrows the approved models in [providers.py](providers.py). OpenRouter also accepts explicit `:free` IDs with zero catalog token prices and zero maximum request and token prices. Unavailable IDs are excluded. No paid-only model is used as fallback.

**Use free-plan accounts without paid overages.** SmartoAI cannot verify your billing plan or remaining balance from the model catalogs. Some services also offer these model IDs on billed accounts. Review [Gemini pricing](https://ai.google.dev/gemini-api/docs/pricing), [Groq limits](https://console.groq.com/docs/rate-limits), [Workers AI allocations](https://developers.cloudflare.com/workers-ai/platform/pricing/) and [OpenRouter free models](https://openrouter.ai/docs/guides/routing/model-variants/free). Restrict `ENABLED_PROVIDERS` or disable fallback for a run to control where data goes.

Only the `static` folder is served as assets. Sessions use HTTP-only cookies and server-side signature, expiry, issuer, role and audience verification. Supabase RLS permits authenticated users to read only their own records. Writes use backend-only credentials and derive ownership from the verified token. Use loopback locally and HTTPS for public deployments. The secret key can bypass RLS.

There is no live web search, arbitrary tool execution, shell, code runner, or agent-initiated external action. Model responses remain text. Review claims, links and proposed actions yourself. Never paste credentials into a task. Signed-in run content and logs are stored in your Supabase project.

## Tests and troubleshooting

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
```

The automated suite uses isolated adapters and locally signed test JWTs. It needs no live service and spends no quota. Use **Try a sample** for a live integration check.

- **Workspace setup** means the app could not access the schema. Check the project, SQL execution, Data API and backend key. Wait for the schema cache to refresh, then retry.
- **Email links** must point at the running local app. Check redirect URLs, email delivery limits and spam folders.
- **Provider unavailable** means its catalog could not be checked or contains no approved ID. Verify credentials, permissions, model settings and free quota. Select **Refresh catalogs**.
- **Budget exhausted** means the run hit a set limit. Reduce team size or raise the limits before retrying.

DM Sans, Source Serif 4 and Lucide are served locally. Their notices are in [static/licenses.txt](static/licenses.txt). The redesign used [Unslop by Damir Sokolovsky](https://github.com/heydamir/unslop), licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The original worktable illustration was generated for SmartoAI.


