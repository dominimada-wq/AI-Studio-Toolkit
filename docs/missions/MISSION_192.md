# Mission 192 — Statut de validation des LoRA : appréciation explicite du LoRA final d'une exécution d'entraînement

> **Clôture (2026-12-14).** La Mission 192 est **close administrativement avec réserves**, sur décision de l'architecte, avec les autres Missions 187 à 192. **Statut courant : publiée le 2026-12-09 (Release `v0.2-mission187`) et close avec réserves** ; il remplace la mention « publiée, non close » de la note du 2026-12-09, conservée telle quelle. Aucune réserve n'est fermée : R1 à R37 restent ouvertes (propres à cette mission : R34 à R37) ; suite complète non validée ; diagnostic des coupures non résolu. Cette clôture n'est pas une validation technique complète.

> **Note de régularisation (2026-12-09).** La Mission 192 a été **publiée le 2026-12-09** dans la Release **`v0.2-mission187`**, qui regroupe les Missions 187 à 192 (https://github.com/dominimada-wq/AI-Studio-Toolkit/releases/tag/v0.2-mission187 ; tag annoté, objet `175f65e273f292de06678beacc31c9d18e21d986`, ciblant exactement `5b95ab7270a3bdedb8c3da10e5306c99eb2ce8b6`) ; elle n'a ni tag ni Release distincts. **Statut courant : publiée, non close.** La **clôture administrative reste à décider** ; la publication n'est ni une validation technique complète ni la fermeture d'une réserve. Les statuts ci-dessous (dont « ni publiée ni close », « commits locaux non poussés » et « aucun tag, aucun push, aucune Release n'est décidé ») sont **historiques** : ils sont ceux de leur date de rédaction, indiquée en tête de chacun, et sont conservés tels quels.

> **STATUT (2026-12-08) : Mission 192 réalisée et vérifiée localement ; vérification avant publication des Missions 187 à 192 faite (section 16) ; publication prévue dans une Release commune ; suite complète non validée ; ni publiée ni close.** Aucune suppression n'existe ni n'est autorisée.
>
> *Statut antérieur, daté et dépassé :* **STATUT (2026-12-03) : Mission 192 réalisée et vérifiée localement (120 tests créés ; validation ciblée de dix-sept modules, un processus par module ; vérification manuelle de l'architecte sur une copie isolée du projet d'essai, huit étapes) ; huit commits de code locaux non poussés ; documentation commitée ; suite complète non validée ; ni publiée ni close.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé. Les Missions 187 (partie B reportée), 188, 189, 190 et 191 attendent leur publication, dans cet ordre ; les commits de cette mission les suivent. Mission indépendante de la réserve R24 : aucun moteur, aucune génération, aucun entraînement, aucun usage du GPU. **Aucune suppression n'existe ni n'est autorisée, et aucun statut ne rend un point de reprise éligible au nettoyage.**

## 1. Objet

Prérequis constaté d'EF-09 : le Toolkit ne savait pas qu'un utilisateur avait jugé un LoRA. Cette mission ajoute une **appréciation explicite** du LoRA final d'une exécution réussie : *non évalué* (défaut), *évaluation en cours*, *validé*, *insatisfaisant*. Elle est enregistrée sur le `TrainingJob` avec sa date et l'**empreinte du fichier jugé**, modifiable, retirable, et affichée dans la page Training et dans la fenêtre « Espace occupé par les entraînements » (Mission 191).

**Ce que le statut est, et n'est pas.** Une appréciation est une **déclaration de l'utilisateur**. Elle ne signifie **ni « sauvegardé », ni « inutile pour reprendre un entraînement », ni « suppression autorisée »**, et elle ne change la protection d'aucun fichier. Le Toolkit ne déduit jamais un statut (ni de la réussite, ni de l'import, ni de l'ancienneté, ni de l'usage dans Inference).

## 2. Décisions de l'architecte

- Choix de la mission ; **rapport d'impact version 2 validé** avec :
  - stockage sur le `TrainingJob` ; absence de décision affichée « Non évalué » ; empreinte complète ; protection des points de reprise d'un LoRA insatisfaisant ; transitions avec confirmation et retour à « Non évalué », **sans historique** ; calcul hors du fil de l'interface ; action dans la page Training ; aucun événement publié ;
  - **D10** : la ligne « Éligible » reste à 0 o, avec « Aucune éligibilité au nettoyage n'est déterminée dans cette version. Tous les points de reprise restent conservés. » (suivie de « Ce classement ne constitue pas une autorisation de suppression. ») ;
  - **D11** : « en attente de validation » devient « décision de conservation non prise », textes et tests harmonisés.
- **Séparation de l'évaluation du LoRA et de la décision de conservation des points de reprise** : le statut « Validé » peut apparaître dans l'analyse, mais **ne rend, à lui seul, aucun point éligible**. Les besoins de reprise et les sauvegardes seront décidés dans une mission distincte de nettoyage.
- **Contrôle rapide et SHA-256 distingués** : taille et date identiques ne prouvent jamais l'identité du contenu ; un calcul annulé, une modification détectée, une erreur ou un échec de sauvegarde laissent la décision précédente intacte.
- L'ordre « nettoyage EF-09 avant sauvegarde EF-08 » **n'est pas validé**. Avant tout nettoyage réel : besoins de reprise, sauvegardes nécessaires avec **restauration vérifiée** (méthode existante possible sans attendre toute la fonction EF-08).
- Essais qui enregistrent ou modifient un statut : **copie isolée** du projet d'essai uniquement.
- **Taille exacte et date dans le détail de la fenêtre d'analyse : non retenues** (le besoin exprimé concernait l'identifiant des exécutions sur la page Training : évolution future EF-13, hors dépôt, l'identifiant suffisant comme « nom »).

## 3. Modèle de données

Cinq champs de `TrainingJob` (`project.json`), tous vides par défaut, `to_dict`/`from_dict` symétriques, gardes de type explicites :

| Champ | Contenu |
|---|---|
| `validation_status` | `""` non évalué (défaut, historique) ; `"evaluating"` ; `"validated"` ; `"unsatisfactory"` |
| `validation_at` | date de la dernière décision explicite (secondes d'époque) ; `0.0` = aucune |
| `validated_file_size` | taille du fichier lu pendant le calcul d'empreinte |
| `validated_file_mtime_ns` | date de modification (nanosecondes) |
| `validated_file_sha256` | SHA-256 du fichier jugé |

Une valeur inconnue ou mal typée (nombre, liste, booléen, casse différente) lue dans un `project.json` modifié à la main est lue **« non évalué »**, jamais comme une décision. Un LoRA historique (aucun champ) et un LoRA explicitement jugé insatisfaisant (statut, date et empreinte) restent ainsi distincts. Le Domain ne juge pas la chaîne de statut : les valeurs comprises sont définies par `lora_assessment.py`.

## 4. Identité du fichier : deux niveaux jamais confondus

- **Contrôle rapide** : taille et date de modification identiques. Il dit « taille et date inchangées (contenu non revérifié) » ; il **n'affirme pas** que le fichier est identique.
- **Vérification du contenu** : SHA-256 recalculé. Seule elle autorise « contenu identique ».

**Quand le SHA-256 est recalculé** : à chaque décision enregistrée ; à l'analyse de la Mission 191, **uniquement** pour une exécution ayant une décision, quand la taille est égale et la date différente ; jamais pour une exécution non évaluée, jamais quand le contrôle rapide réussit, jamais quand la taille diffère (le fichier est alors déclaré modifié sans lecture) ; jamais par la page Training. Les cinq LoRA du projet d'essai ont **exactement la même taille (198 020 960 octets)** : la taille seule ne peut pas servir d'identité.

**Enregistrement d'une décision** : (1) relevé de l'état du fichier avant lecture, puis du descripteur ouvert ; (2) lecture par blocs, annulable ; (3) relevé du descripteur et du chemin après lecture, octets lus = taille ; (4) confirmation de l'utilisateur ; (5) dernier relevé rapide juste avant l'enregistrement ; (6) enregistrement en une opération, annulée si la sauvegarde échoue. **Aucune décision n'est enregistrée** si le fichier change ou est remplacé, en cas d'erreur de lecture, d'annulation, de fermeture du projet, de changement d'exécution ou d'échec de sauvegarde : la décision précédente reste intacte.

Textes : `Validé le 02/12/2026 · contrôle rapide` ; `· date différente` (page, aucune lecture) ; `· SHA-256 vérifié` / « contenu identique (SHA-256 vérifié à l'analyse de hh:mm), date du fichier différente » ; `· fichier modifié depuis la décision` ; `· fichier introuvable` ; `· vérification du contenu impossible`.

## 5. Effet sur la classification de la Mission 191

Les protections existantes passent toujours en premier. **Quel que soit le statut, tous les points de reprise restent protégés** :

| Cas (réussi, relevé complet, LoRA final présent au chemin attendu) | Catégorie |
|---|---|
| Non évalué, en cours d'évaluation, validé (fichier inchangé ou modifié) | **décision de conservation non prise** (motif propre à chaque statut) |
| Insatisfaisant | **protégés : LoRA jugé insatisfaisant** (conservés : ils peuvent servir à reprendre ou poursuivre un entraînement) |
| Exécution non réussie, hors projet, relevé partiel, LoRA final absent ou ailleurs | protégée / anomalie, **inchangé** |

La branche « validé → éligible » de la Mission 191 est **supprimée** (jamais atteinte) ; la catégorie « éligible » existe mais **rien n'y entre**. Invariant testé : protégés par l'état + décision non prise + insatisfaisants + éligibles (0) + anomalies = total des points. La ligne « récupérables après validation » disparaît ; l'avertissement général, la colonne « Appréciation du LoRA », les lignes de synthèse et le détail sont mis à jour ; « Ce classement ne constitue pas une autorisation de suppression » est conservé partout.

## 6. Interface et actualisation

- **Page Training** : bouton « Apprécier le LoRA final… » (exécution réussie dont le fichier existe, ou déjà appréciée) ; la ligne de la liste porte l'appréciation avant l'état d'import (la ligne se termine toujours par cet état) ; contrôle rapide seulement, le fichier n'est jamais lu pour construire la liste.
- **Fenêtre d'appréciation** : calcul de l'empreinte hors du fil de l'interface (barre sans durée annoncée, « Annuler le calcul »), rappel des trois non-significations, nom du fichier seul avec chemin en infobulle, largeur plafonnée à 640 px et à 90 % de l'écran, choix, récapitulatif, « Confirmer l'appréciation », retrait (« Non évalué »), aucun bouton de suppression.
- **Aucun événement** n'est publié par l'enregistrement. **Actualisation** : la page Training reconstruit sa liste après sa propre action et sur `WORKSPACE_SAVED` (câblage de `main_window.py`), la sélection étant conservée par identifiant d'exécution ; la fenêtre de la Mission 191, modale, relit les statuts à l'ouverture et à « Actualiser ». Une modification d'un fichier faite hors du Toolkit n'est vue qu'à la reconstruction suivante de la liste (changer d'entraînement et revenir) : comportement existant, observé à la vérification manuelle.

## 7. Validation automatique

**120 méthodes de test créées** : `test_training_job_validation_fields` 10 (Domain), `test_file_fingerprint` 21 (Infrastructure), `test_training_job_validation_manager` 34 (Manager et contrôle du fichier), `test_training_artifacts_assessment` 19 (analyse), `test_lora_assessment_ui` 36 (page, fenêtre d'appréciation, fenêtre M191).

**Attentes de tests existants adaptées, sans retrait d'assertion** : une attente de forme exacte dans `test_training_roundtrip` (les cinq nouveaux champs) ; `test_training_artifacts_analysis` (12 tests : noms de catégories, motif, invariant à cinq catégories) ; `test_training_artifacts_dialog` (23 tests : textes D10/D11, colonne, détail).

**Exécution finale** (un processus par module, aucun recouvrement) : les 17 modules suivants ont réussi, 0 échec : les cinq ci-dessus, `test_training_artifacts_scan` 15, `test_training_artifacts_analysis` 12, `test_training_artifacts_dialog` 23, `test_settings_page` 99, `test_training_roundtrip` 437, `test_workspace_roundtrip` 159, `test_lora_library_roundtrip` 165, `test_lora_library_path` 5, `test_application_settings_roundtrip` 23, `test_training_caption_analysis` 13, `test_training_page_caption_check` 35, `test_caption_length_check` 45. **Les modules de non-régression ont été lancés avant les deux derniers commits** (`dc3c0f2` : largeur de la fenêtre d'appréciation ; `c6f4fbe` : virgule du récapitulatif), qui ne touchent que `lora_assessment_dialog.py` et son test : c'est une **inférence**, non une exécution. Ont été relancés après eux : `test_lora_assessment_ui` (36/36), `test_training_artifacts_dialog` (23/23), `test_training_page_caption_check` (35/35). La somme des derniers états n'a jamais été exécutée en un seul processus.

**Contrôles de sensibilité** (mutation temporaire du code, restauré ensuite) : 8 mutations (pas de dernier relevé avant enregistrement ; pas de contrôle après lecture ; octets lus non comparés ; « validé » rend éligible ; le contrôle rapide dit « contenu vérifié » ; SHA-256 relu même si le contrôle rapide réussit ; `save()` échoué non annulé ; `set` non idempotent), toutes détectées ; **la troisième ne l'était pas au départ : un test a été ajouté (`8c81cf6`)**.

**Non exécutés** : suite complète, L18, `test_training_page_external_refresh` et les autres modules construisant `MainWindow`, `test_training_job_runner`.

## 8. Contrôle réel en lecture seule (projet d'essai original)

Analyse de la Mission 191 avec le nouveau code sur `Essai-Recette-2` : 7 exécutions, 0,67 s ; points de reprise 21,41 Go, protégés par l'état 1,19 Go, **décision de conservation non prise 20,22 Go**, insatisfaisant 0, **éligible 0**, anomalies 0, autres fichiers 2,91 Go ; partition vraie ; **aucune exécution n'a d'appréciation** ; `project.json` (`EC5DEFEF…88C27`) et les 2 102 fichiers de `training/` inchangés. L'original est resté inchangé pendant toute la mission et reste la référence de la partie B de la Mission 187.

## 9. Vérification manuelle (architecte, 2026-12-02, copie isolée)

Copie légère `Essai-Recette-2_copie_M192_20261202` (`project.json` aux chemins réécrits vers la copie ; images ; 5 LoRA finaux copiés, fichiers indépendants des originaux ; **pas de points de reprise**). Les quatre exécutions « importées » pointaient vers la vraie bibliothèque : seule la lecture (`get`) est exercée par la procédure, aucun import. Sauvegardes de restauration hors de la copie ; état initial consigné (taille, date, SHA-256).

Huit étapes, **toutes conformes** : (1) liste « Non évalué », ligne se terminant par l'état d'import, bouton activé/désactivé ; (2) validation de A (calcul perçu inférieur à 2 s), ligne « Validé le … · contrôle rapide », sélection conservée, décision enregistrée avec l'empreinte initiale ; (3) annulation du calcul **non observée** (trop rapide) ; (4) évaluation en cours, insatisfaisant, fermeture sans enregistrer (aucun changement), retrait (retour à « Non évalué ») ; (5) date seule modifiée sur A : « date différente », sans « identique », décision intacte, contenu relu = SHA-256 initial ; (6) un octet ajouté à C : « fichier modifié depuis la décision », la décision reste affichée ; l'architecte a ensuite **renouvelé** la décision sur le fichier modifié (nouvelle empreinte, ancienne remplacée, aucun historique), puis un second octet a rétabli l'état « modifié » ; (7) fenêtre M191 : « SHA-256 vérifié » et « contenu identique (SHA-256 vérifié à l'analyse de 12:08), date du fichier différente » pour A, « fichier modifié » pour C, « Insatisfaisant … contrôle rapide » pour B, lignes de synthèse et ligne éligible à 0 o avec son texte, infobulles, trois fermetures (bouton, croix, Échap) ; (8) Toolkit fermé, restauration, contrôles : **les 5 LoRA et le `project.json` de la copie ont retrouvé taille, date en nanosecondes et SHA-256 initiaux** ; `project.json` de l'original inchangé.

**Défauts relevés et corrigés** : récapitulatif « (198 020 960 octets  SHA-256 …) » (virgule remplacée par une espace) : `c6f4fbe`, test ajouté ; rendu hors écran de la fenêtre d'appréciation à 1 714 px de large (chemin long non sécable) : `dc3c0f2`, test de petit écran. Aucun autre écart.

## 10. Limites de vérification

- **Annulation du calcul** non observable à l'écran (environ 0,7 s mesurées sur un fichier de 198 Mo, moins de 2 s perçues) : couverte par les tests, une seule tentative faite (R37).
- **Copie sans points de reprise** : les volumes par catégorie ne sont pas visibles à l'écran (0 o) ; la partition et chaque règle de classement sont couvertes par les tests et vérifiées en lecture seule sur l'original.
- **`exec()` modal réel** non exercé en test ; modules `MainWindow` non lancés alors que la page Training y reçoit un bouton (R34) ; l'architecte a vérifié à la main la vraie fenêtre principale.
- Durée du SHA-256 mesurée sur un fichier et un disque seulement ; aucun petit écran physique essayé (seule la taille hors écran est testée).
- Un seul projet réel (copie légère) examiné.

## 11. Réserves (inscrites au registre de `docs/PROJECT_CONTEXT.md`)

- **R34** (limite de couverture) : `exec()` modal de la fenêtre d'appréciation non exercé en test ; modules `MainWindow` non lancés.
- **R35** (réserve établie, limite de conception) : le contrôle rapide ne détecte pas une réécriture qui conserve taille et date ; seul un SHA-256 le fait.
- **R36** (réserve établie) : une version antérieure à `36e2440` ignore les cinq champs et les perd à sa prochaine sauvegarde du projet ; **ne pas ouvrir un projet apprécié avec une ancienne version** (par exemple l'état du bundle de sauvegarde du 2026-12-02 à 09:46).
- **R37** (limite de couverture) : annulation du calcul non observée à l'écran ; durées mesurées sur un fichier et un disque seulement.

Aucune réserve existante n'est fermée. R24 et R30 à R33 restent ouvertes. Limites assumées : statut déclaratif (le Toolkit ne sait pas où ni comment l'évaluation a eu lieu) ; un seul état conservé ; une même décision avec la même empreinte n'est pas ré-enregistrable (la date n'est pas rafraîchie).

## 12. Non implémenté / différé

- **Toute suppression**, règle d'éligibilité, proposition de nettoyage : mission distincte, après définition des besoins de reprise (lien EF-12), des sauvegardes nécessaires avec restauration vérifiée, du mode de suppression ; SHA-256 à relire au moment d'agir.
- EF-13 (identifiant de l'exécution sur la ligne de la liste) ; bouton « Vérifier le contenu » ; affichage ou modification du statut depuis la bibliothèque ou la page LoRA ; historique des décisions ; taille exacte et date dans le détail de la fenêtre d'analyse.
- P2 de la Mission 191, EF-08, EF-10, EF-11, EF-12.

## 13. Commits

| Commit | Couche | Contenu |
|---|---|---|
| `36e24403d75567f17e65620b8c926f35121b35d2` | Domain | cinq champs de `TrainingJob` ; attente de forme exacte adaptée |
| `ac570596168bd3394cad04d872b020370c62c36a` | Infrastructure | `file_fingerprint.py` |
| `82e0eb876831739e2f4f7678c376be661745e8f0` | Manager | `lora_assessment.py` ; `set_job_validation`, `clear_job_validation` |
| `5605155f3a03d99755c17d03fd518b7b61284870` | Manager | appréciation lue et contrôlée par l'analyse ; catégories |
| `8c81cf614fe1d4ac5566612fe20988b0ed13e551` | Infrastructure (test) | lecture trop courte |
| `3414b1f9a40bcbd02b58d7a7e621d746597baf79` | UI | fenêtre d'appréciation, page Training, fenêtre M191 |
| `dc3c0f2d95bc4f42f797015d06a9168e38352f5b` | UI | petits écrans |
| `c6f4fbeb719811d76e2a432e721a7d7c934b1485` | UI | virgule du récapitulatif |

**Note de bissection (vérifiée par exécution)** : l'application **ne s'importe pas** aux commits **`5605155`** et **`8c81cf6`** (la fenêtre de la Mission 191 y cherche des noms renommés ; elle est adaptée par `3414b1f`). Ces deux commits **ne doivent pas être proposés comme points de restauration**. Les autres s'importent ; seul `c6f4fbe` contient la fonction complète et corrigée. L'historique n'est pas réécrit. Le commit documentaire n'est pas cité dans son propre contenu (non-auto-référence).

## 14. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\` : `AUDIT_ET_RAPPORT_IMPACT_M192_VALIDATION_LORA_20261202.md` (versions 1 et 2), `COMPTE_RENDU_M192_20261202.md`, `PROCEDURE_MANUELLE_M192_20261202.md`, `RAPPORT_IMPACT_M192_DOC_20261202.md`, `ETAT_INITIAL_COPIE_M192_20261202.json`, `EVOLUTIONS_FUTURES_TOOLKIT.md` (EF-13) ; captures de l'architecte ; scripts du scratchpad ; copie de vérification et dossier de restauration dans `J:\Recette-AIStudio-Essai\`.

## 15. Archivage documentaire

L'entrée de la Mission 182 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M182-M182.md` et `docs/archive/MANIFEST_M182.json` (octets, empreintes et plage de lignes dans le manifeste et dans `docs/archive/README.md`). L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. `docs/archive/CORRESPONDANCE.md` et les archives et manifestes existants ne sont pas modifiés.

## 16. Vérification avant publication des Missions 187 à 192 (2026-12-08)

Autorisée par l'architecte. Code testé : `726c2ac` ; `src` et `tests` y sont identiques à ceux de `cfe459b`. Aucune génération ni aucun test sous charge.

**Périmètre.** 32 modules sur 82, un processus par module (sauf mention), choisis d'après les imports de code modifié (analyse statique). Réglages et dossiers temporaires redirigés avant tout import du projet, Qt hors écran, écritures hors du bac à sable, réseau et programmes externes refusés.

**Exception autorisée, limitée à sept tests** : les deux tests de `InferencePageComfyUILifecycleRealStartTest`, qui lancent le faux ComfyUI du dépôt (vérifié par lecture : il n'importe que `os`, `sys` et `time` et ne fait qu'attendre) ; les cinq tests de `LoopbackEndToEndTest` qui ouvrent un serveur sur `127.0.0.1`, port aléatoire.

**Résultat** (chaque test compté une fois ; dans ces 32 modules, aucun test en échec, ignoré, exclu ou non exécuté) :

| Ensemble | Tests réussis |
|---|---|
| 29 modules, campagne | 1 821 |
| `test_datasets_page`, classe par classe | 108 |
| `test_inference_page`, complément | 279 |
| `test_diagnostic_protocol_errors`, complément | 61 |
| **Total** | **2 269** |

Une simulation : la jonction de `test_comfyui_download_local_name`, créée dans le processus au lieu de `cmd /c mklink /J`.

**Deux dispositifs.** La campagne et `test_datasets_page` classe par classe : interception par `sys.addaudithook`. Le complément : remplacement de fonctions Python, protections des fichiers comprises (autotest de 26 contrôles), d'une couverture non identique à l'interception. Dans les deux, une écriture faite par le code natif de Qt échappe à la protection des fichiers.

**Origine des 108 tests de `test_datasets_page`.** Exécution classe par classe du 2026-12-08, de 17:03:23 à 17:03:43 : sept processus, sept journaux `datasets_page_classe_<Classe>.log` (31, 15, 8, 30, 5, 6 et 13 tests ; 108 identifiants distincts), dans `campagne_32_modules_20261208_complement\datasets_page_classe_par_classe\` (`datasets_page_classe_seule`, exécution antérieure, n'est pas compté). **Protection des fichiers active** : le lanceur installait alors l'interception sans condition, le mode sans protection n'ayant été ajouté qu'ensuite. Les fichiers de résultat n'enregistrent pas l'état du dispositif ; ce point est établi par le lanceur et la chronologie de ses modifications (version de campagne conservée dans `campagne_32_modules_20261208\res_campagne1\guard_campagne1.py`, alors complétée d'un filtre de tests et d'une trace de plantage).

**Écart de protection découvert.** Trois exécutions de diagnostic ont eu lieu ensuite **sans la protection des fichiers** : `test_datasets_page` en entier deux fois, puis `test_diagnostic_protocol_errors` une fois (arrêté à 47 tests sur 61). Redirections et refus de réseau et de programmes étaient conservés. Ce retrait n'a été signalé à l'architecte qu'au bilan final. Aucun de ces résultats n'est compté.

**Incident provoqué par le lanceur.** Avec l'interception, `test_datasets_page` exécuté en entier s'arrêtait avec `0xC0000374` au 90ᵉ test (4 fois sur 4) ; sans elle, 108/108 (2 fois sur 2). Le plantage est attribué au déclenchement par le lanceur, sans exclure une fragilité de Qt que ce dispositif révèle. Il est **distinct de la réserve R3** (Mission 177, antérieure à ce lanceur, toujours inexpliquée) et **sans lien établi avec les coupures de la machine** (seul le processus de test s'arrêtait).

**Contrôles.** Après le complément, aucun faux processus ni serveur restant ; le Toolkit et Ollama, ouverts avant les tests, sont inchangés (Ollama était à l'écoute pendant la campagne, tout réseau étant refusé). Une comparaison avant/après a encadré la campagne, chaque série de relances (dont celles sans protection) et le complément : **aucune modification détectée**.

**Limites de cette comparaison.** À la campagne, elle portait sur 2 364 éléments : réglages réels et registre LoRA (empreinte SHA-256), bibliothèque LoRA (`Models`), projets d'essai (`J:\Recette-AIStudio-Essai`) et dossiers LoRA de ComfyUI et de Forge (taille et date ; empreinte pour les seuls `project.json`), plus `git status` et `HEAD`. Elle ne voit pas les autres emplacements des disques (reste des dossiers des moteurs, projets situés ailleurs, sauvegardes), le registre Windows, les fichiers ignorés par Git, un nouveau changement dans un fichier que Git signalait déjà modifié ou non suivi, les dossiers vides, les lectures, un contenu changé à taille et date identiques sur les fichiers sans empreinte, ni une modification annulée avant le second relevé. **Elle ne prouve donc pas qu'aucune écriture n'a eu lieu**, en particulier pendant les trois exécutions sans protection.

**Générations réelles.** Six générations du 2026-12-08 : leur rattachement à cfe459b est déduit du reflog et des dates ; le chemin du processus n'a pas été enregistré.

**Portée.** Ce n'est pas une suite complète : 50 modules non relancés, dont L18. Aucune réserve n'est fermée.

**Preuves hors dépôt** : `J:\Projets\Notes-AI-Studio-Toolkit\campagne_32_modules_20261208\` et `campagne_32_modules_20261208_complement\` (résultats, journaux, lanceurs, manifestes SHA-256).
