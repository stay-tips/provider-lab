import base64


def test_turismo5_wsdl_and_movement_submission(clients):
    provider, management = clients
    wsdl = provider.get("/turismo5/service?wsdl")
    assert wsdl.status_code == 200
    assert "inviaMovimentazione" in wsdl.text

    envelope = """<S:Envelope xmlns:S="http://schemas.xmlsoap.org/soap/envelope/">
      <S:Body><ns2:inviaMovimentazione xmlns:ns2="http://checkin.ws.service.turismo5.gies.it/">
        <movimentazione><codice>FAC-001</codice><prodotto>StayTips</prodotto>
          <movimento><data>20260901</data><struttura><apertura>SI</apertura></struttura>
            <arrivi/><partenze/><prenotazioni/><rettifiche/>
          </movimento>
        </movimentazione>
      </ns2:inviaMovimentazione></S:Body>
    </S:Envelope>"""
    authorization = "Basic " + base64.b64encode(b"user:password").decode()
    response = provider.post(
        "/turismo5/service",
        headers={"authorization": authorization, "content-type": "text/xml"},
        content=envelope,
    )

    assert response.status_code == 200
    assert "<successo>true</successo>" in response.text
    state = management.get("/api/providers/turismo5/state").json()
    assert next(iter(state["submissions"].values()))["facility_code"] == "FAC-001"
