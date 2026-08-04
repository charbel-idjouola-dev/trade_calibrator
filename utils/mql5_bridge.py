"""
utils/mql5_bridge.py

Pont fichier partagé vers l'EA MQL5 TradeCalibrator_Drawer.mq5.
Module pur : aucun import Qt, aucun import MT5. Écrit/purge le fichier
partagé lu par l'EA pour dessiner les necklines détectées.

Format d'une ligne : epoch_utc,symbole,type,neckline
- Timestamp : epoch UTC (int). L'EA doit comparer avec TimeGMT()
  (et non TimeCurrent(), qui est en heure serveur du broker).
- PURGE : à chaque écriture, les lignes plus vieilles que max_age_h
  heures ou illisibles sont supprimées. Le fichier reste donc borné
  (au lieu de grossir indéfiniment en append pur), et l'EA n'a jamais
  à parser des signaux morts.

Extrait de ui/main_window.py (_share_pattern_with_mql5, [P1-4]) sans
changement de comportement — seule la gestion des erreurs (affichage
barre de statut + log) reste côté UI, cette fonction se contente de
lever l'exception d'E/S rencontrée.
"""

import os
from datetime import datetime, timezone

SHARED_FILE_NAME = "pattern_detections.txt"


def _shared_file_path() -> str:
    common_dir = os.path.join(
        os.environ["APPDATA"], "MetaQuotes", "Terminal", "Common", "Files"
    )
    os.makedirs(common_dir, exist_ok=True)
    return os.path.join(common_dir, SHARED_FILE_NAME)


def share_pattern_with_mql5(
    symbol: str, pattern_type: str, neckline: float, max_age_h: int
) -> None:
    """
    Écrit un signal dans le fichier partagé avec l'EA, en purgeant les
    lignes obsolètes (plus vieilles que max_age_h heures) ou corrompues.

    Lève toute exception d'E/S rencontrée — à l'appelant de l'attraper
    et de décider comment l'afficher/logger.
    """
    shared_file = _shared_file_path()
    now_ts = int(datetime.now(timezone.utc).timestamp())
    max_age_s = max_age_h * 3600

    kept: list[str] = []
    if os.path.exists(shared_file):
        with open(shared_file, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                parts = line.split(",")
                if len(parts) != 4:
                    continue           # ligne corrompue → purgée
                try:
                    ts = int(parts[0])
                except ValueError:
                    continue           # timestamp illisible → purgée
                if now_ts - ts <= max_age_s:
                    kept.append(line)

    kept.append(f"{now_ts},{symbol},{pattern_type},{neckline:.5f}")

    with open(shared_file, "w", encoding="utf-8") as f:
        f.write("\n".join(kept) + "\n")
