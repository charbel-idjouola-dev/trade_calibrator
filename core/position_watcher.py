"""
core/position_watcher.py

Étape 4 : fermeture automatique par seuil de profit.

Thread de surveillance en arrière-plan, INDÉPENDANT du QTimer de
rafraîchissement de l'UI (qui reste à 1s). Tourne sur son propre
intervalle (par défaut 250ms) pour réagir vite dès qu'une position
atteint le seuil de profit défini.

Portée : TOUTES les positions ouvertes du compte (peu importe quand
elles ont été ouvertes), avec des seuils GLOBAUX uniques en devise.

Utilise QThread + signaux Qt pour rester thread-safe avec PyQt6 —
aucune interaction directe avec les widgets depuis run() ; tout passe
par des signaux consommés dans le thread UI.

─────────────────────────────────────────────────────────────────────────
MISE À JOUR Phase 2 :

[P2-2] SEUIL DE PERTE symétrique — set_loss_threshold(value).
       L'ancien watcher ne surveillait que le côté gagnant : il coupait
       les profits à +seuil mais laissait les pertes courir sans limite
       (l'asymétrie inverse d'une bonne gestion du risque). Désormais :

       - profit >= threshold        → fermeture (prise de gain), inchangé
       - profit <= -loss_threshold  → fermeture (stop de sécurité), si
         loss_threshold > 0 ; 0.0 = désactivé (comportement historique).

       Les deux seuils sont indépendants : le gain peut être actif sans
       la perte, et inversement (la surveillance ne se met en pause que
       si AUCUN des deux n'est actif). Le signal position_closed est
       réutilisé tel quel — le signe du profit émis indique le motif
       (l'UI affiche "profit atteint" ou "perte max atteinte").

       Note d'honnêteté sur ce mécanisme : un stop logiciel dépend de
       l'application (PC allumé, app lancée, connexion vivante). Il ne
       remplace PAS un vrai SL broker posé sur l'ordre (panneau SL/TP
       de l'Étape 2), qui reste actif même app fermée. Les deux sont
       complémentaires : SL broker = filet de sécurité, seuil watcher =
       gestion fine en devise.
─────────────────────────────────────────────────────────────────────────
"""

from PyQt6.QtCore import QThread, pyqtSignal

from core.mt5_connector import MT5Connector


class PositionWatcher(QThread):
    """
    Surveille en continu toutes les positions ouvertes et ferme
    automatiquement chaque position dès que son profit atteint le
    seuil de gain, ou — si activé — dès que sa perte atteint le
    seuil de perte.

    Le thread tourne en permanence après start() ; start_watching() /
    stop_watching() activent ou désactivent la surveillance sans tuer
    le thread (évite le coût de recréation à chaque toggle).
    """

    # object, pas int : les tickets Deriv dépassent 2^32 et pyqtSignal(int)
    # les tronquerait (int C++ 32 bits) — voir positions_panel.py.
    #
    # identifiant de position (stable), symbole, profit au moment de la fermeture
    # (profit >= 0 → seuil de gain ; profit < 0 → seuil de perte)
    position_closed = pyqtSignal(object, str, float)
    # identifiant de position (0 si erreur générale de lecture), message
    close_failed = pyqtSignal(object, str)
    # nombre de positions actuellement surveillées (pour affichage UI)
    cycle_done = pyqtSignal(int)

    def __init__(self, connector: MT5Connector, poll_interval_ms: int = 250):
        super().__init__()
        self.connector = connector
        self.poll_interval_ms = poll_interval_ms
        self.threshold = 0.5        # $ — seuil de GAIN, écrasé par l'UI
        self.loss_threshold = 0.0   # $ — seuil de PERTE ; 0.0 = désactivé [P2-2]
        self._active = False

    # ------------------------------------------------------------------
    # Configuration à chaud (appelée depuis le thread UI)
    # ------------------------------------------------------------------

    def set_threshold(self, value: float):
        """Seuil de gain en devise du compte (> 0)."""
        self.threshold = value

    def set_loss_threshold(self, value: float):
        """
        [P2-2] Seuil de perte en devise du compte, exprimé en POSITIF
        (ex. 1.50 → fermeture dès que le profit passe sous -1.50).
        0.0 (ou négatif) = désactivé.
        """
        self.loss_threshold = max(0.0, value)

    def set_poll_interval(self, ms: int):
        self.poll_interval_ms = max(50, ms)

    def start_watching(self):
        self._active = True
        if not self.isRunning():
            self.start()

    def stop_watching(self):
        self._active = False

    def request_stop(self):
        """Arrêt définitif du thread — à appeler dans closeEvent()."""
        self._active = False
        self.requestInterruption()

    def is_watching(self) -> bool:
        return self._active

    # ------------------------------------------------------------------
    # Boucle du thread
    # ------------------------------------------------------------------

    def run(self):
        while not self.isInterruptionRequested():
            gain_on = self.threshold > 0
            loss_on = self.loss_threshold > 0

            if self._active and self.connector.is_connected() and (gain_on or loss_on):
                try:
                    positions = self.connector.get_open_positions()
                except Exception as e:
                    self.close_failed.emit(0, f"Erreur lecture positions : {e}")
                    positions = []

                # [P2-2] Deux motifs de fermeture, évalués indépendamment.
                to_close = [
                    p for p in positions
                    if (gain_on and p.profit >= self.threshold)
                    or (loss_on and p.profit <= -self.loss_threshold)
                ]

                for pos in to_close:
                    success, msg = self.connector.close_position(pos.identifier)
                    if success:
                        self.position_closed.emit(pos.identifier, pos.symbol, pos.profit)
                    else:
                        self.close_failed.emit(pos.identifier, msg)

                self.cycle_done.emit(len(positions))

            self.msleep(self.poll_interval_ms)
