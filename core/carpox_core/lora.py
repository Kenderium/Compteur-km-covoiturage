"""Trames LoRaWAN du boîtier : encodage (Pico W) et décodage (serveur).

LoRa ne transporte que quelques octets par message et le réseau limite le
temps d'émission (30 s par jour sur The Things Network). Le boîtier envoie
donc deux trames binaires très courtes ; tout le reste (parcours GPS, km sans
badge détaillés, noms des badges) continue de passer par le WiFi.

Port 1, « position » (12 octets), toutes les quelques minutes en roulant et
à l'arrêt :
    lat     int24   lat × 2^23 / 90   (~1 m)
    lon     int24   lon × 2^23 / 180  (~2 m)
    état    uint8   bit 0 trajet badgé en cours, bit 1 fix GPS valide,
                    bit 2 à l'arrêt, bits 3-5 personnes à bord (0 à 7)
    total   uint24  km comptés par le boîtier depuis son installation × 10
    trajet  uint16  km du trajet en cours × 10

Port 2, « fin de trajet » (12 octets), une par trajet badgé :
    seq     uint16  16 bits bas du numéro d'événement du journal
    km      uint24  km × 100
    durée   uint16  minutes
    cond.   uint8   rang du badge du conducteur, 255 si inconnu
    pass.   uint16  un bit par rang de badge (16 badges au plus)
    à bord  uint8   nombre de personnes à bord, conducteur compris
    liste   uint8   empreinte de la liste des badges (voir `badge_list_hash`)

Le « rang » d'un badge est sa place dans la liste triée des numéros de
badges connus du boîtier, la même que celle du serveur (c'est le serveur qui
l'envoie au boîtier). L'empreinte permet au serveur de vérifier que les deux
listes sont identiques.

Tout est en gros-boutiste. Compatible CPython et MicroPython (pas de struct).
"""

import math

PORT_POSITION = 1
PORT_TRIP = 2
POSITION_SIZE = 12
TRIP_SIZE = 12
NO_BADGE = 255
MAX_BADGES = 16

FLAG_TRIP = 1
FLAG_FIX = 2
FLAG_STOPPED = 4


class FrameError(ValueError):
    pass


# --- outils ------------------------------------------------------------------


def _clamp(value, low, high):
    return low if value < low else high if value > high else value


def _put(buf, value, size):
    for i in range(size - 1, -1, -1):
        buf.append((value >> (8 * i)) & 0xFF)


def _get(data, offset, size):
    value = 0
    for i in range(size):
        value = (value << 8) | data[offset + i]
    return value


def _signed24(value):
    return value - (1 << 24) if value & 0x800000 else value


def crc8(data):
    """CRC-8 (polynôme 0x07), sur des octets."""
    crc = 0
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ 0x07) & 0xFF if crc & 0x80 else (crc << 1) & 0xFF
    return crc


def badge_order(uids):
    """Liste triée des numéros de badges : le rang d'un badge est sa place ici."""
    return sorted(str(u) for u in uids)


def badge_list_hash(uids):
    return crc8(",".join(badge_order(uids)).encode())


# --- position ----------------------------------------------------------------


def encode_position(lat, lon, in_trip=False, has_fix=True, stopped=False, people=0,
                    total_km=0.0, trip_km=0.0):
    if not has_fix or lat is None or lon is None:
        lat = lon = 0.0
        has_fix = False
    buf = bytearray()
    _put(buf, int(round(_clamp(lat, -90.0, 90.0) * 8388607 / 90.0)) & 0xFFFFFF, 3)
    _put(buf, int(round(_clamp(lon, -180.0, 180.0) * 8388607 / 180.0)) & 0xFFFFFF, 3)
    flags = (FLAG_TRIP if in_trip else 0) | (FLAG_FIX if has_fix else 0) | (FLAG_STOPPED if stopped else 0)
    flags |= _clamp(int(people), 0, 7) << 3
    buf.append(flags)
    _put(buf, _clamp(int(round(total_km * 10)), 0, 0xFFFFFF), 3)
    _put(buf, _clamp(int(round(trip_km * 10)), 0, 0xFFFF), 2)
    return bytes(buf)


def decode_position(data):
    if len(data) != POSITION_SIZE:
        raise FrameError("trame position : %d octets au lieu de %d" % (len(data), POSITION_SIZE))
    flags = data[6]
    has_fix = bool(flags & FLAG_FIX)
    lat = _signed24(_get(data, 0, 3)) * 90.0 / 8388607
    lon = _signed24(_get(data, 3, 3)) * 180.0 / 8388607
    return {
        "lat": round(lat, 6) if has_fix else None,
        "lon": round(lon, 6) if has_fix else None,
        "has_fix": has_fix,
        "in_trip": bool(flags & FLAG_TRIP),
        "stopped": bool(flags & FLAG_STOPPED),
        "people": (flags >> 3) & 7,
        "total_km": _get(data, 7, 3) / 10.0,
        "trip_km": _get(data, 10, 2) / 10.0,
    }


# --- fin de trajet -----------------------------------------------------------


def encode_trip(seq, km, minutes, driver, passengers, known_uids):
    """`driver`, `passengers` : numéros de badges ; `known_uids` : badges connus du boîtier."""
    order = badge_order(known_uids)
    rank = {}
    for i, uid in enumerate(order):
        rank[uid] = i
    d = rank.get(str(driver))
    if d is None or d >= MAX_BADGES:
        d = NO_BADGE
    mask = 0
    for p in passengers:
        r = rank.get(str(p))
        if r is not None and r < MAX_BADGES:
            mask |= 1 << r
    buf = bytearray()
    _put(buf, int(seq) & 0xFFFF, 2)
    _put(buf, _clamp(int(round(km * 100)), 0, 0xFFFFFF), 3)
    _put(buf, _clamp(int(minutes or 0), 0, 0xFFFF), 2)
    buf.append(d)
    _put(buf, mask, 2)
    buf.append(_clamp(1 + len(passengers), 0, 255))
    buf.append(badge_list_hash(order))
    return bytes(buf)


def decode_trip(data, known_uids=None):
    """Décode une fin de trajet. Avec `known_uids` (badges connus du serveur), traduit
    les rangs en numéros de badges ; `complete` dit si tout le monde est identifié."""
    if len(data) != TRIP_SIZE:
        raise FrameError("trame fin de trajet : %d octets au lieu de %d" % (len(data), TRIP_SIZE))
    driver_rank = data[7]
    mask = _get(data, 8, 2)
    ranks = [i for i in range(MAX_BADGES) if mask & (1 << i)]
    out = {
        "seq16": _get(data, 0, 2),
        "km": _get(data, 2, 3) / 100.0,
        "minutes": _get(data, 5, 2),
        "driver_rank": None if driver_rank == NO_BADGE else driver_rank,
        "passenger_ranks": ranks,
        "people": data[10],
        "badge_hash": data[11],
        "driver": None,
        "passengers": [],
        "complete": False,
    }
    if known_uids is not None:
        order = badge_order(known_uids)
        if badge_list_hash(order) == out["badge_hash"]:
            if out["driver_rank"] is not None and out["driver_rank"] < len(order):
                out["driver"] = order[out["driver_rank"]]
            out["passengers"] = [order[r] for r in ranks if r < len(order)]
            out["complete"] = (out["driver"] is not None
                               and 1 + len(out["passengers"]) == out["people"])
    return out


def full_seq(seq16, last_seq):
    """Retrouve le numéro complet à partir de ses 16 bits bas et du dernier connu."""
    base = last_seq & ~0xFFFF
    seq = base | seq16
    if seq < last_seq - 0x8000:
        seq += 0x10000
    elif seq > last_seq + 0x8000 and seq >= 0x10000:
        seq -= 0x10000
    return seq


# --- temps d'émission ----------------------------------------------------------


def airtime_s(payload_bytes, sf, bw_hz=125000, overhead=13):
    """Durée d'émission d'une trame LoRaWAN (formule Semtech, CR 4/5, préambule 8).

    `overhead` : en-tête LoRaWAN ajouté à la charge utile (13 octets)."""
    n = payload_bytes + overhead
    de = 1 if sf >= 11 and bw_hz == 125000 else 0
    t_sym = (2 ** sf) / bw_hz
    symbols = 8 + max(math.ceil((8 * n - 4 * sf + 28 + 16) / (4 * (sf - 2 * de))) * 5, 0)
    return (8 + 4.25) * t_sym + symbols * t_sym


def sf_for_dr(dr):
    """Data rate EU868 (0 à 5) vers spreading factor (12 à 7)."""
    return 12 - _clamp(int(dr), 0, 5)
