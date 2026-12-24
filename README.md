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

Once the healthcheck reports `healthy`, the services and HTTP surfaces are available at:

- Management UI: <http://127.0.0.1:9091/>
- Control API: <http://127.0.0.1:9091/api/docs>
- Provider gateway: <http://127.0.0.1:9090/>
- Mailpit inbox: <http://127.0.0.1:8025/>

Verify readiness from the command line:

```bash
curl --fail http://127.0.0.1:9090/health
curl --fail http://127.0.0.1:9091/api/health
curl --fail http://127.0.0.1:8025/api/v1/info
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
| Channex | Implemented: whole property, inventory, ARI, channels, Messages app, webhooks | HTTP JSON | `/channex/api/v1` | 93 |
| OpenAPI SDI | Implemented | HTTP JSON/XML + OAuth | `/sdi` | 10 workflows / 13 routes |
| Turismo5 / ROSS1000 | Implemented | SOAP 1.1/WSDL | `/turismo5/service` | 2 |
| Stripe | Implemented: payments, refunds, balance transactions, invoices, Billing Portal sessions | HTTP form/JSON | `/stripe/v1` | 11 |
| AlloggiatiWeb | Implemented from official manuals/tables | SOAP 1.1/1.2 + WSDL | `/alloggiati/service.asmx` | 13 |
| OpenAPI e-signature | Implemented | HTTP JSON/PDF | `/esignature` | 3 |
| AirROI | Implemented | HTTP JSON | `/airroi/v1` | 20 |
| ISTAT Comuni | Implemented | CSV over HTTP | `/istat/comuni.csv` | 1 |
| PayPal | Implemented | HTTP JSON + OAuth | `/paypal` | 5 |
| Klarna | Implemented | HTTP JSON + Basic auth | `/klarna` | 4 |
| Heylight | Implemented | HTTP JSON | `/heylight` | 2 |
| Monerium | Implemented | HTTP JSON | `/monerium` | 2 |
| Mollie | Implemented | HTTP JSON | `/mollie/v2` | 2 |
| CiaoBooking | Implemented consumer contract | HTTP JSON + webhook | `/ciaobooking/v1` | 10 |
| Twilio | Implemented | HTTP form + Basic auth | `/twilio/2010-04-01` | 2 |
| Meta WhatsApp | Implemented | Graph HTTP JSON | `/whatsapp/v21.0` | 1 |
| Slack | Implemented | HTTP JSON webhook | `/slack/webhook` | 1 |
| Anthropic | Implemented | HTTP JSON | `/anthropic/v1` | 1 |
| Alibaba DashScope | Implemented | OpenAI-compatible HTTP JSON | `/dashscope/v1` | 1 |
| DeepL | Implemented | HTTP form/JSON | `/deepl/v2` | 1 |
| GitHub | Implemented | HTTP JSON/raw content | `/github/api`, `/github/raw` | 5 |
| Pinata | Implemented | HTTP multipart/JSON | `/pinata` | 2 |
| Backblaze B2 | Implemented | S3-compatible HTTP | `/b2` | 3 |
| Camino Plugin | Implemented | HTTP JSON | `/camino/api/v1` | 10 |
| SMTP / Mailpit | Companion service | SMTP | `127.0.0.1:1025` | — |
| External CRM | Implemented dynamic sink | HTTP webhook + HMAC | `/callbacks/external-crm/{fixture}` | 1 |

`Implemented` means that Provider Lab exposes the provider-compatible surface consumed by
Stay.Tips, with deterministic state, traffic capture and fault injection. The adjacent Stay.Tips
API honors the local URL overrides listed below while retaining production provider defaults.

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
PAYPAL_API_URL=http://127.0.0.1:9090/paypal
KLARNA_API_URL=http://127.0.0.1:9090/klarna
HEYLIGHT_API_URL=http://127.0.0.1:9090/heylight
MONERIUM_API_URL=http://127.0.0.1:9090/monerium
CIAOBOOKING_BASE_URL=http://127.0.0.1:9090/ciaobooking/v1
TWILIO_API_BASE=http://127.0.0.1:9090/twilio
WHATSAPP_API_BASE=http://127.0.0.1:9090/whatsapp/v21.0
SLACK_WEBHOOK_URL=http://127.0.0.1:9090/slack/webhook/services/local/stay-tips/synthetic
ANTHROPIC_BASE_URL=http://127.0.0.1:9090/anthropic
DASHSCOPE_BASE_URL=http://127.0.0.1:9090/dashscope/v1
DEEPL_SERVER_URL=http://127.0.0.1:9090/deepl
GITHUB_API_URL=http://127.0.0.1:9090/github/api
GITHUB_RAW_URL=http://127.0.0.1:9090/github/raw
PINATA_API_BASE=http://127.0.0.1:9090/pinata
B2_ENDPOINT=http://127.0.0.1:9090/b2
CAMINO_PLUGIN_URL=http://127.0.0.1:9090/camino
SMTP_SERVER=127.0.0.1
SMTP_PORT=1025
```

## Exercise the Apify path

```bash
curl -X POST 'http://127.0.0.1:9090/apify/v2/acts/demo/runs?token=synthetic' \
  -H 'content-type: application/json' -d '{}'
curl 'http://127.0.0.1:9090/apify/v2/actor-runs/run-000001?token=synthetic'
curl 'http://127.0.0.1:9091/api/traffic'
```

## Verification

For each change, run only the fast tests of the touched area (the test files of the modified
modules and of their direct users), as described in [AGENTS.md](AGENTS.md):

```bash
.venv/bin/ruff check <changed files>
.venv/bin/pytest tests/test_<touched area>.py
```

Do not run the full suite, a test-by-test comparison with `main` or heavy tests (Docker build,
real sandbox parity) for a single change; documentation-only changes need no tests. The full
suite (`.venv/bin/pytest`) runs once a day, at night, on `main`; failing tests become a task the
next day.

The complete product boundary and delivery phases remain in [SPEC.md](SPEC.md).

## Verification against the real test environments

`scripts/verify_live.py` sends the same synthetic requests to the Lab (in process) and to the
providers' test environments, and compares status codes, response structure and types, the
fields the API reads and error codes (for AlloggiatiWeb also the SOAP envelope and the official
tables). Without `--live` it only prints the plan: it makes no network call, so it never runs in
CI or in the nightly suite.

```bash
.venv/bin/python scripts/verify_live.py                       # plan only
.venv/bin/python scripts/verify_live.py --live \
  --env-file ../api/.env --env-file ../api/.env.local --out var/verify-live
```

Guards checked before any call: the Stripe key must start with `sk_test_`/`rk_test_`, the Channex
base URL host must be `staging.channex.io`, and the AlloggiatiWeb client can only build
`GenerateToken`, `Authentication_Test`, `Test` (dry run) and `Tabella` (`Send` and `Ricevuta`
are not implemented). Objects written to Channex staging carry the `PLAB-VERIFY-` prefix and are
removed at the end; the report holds shapes only, with identifiers and secrets masked. Calls to
the real environments need the CEO's approval (granted for test environments and synthetic data
on 2026-12-23, STA-51). Operations that matched are marked `verified` in
`contracts/reference/*/consumed-surface.yaml`, with date, environment and provider API version.

### Channex: what the verification covers (STA-54)

For Channex the Lab reproduces the whole resource as staging answers it, defaults included, not
only the fields the API reads: the property's Edit, Content (photos), Settings, Policies, Tax
Sets, Taxes and Webhooks sections and its deletion; room types and rate plans; availability,
restrictions and prices written and read by date range; groups; the application catalogue and
the Messages app installation; message threads (403 `forbidden` while no property of the account
has the Messages app); channels with their mapping, activation, deactivation and deletion.
Catalogues read from staging (facilities, applications, channel adapters) are in
`src/provider_lab/providers/channex/data/`. Message threads come only from OTAs: in the Lab
`POST /channex/lab/guest_messages` plays the guest.

Rules of the Channex run, on top of the `PLAB-VERIFY-` prefix and the final sweep:

- the Messages app is installed only on the run's own property;
- webhooks and the Open Channel connection point only at `https://example.com/plab-verify`;
- channels are created only on the run's own property; the only OTA hotel probed is the
  Booking.com test hotel Channex publishes for staging (`5868189`), never a real hotel, listing
  or Airbnb account; a channel is activated only on an OTA test environment.

The official documentation pages are pinned in `contracts/reference/channex/docs/` (URL and
SHA-256 in `sources.json`; refresh or check with `scripts/official_specs.py channex-docs`).

### Stripe: invoices, Billing Portal, balance transactions (STA-66)

`Invoice.list`, `billing_portal.Session.create` and `BalanceTransaction.retrieve` answer the whole
resource as Stripe test mode does with API version `2026-02-25.clover`, defaults included
(`src/provider_lab/providers/stripe/billing.py`); all three were verified on 2026-12-24.

- **Invoices.** The API only lists them, Stripe Billing issues them: in the Lab
  `POST /stripe/lab/invoices` with `{"customer", "amount", "currency"?, "status"?, "description"?,
  "line_description"?, "metadata"?}` issues a one-line invoice for a Lab customer (`status`
  `draft`, `open` (default), `paid` out of band, `void`). `Invoice.list` filters by `customer` and
  `status`, newest first, paged with `limit`/`starting_after`/`ending_before`;
  `hosted_invoice_url` and `invoice_pdf` are Lab pages under `/stripe/lab/invoices/`.
- **Billing Portal.** A session on the account's default configuration (created with the first
  session); its `url` is a Lab page with the link back to `return_url`.
- **Balance transactions.** Capturing a charge (automatic or `PaymentIntent.capture`) creates its
  `txn_` on the captured amount, with the fee test mode charged on `pm_card_visa` (3.15% +
  €0.25), `status: pending` and `available_on` seven days later at midnight UTC. The API learns
  the id from the charge webhook, which the Lab does not send yet: read it in the `charges` of
  `GET /api/providers/stripe/state` (management app).

In the Stripe run the invoices are issued with `InvoiceItem.create` + `Invoice.create`
(`auto_advance=false`, so Stripe never charges) + finalize, the second paid out of band (no money
moves); the open one is voided at the end. The Billing Portal step creates only a session, with
`return_url` `https://example.com/plab-verify`.

## Contract references

Provider-only consumer contracts live in `contracts/reference/`, separated from implementation
and fixtures. `contracts/control-api.openapi.json` remains outside that folder because it is the
generated contract of Provider Lab's own management API.

## Stay.Tips API routing

The adjacent API clients honor the URL variables shown above and keep their production defaults
when an override is absent. The current API has no outbound municipalities loader using
`ISTAT_COMUNI_URL`; that Lab endpoint is available for the future import workflow.

CiaoBooking is explicitly marked as a consumer contract: its deterministic surface follows the
operations used by the Stay.Tips adapter. The vendor publishes an official documentation portal,
but no versioned vendor OpenAPI contract is bundled here; vendor compatibility therefore remains
a separate credentialed mapping step.

SMTP is delegated to the Mailpit companion container. External CRM webhooks remain
fixture-selected dynamic URLs; the Lab exposes a catch-all sink for those fixtures without adding
a fixed application-side provider base.
