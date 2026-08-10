# Stay.Tips Provider Lab — Product and Architecture Specification

**Status:** Proposed  
**Date:** 2026-08-10  
**Target project:** `stay-tips-provider-lab`  
**Purpose of this copy:** portable specification to move unchanged into the future project repository.

## 1. Summary

Stay.Tips Provider Lab is a local, containerized simulator for the external
providers currently used by Stay.Tips. It lets the API exercise its real HTTP,
SOAP and SDK adapters against deterministic synthetic data without depending on
vendor sandboxes.

The application under test does not know that it is talking to a simulator. It
continues to use the normal provider clients and provider-specific URLs. In a
test environment those URL settings point to Provider Lab on localhost; in a
live environment they point to the real vendors.

Provider Lab is one container with two explicitly separated interfaces:

```text
Stay.Tips API ───────► :9090 provider-compatible interfaces
Developer / CI ─────► :9091 management UI and Control API
```

There is no `fake` mode, implicit URL derivation or alternative mock client in
the Stay.Tips API.

## 2. Goals

1. Simulate the external providers actively exercised by the current API and
   test flows.
2. Preserve the request and response contracts consumed by the real provider
   adapters: method, relative path, authentication shape, content type, status
   code, payload and state transition.
3. Support deterministic, stateful workflows such as start → poll → complete
   and request → callback.
4. Provide a browser-based management interface for datasets, traffic, state,
   callbacks and failure scenarios.
5. Import synthetic data from CSV without editing source fixtures.
6. Support controlled communication and provider failures so retry,
   idempotency, timeout and fail-closed behaviour can be tested.
7. Start and stop as an independent container before and after the tests.

## 3. Initial scope

The first release covers only integrations already used by Stay.Tips:

| Provider | Surface to simulate | Stateful behaviour |
|---|---|---|
| Apify | actor start, run polling, dataset reads | queued/running/succeeded/failed runs |
| Channex | properties, rooms, rate plans, bookings and messages used by the API | resource persistence, pagination and webhooks |
| OpenAPI SDI | company activation, document submission and status operations used by the API | submission state and callbacks |
| Turismo5 / ROSS1000 | WSDL and SOAP operations used for authentication and movement submission | accepted/rejected submissions |
| Stripe | only SDK operations exercised by current payment and check-in flows | customers, intents, confirmations and webhooks |

Mailpit remains a separate companion container because it already provides the
required SMTP implementation and inspection UI. Provider Lab must document how
to run alongside it, but must not reimplement SMTP.

Adding another provider requires a new provider adapter, contract fixtures and
contract tests. It must not require changes to the Provider Lab core.

## 4. Explicit URL configuration

Provider selection is entirely configuration-driven. Example test environment:

```dotenv
APIFY_BASE_URL=http://127.0.0.1:9090/apify/v2
CHANNEX_BASE_URL=http://127.0.0.1:9090/channex/api/v1
OPENAPI_SDI_API_URL=http://127.0.0.1:9090/sdi
TURISMO5_WSDL_URL=http://127.0.0.1:9090/turismo5/service?wsdl
STRIPE_API_BASE=http://127.0.0.1:9090/stripe
```

The production configuration keeps the corresponding real URLs. Provider Lab
does not require or permit a global `EXTERNAL_PROVIDER_MODE` setting in the API.

If an existing client has a hardcoded vendor URL, the API-side prerequisite is
limited to making that URL injectable. Its request construction and domain
behaviour must remain unchanged.

## 5. Container boundaries

The project produces one image and one runtime container:

```text
stay-tips-provider-lab
├── provider gateway       :9090
├── management server      :9091
├── in-memory state store
├── provider adapters
├── fault engine
└── request and event log
```

Both published ports bind to `127.0.0.1` in local development. In CI they are
reachable only inside the isolated job network. The image is test tooling and
must never be part of a production deployment.

Suggested lifecycle:

```bash
docker compose -f docker-compose.test.yml up -d provider-lab mailpit
./scripts/wait-for-provider-lab.sh
pytest ...
docker compose -f docker-compose.test.yml down
```

Provider Lab exposes independent readiness information for the provider and
management surfaces. Readiness means that routes, state store and configured
datasets are available; it does not mean every optional fixture is populated.

## 6. Provider-compatible surface

Each provider adapter owns:

- routes or protocol operations used by Stay.Tips;
- request validation;
- provider-specific authentication validation;
- response schemas and content types;
- state transitions;
- pagination and ordering rules where consumed;
- provider-domain errors;
- asynchronous callbacks and webhook signing.

Contract fidelity applies to the exact surface consumed by Stay.Tips, not to
the vendor's entire public API. When an official OpenAPI document, WSDL or
equivalent contract exists, its version and source must be recorded. Otherwise
the adapter maintains a consumer contract derived from the actual Stay.Tips
client and verified by tests.

Provider routes must not expose Provider Lab control operations. The control
plane lives exclusively on the management port.

## 7. Management UI

The management interface is served at `http://127.0.0.1:9091/` and uses only
the Control API. Business rules must not be duplicated in browser code.

### 7.1 Dashboard

The dashboard shows:

- every installed provider adapter and its readiness;
- current resource and job counts;
- active fault rules;
- pending callbacks and webhooks;
- recent request totals grouped by provider and result;
- a global reset action with explicit confirmation.

### 7.2 Provider detail

For each provider the UI shows:

- supported operations;
- current synthetic resources and workflow states;
- received requests and emitted responses;
- scheduled, delivered and failed callbacks;
- active provider-specific fault rules;
- actions to reset only that provider.

### 7.3 Request traffic

The section is named **Request Log** or **Traffic**, not journal. For every
request it stores and displays:

- timestamp and duration;
- provider and operation;
- method, URL, query, headers and body;
- response status, headers and body;
- matched fault rule;
- attempt number;
- generated callback or webhook references.

The log intentionally retains complete development payloads, including tokens,
passwords, documents and synthetic personal data. Provider Lab accepts only
synthetic development data and displays a permanent warning that real data must
not be loaded. The log can be cleared globally or per provider.

### 7.4 Callback management

The UI permits an operator to:

- inspect pending and delivered callbacks;
- deliver a pending callback immediately;
- delay, drop, duplicate or reorder callbacks;
- replay a previously delivered callback;
- inspect the callback request and API response.

## 8. Synthetic datasets and CSV import

The UI includes a Dataset section. Import workflow:

1. select the provider;
2. select a resource type;
3. download its CSV template;
4. upload a CSV file;
5. preview parsed records and validation results;
6. choose an explicit import mode;
7. apply the import atomically.

Supported modes:

| Mode | Behaviour |
|---|---|
| `validate_only` | validates and previews without modifying state |
| `replace` | replaces the selected resource dataset |
| `upsert` | updates existing IDs and inserts missing IDs |

An invalid row rejects the complete import. Errors include row, column,
received value and violated constraint. No implicit partial import is allowed.

Each resource type has a versioned CSV schema and downloadable example. JSON is
allowed inside a cell for contract fields that are structurally nested. Foreign
keys and required relationships are validated before committing the import.

CSV import is also available through the Control API for CI automation:

```http
POST /api/datasets/{provider}/{resource}/import?mode=replace
Content-Type: text/csv
```

The UI supports browsing, editing, deleting and exporting the resulting
synthetic records. All generated identifiers and timestamps can be fixed by the
dataset or derived deterministically from the active seed and clock.

## 9. Fault injection

Fault injection is configured through the management UI or Control API and is
never encoded into the provider-compatible request contract.

A fault rule identifies:

- provider;
- operation;
- optional request matcher;
- effect;
- activation count or persistent duration;
- optional ordered sequence;
- priority when more than one rule matches.

Initial effects:

| Category | Examples |
|---|---|
| Transport | latency, no response, disconnect, reset during response |
| Authentication | 401, 403, expired token |
| Transient HTTP | 429 with Retry-After, 502, 503 |
| Definitive HTTP | 400, 404, conflict, non-retryable rejection |
| Contract corruption | malformed body, missing field, wrong content type |
| Provider tool | accepted job later reaches a provider-specific failed state |
| Asynchronous | delayed, dropped, duplicated or reordered webhook |
| Data | empty, partial or paginated result within the provider contract |

Example Control API command:

```http
POST /api/faults
Content-Type: application/json

{
  "provider": "apify",
  "operation": "start_actor",
  "times": 2,
  "effect": {
    "type": "http_error",
    "status": 503
  },
  "then": {
    "type": "normal"
  }
}
```

Rules may describe sequences such as `503 → 503 → normal`. The matching result
and consumed sequence position are recorded in Traffic.

## 10. Determinism and isolation

Provider Lab has a controllable clock, random seed and identifier generator.
Reset restores all three along with datasets, jobs, callbacks, traffic and fault
rules.

Tests that mutate provider state or consume fault rules must have a dedicated
Provider Lab instance. Parallel workers receive separate containers or separate
ports; they must not share one mutable instance. Test-specific headers or hidden
branches in production provider clients are forbidden.

## 11. Control API

The minimum Control API surface is:

```text
GET    /api/health
GET    /api/providers
GET    /api/providers/{provider}
POST   /api/providers/{provider}/reset
POST   /api/reset

GET    /api/traffic
GET    /api/traffic/{requestId}
DELETE /api/traffic

GET    /api/faults
POST   /api/faults
DELETE /api/faults/{faultId}

GET    /api/datasets/{provider}/{resource}
POST   /api/datasets/{provider}/{resource}/import
GET    /api/datasets/{provider}/{resource}/export

GET    /api/callbacks
POST   /api/callbacks/{callbackId}/deliver
POST   /api/callbacks/{callbackId}/replay
DELETE /api/callbacks/{callbackId}

GET    /api/clock
PUT    /api/clock
```

The Control API must have its own OpenAPI specification. The browser UI derives
its client types from that contract.

## 12. Persistence

The default state store is in-memory and disappears with the container. This is
the correct behaviour for CI and isolated tests.

Named scenarios and datasets may be exported to versioned JSON or CSV fixture
files and imported at startup. A persistent database is outside the initial
scope and must not be introduced until a demonstrated use case requires it.

## 13. Suggested project structure

This specification is independent of implementation language. The target
repository should preserve these boundaries:

```text
provider-lab/
├── SPEC.md
├── README.md
├── Dockerfile
├── compose.example.yml
├── provider_lab/
│   ├── provider_gateway/
│   ├── management_api/
│   ├── management_ui/
│   ├── control/
│   ├── state/
│   ├── faults/
│   └── providers/
│       ├── apify/
│       ├── channex/
│       ├── sdi/
│       ├── turismo5/
│       └── stripe/
├── contracts/
├── fixtures/
└── tests/
```

Provider modules depend on shared state, clock, traffic and fault interfaces;
they do not depend on one another.

## 14. Test strategy

Every provider adapter requires:

1. contract tests for every consumed operation;
2. state-transition tests;
3. authentication and provider-domain error tests;
4. fault activation, exhaustion and reset tests;
5. callback signing and delivery tests where applicable;
6. one integration test using the unmodified Stay.Tips client pointed at
   localhost;
7. optional parity checks against the real vendor sandbox, run separately from
   deterministic CI.

The Control API requires schema validation, atomic CSV import tests, deterministic
clock/seed tests and concurrent isolation tests. The management UI requires
tests for the core operator flows rather than pixel-level snapshots.

## 15. Delivery phases

### Phase 1 — Skeleton and first useful path

- standalone container and two-port separation;
- health, reset, traffic and deterministic state;
- management UI shell;
- Apify happy path with CSV-backed datasets;
- API base URL injection where currently hardcoded.

### Phase 2 — Current critical providers

- Channex;
- OpenAPI SDI;
- Turismo5 SOAP;
- Stripe operations currently exercised by tests;
- callbacks and webhook inspection.

### Phase 3 — Resilience controls

- fault editor in the UI;
- transport, HTTP, provider-tool and asynchronous faults;
- ordered fault sequences;
- saved scenarios and exports.

## 16. Acceptance criteria

Provider Lab is ready for initial adoption when:

- it starts independently before the Stay.Tips test suite;
- the API uses normal provider clients configured only with localhost URLs;
- no API code branches on a fake/test mode;
- each implemented operation has a pinned consumer contract and validation;
- the UI can inspect complete traffic and provider state;
- CSV data can be validated, atomically imported and exported;
- at least one synchronous and one asynchronous provider flow are stateful;
- a test can configure latency, authentication failure, provider-tool failure
  and a transient error followed by success;
- reset makes the same scenario reproducible;
- parallel mutating tests use isolated Provider Lab instances;
- no component is included in a production deployment.

## 17. Non-goals

- reproducing every public endpoint offered by every vendor;
- replacing Mailpit;
- modifying production business behaviour to support tests;
- recording or importing production traffic or real personal data;
- acting as a proxy to real providers;
- providing a shared long-lived staging database in the initial release;
- silently switching between real and simulated providers.

## 18. Architectural decisions

1. **One provider-lab container, multiple provider adapters.** This minimizes
   operational setup while preserving domain separation in code.
2. **Explicit URLs, no fake mode.** Environment configuration alone selects the
   destination.
3. **Separate provider and management ports.** Management operations can never
   collide with or alter the simulated provider contract.
4. **Full synthetic traffic visibility.** The Request Log is designed for
   debugging and intentionally does not redact synthetic development values.
5. **CSV is an operator input, not the canonical internal model.** Imports are
   validated into typed provider resources before they enter state.
6. **Fault injection is deterministic state.** It is observable, countable,
   resettable and isolated per runtime instance.
7. **Contract fidelity covers the consumed surface.** The lab expands together
   with the production clients instead of pretending to implement entire vendor
   platforms.
