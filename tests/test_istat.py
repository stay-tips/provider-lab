import csv
import io


def test_istat_comuni_csv_and_imported_fixtures(clients):
    provider, management = clients
    response = provider.get("/istat/comuni.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert rows[0]["codice_istat"] == "058091"
    assert rows[0]["denominazione"] == "Roma"

    imported = management.post(
        "/api/datasets/istat/comuni/import?mode=upsert",
        content=(
            "id,codice_istat,denominazione,provincia,sigla_provincia,regione\n"
            "063049,063049,Napoli,Napoli,NA,Campania\n"
        ),
        headers={"content-type": "text/csv"},
    )
    assert imported.status_code == 200
    assert "063049,Napoli" in provider.get("/istat/comuni.csv").text


def test_istat_state_is_visible_in_control_api(clients):
    _, management = clients
    detail = management.get("/api/providers/istat").json()
    assert detail["protocol"] == "CSV over HTTP"
    assert detail["counts"]["comuni"] == 3
