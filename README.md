# Stay.Tips Provider Lab

Local, deterministic simulator for external providers used by Stay.Tips. Implemented adapters
cover: 
- Apify
- Channex
- OpenAPI SDI
- Turismo5/ROSS1000
- Stripe
- AlloggiatiWeb
- OpenAPI e-signature,
- ISTAT
- and more to come...

with state inspection, datasets, traffic capture and ordered fault injection.

Provider-compatible endpoints listen on `9090`; the management UI and Control API listen on
`9091`. Provider Lab is test tooling and must not be deployed to production.

## Docker

Docker Compose is the recommended way to build and run the complete Lab, including the management
UI:

```bash
docker compose up --build -d
docker compose ps
```

Once the healthcheck reports `healthy`, the two surfaces are available at:

- Management UI: <http://127.0.0.1:9091/>
- Control API: <http://127.0.0.1:9091/api/docs>
- Provider gateway: <http://127.0.0.1:9090/>

Verify readiness from the command line:

```bash
curl --fail http://127.0.0.1:9090/health
curl --fail http://127.0.0.1:9091/api/health
```

Inspect logs or stop and remove the container with:

```bash
docker compose logs --follow provider-lab
docker compose down
```

Both published ports bind only to `127.0.0.1`. Provider state is in memory and is reset whenever
the container is recreated.

## Provider catalog

| Provider | Lab status | Protocol | Local prefix | Operations |
|---|---|---|---|---:|
| Apify | Implemented | HTTP JSON | `/apify/v2` | 3 |
| Channex | Implemented | HTTP JSON | `/channex/api/v1` | 30 |
| OpenAPI SDI | Implemented | HTTP JSON/XML + OAuth | `/sdi` | 10 workflows / 13 routes |
| Turismo5 / ROSS1000 | Implemented | SOAP 1.1/WSDL | `/turismo5/service` | 2 |
| Stripe | Implemented | HTTP form/JSON | `/stripe/v1` | 7 |
| AlloggiatiWeb | Implemented | SOAP 1.1/1.2 + WSDL | `/alloggiati/service.asmx` | 13 |
| OpenAPI e-signature | Implemented | HTTP JSON/PDF | `/esignature` | 3 |
| AirROI | Implemented | HTTP JSON | `/airroi/v1` | 20 |
| ISTAT Comuni | Implemented | CSV over HTTP | `/istat/comuni.csv` | 1 |

`Implemented` means that Provider Lab exposes the provider-compatible surface consumed by
Stay.Tips, with deterministic state, traffic capture and fault injection. It does not necessarily
mean that the adjacent Stay.Tips API already honors the corresponding local URL override; those
routing prerequisites are documented below.

## Local development

Python always runs from the repository virtual environment:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/provider-lab
```

In another terminal, build the UI:

```bash
cd frontend
npm install
npm run build
```

Open <http://127.0.0.1:9091/> for the UI or <http://127.0.0.1:9091/api/docs> for the Control API.
The UI provides a vertical provider selector and per-service controls for state, traffic, reset and
fault injection.

Target test configuration for the newly implemented adapters:

```dotenv
ALLOGGIATI_SERVICE_URL=http://127.0.0.1:9090/alloggiati/service.asmx
OPENAPI_ESIGNATURE_API_URL=http://127.0.0.1:9090/esignature
AIRROI_BASE_URL=http://127.0.0.1:9090/airroi/v1
ISTAT_COMUNI_URL=http://127.0.0.1:9090/istat/comuni.csv
```

## Exercise the Apify path

```bash
curl -X POST 'http://127.0.0.1:9090/apify/v2/acts/demo/runs?token=synthetic' \
  -H 'content-type: application/json' -d '{}'
curl 'http://127.0.0.1:9090/apify/v2/actor-runs/run-000001?token=synthetic'
curl 'http://127.0.0.1:9091/api/traffic'
```

## Verification

```bash
.venv/bin/ruff check .
.venv/bin/pytest
docker compose up --build
```

The complete product boundary and delivery phases remain in [SPEC.md](SPEC.md).

## Contract references

Provider-only consumer contracts live in `contracts/reference/`, separated from implementation
and fixtures. `contracts/control-api.openapi.json` remains outside that folder because it is the
generated contract of Provider Lab's own management API.

## Stay.Tips API prerequisite

The adjacent API still has three routing prerequisites before a full application E2E can use every
Lab surface: Apify declares its URL as a module constant; AlloggiatiWeb loads a vendored WSDL whose
`soap:address` points to production; OpenAPI e-signature selects between two hardcoded vendor URLs.
Those clients must honor `APIFY_BASE_URL`, `ALLOGGIATI_SERVICE_URL` and
`OPENAPI_ESIGNATURE_API_URL`, respectively, while retaining their current production defaults.
AirROI already accepts `AIRROI_BASE_URL`. The current adjacent API has no outbound municipalities
loader using `ISTAT_COMUNI_URL` yet; the Lab feed is ready for that consumer. No fake mode or
alternate client is required.
