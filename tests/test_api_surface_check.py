"""The API <-> Lab surface check (scripts/check_api_surface.py) on a tiny synthetic API tree."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "check_api_surface", ROOT / "scripts" / "check_api_surface.py"
)
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def fake_api(tmp_path: Path, channex: str, payments: str) -> Path:
    (tmp_path / "integrations" / "channex").mkdir(parents=True)
    (tmp_path / "integrations" / "channex" / "client.py").write_text(channex)
    (tmp_path / "payments").mkdir()
    (tmp_path / "payments" / "refunds.py").write_text(payments)
    return tmp_path


def test_known_calls_match_and_unknown_ones_are_errors(tmp_path):
    api = fake_api(
        tmp_path,
        channex=(
            "class C:\n"
            "    def a(self, cid):\n"
            "        self._request('POST', f'/channels/{cid}/activate')\n"
            "        self._request('GET', '/channels/{}/not_in_lab'.format(cid))\n"
            "        self._request('POST', f'/channels/{cid}/execute/plab_unknown')\n"
        ),
        payments=(
            "import stripe as s\n"
            "def r(pi):\n"
            "    s.Refund.create(payment_intent=pi)\n"
            "    s.Dispute.close('dp_1')\n"
        ),
    )
    channex, stripe = check.run(api)
    assert any("activate_channel" in item for item in channex.matched)
    assert any("/channels/{}/execute/plab_unknown" in item for item in channex.errors)
    assert any("create_refund" in item for item in stripe.matched)
    assert any("Dispute.close" in item for item in stripe.errors)


def test_normalize_ignores_parameter_names_and_glued_queries():
    assert check.normalize("/channels/{channel_id}/activate") == "/channels/{}/activate"
    assert check.normalize("/booking_revisions/feed{query}") == "/booking_revisions/feed"
