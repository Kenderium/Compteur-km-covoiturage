"""Réception des trames LoRaWAN (webhook The Things Network)."""

import base64

from fastapi.testclient import TestClient

from carpox_core import lora
from carpox_server.app import create_app
from conftest import LORAWAN_SECRET
from test_devices import box_sync, make_device, trip

EUI = "AC1F09FFFE000001"


def uplink(client, dev_eui, port, payload, secret=LORAWAN_SECRET, rssi=-108, snr=4.5):
    """Corps envoyé par un webhook TTN v3 (champs utiles seulement)."""
    body = {
        "end_device_ids": {"device_id": "carpox-golf", "dev_eui": dev_eui,
                           "application_ids": {"application_id": "carpox"}},
        "received_at": "2026-12-10T15:00:00Z",
        "uplink_message": {
            "f_port": port, "f_cnt": 12, "frm_payload": base64.b64encode(payload).decode(),
            "rx_metadata": [{"gateway_ids": {"gateway_id": "gw-1"}, "rssi": rssi - 10, "snr": snr - 3},
                            {"gateway_ids": {"gateway_id": "gw-2"}, "rssi": rssi, "snr": snr}],
        },
    }
    return client.post("/api/lorawan/ttn", headers={"Authorization": "Bearer " + secret}, json=body)


def car_with_lora(client, loic, julien=None):
    device = make_device(client, loic)
    dev = "/api/devices/%s" % device["id"]
    r = client.patch(dev, headers=loic, json={"lora_dev_eui": EUI.lower()})
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["lora_dev_eui"] == EUI
    client.put(dev + "/badges/111", headers=loic, json={"label": "Loic", "username": "loic"})
    if julien:
        client.post(dev + "/members", headers=loic, json={"username": "julien"})
        client.put(dev + "/badges/222", headers=loic, json={"label": "Julien", "username": "julien"})
    return device, dev


def test_secret_et_appareil_inconnu(client, loic):
    car_with_lora(client, loic)
    frame = lora.encode_position(50.67, 4.61)
    assert uplink(client, EUI, 1, frame, secret="faux").status_code == 401
    assert client.post("/api/lorawan/ttn", json={}).status_code == 401
    assert uplink(client, "0000000000000001", 1, frame).status_code == 404
    assert uplink(client, EUI, 1, b"\x00" * 3).status_code == 400
    # Les autres messages de TTN (connexion...) sont acceptés et ignorés.
    r = client.post("/api/lorawan/ttn", headers={"Authorization": "Bearer " + LORAWAN_SECRET},
                    json={"end_device_ids": {"dev_eui": EUI}, "join_accept": {}})
    assert r.status_code == 200 and "ignored" in r.json()


def test_desactive_sans_secret(tmp_path):
    app = create_app(str(tmp_path / "x.sqlite3"), app_dir=str(tmp_path / "no-app"), invite_code="",
                     lorawan_secret="")
    client = TestClient(app)
    assert uplink(client, EUI, 1, lora.encode_position(50.67, 4.61), secret="").status_code == 404


def test_deveui_unique(client, loic, julien):
    car_with_lora(client, loic)
    other = make_device(client, julien, "Polo")
    r = client.patch("/api/devices/%s" % other["id"], headers=julien, json={"lora_dev_eui": EUI})
    assert r.status_code == 409
    assert client.patch("/api/devices/%s" % other["id"], headers=julien,
                        json={"lora_dev_eui": "pas-hexa"}).status_code == 422


def test_position_en_direct_visible_par_le_proprietaire_seulement(client, loic, julien):
    device, dev = car_with_lora(client, loic, julien)
    r = uplink(client, EUI, 1, lora.encode_position(50.67, 4.61, in_trip=True, people=2,
                                                     total_km=1234.5, trip_km=12.3))
    assert r.status_code == 200, r.text
    car = client.get("/api/me/overview", headers=loic).json()["cars"][0]
    assert car["live"]["in_trip"] and car["live"]["people"] == 2
    assert car["live"]["box_km"] == 1234.5 and car["live"]["rssi"] == -108
    assert abs(car["live"]["lat"] - 50.67) < 1e-4
    assert car["last_position"]["source"] == "lorawan"
    other = client.get("/api/me/overview", headers=julien).json()["cars"][0]
    assert other["live"]["in_trip"] and other["live"]["lat"] is None
    assert other["last_position"] is None

    # Sans fix GPS : l'état change, la dernière position connue reste.
    uplink(client, EUI, 1, lora.encode_position(None, None, has_fix=False, stopped=True))
    car = client.get("/api/me/overview", headers=loic).json()["cars"][0]
    assert car["live"]["stopped"] and not car["live"]["in_trip"]
    assert abs(car["live"]["lat"] - 50.67) < 1e-4


def test_trajet_provisoire_remplace_par_la_synchro_wifi(client, loic, julien):
    device, dev = car_with_lora(client, loic, julien)
    box_sync(client, device, [trip(1, 10, "111")])
    frame = lora.encode_trip(3, 42.5, 35, "111", ["222"], ["111", "222"])
    r = uplink(client, EUI, 2, frame)
    assert r.json() == {"ok": True, "kind": "trip", "seq": 3, "stored": True, "identified": True}
    assert uplink(client, EUI, 2, frame).json()["stored"] is False  # TTN qui renvoie : pas de doublon

    trips = client.get(dev + "/trips", headers=loic).json()
    assert [(t["seq"], t["provisional"]) for t in trips] == [(3, True), (1, False)]
    assert trips[0]["people"] == ["Loïc", "Julien"] and trips[0]["km"] == 42.5
    summary = client.get(dev + "/summary", headers=loic).json()
    assert summary["km"]["tracked"] == 52.5  # déjà compté dans les km et les soldes

    # Le boîtier retrouve le WiFi : le trajet 3 n'est pas confirmé tant qu'il n'est pas complet.
    r = box_sync(client, device, [{"seq": 2, "type": "drive", "km": 1.0}])
    assert r.json()["acked_seq"] == 2
    full = {**trip(3, 42.7, "111", "222"), "track": [[50.6, 4.6], [50.7, 4.6]]}
    assert box_sync(client, device, [full]).json()["acked_seq"] == 3
    trips = client.get(dev + "/trips", headers=loic).json()
    assert [(t["seq"], t["provisional"], t["km"]) for t in trips] == [(3, False, 42.7), (2, False, 1.0),
                                                                       (1, False, 10)]
    assert trips[0]["track_points"] == 2
    # Une trame en retard après la synchro ne remplace rien.
    assert uplink(client, EUI, 2, frame).json()["stored"] is False


def test_trajet_avec_badge_inconnu_compte_sans_badge(client, loic):
    device, dev = car_with_lora(client, loic)
    frame = lora.encode_trip(1, 20, 15, "111", ["999"], ["111", "999"])  # liste du boîtier différente
    assert uplink(client, EUI, 2, frame).json()["identified"] is False
    trips = client.get(dev + "/trips", headers=loic).json()
    assert trips[0]["type"] == "drive" and trips[0]["provisional"]
    box_sync(client, device, [trip(1, 20, "111", "999")])
    trips = client.get(dev + "/trips", headers=loic).json()
    assert trips[0]["type"] == "trip" and not trips[0]["provisional"]


def test_numero_de_trajet_au_dela_de_65535(client, loic):
    device, dev = car_with_lora(client, loic)
    box_sync(client, device, [trip(65535, 1, "111")])
    r = uplink(client, EUI, 2, lora.encode_trip(65537, 5, 5, "111", [], ["111"]))
    assert r.json()["seq"] == 65537


def test_jeton_lecture_seule_ne_peut_pas_regler_le_deveui(client, loic):
    device = make_device(client, loic)
    token = client.post("/api/me/tokens", headers=loic, json={"name": "HA"}).json()["token"]
    r = client.patch("/api/devices/%s" % device["id"], headers={"Authorization": "Bearer " + token},
                     json={"lora_dev_eui": EUI})
    assert r.status_code == 403
