"""Safety properties of scripts/verify_live.py. None of these tests touches the network."""

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("verify_live", ROOT / "scripts/verify_live.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_live"] = module  # dataclasses resolve annotations through sys.modules
    spec.loader.exec_module(module)
    return module


verify = load()


def test_without_live_flag_nothing_is_called(monkeypatch, capsys):
    def no_network(*args, **kwargs):
        raise AssertionError("network used without --live")

    monkeypatch.setattr(verify, "live_client", no_network)
    monkeypatch.setattr(verify, "lab_client", no_network)
    assert verify.main([]) == 0
    assert "Plan only" in capsys.readouterr().out


def test_live_without_variables_stops_before_any_call(monkeypatch, tmp_path):
    def no_network(*args, **kwargs):
        raise AssertionError("network used without variables")

    monkeypatch.setattr(verify, "live_client", no_network)
    for name in ("STRIPE_PRIVATE_KEY", "CHANNEX_API_KEY", "CHANNEX_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    empty = tmp_path / ".env"
    empty.write_text("")
    assert verify.main(["--live", "--env-file", str(empty), "--providers", "stripe"]) == 2


@pytest.mark.parametrize("key", ["sk_live_x", "rk_live_x", "pk_test_x", ""])
def test_stripe_guard_refuses_non_test_keys(key):
    with pytest.raises(verify.GuardError):
        verify.guard_stripe({"STRIPE_PRIVATE_KEY": key})
    verify.guard_stripe({"STRIPE_PRIVATE_KEY": "sk_test_x"})
    verify.guard_stripe({"STRIPE_PRIVATE_KEY": "rk_test_x"})


@pytest.mark.parametrize(
    "url",
    [
        "https://app.channex.io/api/v1",
        "https://staging.channex.io.evil.example/api/v1",
        "https://evil.example/staging.channex.io",
    ],
)
def test_channex_guard_accepts_staging_only(url):
    with pytest.raises(verify.GuardError):
        verify.guard_channex({"CHANNEX_BASE_URL": url})
    verify.guard_channex({"CHANNEX_BASE_URL": "https://staging.channex.io/api/v1"})


@pytest.mark.parametrize(
    "operation",
    ["Send", "Ricevuta", "GestioneAppartamenti_Send", "GestioneAppartamenti_FileUnico_Send"],
)
def test_alloggiati_client_cannot_build_forbidden_operations(operation):
    with pytest.raises(verify.GuardError):
        verify.alloggiati_envelope(operation, {})
    assert verify.ALLOGGIATI_ALLOWED == {"GenerateToken", "Authentication_Test", "Test", "Tabella"}


def test_synthetic_record_has_the_official_length():
    from datetime import date

    assert len(verify.synthetic_record(date(2026, 12, 23))) == 168


def test_redact_masks_keys_ids_and_given_secrets():
    text = (
        "sk_test_abc123 whsec_xyz cus_ABCDEF123 pi_3Abcdefgh "
        "12fe4a94-db28-44f8-b1bf-936ebdedfb00 pi_x_secret_q1w2 hunter2"
    )
    masked = verify.redact(text, ["hunter2"])
    for secret in ("sk_test_abc123", "whsec_xyz", "cus_ABCDEF123", "12fe4a94", "q1w2", "hunter2"):
        assert secret not in masked


def test_redact_masks_billing_ids_and_hosted_url_secrets():
    text = (
        "in_1UqGhPBRc9 il_1UqGhPBRc9 ii_1UqGhPBRc9 bps_1UqGhTBRc9 bpc_1UqGhTBRc9 "
        "price_1UqGhPBRc9 prod_Vs0ijZvl7F txn_3UqGhSBRc9 "
        "https://billing.stripe.com/p/session?secret=test_YWNjdF8xT2xweEpCUmM5S21BYjlK "
        "https://invoice.stripe.com/i/acct_1OlpxJBRc9/test_YWNjdF8xT2xweEpCUmM5S21BYjlK?s=ap"
    )
    masked = verify.redact(text)
    for secret in ("1UqGh", "Vs0ijZ", "3UqGh", "YWNjdF8x", "1OlpxJ"):
        assert secret not in masked


def test_shape_comparison_reports_lab_only_fields_and_type_changes():
    lab = verify.Exchange(200, {"id": "a", "rate": 1, "extra": "x"}, "")
    live = verify.Exchange(200, {"id": "b", "rate": "1.00", "more": True}, "")
    result = verify.compare_json("p", "op", "step", lab, live, consumed=("id",))
    assert result.verdict == "differs"
    assert any("$.extra: only in the Lab" in d for d in result.differences)
    assert any("$.rate: Lab integer, live string" in d for d in result.differences)
    assert "$.more" in result.live_only_fields
