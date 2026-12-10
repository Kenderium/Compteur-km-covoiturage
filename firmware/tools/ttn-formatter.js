// Formateur de charge utile pour la console The Things Network (facultatif).
// Application > Payload formatters > Uplink > Custom Javascript formatter.
// Il ne sert qu'à lire les trames dans la console : le serveur CarpoX décode
// lui-même la charge utile brute (core/carpox_core/lora.py).
function decodeUplink(input) {
  var b = input.bytes;
  function u(o, n) { var v = 0; for (var i = 0; i < n; i++) v = v * 256 + b[o + i]; return v; }
  function s24(o) { var v = u(o, 3); return v >= 0x800000 ? v - 0x1000000 : v; }
  if (input.fPort === 1 && b.length === 12) {
    var f = b[6];
    var fix = (f & 2) !== 0;
    return { data: {
      lat: fix ? s24(0) * 90 / 8388607 : null,
      lon: fix ? s24(3) * 180 / 8388607 : null,
      en_trajet: (f & 1) !== 0, a_l_arret: (f & 4) !== 0, a_bord: (f >> 3) & 7,
      km_boitier: u(7, 3) / 10, km_trajet: u(10, 2) / 10
    } };
  }
  if (input.fPort === 2 && b.length === 12) {
    return { data: {
      seq16: u(0, 2), km: u(2, 3) / 100, minutes: u(5, 2),
      rang_conducteur: b[7] === 255 ? null : b[7], masque_passagers: u(8, 2),
      a_bord: b[10], empreinte_badges: b[11]
    } };
  }
  return { errors: ["trame inconnue (port " + input.fPort + ", " + b.length + " octets)"] };
}
