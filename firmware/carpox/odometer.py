"""Compteur kilométrique du boîtier : tous les km comptés depuis son installation.

Il additionne chaque position GPS, en trajet ou non, et se sauvegarde
régulièrement (le contact coupe aussi le boîtier). Envoyé par LoRa, il permet
au serveur de suivre les km de la voiture sans attendre la synchro WiFi.
"""

import json

from carpox_core.geo import DistanceAccumulator


class Odometer:
    def __init__(self, path="odometer.json"):
        self.path = path
        self.acc = DistanceAccumulator()
        self._saved_m = 0.0
        try:
            with open(path) as f:
                self.acc.total_m = float(json.loads(f.read()).get("total_m", 0.0))
        except (OSError, ValueError, AttributeError):
            pass
        self._saved_m = self.acc.total_m

    @property
    def km(self):
        return self.acc.total_km

    def add_fix(self, lat, lon, t_s=None, hdop=None):
        return self.acc.add(lat, lon, t_s, hdop)

    def save(self):
        """Écrit le compteur s'il a changé."""
        if self.acc.total_m == self._saved_m:
            return
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            f.write(json.dumps({"total_m": self.acc.total_m}))
        try:
            import os
        except ImportError:  # pragma: no cover
            import uos as os
        try:
            os.remove(self.path)
        except OSError:
            pass
        os.rename(tmp, self.path)
        self._saved_m = self.acc.total_m
