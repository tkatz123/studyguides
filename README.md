# Lecture Slides to Study Guides

IST 615 Cloud Management final project. Tyler Katz, Syracuse University, fall 2026.

Upload a lecture deck as a PDF and get back a structured study guide (summary, key concepts, definitions, practice questions with answers), stored and browsable by class. Everything runs serverless on Microsoft Azure.

Live site: https://stist615tk.z20.web.core.windows.net

## How it works

1. The page (static files in the `$web` container of storage account `stist615tk`) posts the PDF to the **Upload** function.
2. Upload saves it to the private `uploads` container as `{class}/{uuid}-{filename}` and returns 202 with the blob name.
3. A Blob Created event reaches the **Process** function through an Event Grid subscription.
4. Process sends the whole PDF to the `gpt-5-mini` deployment on Azure OpenAI (Responses API), which returns a guide matching `guide_schema.json`.
5. Process upserts the guide into Cosmos DB (database `studyguides`, container `guides`, partition key `/class`), using the upload uuid as its id.
6. The page polls **Get** until the guide exists, then shows it. **List** and **Delete** cover browsing and removal.

## Azure resources

All in resource group `rg-ist615-studyguides`, East US 2.

| Resource | Name | Notes |
|---|---|---|
| Storage account | `stist615tk` | Private `uploads` container; static website enabled (`$web`) |
| Function App | `func-ist615-tk` | Flex Consumption, Python, v2 programming model |
| Event Grid subscription | on `stist615tk` | Blob Created, subject begins with `/blobServices/default/containers/uploads/blobs/`, web hook to `process_upload` |
| Azure OpenAI | `aoai-ist615-tk` | Deployment `gpt-5-mini` |
| Cosmos DB | `cosmos-ist615-tk` | NoSQL API, serverless |
| Application Insights | `func-ist615-tk` | Function logs |

## API

Every route needs a function or host key in the `x-functions-key` header.

| Method and route | Returns |
|---|---|
| `POST /api/upload?class=&filename=` (raw PDF body) | 202 `{"blob": "<class>/<uuid>-<filename>"}`; 400 on bad input |
| `GET /api/guides?class=` | 200 `[{id, title, created_at}]`, newest first |
| `GET /api/guides/{id}?class=` | 200 with the whole guide; 404 if absent |
| `DELETE /api/guides/{id}?class=` | 204 (guide and its PDF deleted); 404 if absent |

Process has no route: it runs from the blob trigger (Event Grid source, required on Flex Consumption).

## Repository layout

```
function_app.py        the five functions
pipeline.py            model call (generate_guide), system prompt, document builder
guide_schema.json      strict JSON schema for a guide
requirements.txt       Function App dependencies
host.json              Functions host configuration
.funcignore            keeps frontend/ and local files out of the Function App deploy
frontend/              index.html, style.css, app.js, config.example.js
.github/workflows/     deploy-frontend.yml
```

## Configuration

The Function App reads five application settings. Locally they go in `local.settings.json` (gitignored); in Azure they are added by hand under the Function App's Environment variables, not with Upload Local Settings, which would also push local-only values.

| Setting | Value |
|---|---|
| `STORAGE_CONNECTION` | Connection string of `stist615tk` |
| `AOAI_ENDPOINT` | Base URL of `aoai-ist615-tk`, ending in `/` |
| `AOAI_KEY` | Azure OpenAI key |
| `AOAI_DEPLOYMENT` | `gpt-5-mini` |
| `COSMOS_CONNECTION` | Connection string of `cosmos-ist615-tk` |

For local runs, `local.settings.json` also needs `"AzureWebJobsStorage": "UseDevelopmentStorage=true"` and `"FUNCTIONS_WORKER_RUNTIME": "python"`.

The page reads `frontend/config.js` (gitignored). Copy `config.example.js` to `config.js` and paste the Function App's `default` host key. CORS on the Function App must allow the page's origin.

## Running locally

Needs Python, Azure Functions Core Tools 4, and the Azurite storage emulator (the blob trigger needs host storage).

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
# start Azurite (VS Code: "Azurite: Start"), then
func start
```

Event Grid cannot reach `localhost`, so fire Process by hand after an upload:

```bash
curl -X POST http://localhost:7071/admin/functions/process_upload \
  -H "Content-Type: application/json" \
  -d '{"input": "uploads/<class>/<uuid>-<filename>.pdf"}'
```

Local runs use the real Cosmos DB and Blob Storage named in `local.settings.json`.

## Deploying

**Function App:** deploy from VS Code (Azure Functions extension, Deploy to Function App). On a new app, add the five settings first, then create the Event Grid subscription on `stist615tk` with a web hook to:

```
https://<function app default domain>/runtime/webhooks/blobs?functionName=Host.Functions.process_upload&code=<blobs_extension system key>
```

Copy the default domain from the Function App's Overview blade (Flex Consumption gives a unique host name) and the key from App keys.

**Web page:** GitHub Actions (`.github/workflows/deploy-frontend.yml`) runs on every push to `master` that changes `frontend/`, writes `config.js` from a secret, and uploads `frontend/` to `$web`. Repository secrets:

- `AZURE_STORAGE_CONNECTION_STRING`: connection string of `stist615tk`
- `FUNCTION_HOST_KEY`: the Function App's `default` host key

## Known tradeoffs

- The host key is in the page's JavaScript, so anyone with the page can call the API, including Delete. CORS limits browsers only.
- The deployment secret is a full-access storage connection string; a SAS token scoped to `$web` would be tighter.
- Re-uploading the same deck creates a second guide. The upsert only makes repeated Event Grid deliveries harmless.
- Guides are AI-generated and can contain errors; the page labels them as such.

## Sources and AI use

Every code file opens with a Sources block linking the documentation it follows. The web page (`frontend/`) and the GitHub Actions workflow were generated with AI assistance (Claude, Anthropic), as were `guide_schema.json` and parts of `pipeline.py` and `function_app.py` listed in the final report. The rest of the Azure Functions Python was written by Tyler Katz.
