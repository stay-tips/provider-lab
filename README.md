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
| Stripe | Implemented: payments, refunds, balance transactions, invoices, Billing Portal sessions, webhooks to the API | HTTP form/JSON | `/stripe/v1` | 11 |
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

## Exercise AlloggiatiWeb with the Lab clock

The API's `.env.example` points `ALLOGGIATI_SERVICE_URL` at port `19090`. Start the Lab on that
port (management API on `19091`):

```bash
PROVIDER_LAB_HOST=127.0.0.1 PROVIDER_LAB_PROVIDER_PORT=19090 PROVIDER_LAB_MANAGEMENT_PORT=19091 \
  .venv/bin/provider-lab
# API side: ALLOGGIATI_SERVICE_URL=http://127.0.0.1:19090/alloggiati/service.asmx
```

**Clock.** The Lab starts at `2026-01-01T00:00:00Z` (`PROVIDER_LAB_INITIAL_TIME`). Set it with
`PUT /api/clock` on the management port. The body is `{"now": <ISO 8601 datetime>}`. Give it an
offset, because the Lab stores and returns the time in UTC. Read it back with `GET /api/clock`.
`POST /api/reset` puts it back to the initial time.

```bash
curl -X PUT http://127.0.0.1:19091/api/clock \
  -H 'content-type: application/json' -d '{"now": "2026-12-24T10:00:00+01:00"}'
# {"now":"2026-12-24T09:00:00Z","seed":42}
curl http://127.0.0.1:19091/api/clock
```

**Credentials.** These are synthetic. `GenerateToken` accepts any non-empty `Utente`,
`Password` and `WsKey`, for example `LABTEST01` / `lab-password` / `lab-wskey`. An empty
field gets code 1 for `Utente`, 4 for `Password` and 5 for `WsKey`. Tokens last one hour of
Lab time, and they are bound to the `Utente` that requested them. Because tokens follow the
Lab clock, generate the token *after* you move the clock.

**Arrival date.** Like the live service (checked with `Test()` on 2026-12-23), the Lab accepts
only today's or yesterday's arrival, using the Lab clock in Italian civil time. An older
arrival is rejected for that record only. The call itself still answers
`TestResult/esito=true`. In `result/Dettaglio/EsitoOperazioneServizio`, the record gets
`esito=false`, `ErroreCod=12`, `ErroreDes=SCHEDINA_CAMPO_NON_CORRETTO` and
`ErroreDettaglio=Data di Arrivo Errata`, and `SchedineValide` is `0`:

```bash
P=http://127.0.0.1:19090/alloggiati/service.asmx
soap() { curl -s "$P" -H 'content-type: text/xml; charset=utf-8' \
  -H "soapaction: \"AlloggiatiService/$1\"" --data-binary \
  "<soap:Envelope xmlns:soap=\"http://schemas.xmlsoap.org/soap/envelope/\" xmlns:a=\"AlloggiatiService\"><soap:Body><a:$1>$2</a:$1></soap:Body></soap:Envelope>"; }
rec() { printf '16%s03%-50s%-30s1%s412058091RM100000100100000100IDENT%-20s412058091' \
  "$1" ROSSI MARIO 01/01/1990 AB12345; }   # 168-character record, arrival $1
T=$(soap GenerateToken '<a:Utente>LABTEST01</a:Utente><a:Password>lab-password</a:Password><a:WsKey>lab-wskey</a:WsKey>' \
  | sed -n 's:.*<ns1\:token>\([^<]*\)</ns1\:token>.*:\1:p')
soap Test "<a:Utente>LABTEST01</a:Utente><a:token>$T</a:token><a:ElencoSchedine><a:string>$(rec 22/12/2026)</a:string></a:ElencoSchedine>"
# with the clock at 24/12/2026: record esito=false, ErroreCod=12, "Data di Arrivo Errata"
# 23/12/2026 and 24/12/2026 give SchedineValide=1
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
  €0.25), `status: pending` and `available_on` seven days later at midnight UTC. A refund
  creates its own `txn_` (`type: refund`). The API learns the charge's `txn_` from the webhook
  events below.

In the Stripe run the invoices are issued with `InvoiceItem.create` + `Invoice.create`
(`auto_advance=false`, so Stripe never charges) + finalize, the second paid out of band (no money
moves); the open one is voided at the end. The Billing Portal step creates only a session, with
`return_url` `https://example.com/plab-verify`.

### Stripe: webhook events to the API (STA-70)

The Lab sends the API the events Stripe test mode emits for the payments it simulates, signed
like Stripe and retried until the API answers 2xx (`src/provider_lab/providers/stripe/webhooks.py`).
Each event is the whole object in `data.object`, with `api_version` `2026-02-25.clover` and
`livemode: false`. The header is `Stripe-Signature: t=…,v1=…`, so `stripe.Webhook.construct_event`
accepts it.

| Lab operation | Events, in order |
|---|---|
| `PaymentIntent.create` manual hold | `payment_intent.created`, `charge.succeeded`, `payment_intent.amount_capturable_updated` |
| `PaymentIntent.capture` | `charge.captured` (with `balance_transaction`), `payment_intent.succeeded` |
| `PaymentIntent.create` automatic (default `automatic_async`) | `payment_intent.created`, `charge.succeeded` (`balance_transaction: null`), `payment_intent.succeeded`, `charge.updated` (with `balance_transaction`) |
| `PaymentIntent.create` `capture_method=automatic` | `payment_intent.created`, `charge.succeeded` (with `balance_transaction`), `payment_intent.succeeded` |
| `PaymentIntent.create` with `pm_card_chargeDeclined` | HTTP 402 `card_error`; `payment_intent.created`, `charge.failed`, `payment_intent.payment_failed` |
| `PaymentIntent.cancel` | `payment_intent.canceled` |
| `Refund.create` | `refund.created`, `charge.refunded`, `refund.updated`, `charge.refund.updated` |

All 13 event types were compared with `GET /v1/events` of synthetic payments on test mode on
2026-12-25, without registering any webhook endpoint (`scripts/verify_live.py --live`), and all
13 matched. Stripe emits no event for customers, SetupIntents or invoices here, and the Lab
emits none either. It does not simulate Checkout Sessions, disputes or Connect transfers.

**Local setup.** Use the same *synthetic* secret on both sides, never the secret of a real Stripe
endpoint:

```bash
# Lab
PROVIDER_LAB_STRIPE_WEBHOOK_URL=http://127.0.0.1:8080/v1/webhooks/stripe \
PROVIDER_LAB_STRIPE_WEBHOOK_SECRET=whsec_provider_lab_local .venv/bin/provider-lab
# API (.env.local): STRIPE_API_BASE=http://127.0.0.1:9090/stripe
#                   STRIPE_WEBHOOK_SECRET=whsec_provider_lab_local
```

Or set it at runtime on the management port:

```bash
curl -X PUT http://127.0.0.1:9091/api/providers/stripe/webhooks/endpoint \
  -H 'content-type: application/json' \
  -d '{"url": "http://127.0.0.1:8080/v1/webhooks/stripe", "secret": "whsec_provider_lab_local"}'
curl http://127.0.0.1:9091/api/providers/stripe/webhooks/deliveries            # events and outcome
curl 'http://127.0.0.1:9091/api/providers/stripe/webhooks/deliveries?type=charge.updated'
curl http://127.0.0.1:9091/api/providers/stripe/webhooks/deliveries/<evt_id>   # body and attempts
curl -X POST http://127.0.0.1:9091/api/providers/stripe/webhooks/deliveries/<evt_id>/resend
```

The secret is never returned. The endpoint body also takes `enabled_events` (`["*"]`,
`["charge.*"]`, …) and `retry_schedule_seconds`. The default schedule is `10,60,300`
(`PROVIDER_LAB_STRIPE_WEBHOOK_RETRY_SCHEDULE`), so four attempts in all. Delivery statuses are:

- `pending`: queued, not tried yet;
- `retrying`: an attempt failed and another is scheduled;
- `delivered`: the API answered 2xx;
- `failed`: every attempt failed;
- `skipped`: never sent, with the reason (no endpoint, no secret, or the type is not enabled).

A manual resend always makes one attempt now. Events are delivered one at a time, in order, and
a failing event does not hold back the next ones. Event ids (`evt_…`) are unique across Lab
restarts, because the API drops an event id it has already seen. `POST /api/reset` clears the
events but keeps the endpoint.

**Delivery check against the API.** `tests/test_stripe_webhooks_api.py` is opt-in. With the API
running on the synthetic secret, set `PROVIDER_LAB_API_WEBHOOK_URL` and
`PROVIDER_LAB_API_WEBHOOK_SECRET` and run it. It checks that the API accepts the Lab's signature
and answers 401 `stripe_signature_invalid` to a wrong one.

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
