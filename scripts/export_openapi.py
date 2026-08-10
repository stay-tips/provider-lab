import json
from pathlib import Path

from provider_lab.app import management_app


def main() -> None:
    destination = Path("contracts/control-api.openapi.json")
    destination.write_text(
        json.dumps(management_app.openapi(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(destination)


if __name__ == "__main__":
    main()
