//+------------------------------------------------------------------+
//|                                     TradeCalibrator_Drawer.mq5   |
//|                                     Trade Calibrator — Étape 5   |
//+------------------------------------------------------------------+
#property copyright "Trade Calibrator"
#property link      ""
#property version   "1.10"
#property description "Dessine automatiquement les necklines des figures W/M sur le graphique."
#property description "Lit les signaux partages par le bot Python Trade Calibrator."
#property description "v1.10 : timestamps compares en GMT (alignement Python UTC),"
#property description "        nettoyage des lignes orphelines apres purge du fichier."

//─────────────────────────────────────────────────────────────────────
// MISE A JOUR Phase 1 :
//
// [P1-8] FIX FUSEAU HORAIRE. Python ecrit desormais explicitement un
//        timestamp epoch UTC. L'ancienne comparaison utilisait
//        TimeCurrent() — qui est l'heure SERVEUR du broker (souvent
//        UTC+2/UTC+3) exprimee en secondes depuis 1970 — d'ou un
//        decalage de plusieurs heures sur l'expiration des lignes.
//        On compare maintenant avec TimeGMT() : meme referentiel que
//        Python, calcul d'age exact.
//
// [P1-9] NETTOYAGE DES ORPHELINS. Python purge le fichier partage a
//        chaque ecriture (lignes > 24h supprimees). Consequence : une
//        ligne expiree DISPARAIT du fichier, donc l'ancien mecanisme
//        de suppression (qui ne se declenchait qu'en RELISANT la ligne
//        expiree) ne voyait plus jamais ces entrees → objets orphelins
//        a l'ecran pour toujours. CleanupExpiredObjects() parcourt
//        desormais directement les objets du graphique prefixes
//        "TC_Neckline_", extrait le timestamp du nom, et supprime
//        ceux qui depassent KeepAlertsHours — independamment du
//        contenu du fichier.
//
// Rappel du format d'une ligne (ecrit par ui/main_window.py) :
//        epoch_utc,symbole,type,neckline
// et du nom d'objet : TC_Neckline_<symbole>_<epoch_utc>
// (le symbole peut contenir espaces et underscores → le timestamp se
//  parse comme le DERNIER segment apres le dernier '_').
//─────────────────────────────────────────────────────────────────────

// Inputs
input int      ScanIntervalSeconds = 1;         // Intervalle de scan du fichier (secondes)
input color    W_PatternColor      = clrGreen;  // Couleur de la neckline pour les figures W
input color    M_PatternColor      = clrRed;    // Couleur de la neckline pour les figures M
input int      LineThickness       = 2;         // Epaisseur des lignes necklines
input int      KeepAlertsHours     = 24;        // Duree de conservation des lignes (heures)

// Globals
string shared_filename = "pattern_detections.txt";
string obj_prefix      = "TC_Neckline_";

//+------------------------------------------------------------------+
//| Expert initialization function                                   |
//+------------------------------------------------------------------+
int OnInit()
{
   EventSetTimer(ScanIntervalSeconds);
   Print("TradeCalibrator Drawer v1.10 initialise. En attente de signaux dans le dossier commun.");
   // Lancer un premier scan immediat
   ScanAndDraw();
   return(INIT_SUCCEEDED);
}

//+------------------------------------------------------------------+
//| Expert deinitialization function                                 |
//+------------------------------------------------------------------+
void OnDeinit(const int reason)
{
   EventKillTimer();
   Print("TradeCalibrator Drawer desactive.");
}

//+------------------------------------------------------------------+
//| Expert timer function                                            |
//+------------------------------------------------------------------+
void OnTimer()
{
   ScanAndDraw();
   CleanupExpiredObjects();   // [P1-9]
}

//+------------------------------------------------------------------+
//| Scan du fichier partage et dessin des necklines                  |
//+------------------------------------------------------------------+
void ScanAndDraw()
{
   // Tente d'ouvrir le fichier dans le dossier commun des terminaux
   int file_handle = FileOpen(shared_filename, FILE_READ|FILE_CSV|FILE_ANSI|FILE_COMMON, ',');
   if(file_handle == INVALID_HANDLE)
   {
      // Fichier non existant ou vide (aucun signal encore emis), c'est normal
      return;
   }

   // [P1-8] TimeGMT() : meme referentiel (UTC) que l'epoch ecrit par
   // Python. TimeCurrent() (heure serveur broker) introduisait un
   // decalage de plusieurs heures dans le calcul d'age.
   datetime now_gmt = TimeGMT();
   long max_age = (long)KeepAlertsHours * 3600;

   bool need_redraw = false;

   // Lire tout le fichier (deja purge cote Python : uniquement des
   // signaux de moins de 24h, taille bornee)
   while(!FileIsEnding(file_handle))
   {
      string timestamp_str = FileReadString(file_handle);
      string symbol        = FileReadString(file_handle);
      string type          = FileReadString(file_handle);
      string price_str     = FileReadString(file_handle);

      if(timestamp_str == "" || symbol == "" || type == "" || price_str == "")
         continue;

      long   timestamp = StringToInteger(timestamp_str);
      double price     = StringToDouble(price_str);

      if(timestamp <= 0 || price <= 0.0)
         continue;

      // Ignorer les detections trop anciennes (double securite : la
      // purge Python devrait deja les avoir retirees du fichier)
      if((long)now_gmt - timestamp > max_age)
         continue;

      // Dessiner uniquement si le symbole correspond a celui du graphique courant
      if(symbol != _Symbol)
         continue;

      string obj_name = obj_prefix + symbol + "_" + timestamp_str;

      // Verifier si la ligne existe deja
      if(ObjectFind(0, obj_name) >= 0)
         continue;

      // Creation de la ligne horizontale
      if(ObjectCreate(0, obj_name, OBJ_HLINE, 0, 0, price))
      {
         // Customisation
         color l_color = (type == "W") ? W_PatternColor : M_PatternColor;
         ObjectSetInteger(0, obj_name, OBJPROP_COLOR, l_color);
         ObjectSetInteger(0, obj_name, OBJPROP_WIDTH, LineThickness);
         ObjectSetInteger(0, obj_name, OBJPROP_STYLE, STYLE_DASH);
         ObjectSetInteger(0, obj_name, OBJPROP_SELECTABLE, false);

         // Tooltip et label
         string desc = "Neckline " + type + " detectee par Trade Calibrator";
         ObjectSetString(0, obj_name, OBJPROP_TEXT, desc);
         ObjectSetString(0, obj_name, OBJPROP_TOOLTIP, desc + "\nNiveau: " + price_str);

         Print("Dessin de la neckline " + type + " pour " + symbol + " a " + price_str);
         need_redraw = true;
      }
      else
      {
         Print("Erreur lors de la creation de l'objet horizontal. Code erreur: ", GetLastError());
      }
   }

   FileClose(file_handle);

   if(need_redraw)
      ChartRedraw();
}

//+------------------------------------------------------------------+
//| [P1-9] Suppression des lignes expirees, INDEPENDAMMENT du fichier|
//|                                                                  |
//| Necessaire depuis que Python purge le fichier : une ligne agee   |
//| n'y figure plus, donc on ne peut plus s'appuyer sur sa relecture |
//| pour declencher la suppression de l'objet correspondant.         |
//| On parcourt les objets du graphique prefixes TC_Neckline_ et on  |
//| supprime ceux dont le timestamp (dernier segment du nom, apres   |
//| le dernier '_') depasse KeepAlertsHours.                         |
//+------------------------------------------------------------------+
void CleanupExpiredObjects()
{
   datetime now_gmt = TimeGMT();          // [P1-8] referentiel UTC
   long max_age = (long)KeepAlertsHours * 3600;

   bool need_redraw = false;
   int  total = ObjectsTotal(0, -1, OBJ_HLINE);

   // Parcours a l'envers : la suppression reindexe la liste d'objets
   for(int i = total - 1; i >= 0; i--)
   {
      string name = ObjectName(0, i, -1, OBJ_HLINE);
      if(StringFind(name, obj_prefix) != 0)
         continue;   // pas un objet a nous

      // Timestamp = dernier segment apres le dernier '_' (le nom du
      // symbole peut lui-meme contenir des '_' ou des espaces)
      int last_us = -1;
      int pos = StringFind(name, "_", 0);
      while(pos >= 0)
      {
         last_us = pos;
         pos = StringFind(name, "_", pos + 1);
      }
      if(last_us < 0 || last_us >= StringLen(name) - 1)
         continue;

      long timestamp = StringToInteger(StringSubstr(name, last_us + 1));
      if(timestamp <= 0)
         continue;   // nom inattendu : on ne touche pas

      if((long)now_gmt - timestamp > max_age)
      {
         ObjectDelete(0, name);
         need_redraw = true;
      }
   }

   if(need_redraw)
      ChartRedraw();
}
