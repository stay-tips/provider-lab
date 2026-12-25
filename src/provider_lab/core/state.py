import asyncio
import copy
import random
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from provider_lab.core.clock import DeterministicClock
from provider_lab.models import ApifyRun, CallbackRecord, FaultRule, TrafficEntry
from provider_lab.providers.channex.scenarios import default_ota_hotels


class InMemoryStateStore:
    """Mutable runtime state with one lock and deterministic reset semantics."""

    def __init__(self, *, seed: int, initial_time: str) -> None:
        self.seed = seed
        self.clock = DeterministicClock(initial_time)
        self.lock = asyncio.Lock()
        self.random = random.Random(seed)
        self.id_counters: dict[str, int] = defaultdict(int)
        self.apify_runs: dict[str, ApifyRun] = {}
        self.datasets: dict[str, dict[str, list[dict[str, Any]]]] = {}
        self.resources: dict[str, dict[str, Any]] = {}
        self.faults: dict[str, FaultRule] = {}
        self.traffic: list[TrafficEntry] = []
        self.callbacks: dict[str, CallbackRecord] = {}
        #: Called with the provider name (``None`` for a whole reset) after a reset, for state
        #: kept outside this store (the Stripe webhook queue).
        self.reset_listeners: list[Callable[[str | None], None]] = []
        self.reset_unlocked()

    def next_id(self, namespace: str) -> str:
        self.id_counters[namespace] += 1
        return f"{namespace}-{self.id_counters[namespace]:06d}"

    def reset_unlocked(self) -> None:
        self.clock.reset()
        self.random.seed(self.seed)
        self.id_counters.clear()
        self.apify_runs.clear()
        self.datasets = {"apify": copy.deepcopy(self._default_apify_dataset())}
        self.resources = self._default_resources()
        self.faults.clear()
        self.traffic.clear()
        self.callbacks.clear()
        for listener in self.reset_listeners:
            listener(None)

    async def reset(self) -> None:
        async with self.lock:
            self.reset_unlocked()

    async def reset_provider(self, provider: str) -> None:
        async with self.lock:
            if provider == "apify":
                self.apify_runs.clear()
                self.datasets[provider] = copy.deepcopy(self._default_apify_dataset())
            else:
                self.resources[provider] = self._default_resources()[provider]
            self.faults = {
                key: rule for key, rule in self.faults.items() if rule.provider != provider
            }
            self.traffic = [entry for entry in self.traffic if entry.provider != provider]
            self.callbacks = {
                key: callback
                for key, callback in self.callbacks.items()
                if callback.provider != provider
            }
            for listener in self.reset_listeners:
                listener(provider)

    @staticmethod
    def _default_apify_dataset() -> dict[str, list[dict[str, Any]]]:
        return {
            "google_places": [
                {
                    "id": "place-001",
                    "placeId": "synthetic-place-001",
                    "title": "Synthetic Trattoria Roma",
                    "location": {"lat": 41.8902, "lng": 12.4922},
                    "address": "Via Test 1, Roma",
                    "totalScore": 4.8,
                    "reviewsCount": 128,
                    "categoryName": "Italian restaurant",
                    "imageUrls": [],
                },
                {
                    "id": "place-002",
                    "placeId": "synthetic-place-002",
                    "title": "Synthetic Museum Roma",
                    "location": {"lat": 41.8986, "lng": 12.4768},
                    "address": "Piazza Test 2, Roma",
                    "totalScore": 4.6,
                    "reviewsCount": 64,
                    "categoryName": "Museum",
                    "imageUrls": [],
                },
            ],
            "booking_search": [
                {
                    "id": "booking-result-001",
                    "name": "Synthetic Hotel Roma",
                    "rating": 9.1,
                    "stars": 4,
                    "reviews": 320,
                    "address": "Via Test 10, Roma",
                    "url": "https://example.invalid/synthetic-hotel-roma",
                    "currency": "EUR",
                    "price": 180,
                    "roomType": "Double room",
                }
            ],
            "airbnb_listing": [
                {
                    "id": "airbnb-listing-001",
                    "name": "Synthetic Apartment Roma",
                    "description": "Synthetic listing for deterministic tests.",
                    "address": "Via Test 20",
                    "city": "Roma",
                    "bedrooms": 2,
                    "personCapacity": 4,
                    "amenities": [{"name": "Wi-Fi"}, {"name": "Kitchen"}],
                    "photos": [],
                }
            ],
            "booking_listing": [
                {
                    "id": "booking-listing-001",
                    "name": "Synthetic Guest House",
                    "description": "Synthetic listing for deterministic tests.",
                    "address": "Via Test 30",
                    "city": "Roma",
                    "bedrooms": 1,
                    "maxPersons": 2,
                    "facilities": ["Wi-Fi", "Air conditioning"],
                    "images": [],
                }
            ],
        }

    @staticmethod
    def _default_resources() -> dict[str, dict[str, Any]]:
        return {
            "channex": {
                "properties": {},
                "room_types": {},
                "rate_plans": {},
                "taxes": {},
                "tax_sets": {},
                "restrictions": [],
                "availability": [],
                "hotel_policies": {},
                "cancellation_policies": {},
                # Extra facilities next to the staging catalogue (data/facilities.json).
                "property_facilities": {},
                "room_facilities": {},
                "photos": {},
                "webhooks": {},
                "app_installations": {},
                "availability_grid": {},
                "restrictions_grid": {},
                "removed_with_property": {},
                "groups": {},
                "group_properties": {},
                "message_threads": {},
                "booking_revisions": {},
                "channels": {},
                "connection_links": {},
                "ota_hotels": default_ota_hotels(),
            },
            "openapi-sdi": {
                "business_registry_configurations": {},
                "api_configurations": {},
                "invoices": {},
                "notifications": {},
                "tokens": {},
            },
            "turismo5": {"submissions": {}},
            "stripe": {
                "customers": {},
                "setup_intents": {},
                "payment_intents": {},
                "transfers": {},
                "refunds": {},
                # Charges are not served (no Charge.retrieve): the API learns them, and the id of
                # their balance transaction, from the webhook events (STA-70).
                "charges": {},
                "payment_methods": {},
                "balance_transactions": {},
                "invoices": {},
                "billing_portal_configurations": {},
                "billing_portal_sessions": {},
                "idempotency": {},
            },
            "alloggiatiweb": {
                "tokens": {},
                "submissions": {},
                "apartments": {},
                "receipts": {},
            },
            "openapi-esignature": {
                "sessions": {},
                "documents": {},
            },
            "airroi": {
                "markets": {
                    "rome": {
                        "id": "rome",
                        "country": "Italy",
                        "region": "Lazio",
                        "locality": "Rome",
                        "district": "Municipio Roma I",
                        "native_currency": "EUR",
                    }
                },
                "listings": {
                    "airroi-listing-001": {
                        "id": "airroi-listing-001",
                        "name": "Synthetic Apartment Roma",
                        "latitude": 41.8992,
                        "longitude": 12.4731,
                        "bedrooms": 2,
                        "bathrooms": 1,
                        "accommodates": 4,
                        "average_daily_rate": 178.0,
                        "occupancy": 0.72,
                        "revenue": 46785.6,
                    }
                },
                "requests": [],
            },
            "istat": {
                "comuni": {
                    "058091": {
                        "id": "058091",
                        "codice_istat": "058091",
                        "denominazione": "Roma",
                        "provincia": "Roma",
                        "sigla_provincia": "RM",
                        "regione": "Lazio",
                    },
                    "015146": {
                        "id": "015146",
                        "codice_istat": "015146",
                        "denominazione": "Milano",
                        "provincia": "Milano",
                        "sigla_provincia": "MI",
                        "regione": "Lombardia",
                    },
                    "048017": {
                        "id": "048017",
                        "codice_istat": "048017",
                        "denominazione": "Firenze",
                        "provincia": "Firenze",
                        "sigla_provincia": "FI",
                        "regione": "Toscana",
                    },
                }
            },
            "paypal": {"tokens": {}, "orders": {}},
            "klarna": {"sessions": {}, "orders": {}, "captures": {}},
            "heylight": {"tokens": {}, "payment_links": {}},
            "monerium": {"orders": {}},
            "mollie": {"payments": {}},
            "ciaobooking": {
                "properties": {},
                "room_types": {},
                "rate_plans": {},
                "availability": [],
                "restrictions": [],
            },
            "twilio": {"messages": {}},
            "meta-whatsapp": {"messages": {}},
            "slack": {"deliveries": {}},
            "anthropic": {"messages": {}},
            "dashscope": {"completions": {}},
            "deepl": {"translations": {}},
            "github": {
                "commits": {
                    "synthetic-sha-001": {
                        "sha": "synthetic-sha-001",
                        "commit": {"message": "Synthetic knowledge-base update"},
                        "files": [{"filename": "guides/welcome.md", "status": "modified"}],
                    }
                },
                "raw": {
                    "stay-tips/knowledge-base/main/guides/welcome.md": (
                        "# Synthetic welcome guide\n\nProvider Lab deterministic content.\n"
                    )
                },
                "dispatches": {},
            },
            "pinata": {"pins": {}},
            "backblaze-b2": {"objects": {}},
            "camino": {"mints": {}, "transactions": {}, "nonces": {}, "wallets": {}},
            "external-crm": {"deliveries": {}},
        }
