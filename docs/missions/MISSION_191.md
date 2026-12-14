# Mission 191 — Analyser en lecture seule l'espace occupé par les entraînements (EF-09, première étape)

> **Clôture (2026-12-14).** La Mission 191 est **close administrativement avec réserves**, sur décision de l'architecte, avec les autres Missions 187 à 192. **Statut courant : publiée le 2026-12-09 (Release `v0.2-mission187`) et close avec réserves** ; il remplace la mention « publiée, non close » de la note du 2026-12-09, conservée telle quelle. Aucune réserve n'est fermée : R1 à R37 restent ouvertes (propres à cette mission : R30 à R33) ; suite complète non validée ; diagnostic des coupures non résolu. Cette clôture n'est pas une validation technique complète.

> **Note de régularisation (2026-12-09).** La Mission 191 a été **publiée le 2026-12-09** dans la Release **`v0.2-mission187`**, qui regroupe les Missions 187 à 192 (https://github.com/dominimada-wq/AI-Studio-Toolkit/releases/tag/v0.2-mission187 ; tag annoté, objet `175f65e273f292de06678beacc31c9d18e21d986`, ciblant exactement `5b95ab7270a3bdedb8c3da10e5306c99eb2ce8b6`) ; elle n'a ni tag ni Release distincts. **Statut courant : publiée, non close.** La **clôture administrative reste à décider** ; la publication n'est ni une validation technique complète ni la fermeture d'une réserve. Les statuts ci-dessous (dont « ni publiée ni close », « commits locaux non poussés » et « aucun tag, aucun push, aucune Release n'est décidé ») sont **historiques** : ils sont ceux de leur date de rédaction, indiquée en tête de chacun, et sont conservés tels quels.

> **STATUT (2026-12-08) : Mission 191 réalisée et vérifiée localement ; documentation commitée ; publication prévue dans la Release commune des Missions 187 à 192 ; suite complète non validée ; ni publiée ni close.** Aucune suppression n'existe ni n'est autorisée.
>
> *Statut antérieur, daté et dépassé :* **STATUT (2026-12-01) : Mission 191 réalisée et vérifiée localement (52 tests créés ; validation ciblée de douze modules puis du module de la fenêtre ; vérifications manuelle et visuelle réalisées par l'architecte) ; quatre commits fonctionnels locaux non poussés ; documentation en cours de finalisation ; suite complète non validée ; ni publiée ni close.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé. Les Missions 187 (partie B reportée), 188, 189 et 190 attendent leur publication, dans cet ordre ; les commits de cette mission les suivent. Mission indépendante de la réserve R24 : aucun moteur, aucune génération, aucun entraînement, aucun usage du GPU. **Aucune suppression n'existe ni n'est autorisée.**

## 1. Objet

Première étape d'EF-09 (nettoyage sécurisé des fichiers intermédiaires d'entraînement). OneTrainer conserve ses points de reprise dans `training/<entraînement>/jobs/<exécution>/workspace/backup/<date>-backup-<pas>/` (un LoRA et un état d'optimiseur, environ 0,6 Go par point) ; le projet d'essai en occupe plus de 21 Go. **Cette mission ne supprime, ne déplace et ne modifie rien** : elle mesure et classe, en **lecture seule**, l'espace occupé par les fichiers intermédiaires du **projet ouvert**, et l'affiche dans une fenêtre dédiée ouverte depuis Paramètres → Espace disque → « Analyser l'espace des entraînements… ».

## 2. Décisions de l'architecte

- M191 se limite à l'**analyse en lecture seule** ; toute suppression est renvoyée à une mission ultérieure, dont le mode (corbeille, mise de côté, suppression définitive) n'est pas décidé.
- Accès par une section de Paramètres et une fenêtre dédiée ; **projet ouvert seulement**.
- **Politique de protection.** Les points de reprise sont protégés, sauf si l'entraînement a **réussi** et si le LoRA final est **validé explicitement par l'utilisateur** ; ils deviennent alors tous éligibles. **Le LoRA final reste toujours protégé.** Une validation explicite suffit : l'import dans la bibliothèque n'est pas exigé. La conservation du dernier point n'est pas imposée.
- **Aucun mécanisme de validation n'existe** dans le Toolkit. Rien n'est déduit de l'import ni de la réussite d'un entraînement : le volume « éligible » est donc **0 octet**, et la validation des LoRA est une **mission prérequise distincte** (voir section 12).
- EF-11 (réglage à la source des points de reprise de OneTrainer) et EF-12 (reprise et prolongation) sont enregistrées hors dépôt ; elles ne font pas partie de la mission.

## 3. Écart accepté

Le rapport d'impact prévoyait l'espace libre dans la section Paramètres ; il est affiché **dans la fenêtre d'analyse**. **Écart accepté par l'architecte le 2026-12-01.** Justification : éviter un calcul à la construction de la page Paramètres et l'affichage d'une valeur périmée.

## 4. Adaptations décidées pendant la mission

- **P1 (validée).** Libellé « Points de reprise répondant aux critères de conservation : 0 o », accompagné de « Aucun actuellement : la validation des LoRA n'est pas encore disponible. Ce classement ne constitue pas une autorisation de suppression. » (Si le volume n'est pas nul, seule la seconde phrase est conservée.)
- **P3 (validée).** Mention permanente : « Si des fichiers sont modifiés pendant l'analyse, les résultats peuvent être inexacts. Ces modifications ne sont pas détectées. »
- **P2 (différée).** L'état d'import décrit la **présence d'un enregistrement dans la bibliothèque**, sans vérifier l'existence de la copie sur disque, et **n'intervient pas dans le classement** ; « non vérifié » signale une absence de vérification, jamais un « non ». Une mention « référence introuvable » est reportée.
- **Correction de lisibilité (validée : A1, A2, A3, B1, B2 ; A4 écartée).** Fenêtre ouverte à 90 % de l'écran disponible (plafond 1400 × 950) ; tableau plus haut que le détail (partage 2/3 – 1/3, sans réduction automatique à zéro) ; hauteurs minimales plafonnées à 12 % de l'écran ; colonne « Protection » plafonnée à 48 caractères ; texte complet de chaque cellule en infobulle (identifiant complet pour la colonne « Job »), conservé aussi dans le détail. La hauteur des lignes n'est pas modifiée (A4 écartée).
- **Retour automatique à la ligne des libellés et des valeurs générales, et mode « retour à la ligne » des deux formulaires : adaptation nécessaire de la correction de lisibilité**, en réponse à l'exigence de l'architecte de compatibilité avec les petits écrans et la mise à l'échelle de Windows : sans elle, la largeur minimale de la fenêtre atteignait 1 504 px sur l'écran hors écran de test.

## 5. Comportement

- **Relevé.** Parcours itératif et déterministe de chaque dossier d'exécution ; `os.stat` sans suivre les liens ; liens symboliques, jonctions et points de réanalyse **jamais suivis** (comptés comme ignorés, résultat partiel) ; erreurs d'accès et fichiers disparus consignés sans interrompre le relevé. Le **rôle** d'un fichier est déterminé **par sa position** dans l'arborescence (LoRA final, point de reprise, journaux, configuration, cache, copie du dataset, rôle inconnu), jamais par l'extension. Un point de reprise est **complet** s'il contient `meta.json`, au moins un fichier sous `lora/` et au moins un sous `optimizer/`. Les liens physiques sont dédoublonnés (octets comptés une fois) ; les copies indépendantes sont comptées chacune ; aucun hachage. Les dossiers d'exécution présents sur le disque mais absents de `project.json` sont relevés et protégés.
- **Classement** (ordre d'application) : exécution hors projet, relevé partiel, état actif, interrompu (`unknown`), échoué ou annulé, état non reconnu, LoRA final absent ou vide, LoRA final ailleurs que le chemin attendu : tous **protégés** ; exécution réussie dont la validation vaut `True` : **éligible** ; sinon **en attente de validation**. Aujourd'hui la validation vaut toujours « inconnue » : la branche « éligible » existe pour la mission future, **rien n'y entre**. Invariant testé : protégés par l'état + en attente + éligibles + anomalies = total des points.
- **Tailles.** Tailles **logiques** relevées au moment de l'analyse (ni taille sur disque ni clusters), unités décimales ; espace libre tel que rapporté par le système (« indisponible » si l'appel échoue). Aucune somme n'est présentée comme un espace libéré garanti ; « récupérables après validation » est le même volume que « en attente » (« à ne pas additionner »).
- **Analyse en arrière-plan** : fil Python démon et signaux Qt avec numéro de série (même choix que `CaptionCheckWorker`) ; bouton Annuler ; bouton Actualiser (annule, relance, ignore tout résultat d'un numéro antérieur) ; résultat rejeté si le projet a changé ou été fermé (« Le projet ouvert a changé pendant l'analyse… ») ; fermeture de la fenêtre : annulation du worker. Les exceptions inattendues deviennent « Analyse impossible : … », jamais un résultat rassurant. Sans projet ouvert, un message d'information remplace la fenêtre.
- **Fenêtre** : avertissement en gras (informative, rien n'est supprimé, déplacé ni modifié ; tailles logiques ; aucun point éligible) ; informations générales (projet, espace libre, date et heure, nombre d'entraînements et d'exécutions) ; sept lignes de synthèse ; tableau triable de 14 colonnes (colonnes numériques triées sur la valeur) ; détail de l'exécution sélectionnée ; boutons Actualiser, Annuler l'analyse, Fermer. **Aucun bouton de suppression** (vérifié par test).
- **Aucune** écriture, sauvegarde, suppression, déplacement, changement d'état, événement publié, nouvel état persistant, dépendance, processus externe ni surveillance permanente. Domain, `TrainingManager`, `WorkspaceStorage`, `MainWindow.closeEvent` et Blueprint inchangés.

## 6. Validation automatique

**52 méthodes de test créées** : `test_training_artifacts_scan` 15 (relevé), `test_training_artifacts_analysis` 12 (classement), `test_training_artifacts_dialog` 23 (version finale, dont 2 sous l'exception de la section 7), `test_settings_page` 2 (section « Espace disque », dans un module qui en compte 99).

**Exécutions (elles se recouvrent ; ne pas les additionner)** :

1. Exécution groupée de **douze modules : 1 025 tests réussis en 70,2 s**, avant les textes P1/P3 et la lisibilité. Scan 15, analyse 12, fenêtre 17 (version d'alors), `test_settings_page` 99, et huit modules de non-régression (**882** tests) : `test_training_roundtrip` 437, `test_workspace_roundtrip` 159, `test_lora_library_roundtrip` 165, `test_lora_library_path` 5, `test_application_settings_roundtrip` 23, `test_training_caption_analysis` 13, `test_training_page_caption_check` 35, `test_caption_length_check` 45.
2. Après P1 et P3 : module de la fenêtre seul, **17/17**.
3. Après la lisibilité : module de la fenêtre seul, **23/23**.

La somme des derniers états connus (1 031) **n'a jamais été exécutée en une seule fois** et n'est pas présentée comme telle. Les modules autres que celui de la fenêtre n'ont **pas été relancés** après P1/P3 et la lisibilité : ces deux corrections ne touchent que `training_artifacts_dialog.py` et son test (**inférence** fondée sur le périmètre des commits, non une exécution).

**Réel / simulé** : réels, les jonctions NTFS (`_winapi.CreateJunction`), les liens physiques (`os.link`) et l'espace libre ; **simulés**, le lien symbolique (création refusée sans privilège, test par substitution), le refus d'accès (`PermissionError` injectée), le fichier disparu et l'échec de `disk_usage`.

**Non exécutés** : la suite complète, L18, les autres modules construisant `MainWindow` (dont `test_training_page_external_refresh`) et `test_training_job_runner` (vrais sous-processus). Calculs de taille de fenêtre : 800 × 600, 1 280 × 680 et 1 920 × 1 040 sont des **entrées de calcul** de fonctions pures (résultats 720 × 540, 1 152 × 612 et 1 400 × 936), **pas des écrans testés**.

## 7. Exception de tests `MainWindow` (propre à cette mission)

Classe `MainWindowTrainingArtifactsTest` (2 tests), sous les protections de la Mission 190 : processeur seul ; projets, réglages et bibliothèque de LoRA temporaires (`LOCALAPPDATA` et `USERPROFILE` redirigés) ; `urllib.request.urlopen` et `subprocess.Popen` remplacés par des gardes qui feraient échouer le test ; fenêtre fermée et détruite ; aucun worker survivant. Vérifié : sans projet, le message d'information remplace la fenêtre ; avec un projet, la fenêtre s'ouvre avec `MainWindow` pour parent, analyse le projet ouvert et ne modifie rien. **Limite** : `exec()` est remplacé par une fonction non modale ; la boucle modale réelle n'est pas exercée (R31). Cette exception ne modifie pas les règles générales de tests.

## 8. Contrôle réel en lecture seule

Projet d'essai `J:\Recette-AIStudio-Essai\Essai-Recette-2` (jamais un projet réel de travail) : 4 entraînements, 7 exécutions, toutes analysées entièrement, **aucune partielle**, analyse en **0,63 s**. Total des points de reprise **21,41 Go** ; protégés par l'état **1,19 Go** (deux exécutions interrompues) ; en attente de validation **20,22 Go** (cinq exécutions réussies) ; éligibles **0 o** ; anomalies **0 o** ; autres fichiers intermédiaires **2,91 Go**. L'égalité de partition est vraie. **`project.json` et les 2 102 fichiers de `training/` (25,31 Go) sont inchangés** (empreintes, nombres, tailles, dates). Les écarts de 0,01 à 0,02 Go avec l'audit préparatoire sont attribués à l'arrondi et aux conventions de calcul ; **la méthode de l'audit n'a pas été rejouée**. L'état d'import n'a pas été évalué dans ce contrôle (la bibliothèque n'a pas été lue, pour ne pas lire les réglages réels).

## 9. Vérifications manuelles (architecte, 2026-12-01)

- **Procédure de neuf étapes** : section Paramètres, ouverture de la fenêtre, tris, Actualiser, détail d'une exécution, fermeture par le bouton, la croix et la touche Échap, message sans projet ouvert. Empreinte SHA-256 et date de `project.json` identiques avant et après les deux sessions (`EC5DEFEF…88C27`, date `2026-11-21T11:12:32.9193188+03:00`, 183 586 octets).
- **Cinq points visuels après la correction de lisibilité** : sept lignes sur sept visibles à l'ouverture, infobulle de la colonne « Protection », détail avec barre de défilement, redimensionnements.
- **Contrôle final** : aucun processus `src.core.main` (Toolkit fermé, vérifié en lecture seule) ; empreinte relancée par l'architecte et relue : **identique** à la référence. Un contrôle intermédiaire fait Toolkit ouvert a été remplacé par ce contrôle.

## 10. Limites de vérification

- **Infobulle de la colonne « Job »** : **comportement non observé à l'écran** (aucune capture ne la montre) ; **aucun défaut constaté** ; couverte par le test `test_every_cell_shows_its_full_text_on_hover`. Aucune réserve nouvelle.
- **Petits écrans** : l'écran hors écran de Qt utilisé par les tests mesure **800 × 800** (une mention « 800 × 600 » antérieure était une erreur). Sur cet écran, fenêtre de 720 × 720, taille minimale **718 × 496** (1 504 px de large avant l'adaptation), boutons visibles. **Aucun petit écran physique n'a été essayé** ; la police hors écran est plus large que Segoe UI ; le rendu réel sous Windows n'est confirmé que sur l'écran de l'architecte.
- **Annulation** : non observable à l'écran (analyse d'environ 1 s) ; couverte par les tests.
- **Un seul projet réel examiné** : ce n'est pas une compatibilité générale. La taille sur disque (clusters, compression NTFS) n'est pas calculée.

## 11. Réserves (inscrites au registre de `docs/PROJECT_CONTEXT.md`)

- **R30** (limite de couverture) : liens symboliques et refus d'accès testés par **simulation** seulement.
- **R31** (limite de couverture) : boucle modale réelle de la fenêtre et fermeture de l'application avec la fenêtre ouverte non testées automatiquement ; la fermeture normale a été vérifiée à la main ; le fait que le fil démon ne bloque pas la sortie est une **inférence**.
- **R32** (réserve établie, limite de conception) : un fichier modifié **pendant** l'analyse n'est pas détecté et le résultat peut être inexact ; signalé dans la fenêtre (texte P3) ; **aucune surveillance n'est prévue**.
- **R33** (réserve établie, lecture du code) : une erreur d'accès sur `training/` pendant la recherche des dossiers orphelins donne « Analyse impossible » au lieu d'un résultat partiel.

Aucune réserve existante n'est fermée. R24 reste ouverte.

## 12. Non implémenté / différé

- **Statut de validation des LoRA** : future mission distincte et prérequise (statuts en attente, en cours d'évaluation, validé, insatisfaisant ; statut modifiable avec une date ; association fiable avec le fichier évalué ; accès depuis Training, éventuellement LoRA ; aucun statut déduit pour les LoRA historiques). **Une validation ne vaudra pas autorisation de nettoyage : aucune suppression n'est autorisée sans mission et décision dédiées.**
- **Fonctions de nettoyage** (EF-09, suite) : mode de suppression non décidé ; soumises à des décisions séparées.
- P2 ; EF-08, EF-10, EF-11, EF-12.

## 13. Commits

| Commit | Contenu |
|---|---|
| `8f48c27` | Relevé en lecture seule des dossiers d'exécution : `src/infrastructure/storage/training_artifacts.py`, test (15) |
| `eb813c3` | Classement et politique de protection : `src/managers/training_artifacts_analysis.py`, test (12) |
| `07f3307` | Fenêtre d'analyse, section « Espace disque » de Paramètres, ouverture depuis `MainWindow`, textes P1 et P3, tests |
| `3219691` | Lisibilité du tableau (taille adaptée à l'écran, partage tableau/détail, infobulles, colonne « Protection » plafonnée, retour à la ligne) et tests |

Le commit documentaire n'est pas cité dans son propre contenu (non-auto-référence).

## 14. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\` : `AUDIT_M191_EF09_20261201.md`, `RAPPORT_IMPACT_M191_EF09_20261201.md`, `COMPTE_RENDU_M191_20261201.md`, `PRECISIONS_M191_20261201.md`, `PROCEDURE_MANUELLE_M191_20261201.md`, `RAPPORT_IMPACT_M191_LISIBILITE_20261201.md`, `RAPPORT_IMPACT_M191_DOC_20261201.md`, `EVOLUTIONS_FUTURES_TOOLKIT.md` (EF-09, EF-11, EF-12) ; captures de l'architecte ; scripts de contrôle du scratchpad de session.

## 15. Archivage documentaire

L'entrée de la Mission 181 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M181-M181.md` et `docs/archive/MANIFEST_M181.json` (octets, empreintes et plage de lignes dans le manifeste et dans `docs/archive/README.md`). L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. `docs/archive/CORRESPONDANCE.md` et les archives et manifestes existants ne sont pas modifiés.
