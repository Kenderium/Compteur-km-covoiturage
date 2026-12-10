"""Modem LoRaWAN et choix des trames, sans matériel."""

import pytest

from carpox.lora import LoraReporter, RakModem
from carpox_core import lora as frames


class Ticks:
    def __init__(self):
        self.ms = 0

    def ticks_ms(self):
        return self.ms

    def ticks_diff(self, a, b):
        return a - b

    def ticks_add(self, a, b):
        return a + b


class Uart:
    """Le test décide de chaque réponse du modem."""

    def __init__(self):
        self.out = b""
        self.commands = []

    def any(self):
        return len(self.out)

    def read(self):
        data, self.out = self.out, b""
        return data

    def write(self, data):
        self.commands.append(data.decode().strip())

    def reply(self, *lines):
        self.out += "".join(line + "\r\n" for line in lines).encode()


def joined_modem(ticks=None):
    ticks = ticks or Ticks()
    uart = Uart()
    modem = RakModem(uart, "0000000000000000", "00" * 16, 3, ticks)
    while modem.state == "setup":
        if uart.commands[-1] == "AT+DEVEUI=?":
            uart.reply("AT+DEVEUI=ac1f09fffe000001")
        uart.reply("OK")
        modem.poll()
    assert uart.commands[-1].startswith("AT+JOIN=1")
    uart.reply("OK", "+EVT:JOINED")
    modem.poll()
    assert modem.ready()
    return modem, uart, ticks


def test_configuration_et_connexion():
    modem, uart, _ = joined_modem()
    assert modem.dev_eui == "AC1F09FFFE000001"
    assert "AT+ADR=0" in uart.commands and "AT+CFM=0" in uart.commands
    assert modem.label() == "ok"


def test_envoi_puis_limite_de_la_bande():
    modem, uart, _ = joined_modem()
    assert modem.send(1, b"\x01\xab")
    assert uart.commands[-1] == "AT+SEND=1:01AB"
    assert not modem.ready()
    uart.reply("OK")
    assert modem.poll() is None
    uart.reply("+EVT:TX_DONE")
    assert modem.poll() == "ok"
    modem.send(2, b"\x00")
    uart.reply("AT_BUSY_ERROR")
    assert modem.poll() == "busy"
    assert modem.ready()


def test_modem_absent_puis_reessai():
    ticks = Ticks()
    uart = Uart()
    modem = RakModem(uart, "0" * 16, "0" * 32, 3, ticks)
    ticks.ms = 3500
    modem.poll()
    assert modem.state == "error" and modem.label() == "pas de modem"
    ticks.ms += 31000
    modem.poll()
    assert modem.state == "setup" and uart.commands[-1] == "AT"


def test_echec_de_connexion_reessaie_de_plus_en_plus_tard():
    modem, uart, ticks = joined_modem()
    modem.state = "joining"
    modem._join(ticks.ms)
    uart.reply("OK", "+EVT:JOIN FAILED")
    modem.poll()
    first = modem.retry_at - ticks.ms
    ticks.ms = modem.retry_at
    modem.poll()
    assert uart.commands[-1].startswith("AT+JOIN")
    uart.reply("OK", "+EVT:JOIN_FAILED_RX_TIMEOUT")
    modem.poll()
    assert modem.retry_at - ticks.ms == 2 * first


class FakeModem:
    def __init__(self):
        self.sent = []
        self.result = None

    def ready(self):
        return self.result is None

    def send(self, port, payload):
        self.sent.append((port, payload))
        self.result = "ok"
        return True

    def poll(self):
        r, self.result = self.result, None
        return r


STATUS = {"in_trip": False, "people": 0, "total_km": 100.0, "trip_km": 0.0}


def drive(rep, seconds, start=0, lat=50.0):
    step = 0.0002  # ~22 m par seconde
    for s in range(seconds):
        lat += step
        rep.on_fix(lat, 4.6, start + s)
        rep.tick(start + s, STATUS)
    return lat


def test_cadence_en_route_et_a_l_arret():
    modem = FakeModem()
    rep = LoraReporter(modem, interval_s=300, stop_s=60)
    lat = drive(rep, 900)
    assert len(modem.sent) == 3  # à 3 s, 303 s, 603 s
    for t in range(900, 1000):
        rep.tick(t, STATUS)
    last = frames.decode_position(modem.sent[-1][1])
    # À 903 s la voiture roulait encore il y a 4 s : une position normale, puis l'arrêt.
    assert len(modem.sent) == 5 and last["stopped"]
    assert last["lat"] == pytest.approx(lat, abs=1e-4)
    for t in range(1000, 5000, 10):
        rep.tick(t, STATUS)
    assert len(modem.sent) == 5  # garée : silence


def test_budget_d_emission_garde_une_marge_pour_les_trajets():
    modem = FakeModem()
    rep = LoraReporter(modem, interval_s=1, stop_s=60, dr=0, budget_s=10.0)  # SF12 : ~1,5 s par trame
    drive(rep, 60)
    positions = len(modem.sent)
    assert positions == 5  # 5 × 1,5 s = 7,4 s ; la 6e dépasserait 80 % du budget
    rep.trip_finished(7, 3.2, 5, "1", [], ["1"], STATUS)
    rep.tick(61, STATUS)
    rep.tick(62, STATUS)
    assert modem.sent[-1][0] == frames.PORT_TRIP
    assert rep.used_s(62) <= 10.0
    assert rep.used_s(62 + 86400) == 0  # le budget se renouvelle sur 24 h
