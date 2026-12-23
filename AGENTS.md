# Istruzioni per gli agenti — Provider Lab

Leggi `README.md`, `SPEC.md` e `contracts/reference/README.md` prima di lavorare.

## Test (regola del CEO, 23/12/2026)

- Per ogni modifica lancia **solo i test veloci della parte toccata**: i file di test dei
  moduli modificati e di quelli che li usano direttamente. Deve durare pochi minuti.

  ```bash
  .venv/bin/ruff check <file modificati>
  .venv/bin/pytest tests/test_<parte toccata>.py
  ```

  Esempi: `src/provider_lab/providers/stripe/` → `tests/test_stripe.py`;
  `src/provider_lab/providers/alloggiati/` → `tests/test_alloggiati.py`;
  `src/provider_lab/management/` → `tests/test_control_api.py`;
  `src/provider_lab/core/faults.py` → `tests/test_provider_faults.py`;
  `scripts/drift_report.py` → `tests/test_drift_report.py`.
- Per una singola modifica **non** lanciare la suite completa (`.venv/bin/pytest` senza
  argomenti), **non** fare il confronto test per test con `main`, **non** lanciare test
  pesanti (build Docker, controlli di parità con ambienti reali).
- Se cambi solo documenti (`*.md`, `docs/`), non serve lanciare test.
- La suite completa gira una volta al giorno, di notte, su `main`; i test rossi diventano
  un task il giorno dopo.

## Altre regole

- Le chiamate verso ambienti di prova reali dei provider richiedono l'approvazione
  esplicita del CEO.
