# Checklist de test manuel — Trade Calibrator v0.6

> Protocole à dérouler sur **compte DÉMO uniquement**, dans l'ordre.
> Chaque test indique l'action, le résultat attendu, et où vérifier.
> Coche au fur et à mesure. Si un test échoue, note le message exact de
> la barre de statut ET la ligne correspondante dans
> `logs/trade_calibrator.log` avant de continuer.

Préambule : MT5 ouvert et connecté au compte démo, AutoTrading activé
(bouton vert), l'app lancée depuis la racine avec `python main.py`.

---

## A. Connexion et santé (P2-1)

- [ ] **A1 — Démarrage nominal.** Lancer l'app avec MT5 ouvert.
      Attendu : "Statut : connecté ✔" vert, infos compte remplies,
      liste des symboles chargée dans le combo, ligne "Démarrage de
      Trade Calibrator v0.6" dans le log.
- [ ] **A2 — Perte du terminal.** MT5 étant connecté, **fermer
      complètement MT5**. Attendu sous ~2 s : statut rouge "non
      connecté ✘", UN SEUL message de perte (pas de spam chaque
      seconde), ligne WARNING dans le log.
- [ ] **A3 — Reconnexion automatique.** Rouvrir MT5 et attendre sans
      rien toucher. Attendu : statut repasse vert tout seul,
      message "Connexion MT5 rétablie automatiquement", symboles
      rechargés.
- [ ] **A4 — Démarrage sans MT5.** Fermer MT5, lancer l'app, PUIS
      ouvrir MT5. Attendu : l'app démarre en rouge sans planter, puis
      passe verte seule quand MT5 est prêt.

## B. Ordres manuels et tableau (P1-2, P1-6)

- [ ] **B1 — BUY nu.** SL/TP décoché, volume 0.01, symbole liquide
      (ex. EURUSD). Cliquer BUY. Attendu : "BUY ouvert — ticket #...",
      la position apparaît dans le tableau, ligne "ORDRE BUY" dans le
      log.
- [ ] **B2 — Colonne TP.** Le tableau affiche 12 colonnes dont **SL
      ET TP** (tirets si non définis).
- [ ] **B3 — SELL avec SL/TP points.** Cocher SL/TP, mode "points"
      (les champs se pré-remplissent au minimum broker ×1.2).
      Cliquer SELL. Attendu : ticket avec SL et TP visibles dans le
      tableau ET dans MT5 (mêmes valeurs).
- [ ] **B4 — SL/TP mode devise.** Passer en mode "devise", vérifier
      que "min :" affiche un montant en devise, passer un ordre.
      Attendu : SL/TP posés ; dans MT5, la perte au SL ≈ la valeur
      saisie.
- [ ] **B5 — Close partiel.** Sur une position ≥ 0.02 lot : saisir la
      moitié dans "Vol. à fermer", cliquer "½ Close". Attendu :
      volume de la position réduit, PAS de nouvelle position,
      message "x lot(s) fermé(s), y restant(s)".
- [ ] **B6 — Close et Close All.** Fermer une position via "Close",
      puis ouvrir 2-3 positions et cliquer CLOSE ALL. Attendu :
      "n fermée(s), 0 échec(s)", tableau vide.
- [ ] **B7 — Échec propre (anti-deadlock P1-1).** Marché FERMÉ sur un
      symbole (ex. XAUUSD le week-end) : cliquer BUY. Attendu : un
      message d'erreur clair en barre de statut et **l'app reste
      parfaitement réactive** (l'ancienne version pouvait geler ici).
- [ ] **B8 — AutoTrading OFF.** Désactiver AutoTrading dans MT5.
      Attendu : voyant rouge, boutons BUY/SELL/CLOSE ALL grisés avec
      tooltip. Réactiver → tout revient.

## C. Watcher gain / perte (Étape 4 + P2-2)

- [ ] **C1 — Seuil de gain.** Ouvrir une petite position, cocher
      "Activer" avec Gain = 0.10 $. Attendu : dès que le profit
      atteint +0.10, fermeture automatique, compteur "Fermetures
      auto : 1", message "profit atteint", ligne AUTO-CLOSE dans le
      log.
- [ ] **C2 — Seuil de perte.** Ouvrir une position, cocher "Perte
      max ($)" = 0.20. Attendu : fermeture automatique quand le
      profit passe sous −0.20, message "perte max atteinte".
- [ ] **C3 — Indépendance des seuils.** Décocher "Perte max" en
      laissant le gain actif : seule la prise de gain doit opérer
      (et inversement).

## D. Panneau Gestion du risque (P2-5)

- [ ] **D1 — Aperçu lot auto.** Cocher "Lot auto", 1 %. SL/TP décoché.
      Attendu : aperçu "impossible" + message demandant d'activer
      SL/TP en points. Activer SL/TP mode points → l'aperçu affiche
      un lot et le risque en devise, et se met à jour quand tu
      changes le SL ou le symbole.
- [ ] **D2 — Ordre avec lot auto.** Cliquer BUY. Attendu : le champ
      Volume est réécrit avec le lot calculé, ordre passé, message
      "Lot auto : x lot(s) — risque effectif y". Vérifier dans MT5 :
      perte au SL ≈ 1 % du solde.
- [ ] **D3 — Refus lot min.** Mettre un SL énorme (ex. 100 000 pts)
      avec 0.1 % de risque. Attendu : ORDRE REFUSÉ avec message
      expliquant le risque minimal atteignable — jamais d'ordre au
      lot min silencieux.
- [ ] **D4 — Refus mode devise.** Lot auto coché + SL/TP en mode
      "devise" : BUY doit être refusé avec le message "mode points".
- [ ] **D5 — Max positions.** Max positions = 2, ouvrir 2 positions,
      tenter une 3e. Attendu : "Ordre refusé : 2 position(s)
      ouverte(s), plafond fixé à 2". Repasser à 0 → illimité.
- [ ] **D6 — Stop de session.** Cocher "Stop session" avec limite
      0.50 $. Le label affiche "armé (DD +x.xx / 0.50)". Ouvrir une
      position et la laisser perdre > 0.50 d'équité. Attendu :
      CLOSE ALL automatique, popup "Stop de perte de session",
      label "LIMITE ATTEINTE — verrouillé", **BUY/SELL grisés,
      CLOSE ALL toujours actif**, ligne WARNING "STOP SESSION
      DÉCLENCHÉ" dans le log.
- [ ] **D7 — Ré-armement.** Décocher puis recocher "Stop session".
      Attendu : verrou levé, BUY/SELL réactivés, nouvelle référence
      d'équité (DD repart de 0).

## E. Détecteur de figures + EA MQL5 (Étape 5, P1-3/4/5/7/8/9)

- [ ] **E1 — Activation.** Cocher "Activer" du détecteur (H1, les 3
      symboles par défaut ou corrigés). Attendu : "Détecteur de
      figures : actif", aucune erreur de scan dans la minute.
- [ ] **E2 — Alerte complète.** Au premier signal (peut prendre des
      heures en H1 — passer en M15 pour accélérer) : ligne dans le
      journal des figures, son (2 bips) **sans gel de l'interface**,
      toast Windows, popup non bloquante, ligne SIGNAL dans le log.
- [ ] **E3 — Fichier partagé.** Ouvrir
      `%APPDATA%\MetaQuotes\Terminal\Common\Files\pattern_detections.txt`.
      Attendu : lignes `epoch,symbole,type,neckline`, epoch cohérent
      avec l'heure UTC actuelle (± quelques minutes), AUCUNE ligne
      de plus de 24 h.
- [ ] **E4 — EA Drawer.** Compiler TradeCalibrator_Drawer.mq5 v1.10
      dans MetaEditor (0 erreur), l'attacher au graphique du symbole
      signalé. Attendu : neckline dessinée (verte W / rouge M,
      pointillés), non sélectionnable au clic, tooltip au survol.
- [ ] **E5 — Expiration GMT.** Réduire l'input KeepAlertsHours à 1 h
      sur un signal vieux de plus d'1 h. Attendu : la ligne disparaît
      du graphique dans la seconde (ancienne version : décalage de
      2-3 h à cause de l'heure serveur).
- [ ] **E6 — Dédup par symbole (P1-7).** Sur M15, laisser tourner
      plusieurs heures : deux signaux de même type à des necklines
      proches mais distinctes (> 1 pip sur forex) doivent produire
      DEUX lignes de journal, pas une.

## F. Persistance et journal (P2-3, P2-4)

- [ ] **F1 — Réglages restaurés.** Régler symbole, volume, SL/TP,
      seuils watcher, % risque, limite session, timeframe et
      symboles du détecteur. Fermer l'app, relancer. Attendu : tout
      est restauré, y compris la taille/position de la fenêtre,
      **MAIS** les cases "Activer" du watcher, du détecteur et du
      stop session sont DÉCOCHÉES (sécurité voulue).
- [ ] **F2 — Journal.** Ouvrir `logs/trade_calibrator.log`. Attendu :
      démarrage, connexions, chaque ordre/fermeture/signal des tests
      précédents, horodatés. Le fichier tourne à 1 Mo (×5).

---

## En cas d'échec

Pour tout test raté, relève : (1) le numéro du test, (2) le message
exact de la barre de statut, (3) les lignes correspondantes du log,
(4) si pertinent, le journal Experts de MT5 (onglet Experts) pour
l'EA. Ces quatre éléments suffisent généralement à diagnostiquer sans
reproduction.
