"""Synthetic OTA scenarios behind the Channex channel endpoints.

Every hotel, room, rate and listing here is invented. Hotel IDs are looked up as
``"<adapter>:<hotel_id>"`` in the ``ota_hotels`` resource, so a test can add its own hotel
through the Control API dataset import.

Scenarios (see ``contracts/reference/channex/consumed-surface.yaml``):

- Booking.com, Expedia and Agoda are connected with the OTA Hotel ID alone
  (``test_connection`` -> ``mapping_details`` -> ``POST /channels`` -> ``activate``).
- Airbnb is connected through the owner's authorization link
  (``/meta/airbnb/connection_link``); the Lab page at the returned URL plays the owner.
- Vrbo has no Hotel ID check and no listing action: its channel exists only once created
  with ``POST /channels`` (in production it is made in the Channex iframe).
"""

from typing import Any

#: Channex adapter names connected with the OTA Hotel ID (as sent by the API's channel catalogue).
HOTEL_ID_ADAPTERS = ("BookingCom", "Expedia", "Agoda")
#: Adapter of the channel created by the Airbnb authorization link (Channex code ABB; the
#: adapter string is the one Channex shows in OTA fields, not yet verified on staging).
AIRBNB_ADAPTER = "AirBNB"
#: Channex code VRB; the adapter string is not documented and not yet verified on staging.
VRBO_ADAPTER = "VRBO"
KNOWN_ADAPTERS = (*HOTEL_ID_ADAPTERS, AIRBNB_ADAPTER, VRBO_ADAPTER)

#: Validity of an Airbnb authorization link, as documented by Channex (two hours).
AIRBNB_LINK_VALIDITY_SECONDS = 2 * 60 * 60


def _hotel(
    adapter: str,
    hotel_id: str,
    *,
    ready: bool = True,
    currency: str = "EUR",
    pricing_type: str = "Standard",
    rooms: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": f"{adapter}:{hotel_id}",
        "channel": adapter,
        "hotel_id": hotel_id,
        "ready": ready,
        "title": f"Synthetic {adapter} hotel {hotel_id}",
        "currency": currency,
        "pricing_type": pricing_type,
        "rooms": rooms or [],
    }


def _rate(
    rate_id: int,
    title: str,
    *,
    pricing: str,
    occupancies: list[int] | None = None,
    readonly: bool = False,
) -> dict[str, Any]:
    """A rate with the fields of the official Booking.com mapping details."""
    return {
        "id": rate_id,
        "title": title,
        "max_persons": max(occupancies) if occupancies else 2,
        "occupancies": occupancies or [],
        "price_1": None if pricing == "OBP" else False,
        "pricing": pricing,
        "parent_rate_id": "",
        "readonly": readonly,
    }


def default_ota_hotels() -> dict[str, dict[str, Any]]:
    hotels = [
        # Standard pricing, one room: pairs automatically with a one-room property; the
        # second rate is read-only and refused in a mapping.
        _hotel(
            "BookingCom",
            "1000001",
            rooms=[
                {
                    "id": 100000101,
                    "title": "Camera Doppia",
                    "max_children": 0,
                    "rates": [
                        _rate(500101, "Standard Rate", pricing="Standard"),
                        _rate(500102, "Non Refundable", pricing="Standard", readonly=True),
                    ],
                }
            ],
        ),
        # Occupancy-based pricing, two named rooms.
        _hotel(
            "BookingCom",
            "1000002",
            pricing_type="OBP",
            rooms=[
                {
                    "id": 100000201,
                    "title": "Camera Doppia",
                    "max_children": 0,
                    "rates": [_rate(500201, "Standard Rate", pricing="OBP", occupancies=[1, 2])],
                },
                {
                    "id": 100000202,
                    "title": "Suite",
                    "max_children": 2,
                    "rates": [
                        _rate(500202, "Standard Rate", pricing="OBP", occupancies=[1, 2, 3, 4])
                    ],
                },
            ],
        ),
        # Known to the OTA but not open to a channel manager: test_connection says no.
        _hotel("BookingCom", "1000009", ready=False),
        _hotel(
            "Expedia",
            "2000001",
            rooms=[
                {
                    "id": 200000101,
                    "title": "Appartamento",
                    "rates": [_rate(600101, "Standard", pricing="Standard")],
                }
            ],
        ),
        _hotel(
            "Agoda",
            "3000001",
            rooms=[
                {
                    "id": 300000101,
                    "title": "Appartamento",
                    "rates": [_rate(700101, "Standard", pricing="Standard")],
                }
            ],
        ),
    ]
    return {hotel["id"]: hotel for hotel in hotels}


def airbnb_listings(channel_id: str) -> list[dict[str, Any]]:
    """The listings of the synthetic Airbnb account behind one authorized channel."""
    suffix = channel_id.rsplit("-", 1)[-1]
    return [
        {
            "id": f"9{suffix}01",
            "title": "Synthetic Loft Roma",
            "type": "entire_home",
            "city": "Roma",
            "country_code": "IT",
            "occupancies": [1, 2, 3, 4],
            "quality_status": "ok",
            "synchronization_category": None,
        },
        {
            "id": f"9{suffix}02",
            "title": "Synthetic Studio Roma",
            "type": "entire_home",
            "city": "Roma",
            "country_code": "IT",
            "occupancies": [1, 2],
            "quality_status": "incomplete",
            "synchronization_category": None,
        },
    ]
