import pytest

from carpox_core import lora


def test_position_aller_retour():
    frame = lora.encode_position(50.668012, 4.611834, in_trip=True, people=3, total_km=12345.6, trip_km=42.3)
    assert len(frame) == lora.POSITION_SIZE
    d = lora.decode_position(frame)
    assert d["lat"] == pytest.approx(50.668012, abs=2e-5)
    assert d["lon"] == pytest.approx(4.611834, abs=3e-5)
    assert d["in_trip"] and d["has_fix"] and not d["stopped"]
    assert d["people"] == 3
    assert d["total_km"] == pytest.approx(12345.6)
    assert d["trip_km"] == pytest.approx(42.3)


def test_position_hemisphere_sud_ouest_et_bornes():
    d = lora.decode_position(lora.encode_position(-33.8688, -151.2093, stopped=True, people=12,
                                                  total_km=-5, trip_km=99999))
    assert d["lat"] == pytest.approx(-33.8688, abs=2e-5)
    assert d["lon"] == pytest.approx(-151.2093, abs=3e-5)
    assert d["stopped"] and not d["in_trip"]
    assert d["people"] == 7
    assert d["total_km"] == 0
    assert d["trip_km"] == pytest.approx(6553.5)


def test_position_sans_fix():
    d = lora.decode_position(lora.encode_position(None, None, has_fix=False, total_km=3))
    assert d["lat"] is None and d["lon"] is None and not d["has_fix"]
    assert d["total_km"] == 3


def test_fin_de_trajet_traduit_les_rangs():
    badges = ["707308629", "54835169", "401531548", "999"]
    frame = lora.encode_trip(70000, 23.456, 31, "54835169", ["707308629", "401531548"], badges)
    assert len(frame) == lora.TRIP_SIZE
    d = lora.decode_trip(frame, badges[::-1])  # l'ordre d'arrivée ne compte pas
    assert d["seq16"] == 70000 & 0xFFFF
    assert d["km"] == pytest.approx(23.46)
    assert d["minutes"] == 31
    assert d["driver"] == "54835169"
    assert sorted(d["passengers"]) == ["401531548", "707308629"]
    assert d["people"] == 3
    assert d["complete"]


def test_fin_de_trajet_liste_de_badges_differente():
    frame = lora.encode_trip(5, 10, 12, "1", ["2"], ["1", "2"])
    d = lora.decode_trip(frame, ["1", "2", "3"])
    assert d["driver"] is None and not d["complete"]
    assert d["driver_rank"] == 0 and d["passenger_ranks"] == [1]


def test_fin_de_trajet_passager_inconnu_incomplet():
    frame = lora.encode_trip(5, 10, 12, "1", ["2", "inconnu"], ["1", "2"])
    d = lora.decode_trip(frame, ["1", "2"])
    assert d["driver"] == "1" and d["passengers"] == ["2"]
    assert d["people"] == 3 and not d["complete"]


def test_trame_de_mauvaise_taille():
    with pytest.raises(lora.FrameError):
        lora.decode_position(b"\x00" * 5)
    with pytest.raises(lora.FrameError):
        lora.decode_trip(b"\x00" * 13)


@pytest.mark.parametrize("seq16,last,expected", [
    (12, 10, 12), (9, 10, 9), (3, 65534, 65539), (65535, 65540, 65535), (5, 0, 5),
])
def test_numero_complet(seq16, last, expected):
    assert lora.full_seq(seq16, last) == expected


def test_temps_d_emission():
    # Valeurs de référence du calculateur Semtech (12 octets utiles + 13 d'en-tête).
    assert lora.airtime_s(12, 7) == pytest.approx(0.0617, abs=0.002)
    assert lora.airtime_s(12, 9) == pytest.approx(0.2058, abs=0.005)
    assert lora.airtime_s(12, 12) == pytest.approx(1.4828, abs=0.02)
    assert lora.sf_for_dr(3) == 9
