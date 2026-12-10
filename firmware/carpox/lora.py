"""Liaison LoRaWAN : quelques octets envoyés à distance, sans WiFi.

Matériel : un modem RAK3172 (firmware RUI3, commandes AT) sur l'UART0 du
Pico W (GP0 vers RX du modem, GP1 depuis TX du modem), 115200 bauds.

Deux parties :
- `RakModem` parle au modem sans jamais bloquer la boucle principale :
  configuration, connexion au réseau (OTAA), envoi d'une trame.
- `LoraReporter` décide quoi envoyer et quand : la position toutes les
  `LORA_INTERVAL_S` secondes quand la voiture roule, une position « à
  l'arrêt » après `LORA_STOP_S` secondes immobile, et un résumé à la fin de
  chaque trajet badgé. Il tient le compte du temps d'émission pour rester
  sous la limite du réseau (30 s par jour sur The Things Network).

Le boîtier se coupe avec le contact : la dernière position connue est celle
envoyée à l'arrêt ou à la fin du trajet.

Les trames elles-mêmes sont décrites dans carpox_core/lora.py.
"""

from carpox_core import lora as frames
from carpox_core.geo import haversine_m

CMD_TIMEOUT_MS = 3000
TX_TIMEOUT_MS = 15000
JOIN_TIMEOUT_MS = 120000
RETRY_MIN_MS = 30000
RETRY_MAX_MS = 600000
DAY_S = 86400


def _hex(data):
    return "".join("%02X" % b for b in data)


class RakModem:
    """Modem RAK3172 piloté en AT (RUI3). `poll()` à appeler à chaque tour de boucle.

    `ticks` : objet avec ticks_ms(), ticks_diff(a, b), ticks_add(a, b) (le module `time` de
    MicroPython) ; remplacé dans les tests.
    """

    def __init__(self, uart, app_eui, app_key, dr, ticks):
        self.uart = uart
        self.ticks = ticks
        self.setup = [
            "AT",
            "AT+NWM=1",        # mode LoRaWAN
            "AT+NJM=1",        # connexion OTAA
            "AT+BAND=4",       # EU868
            "AT+CLASS=A",
            "AT+ADR=0",        # objet mobile : débit fixe
            "AT+DR=%d" % dr,
            "AT+CFM=0",        # trames non confirmées (économise les messages descendants)
            "AT+APPEUI=" + app_eui,
            "AT+APPKEY=" + app_key,
            "AT+DEVEUI=?",
        ]
        self.state = "setup"     # setup -> joining -> joined ; "error" si le modem ne répond pas
        self.step = 0
        self.dev_eui = None
        self.waiting = None      # commande en attente de réponse
        self.waiting_since = 0
        self.tx = None           # (port, payload) en cours d'envoi
        self.tx_since = 0
        self.tx_result = None    # dernier résultat : "ok", "busy", "error", "not_joined"
        self.retry_at = None
        self.retry_ms = RETRY_MIN_MS
        self.join_since = 0
        self._buf = b""
        self._command(self.setup[0])

    # --- état ------------------------------------------------------------

    def ready(self):
        """Vrai quand une trame peut partir."""
        return self.state == "joined" and self.waiting is None and self.tx is None

    def label(self):
        return {"setup": "demarrage", "joining": "connexion", "joined": "ok",
                "error": "pas de modem"}.get(self.state, self.state)

    def send(self, port, payload):
        if not self.ready():
            return False
        self.tx = (port, payload)
        self.tx_since = self.ticks.ticks_ms()
        self.tx_result = None
        self._command("AT+SEND=%d:%s" % (port, _hex(payload)))
        return True

    # --- boucle ----------------------------------------------------------

    def poll(self):
        """Lit les réponses du modem. Retourne "ok", "busy", "error" quand une trame
        vient de finir (envoyée ou non), sinon None."""
        now = self.ticks.ticks_ms()
        done = None
        for line in self._lines():
            done = self._handle(line, now) or done
        if self.waiting is not None and self.ticks.ticks_diff(now, self.waiting_since) > CMD_TIMEOUT_MS:
            done = self._timeout(now) or done
        if self.tx is not None and self.waiting is None and \
                self.ticks.ticks_diff(now, self.tx_since) > TX_TIMEOUT_MS:
            done = self._finish_tx("ok")  # pas d'événement reçu : on considère la trame partie
        if self.state == "joining" and self.waiting is None and \
                self.ticks.ticks_diff(now, self.join_since) > JOIN_TIMEOUT_MS:
            self._schedule_retry(now)
        if self.retry_at is not None and self.ticks.ticks_diff(now, self.retry_at) >= 0:
            self.retry_at = None
            if self.state == "error":
                self.state, self.step = "setup", 0
                self._command(self.setup[0])
            else:
                self._join(now)
        return done

    def _lines(self):
        while self.uart.any():
            data = self.uart.read()
            if not data:
                break
            self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if line:
                try:
                    yield line.decode()
                except UnicodeError:
                    pass

    def _command(self, cmd):
        self.waiting = cmd
        self.waiting_since = self.ticks.ticks_ms()
        self.uart.write((cmd + "\r\n").encode())

    def _handle(self, line, now):
        if line.startswith("+EVT:"):
            return self._event(line[5:], now)
        if self.waiting is None:
            return None
        cmd = self.waiting
        if cmd == "AT+DEVEUI=?" and line.startswith("AT+DEVEUI="):
            self.dev_eui = line.split("=", 1)[1].strip().upper()
            return None
        if line == "OK":
            self.waiting = None
            return self._ok(cmd, now)
        if line.startswith("AT_") or line == "ERROR":
            self.waiting = None
            return self._error(cmd, line, now)
        return None

    def _ok(self, cmd, now):
        if self.state == "setup":
            self.step += 1
            if self.step < len(self.setup):
                self._command(self.setup[self.step])
            else:
                self._join(now)
        return None

    def _error(self, cmd, line, now):
        if cmd.startswith("AT+SEND"):
            if line == "AT_BUSY_ERROR":
                return self._finish_tx("busy")      # limite d'émission de la bande : plus tard
            if line == "AT_NO_NETWORK_JOINED":
                self.tx = None
                self.tx_result = "not_joined"
                self._join(now)
                return "busy"
            return self._finish_tx("error")
        if cmd.startswith("AT+JOIN"):
            self._schedule_retry(now)
            return None
        if self.state == "setup":  # réglage refusé : on continue avec la suite
            return self._ok(cmd, now)
        return None

    def _timeout(self, now):
        cmd, self.waiting = self.waiting, None
        if cmd.startswith("AT+SEND"):
            return self._finish_tx("error")
        if self.state == "setup":
            if self.step == 0:  # le modem ne répond pas du tout
                self.state = "error"
                self._schedule_retry(now)
                return None
            if cmd == "AT+NWM=1":  # changer de mode redémarre le modem : on reprend
                self._command(self.setup[0])
                self.step = 0
                return None
            return self._ok(cmd, now)
        return None

    def _event(self, evt, now):
        if evt.startswith("JOINED"):
            self.state = "joined"
            self.retry_ms = RETRY_MIN_MS
            return None
        if evt.startswith("JOIN"):  # JOIN FAILED, JOIN_FAILED_...
            self._schedule_retry(now)
            return None
        if evt.startswith("TX_DONE") or evt.startswith("SEND_CONFIRMED_OK"):
            return self._finish_tx("ok")
        if evt.startswith("SEND_CONFIRMED_FAILED"):
            return self._finish_tx("error")
        return None

    def _join(self, now):
        self.state = "joining"
        self.join_since = now
        self._command("AT+JOIN=1:0:10:3")

    def _schedule_retry(self, now):
        if self.state != "error":
            self.state = "joining"
        self.join_since = now
        self.retry_at = self.ticks.ticks_add(now, self.retry_ms)
        self.retry_ms = min(self.retry_ms * 2, RETRY_MAX_MS)

    def _finish_tx(self, result):
        if self.tx is None:
            return None
        self.tx = None
        self.tx_result = result
        return result


class LoraReporter:
    """Choisit les trames à envoyer et respecte le budget d'émission."""

    def __init__(self, modem, interval_s=300, stop_s=60, dr=3, budget_s=30.0,
                 move_m=50.0):
        self.modem = modem
        self.interval_s = interval_s
        self.stop_s = stop_s
        self.sf = frames.sf_for_dr(dr)
        self.budget_s = budget_s
        self.move_m = move_m
        self.position = None      # dernière position GPS (lat, lon)
        self.anchor = None        # position du dernier déplacement compté
        self.last_move_s = None
        self.stop_sent = True     # rien à signaler tant que la voiture n'a pas bougé
        self.last_position_sent_s = None
        self.queue = []           # [(port, payload, priorité)] ; une seule position à la fois
        self.sent = []            # [(heure, secondes d'émission)] sur 24 h
        self.frames_sent = 0
        self._inflight = None

    # --- entrées -----------------------------------------------------------

    def on_fix(self, lat, lon, now_s):
        self.position = (lat, lon)
        if self.anchor is None:
            self.anchor = (lat, lon)
            return
        if haversine_m(self.anchor[0], self.anchor[1], lat, lon) >= self.move_m:
            self.anchor = (lat, lon)
            self.last_move_s = now_s
            self.stop_sent = False

    def moving(self, now_s):
        return self.last_move_s is not None and now_s - self.last_move_s < self.stop_s

    def trip_finished(self, seq, km, minutes, driver, passengers, known_uids, status):
        """Fin d'un trajet badgé : son résumé, puis la position d'arrivée."""
        payload = frames.encode_trip(seq, km, minutes, driver, passengers, known_uids)
        self.queue.insert(0, (frames.PORT_TRIP, payload, True))
        status = dict(status)
        status["in_trip"] = False
        self._queue_position(status, stopped=True)
        # Arrivée : la voiture est considérée garée jusqu'au prochain déplacement.
        self.stop_sent = True
        self.last_move_s = None

    # --- boucle ------------------------------------------------------------

    def tick(self, now_s, status):
        """`status` : in_trip, people, total_km, trip_km (état du boîtier)."""
        if self.moving(now_s):
            due = self.last_position_sent_s is None or now_s - self.last_position_sent_s >= self.interval_s
            if due and not self._position_queued():
                self._queue_position(status, stopped=False)
                self.last_position_sent_s = now_s
        elif not self.stop_sent and self.last_move_s is not None:
            self._queue_position(status, stopped=True)
            self.stop_sent = True
            self.last_position_sent_s = now_s
        self._pump(now_s)

    def _queue_position(self, status, stopped):
        pos = self.position
        payload = frames.encode_position(
            pos[0] if pos else None, pos[1] if pos else None,
            in_trip=status.get("in_trip", False), has_fix=pos is not None, stopped=stopped,
            people=status.get("people", 0), total_km=status.get("total_km", 0.0),
            trip_km=status.get("trip_km", 0.0))
        self.queue = [q for q in self.queue if q[0] != frames.PORT_POSITION]
        self.queue.append((frames.PORT_POSITION, payload, False))

    def _position_queued(self):
        for q in self.queue:
            if q[0] == frames.PORT_POSITION:
                return True
        return False

    def used_s(self, now_s):
        self.sent = [s for s in self.sent if now_s - s[0] < DAY_S]
        total = 0.0
        for s in self.sent:
            total += s[1]
        return total

    def _pump(self, now_s):
        result = self.modem.poll()
        if result is not None and self._inflight is not None:
            item, airtime = self._inflight
            self._inflight = None
            if result == "ok":
                self.sent.append((now_s, airtime))
                self.frames_sent += 1
            elif result == "busy":
                self.queue.insert(0, item)  # réessayée au prochain tour libre
            # "error" : abandonnée, le WiFi enverra le détail
        if not self.queue or self._inflight is not None or not self.modem.ready():
            return
        item = self.queue[0]
        airtime = frames.airtime_s(len(item[1]), self.sf)
        # Les positions gardent une marge (20 %) pour les fins de trajet.
        limit = self.budget_s if item[2] else self.budget_s * 0.8
        if self.used_s(now_s) + airtime > limit:
            if not item[2]:
                self.queue.pop(0)
            return
        if self.modem.send(item[0], item[1]):
            self.queue.pop(0)
            self._inflight = (item, airtime)


def from_config(config, ticks):
    """Crée la liaison à partir de config.py, ou None si LoRa n'est pas activé."""
    if not getattr(config, "LORA_ENABLED", False):
        return None
    import machine
    uart = machine.UART(getattr(config, "LORA_UART", 0), baudrate=115200,
                        tx=machine.Pin(getattr(config, "LORA_TX", 0)),
                        rx=machine.Pin(getattr(config, "LORA_RX", 1)))
    dr = getattr(config, "LORA_DR", 3)
    modem = RakModem(uart, config.LORA_APP_EUI, config.LORA_APP_KEY, dr, ticks)
    return LoraReporter(modem, interval_s=getattr(config, "LORA_INTERVAL_S", 300),
                        stop_s=getattr(config, "LORA_STOP_S", 60), dr=dr)
