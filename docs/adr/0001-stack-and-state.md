# ADR-0001: Python/FastAPI, React and ephemeral state

**Status:** Accepted  
**Date:** 2026-08-10  
**Deciders:** Stay.Tips maintainers

## Context

Provider Lab must emulate narrow HTTP, SOAP and SDK contracts, expose a separate Control API,
remain deterministic between resets and run as one isolated test container. The Stay.Tips API and
its provider tests already use Python, Uvicorn and pytest.

## Decision

- Use Python 3.14, FastAPI, Pydantic and Uvicorn for both server surfaces.
- Run two ASGI applications in one process so ports `9090` and `9091` share one runtime state.
- Use React and TypeScript for the management UI and generate its API types from Control OpenAPI.
- Put all mutable state behind `InMemoryStateStore`; use versioned JSON/CSV for portability.
- Do not add a database until a demonstrated persistence requirement appears.

## Options considered

| Option | Complexity | Fit | Main trade-off |
|---|---:|---:|---|
| Python/FastAPI + React | Medium | High | Two build toolchains |
| TypeScript end-to-end | Medium | Medium | Less alignment with provider clients and pytest |
| Python + server-rendered UI | Low initially | Medium | Harder rich traffic/dataset interaction |
| SQLite from phase one | Medium | Low | Persistence conflicts with disposable deterministic runs |

## Consequences

- Control API schemas and validation come from typed Python models.
- Provider adapters share core interfaces but never depend on one another.
- Reset is a cheap atomic replacement of runtime state.
- Parallel mutating tests still require separate processes/containers.
- A future SQLite implementation can satisfy the state interface without changing adapters.

