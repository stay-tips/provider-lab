"""Compare the provider calls in the Stay.Tips API code with the Lab's contracts and routes.

Usage::

    python scripts/check_api_surface.py --api ../api            # markdown report, exit 1 on gaps
    python scripts/check_api_surface.py --api ../api --json     # machine-readable report

Three sources are compared, per provider:

- **API**: the calls found statically in the API source (``ChannexClient._request(...)`` calls
  and every ``stripe.<Resource>.<method>`` reference, aliases included);
- **contract**: ``contracts/reference/<provider>/consumed-surface.yaml``; each operation has a
  ``status`` — ``implemented``/``verified`` (the Lab simulates it) or ``not_simulated`` (a
  known, documented gap);
- **Lab**: the routes the provider gateway actually serves.

Errors (exit code 1): an API call missing from the contract, a contract operation marked as
simulated without a Lab route, a Stripe SDK call the checker cannot map to an HTTP route.
Warnings: contract operations no longer called by the API, Lab routes outside the contract.
"""

import argparse
import ast
import json
import re
import sys
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT / "contracts" / "reference"
EXCLUDED_DIRS = {"test", "tests", "test_support", ".venv", "node_modules", "__pycache__", "var"}
SIMULATED = {"implemented", "verified"}

#: stripe-python operation -> (HTTP method, path relative to /v1); ``None`` for local helpers.
STRIPE_SDK_ROUTES: dict[str, tuple[str, str] | None] = {
    "Account.create": ("POST", "/accounts"),
    "Account.retrieve": ("GET", "/accounts/{}"),
    "BalanceTransaction.retrieve": ("GET", "/balance_transactions/{}"),
    "Customer.create": ("POST", "/customers"),
    "Invoice.list": ("GET", "/invoices"),
    "OAuth.token": ("POST", "connect:/oauth/token"),
    "PaymentIntent.cancel": ("POST", "/payment_intents/{}/cancel"),
    "PaymentIntent.capture": ("POST", "/payment_intents/{}/capture"),
    "PaymentIntent.create": ("POST", "/payment_intents"),
    "PaymentIntent.retrieve": ("GET", "/payment_intents/{}"),
    "Price.retrieve": ("GET", "/prices/{}"),
    "Product.create": ("POST", "/products"),
    "Product.retrieve": ("GET", "/products/{}"),
    "Refund.create": ("POST", "/refunds"),
    "SetupIntent.create": ("POST", "/setup_intents"),
    "Subscription.retrieve": ("GET", "/subscriptions/{}"),
    "Transfer.create": ("POST", "/transfers"),
    "billing_portal.Configuration.retrieve": ("GET", "/billing_portal/configurations/{}"),
    "billing_portal.Session.create": ("POST", "/billing_portal/sessions"),
    "checkout.Session.create": ("POST", "/checkout/sessions"),
    "checkout.Session.expire": ("POST", "/checkout/sessions/{}/expire"),
    "checkout.Session.list": ("GET", "/checkout/sessions"),
    "checkout.Session.retrieve": ("GET", "/checkout/sessions/{}"),
    "Webhook.construct_event": None,
}

PROVIDERS = {
    "channex": {"lab_prefix": "/channex/api/v1"},
    "stripe": {"lab_prefix": "/stripe/v1"},
}


@dataclass(frozen=True)
class Call:
    method: str
    path: str
    origin: str
    sdk: str | None = None


@dataclass
class Report:
    provider: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    not_simulated: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)


def normalize(path: str) -> str:
    """``/channels/{channel_id}/activate`` and ``/channels/{}/activate`` compare equal."""
    path = path.split("?", 1)[0]
    segments = []
    for segment in path.strip("/").split("/"):
        if segment.startswith("{") and segment.endswith("}"):
            segments.append("{}")
        else:
            # ``feed{query}``: a value glued to a literal is a query string built elsewhere.
            segments.append(re.sub(r"\{[^}]*\}$", "", segment))
    return "/" + "/".join(segments)


def python_files(base: Path):
    for path in sorted(base.rglob("*.py")):
        relative = path.relative_to(base)
        directories = relative.parts[:-1]
        if (
            EXCLUDED_DIRS.intersection(directories)
            # hidden directories: .venv-old, local worktrees (.worktrees, .claude), .local
            or any(part.startswith(".") for part in directories)
            or path.name.startswith("test_")
        ):
            continue
        yield path, relative


def literal_path(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                parts.append("{}")
        return "".join(parts)
    return None


def channex_calls(api: Path) -> list[Call]:
    calls = []
    for path, relative in python_files(api / "integrations" / "channex"):
        tree = ast.parse(path.read_text(), filename=str(path))
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_request"
                and len(node.args) >= 2
            ):
                continue
            method, target = node.args[0], literal_path(node.args[1])
            if isinstance(method, ast.Constant) and target and target.startswith("/"):
                origin = f"integrations/channex/{relative}:{node.lineno}"
                calls.append(Call(method.value, normalize(target), origin))
    return calls


def stripe_aliases(tree: ast.AST) -> set[str]:
    """Names bound to the stripe module: imports (aliases included, at any depth) and the bare
    name ``stripe``, which modules also use for a module returned by a factory function."""
    aliases = {"stripe"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update(a.asname or a.name for a in node.names if a.name == "stripe")
    return aliases


def attribute_chain(node: ast.Attribute) -> list[str] | None:
    parts = []
    current: ast.AST = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if not isinstance(current, ast.Name):
        return None
    parts.append(current.id)
    return list(reversed(parts))


def stripe_calls(api: Path) -> tuple[list[Call], list[str]]:
    calls, unmapped = [], []
    for path, relative in python_files(api):
        source = path.read_text()
        if "stripe" not in source:
            continue
        tree = ast.parse(source, filename=str(path))
        aliases = stripe_aliases(tree)
        seen_nodes = set()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute) or id(node) in seen_nodes:
                continue
            chain = attribute_chain(node)
            if not chain or chain[0] not in aliases or len(chain) not in (3, 4):
                continue
            # Skip inner nodes of a longer chain (``stripe.checkout.Session`` of ``...create``).
            for inner in ast.walk(node):
                seen_nodes.add(id(inner))
            operation = ".".join(chain[1:])
            resource = chain[-2]
            if not resource[:1].isupper() or chain[1] == "error":
                continue
            origin = f"{relative}:{node.lineno}"
            if operation not in STRIPE_SDK_ROUTES:
                unmapped.append(f"{operation} ({origin})")
                continue
            route = STRIPE_SDK_ROUTES[operation]
            if route is not None:
                calls.append(Call(route[0], normalize(route[1]), origin, sdk=operation))
    return calls, unmapped


def lab_routes(prefix: str) -> set[tuple[str, str]]:
    """The provider gateway's routes, read from its generated OpenAPI (it lists every router
    the gateway includes, whatever FastAPI's internal route objects look like)."""
    sys.path.insert(0, str(ROOT / "src"))
    from provider_lab.provider_gateway.app import create_provider_app
    from provider_lab.runtime import Runtime

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # duplicate operation ids elsewhere in the gateway
        paths = create_provider_app(Runtime()).openapi()["paths"]
    routes = set()
    for path, operations in paths.items():
        if not path.startswith(prefix + "/"):
            continue
        for method in operations:
            routes.add((method.upper(), normalize(path[len(prefix) :])))
    return routes


def load_contract(provider: str) -> dict:
    return yaml.safe_load((CONTRACTS / provider / "consumed-surface.yaml").read_text())


def compare(provider: str, api_calls: list[Call], unmapped: list[str]) -> Report:
    report = Report(provider)
    contract = load_contract(provider)
    operations = {
        (op["method"], normalize(op["path"])): op for op in contract.get("operations", [])
    }
    lab = lab_routes(PROVIDERS[provider]["lab_prefix"])
    used = {}
    for call in api_calls:
        used.setdefault((call.method, call.path), []).append(call)
    for key, callers in sorted(used.items()):
        label = f"{key[0]} {key[1]}"
        if callers[0].sdk:
            label += f" ({callers[0].sdk})"
        where = ", ".join(sorted({c.origin for c in callers}))
        op = operations.get(key)
        if op is None:
            report.errors.append(f"API calls {label} but the contract does not list it [{where}]")
        elif op.get("status") == "not_simulated":
            report.not_simulated.append(f"{label}: {op.get('reason', 'no reason recorded')}")
        else:
            report.matched.append(f"{label} -> {op['id']} [{op.get('status')}]")
    for key, op in sorted(operations.items()):
        label = f"{key[0]} {key[1]} ({op['id']})"
        if op.get("status") in SIMULATED and key not in lab:
            report.errors.append(
                f"contract marks {label} as {op['status']} but the Lab has no route"
            )
        if op.get("status") not in SIMULATED | {"not_simulated"}:
            report.errors.append(f"contract {label} has unknown status {op.get('status')!r}")
        if key not in used and not op.get("lab_only"):
            report.warnings.append(f"contract lists {label} but the API no longer calls it")
    for key in sorted(lab - set(operations)):
        report.warnings.append(f"Lab serves {key[0]} {key[1]} outside the contract")
    report.errors.extend(f"unmapped Stripe SDK call {item}" for item in unmapped)
    return report


def run(api: Path) -> list[Report]:
    reports = [compare("channex", channex_calls(api), [])]
    stripe, unmapped = stripe_calls(api)
    reports.append(compare("stripe", stripe, unmapped))
    return reports


def markdown(reports: list[Report]) -> str:
    lines = ["# API ↔ Provider Lab surface check", ""]
    for report in reports:
        lines.append(f"## {report.provider}")
        lines.append(
            f"{len(report.matched)} simulated, {len(report.not_simulated)} known gaps, "
            f"{len(report.errors)} errors, {len(report.warnings)} warnings"
        )
        for title, items in (
            ("Errors", report.errors),
            ("Known gaps (not simulated)", report.not_simulated),
            ("Warnings", report.warnings),
        ):
            if items:
                lines += ["", f"### {title}", *[f"- {item}" for item in items]]
        lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--api", type=Path, default=ROOT.parent / "api")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if not (args.api / "integrations" / "channex" / "client.py").is_file():
        parser.error(f"{args.api} does not look like the Stay.Tips API checkout")
    reports = run(args.api)
    if args.json:
        print(json.dumps([report.__dict__ for report in reports], indent=1))
    else:
        print(markdown(reports))
    return 1 if any(report.errors for report in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
