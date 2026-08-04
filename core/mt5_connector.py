"""
core/mt5_connector.py

Couche d'abstraction au-dessus du package MetaTrader5.
Toute la logique de communication avec le terminal MT5 passe par ici.

Etape 0 : connexion, infos compte, positions ouvertes.
Etape 1 : buy, sell, close_position, close_all, get_all_symbols.
Etape 2 : SL/TP automatique à l'entrée (mode points ou mode devise).
          get_min_stop() : distance minimale SL/TP acceptée par le broker.
Etape 3 : close_partial() : fermeture partielle d'une position.
Etape 4 : verrou global autour de tous les appels mt5.* — nécessaire car
          les threads de surveillance (position_watcher, pattern_watcher)
          lisent/ferment des positions en parallèle du thread UI et du
          ThreadPoolExecutor de close_all(). Le package MetaTrader5
          n'étant pas garanti thread-safe, on sérialise tous les appels.

─────────────────────────────────────────────────────────────────────────
MISE À JOUR Phase 1 + 2 :

[P1-1] FIX DEADLOCK : threading.Lock (non réentrant) remplacé par
       threading.RLock. Les chemins d'échec de buy/sell/close_position/
       close_partial appelaient get_last_error() — qui reprend le même
       verrou — depuis l'intérieur du bloc `with self._lock` → gel
       définitif de l'application au premier order_send retournant None.
       En complément, usage interne de _fmt_last_error() (sans prise de
       verrou supplémentaire) dans ces chemins.

[P1-2] get_tick(symbol) : accès public et verrouillé au tick courant.
       L'UI ne doit PLUS appeler mt5.symbol_info_tick() directement
       (elle contournait la sérialisation des accès).

[P1-3] ANTI-REPAINT : get_candles() lit désormais depuis la position 1
       (copy_rates_from_pos(..., 1, count)) → uniquement des bougies
       CLOSES. La position 0 est la bougie en formation : un breakout
       validé dessus peut se dé-valider avant la clôture réelle.

[P2-5] get_symbol_trade_info() : expose les paramètres de trading du
       symbole (point, tick_size, tick_value, volume min/max/step,
       digits) sous forme de SymbolTradeInfo — le dataclass vit dans
       core/risk_manager.py (module pur) pour que le calcul de lot
       reste testable sans le package MetaTrader5.

[P2-1] SANTÉ DE CONNEXION : is_connected() reste un simple flag (chemin
       chaud, appelé toutes les 250 ms par les watchers, sans verrou).
       check_health() effectue le VRAI contrôle : sonde terminal_info(),
       met à jour le flag, et tente une reconnexion automatique si
       demandé. À appeler périodiquement depuis le thread UI (le QTimer
       à 1 s convient parfaitement). Si le terminal MT5 est fermé ou
       plante, les watchers s'arrêtent d'eux-mêmes au cycle suivant
       (flag repassé à False) au lieu de tourner dans le vide.
─────────────────────────────────────────────────────────────────────────
"""

import threading
import MetaTrader5 as mt5
from dataclasses import dataclass
from typing import Optional
from concurrent.futures import ThreadPoolExecutor, as_completed

from core.pattern_detector import Candle
from core.risk_manager import SymbolTradeInfo

_FILLING_FOK = 1
_FILLING_IOC = 2

# Etape 5 : mapping des timeframes utilisables par le détecteur de figures.
TIMEFRAMES = {
    "M15": mt5.TIMEFRAME_M15,
    "H1":  mt5.TIMEFRAME_H1,
}


@dataclass
class AccountInfo:
    login: int
    balance: float
    equity: float
    margin: float
    margin_free: float
    profit: float
    currency: str
    server: str
    leverage: int
    # mt5.account_info().trade_mode : 0=démo (ACCOUNT_TRADE_MODE_DEMO),
    # 1=concours (CONTEST), 2=réel (REAL). Valeur par défaut 0 pour ne
    # rien casser si un appelant construit AccountInfo sans ce champ.
    trade_mode: int = 0

    @property
    def trade_mode_label(self) -> str:
        return {0: "DÉMO", 1: "CONCOURS", 2: "RÉEL"}.get(self.trade_mode, "?")

    @property
    def is_real(self) -> bool:
        return self.trade_mode == 2


@dataclass
class PositionInfo:
    ticket: int
    identifier: int
    symbol: str
    type: str
    volume: float
    price_open: float
    price_current: float
    sl: float
    tp: float
    profit: float


@dataclass
class TickInfo:
    """[P1-2] Tick courant d'un symbole, exposé proprement à l'UI."""
    bid: float
    ask: float
    time: int  # epoch (heure serveur MT5)


class MT5Connector:

    def __init__(self):
        self._connected = False
        # [P1-1] RLock : réentrant. Une méthode publique verrouillée peut
        # en appeler une autre sans s'auto-bloquer. Conserve la
        # sérialisation inter-threads des appels mt5.* (Etape 4).
        self._lock = threading.RLock()

    # ------------------------------------------------------------------
    # Helpers internes
    # ------------------------------------------------------------------

    def _fmt_last_error(self) -> str:
        """
        Formatage de mt5.last_error() SANS reprise du verrou.
        À n'appeler que depuis un bloc détenant déjà self._lock.
        (Avec RLock ce ne serait plus fatal, mais on garde la
        discipline : une seule prise de verrou par chemin d'exécution.)
        """
        code, msg = mt5.last_error()
        return f"({code}) {msg}"

    # ------------------------------------------------------------------
    # Connexion
    # ------------------------------------------------------------------

    def connect(self) -> tuple[bool, str]:
        with self._lock:
            if not mt5.initialize():
                code, msg = mt5.last_error()
                self._connected = False
                return False, f"Échec de connexion à MT5 (code {code}) : {msg}"
            self._connected = True
            return True, "Connecté à MT5."

    def disconnect(self):
        with self._lock:
            if self._connected:
                mt5.shutdown()
                self._connected = False

    def is_connected(self) -> bool:
        """
        Simple lecture du flag interne — PAS un contrôle réel.
        Volontairement sans verrou ni appel mt5.* : cette méthode est
        appelée toutes les 250 ms par les threads watchers (chemin chaud).
        Le flag est maintenu à jour par connect()/disconnect()/check_health().
        """
        return self._connected

    def check_health(self, auto_reconnect: bool = True) -> tuple[bool, str]:
        """
        [P2-1] Contrôle RÉEL de l'état de la connexion.

        Sonde mt5.terminal_info() : retourne None si le terminal est
        fermé, planté, ou si la session IPC est morte — même si notre
        flag interne croit encore être connecté.

        - Terminal joignable      → flag maintenu à True, (True, "OK").
        - Terminal injoignable    → flag passé à False (les watchers se
          mettent en pause au cycle suivant), puis si auto_reconnect :
          shutdown() propre + tentative de ré-initialisation.

        À appeler périodiquement depuis le thread UI (QTimer 1 s).
        Coût négligeable : terminal_info() est un appel local léger.
        """
        with self._lock:
            info = mt5.terminal_info()
            if info is not None:
                # Terminal vivant. On resynchronise le flag au passage
                # (couvre le cas : connect() jamais appelé mais terminal ouvert).
                self._connected = True
                return True, "OK"

            # Terminal injoignable.
            was_connected = self._connected
            self._connected = False

            if not auto_reconnect:
                return False, "Terminal MT5 injoignable."

            # Tentative de reconnexion : on repart d'un état propre.
            mt5.shutdown()
            if mt5.initialize():
                self._connected = True
                return True, "Connexion MT5 rétablie automatiquement."

            code, msg = mt5.last_error()
            prefix = "Connexion MT5 perdue" if was_connected else "MT5 injoignable"
            return False, f"{prefix} — reconnexion échouée (code {code}) : {msg}"

    def get_last_error(self) -> str:
        with self._lock:
            return self._fmt_last_error()

    # ------------------------------------------------------------------
    # Lecture du compte
    # ------------------------------------------------------------------

    def get_account_info(self) -> Optional[AccountInfo]:
        with self._lock:
            info = mt5.account_info()
            if info is None:
                return None
            return AccountInfo(
                login=info.login,
                balance=info.balance,
                equity=info.equity,
                margin=info.margin,
                margin_free=info.margin_free,
                profit=info.profit,
                currency=info.currency,
                server=info.server,
                leverage=info.leverage,
                trade_mode=int(info.trade_mode),
            )

    def is_autotrading_enabled(self) -> bool:
        with self._lock:
            info = mt5.terminal_info()
            if info is None:
                return False
            return bool(info.trade_allowed)

    def get_open_positions(self) -> list[PositionInfo]:
        with self._lock:
            positions = mt5.positions_get()
            if positions is None:
                return []
            result = []
            for p in positions:
                pos_type = "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL"
                result.append(PositionInfo(
                    ticket=p.ticket,
                    identifier=p.identifier,
                    symbol=p.symbol,
                    type=pos_type,
                    volume=p.volume,
                    price_open=p.price_open,
                    price_current=p.price_current,
                    sl=p.sl,
                    tp=p.tp,
                    profit=p.profit,
                ))
            return result

    # ------------------------------------------------------------------
    # Symboles / ticks
    # ------------------------------------------------------------------

    def get_all_symbols(self) -> list[str]:
        with self._lock:
            symbols = mt5.symbols_get()
            if symbols is None:
                return []
            return sorted([s.name for s in symbols])

    def get_tick(self, symbol: str) -> Optional[TickInfo]:
        """
        [P1-2] Tick courant d'un symbole (bid/ask), sous verrou.
        Remplace les appels directs mt5.symbol_info_tick() que faisait
        l'UI dans on_buy()/on_sell() en contournant la sérialisation.
        Retourne None si le symbole est inconnu ou le marché injoignable.
        """
        with self._lock:
            tick = mt5.symbol_info_tick(symbol)
            if tick is None:
                return None
            return TickInfo(bid=tick.bid, ask=tick.ask, time=int(tick.time))

    def get_symbol_digits(self, symbol: str) -> int:
        """
        Nombre de décimales du symbole (info.digits).
        Utilisé notamment par le pattern_watcher pour une clé de
        déduplication adaptée au symbole (Phase 1, pattern_watcher.py).
        Retourne 5 par défaut si le symbole est inconnu.
        """
        with self._lock:
            info = mt5.symbol_info(symbol)
            if info is None:
                return 5
            return int(info.digits)

    def get_symbol_trade_info(self, symbol: str) -> Optional[SymbolTradeInfo]:
        """
        [P2-5] Paramètres de trading du symbole pour le calcul de lot
        automatique (core/risk_manager.compute_volume).
        Retourne None si le symbole est inconnu.
        """
        with self._lock:
            info = mt5.symbol_info(symbol)
            if info is None:
                return None
            return SymbolTradeInfo(
                point=float(info.point),
                tick_size=float(info.trade_tick_size),
                tick_value=float(info.trade_tick_value),
                volume_min=float(info.volume_min),
                volume_max=float(info.volume_max),
                volume_step=float(info.volume_step),
                digits=int(info.digits),
            )

    # ------------------------------------------------------------------
    # Etape 5 : bougies OHLC (pour le détecteur de figures chartistes)
    # ------------------------------------------------------------------

    def get_candles(self, symbol: str, timeframe_str: str, count: int = 300) -> list[Candle]:
        """
        Récupère les `count` dernières bougies CLOSES pour un symbole
        et un timeframe donnés ("M15" ou "H1", voir TIMEFRAMES).

        [P1-3] ANTI-REPAINT : lecture depuis la position 1. La position 0
        est la bougie en cours de formation ; l'inclure faisait apparaître
        (puis parfois disparaître) des breakouts non confirmés.

        Retourne une liste vide si le symbole/timeframe est invalide
        ou si MT5 ne renvoie rien (marché fermé, symbole inconnu...).
        """
        timeframe = TIMEFRAMES.get(timeframe_str)
        if timeframe is None:
            return []

        with self._lock:
            if not mt5.symbol_select(symbol, True):
                return []
            rates = mt5.copy_rates_from_pos(symbol, timeframe, 1, count)
            if rates is None or len(rates) == 0:
                return []

            return [
                Candle(
                    time=int(r["time"]),
                    open=float(r["open"]),
                    high=float(r["high"]),
                    low=float(r["low"]),
                    close=float(r["close"]),
                )
                for r in rates
            ]

    # ------------------------------------------------------------------
    # Filling mode
    # ------------------------------------------------------------------

    def _get_filling_mode(self, symbol: str) -> int:
        # Appelée uniquement depuis des méthodes détenant déjà le verrou
        # (buy/sell/close_position/close_partial). Avec RLock, une prise
        # de verrou ici serait sans danger, mais inutile.
        info = mt5.symbol_info(symbol)
        if info is None:
            return mt5.ORDER_FILLING_IOC
        filling = info.filling_mode
        if filling & _FILLING_FOK:
            return mt5.ORDER_FILLING_FOK
        if filling & _FILLING_IOC:
            return mt5.ORDER_FILLING_IOC
        return mt5.ORDER_FILLING_RETURN

    # ------------------------------------------------------------------
    # Etape 2 : distance minimale SL/TP
    # ------------------------------------------------------------------

    def get_min_stop(self, symbol: str, volume: float = 0.01, mode: str = "points") -> str:
        """
        Retourne la distance minimale SL/TP en temps réel depuis MT5.
        Prend en compte le stops_level du broker + le spread actuel pour éviter l'erreur 10016.
        Aucune valeur hardcodée : affichage et recalage sont toujours synchronisés.
        """
        with self._lock:
            info = mt5.symbol_info(symbol)
            if info is None:
                return "—"

            stops_level = info.trade_stops_level
            tick = mt5.symbol_info_tick(symbol)
            spread_points = 0
            if tick is not None and info.point > 0:
                spread_points = int(round((tick.ask - tick.bid) / info.point))

            effective_min = stops_level + spread_points

            if effective_min == 0:
                return "0 (pas de minimum)"

            if mode == "points":
                return f"{effective_min} pts"

            # Mode devise
            point      = info.point
            tick_size  = info.trade_tick_size
            tick_value = info.trade_tick_value

            if tick_size == 0 or tick_value == 0:
                return f"{effective_min} pts (conversion impossible)"

            point_value = (tick_value / tick_size) * point * volume
            min_devise  = effective_min * point_value

            account  = mt5.account_info()
            currency = account.currency if account else "$"
            return f"{min_devise:.2f} {currency}"

    def get_min_stop_points(self, symbol: str) -> int:
        """
        Retourne le stops_level brut + spread en points pour usage programmatique.
        Utilisé pour pré-remplir les champs SL/TP dans l'interface.
        Retourne 0 si le symbole est inconnu ou sans minimum.
        """
        with self._lock:
            info = mt5.symbol_info(symbol)
            if info is None:
                return 0

            stops_level = info.trade_stops_level
            tick = mt5.symbol_info_tick(symbol)
            spread_points = 0
            if tick is not None and info.point > 0:
                spread_points = int(round((tick.ask - tick.bid) / info.point))

            return int(stops_level + spread_points)

    # ------------------------------------------------------------------
    # Etape 2 : calcul SL/TP
    # ------------------------------------------------------------------

    def compute_sl_tp(
        self,
        symbol: str,
        direction: str,
        entry_price: float,
        sl_value: float,
        tp_value: float,
        volume: float,
        mode: str,
    ) -> tuple[float, float]:
        """
        Calcule les prix SL et TP puis vérifie en temps réel que la distance
        respecte le stops_level actuel du broker + le spread au moment de l'appel.
        Si la distance calculée est insuffisante, elle est ajustée automatiquement
        avec une marge de 10% au-dessus du minimum requis.
        """
        with self._lock:
            info = mt5.symbol_info(symbol)
            if info is None:
                return 0.0, 0.0

            point      = info.point
            tick_size  = info.trade_tick_size
            tick_value = info.trade_tick_value

            if mode == "points":
                sl_pts = sl_value * point if sl_value > 0 else 0.0
                tp_pts = tp_value * point if tp_value > 0 else 0.0
            else:
                if tick_size == 0 or tick_value == 0:
                    return 0.0, 0.0
                point_value = (tick_value / tick_size) * point * volume
                if point_value == 0:
                    return 0.0, 0.0
                sl_pts = (sl_value / point_value) * point if sl_value > 0 else 0.0
                tp_pts = (tp_value / point_value) * point if tp_value > 0 else 0.0

            # Obtenir le tick en temps réel pour le spread
            tick = mt5.symbol_info_tick(symbol)
            if tick is None:
                bid = entry_price
                ask = entry_price
            else:
                bid = tick.bid
                ask = tick.ask

            min_distance = info.trade_stops_level * point
            margin       = min_distance * 1.10

            if direction == "BUY":
                sl_price = entry_price - sl_pts if sl_pts > 0 else 0.0
                tp_price = entry_price + tp_pts if tp_pts > 0 else 0.0

                if sl_price > 0.0:
                    max_sl = bid - margin
                    if sl_price > max_sl:
                        sl_price = max_sl
                if tp_price > 0.0:
                    min_tp = bid + margin
                    if tp_price < min_tp:
                        tp_price = min_tp
            else:
                sl_price = entry_price + sl_pts if sl_pts > 0 else 0.0
                tp_price = entry_price - tp_pts if tp_pts > 0 else 0.0

                if sl_price > 0.0:
                    min_sl = ask + margin
                    if sl_price < min_sl:
                        sl_price = min_sl
                if tp_price > 0.0:
                    max_tp = ask - margin
                    if tp_price > max_tp:
                        tp_price = max_tp

            sl_price = round(sl_price, info.digits) if sl_price > 0 else 0.0
            tp_price = round(tp_price, info.digits) if tp_price > 0 else 0.0

            return sl_price, tp_price

    # ------------------------------------------------------------------
    # Passage d'ordres
    # ------------------------------------------------------------------

    def buy(
        self,
        symbol: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "TC-buy",
    ) -> tuple[bool, str]:
        with self._lock:
            if not mt5.symbol_select(symbol, True):
                return False, f"Symbole {symbol} introuvable ou non sélectionnable."

            tick = mt5.symbol_info_tick(symbol)
            if tick is None:
                return False, f"Impossible de lire le tick pour {symbol} (marché fermé ?)."

            request = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       symbol,
                "volume":       float(volume),
                "type":         mt5.ORDER_TYPE_BUY,
                "price":        tick.ask,
                "sl":           sl,
                "tp":           tp,
                "deviation":    20,
                "magic":        20240101,
                "comment":      comment,
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": self._get_filling_mode(symbol),
            }
            result = mt5.order_send(request)
            if result is None:
                # [P1-1] _fmt_last_error() : plus de get_last_error() ici
                # (auto-deadlock avec l'ancien Lock non réentrant).
                return False, f"order_send a retourné None : {self._fmt_last_error()}"
            if result.retcode != mt5.TRADE_RETCODE_DONE:
                return False, f"BUY refusé (code {result.retcode}) : {result.comment}"

            sl_info = f" | SL={sl:.5f}" if sl else ""
            tp_info = f" | TP={tp:.5f}" if tp else ""
            return True, f"BUY ouvert — ticket #{result.order}{sl_info}{tp_info}"

    def sell(
        self,
        symbol: str,
        volume: float,
        sl: float = 0.0,
        tp: float = 0.0,
        comment: str = "TC-sell",
    ) -> tuple[bool, str]:
        with self._lock:
            if not mt5.symbol_select(symbol, True):
                return False, f"Symbole {symbol} introuvable ou non sélectionnable."

            tick = mt5.symbol_info_tick(symbol)
            if tick is None:
                return False, f"Impossible de lire le tick pour {symbol} (marché fermé ?)."

            request = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       symbol,
                "volume":       float(volume),
                "type":         mt5.ORDER_TYPE_SELL,
                "price":        tick.bid,
                "sl":           sl,
                "tp":           tp,
                "deviation":    20,
                "magic":        20240101,
                "comment":      comment,
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": self._get_filling_mode(symbol),
            }
            result = mt5.order_send(request)
            if result is None:
                # [P1-1] idem buy().
                return False, f"order_send a retourné None : {self._fmt_last_error()}"
            if result.retcode != mt5.TRADE_RETCODE_DONE:
                return False, f"SELL refusé (code {result.retcode}) : {result.comment}"

            sl_info = f" | SL={sl:.5f}" if sl else ""
            tp_info = f" | TP={tp:.5f}" if tp else ""
            return True, f"SELL ouvert — ticket #{result.order}{sl_info}{tp_info}"

    # ------------------------------------------------------------------
    # Fermeture de positions
    # ------------------------------------------------------------------

    def _find_by_identifier(self, identifier: int):
        """
        Résout une position par son identifiant STABLE (POSITION_IDENTIFIER),
        pas par son ticket (POSITION_TICKET) : MT5 documente que ce dernier
        peut changer pendant la vie d'une position (ex. réouverture serveur
        lors de la charge de swap), ce qui provoquait des échecs "introuvable"
        sur des positions pourtant toujours ouvertes — le ticket capturé au
        dernier rafraîchissement UI n'était alors déjà plus valide.
        """
        positions = mt5.positions_get()
        if not positions:
            return None
        return next((p for p in positions if p.identifier == identifier), None)

    def close_position(self, identifier: int) -> tuple[bool, str]:
        with self._lock:
            pos = self._find_by_identifier(identifier)
            if pos is None:
                return False, f"Position #{identifier} introuvable (déjà fermée ?)."

            ticket = pos.ticket
            tick = mt5.symbol_info_tick(pos.symbol)
            if tick is None:
                return False, f"Impossible de lire le tick pour {pos.symbol}."

            if pos.type == mt5.POSITION_TYPE_BUY:
                order_type = mt5.ORDER_TYPE_SELL
                price      = tick.bid
            else:
                order_type = mt5.ORDER_TYPE_BUY
                price      = tick.ask

            request = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       pos.symbol,
                "volume":       pos.volume,
                "type":         order_type,
                "position":     ticket,
                "price":        price,
                "deviation":    20,
                "magic":        20240101,
                "comment":      "TC-close",
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": self._get_filling_mode(pos.symbol),
            }
            result = mt5.order_send(request)
            if result is None:
                # [P1-1] idem buy().
                return False, f"order_send a retourné None : {self._fmt_last_error()}"
            if result.retcode != mt5.TRADE_RETCODE_DONE:
                return False, f"Fermeture #{ticket} refusée (code {result.retcode}) : {result.comment}"
            return True, f"Position #{ticket} fermée."

    def close_partial(self, identifier: int, volume: float) -> tuple[bool, str]:
        """
        Ferme partiellement une position existante.

        Le volume demandé doit être :
        - supérieur à 0.01
        - strictement inférieur au volume total (sinon utiliser close_position)
        - inférieur ou égal au volume total de la position

        MT5 exécute la clôture partielle en envoyant un ordre de sens
        inverse avec le volume partiel et la référence au ticket de la
        position d'origine. La position originale subsiste avec le
        volume restant (volume_total - volume_demandé).

        Résolue par identifiant stable (cf. _find_by_identifier) : le
        ticket peut avoir changé depuis le dernier rafraîchissement UI.
        """
        with self._lock:
            pos = self._find_by_identifier(identifier)
            if pos is None:
                return False, f"Position #{identifier} introuvable (déjà fermée ?)."

            ticket = pos.ticket

            volume = round(float(volume), 2)

            if volume <= 0:
                return False, "Volume partiel doit être supérieur à 0."
            if volume > pos.volume:
                return False, (
                    f"Volume demandé ({volume}) supérieur au volume "
                    f"de la position ({pos.volume})."
                )

            tick = mt5.symbol_info_tick(pos.symbol)
            if tick is None:
                return False, f"Impossible de lire le tick pour {pos.symbol}."

            if pos.type == mt5.POSITION_TYPE_BUY:
                order_type = mt5.ORDER_TYPE_SELL
                price      = tick.bid
            else:
                order_type = mt5.ORDER_TYPE_BUY
                price      = tick.ask

            request = {
                "action":       mt5.TRADE_ACTION_DEAL,
                "symbol":       pos.symbol,
                "volume":       volume,
                "type":         order_type,
                "position":     ticket,
                "price":        price,
                "deviation":    20,
                "magic":        20240101,
                "comment":      f"TC-partial-{volume}",
                "type_time":    mt5.ORDER_TIME_GTC,
                "type_filling": self._get_filling_mode(pos.symbol),
            }
            result = mt5.order_send(request)
            if result is None:
                # [P1-1] idem buy().
                return False, f"order_send a retourné None : {self._fmt_last_error()}"
            if result.retcode != mt5.TRADE_RETCODE_DONE:
                return False, (
                    f"Clôture partielle #{ticket} refusée "
                    f"(code {result.retcode}) : {result.comment}"
                )

            remaining = round(pos.volume - volume, 2)
            return True, (
                f"Clôture partielle #{ticket} : {volume} lot(s) fermé(s), "
                f"{remaining} lot(s) restant(s)."
            )

    def close_all(self) -> tuple[int, int, str]:
        positions = self.get_open_positions()
        if not positions:
            return 0, 0, "Aucune position ouverte."

        ok, fail, errors = 0, 0, []

        with ThreadPoolExecutor(max_workers=len(positions)) as executor:
            futures = {
                executor.submit(self.close_position, pos.identifier): pos.identifier
                for pos in positions
            }
            for future in as_completed(futures):
                success, msg = future.result()
                if success:
                    ok += 1
                else:
                    fail += 1
                    errors.append(msg)

        summary = f"{ok} fermée(s), {fail} échec(s)."
        if errors:
            summary += " — " + " | ".join(errors)
        return ok, fail, summary
