# Mission 190 — Refuser au chargement les conteneurs imbriqués mal typés de `project.json` (réserve R9)

> **Clôture (2026-12-14).** La Mission 190 est **close administrativement avec réserves**, sur décision de l'architecte, avec les autres Missions 187 à 192. **Statut courant : publiée le 2026-12-09 (Release `v0.2-mission187`) et close avec réserves** ; il remplace la mention « publiée, non close » de la note du 2026-12-09, conservée telle quelle. Aucune réserve n'est fermée : R1 à R37 restent ouvertes (propres à cette mission : R27 à R29, et R9 traitée en partie) ; suite complète non validée ; diagnostic des coupures non résolu. Cette clôture n'est pas une validation technique complète.

> **Note de régularisation (2026-12-09).** La Mission 190 a été **publiée le 2026-12-09** dans la Release **`v0.2-mission187`**, qui regroupe les Missions 187 à 192 (https://github.com/dominimada-wq/AI-Studio-Toolkit/releases/tag/v0.2-mission187 ; tag annoté, objet `175f65e273f292de06678beacc31c9d18e21d986`, ciblant exactement `5b95ab7270a3bdedb8c3da10e5306c99eb2ce8b6`) ; elle n'a ni tag ni Release distincts. **Statut courant : publiée, non close.** La **clôture administrative reste à décider** ; la publication n'est ni une validation technique complète ni la fermeture d'une réserve. Les statuts ci-dessous (dont « ni publiée ni close », « commits locaux non poussés » et « aucun tag, aucun push, aucune Release n'est décidé ») sont **historiques** : ils sont ceux de leur date de rédaction, indiquée en tête de chacun, et sont conservés tels quels.

> **STATUT (2026-12-01) : Mission 190 implémentée et validée localement (validation ciblée de dix modules, 1 396 méthodes de test réussies) ; un commit fonctionnel local non poussé ; suite complète non validée ; ni publiée ni close.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé. Les Missions 187 (partie B reportée), 188 et 189 attendent leur publication, dans cet ordre ; les commits de cette mission les suivent. Mission indépendante de la réserve R24 : aucun moteur, aucune génération, aucun entraînement.

## 1. Défaut initial et conséquences

La Mission 179 refuse au chargement un `project.json` dont une collection **de premier niveau** (`images`, `models`, `workflows`, `characters`) n'est pas une liste ; elle avait explicitement laissé hors périmètre les collections imbriquées et `settings` (réserve R9, alors « piste non confirmée »). L'audit du 2026-12-01 a **confirmé R9 par l'exécution** (dossiers temporaires, 13 conteneurs × 13 valeurs) :

- **`TypeError` non contrôlée** pour `true`, `7` ou `1.5` dans `datasets`, `loras`, `prompts`, `trainings` d'un personnage, `images` d'un dataset et `jobs` d'un entraînement : `MainWindow.open_project()` n'attrapant que `WorkspaceManagerError`, l'utilisateur ne voyait **aucun message** ;
- **vidage silencieux** (`{}`, `false`, `0`, `""`, `"abc"`, objet non vide lus comme une liste vide, à cause de l'expression `(valeur or [])`) : perte définitive à la sauvegarde suivante ;
- **corruption silencieuse** : dans `images` d'un dataset, chaque caractère d'une chaîne ou chaque clé d'un objet devenait une fausse image ;
- **valeur conservée de mauvais type** : `files` d'un LoRA ;
- **remplacement silencieux par une valeur par défaut** : `entries` d'un dataset, réglages OneTrainer et `settings`.

## 2. Décisions de l'architecte (2026-12-01)

Choix de la mission ; **refus intégral** du fichier (jamais d'omission, de vidage, de valeur par défaut ni de réparation) ; **option B** : les 8 collections et 5 objets imbriqués analysés (13 champs), sans extension à d'autres champs, aux paramètres de génération, aux autres stockages ni à la validation métier ; contrôle **à la frontière du stockage**, comme la Mission 179 ; **aucune garde supplémentaire dans les constructeurs du Domain** ; message en anglais avec chemin complet, type attendu et type trouvé ; réserves R27, R28 et R29 ; exception de tests `MainWindow` limitée à cette mission ; modification ciblée du test historique de la Mission 179 ; commits locaux et actualisation de la sauvegarde du développement.

## 3. Périmètre : les 13 champs contrôlés (type du conteneur)

| Chemin | Type attendu |
|---|---|
| `settings` | objet |
| `characters[i].datasets` | liste |
| `characters[i].datasets[j].images` | liste |
| `characters[i].datasets[j].entries` | objet |
| `characters[i].loras` | liste |
| `characters[i].loras[k].files` | liste |
| `characters[i].prompts` | liste |
| `characters[i].trainings` | liste |
| `characters[i].trainings[t].jobs` | liste |
| `characters[i].trainings[t].onetrainer_settings` | objet |
| `….onetrainer_settings.optimizer_settings` | objet |
| `….onetrainer_settings.optimizer_settings.extra_overrides` | objet |
| `….onetrainer_settings.extra_overrides` | objet |

**Règles** : clé absente ou `null` : acceptée (comportement historique : collection vide ou valeur par défaut) ; conteneur du bon type, vide ou non : accepté ; toute autre valeur : **refus de tout le fichier**. Le test porte sur le **type**, jamais sur la vérité : `{}`, `[]`, `false`, `0`, `0.0` et `""` sont refusés lorsqu'ils n'ont pas le type attendu. Un seul défaut est signalé, dans un ordre fixe indépendant de l'ordre des clés : `settings`, puis chaque personnage dans l'ordre et, en son sein, `datasets` (pour chaque dataset `images` puis `entries`), `loras` (`files`), `prompts`, `trainings` (`jobs`, `onetrainer_settings`, `optimizer_settings`, leurs `extra_overrides`). Les refus de la Mission 179 restent prioritaires et leurs messages inchangés.

**Trois niveaux de validation, strictement distingués** : (1) **type du conteneur** : traité ici ; (2) **type des éléments** (élément non objet d'une liste, élément non textuel de `files`) : **inchangé**, hors périmètre (règle permanente de `CLAUDE.md` ; réserves R28 et R29) ; (3) **validité métier** (identifiant vide, chemin inexistant) : **inchangée**, hors périmètre.

**Exclusions** : paramètres de génération (`generation_metadata`, `references`) ; autres stockages (bibliothèque centrale de LoRA, réglages de l'application, rapports de légendes) ; champs simples (`name`, `version`, nombres, textes) ; `RecursionError`, autres `ValueError`, fichier modifié pendant la lecture ; relecture de `onetrainer_config.json` (R10) ; toute réparation ou migration ; interface (aucun changement : la fenêtre « Erreur » existante affiche le message).

## 4. Implémentation (un commit local)

| Commit | Contenu |
|---|---|
| `9c641b0cf7ccbccc09a697c14ead75abad1b7e1e` | `src/infrastructure/storage/workspace_storage.py` (+133 lignes) : `_json_type_name()` (vocabulaire JSON : `a boolean`, `a number`, `a string`, `an array`, `an object`), contrôle ajouté à `WorkspaceStorage.load()` après celui de la Mission 179, `_nested_container_fault()` ; `tests/integration/test_workspace_nested_collection_containers.py` (nouveau, 14 tests) ; `tests/integration/test_workspace_collection_containers.py` (modification ciblée, section 6). |

**Message** : `<fichier> has a '<chemin>' value that is not a list|an object (found <type JSON>)`, par exemple `… has a 'characters[1].datasets[2].entries' value that is not an object (found an array)` ; un seul enregistrement de journal, aucune cause chaînée. **Propagation** : `WorkspaceStorageError` → `WorkspaceManagerError` (existant) → fenêtre « Erreur » de `MainWindow.open_project()` (existante). L'erreur est levée avant toute construction d'objet : le fichier reste inchangé, aucun projet partiellement chargé ne devient actif, le projet précédent reste en place, aucun événement n'est publié, aucune sauvegarde n'est déclenchée. Domain, Managers, interface et EventBus : **inchangés**.

## 5. Changement de comportement volontaire

Un projet que l'application ouvrait jusqu'ici en vidant, remplaçant ou corrompant silencieusement l'un de ces 13 conteneurs est désormais **refusé** avec un message précis. Justification : empêcher des pertes de données silencieuses lors d'une sauvegarde ultérieure.

## 6. Modification justifiée du test historique de la Mission 179

`test_workspace_collection_containers.py` vérifiait, dans `test_fields_out_of_scope_are_not_refused`, que des champs **hors du périmètre de la Mission 179** n'étaient pas refusés. Trois de ses sept cas (« settings is a string », « nested datasets of a character is a string », « nested loras of a character is an integer ») entrent dans le périmètre validé de la Mission 190 : ils ont été retirés de `OUT_OF_SCOPE_PAYLOADS`, avec un commentaire indiquant qu'ils étaient hors périmètre de la Mission 179, qu'ils sont contrôlés par la Mission 190 et que leur refus est vérifié dans `test_workspace_nested_collection_containers.py` ; la description du module le précise. Les quatre autres cas (`name`, `version`, anciennes clés de premier niveau, éléments d'une liste) sont conservés à l'identique et passent. Aucune autre attente de la Mission 179 n'est modifiée ; sa documentation historique n'est pas réécrite. Avant la modification, ce module échouait sur ces trois cas (3 erreurs) : effet attendu du changement, non une régression.

## 7. Validation automatique ciblée (2026-12-01)

Exécutions sur processeur, un processus par module, plateforme Qt hors écran :

| Module | Méthodes de test | Résultat |
|---|---|---|
| `test_workspace_nested_collection_containers` (nouveau) | 14 | réussies |
| `test_workspace_collection_containers` (Mission 179, modifié) | 8 | réussies |
| `test_storage_read_boundary` (Mission 178) | 38 | réussies |
| `test_workspace_roundtrip` | 159 | réussies |
| `test_workspace_lifecycle` | 17 | réussies |
| `test_character_roundtrip` | 81 | réussies |
| `test_dataset_roundtrip` | 167 | réussies |
| `test_lora_roundtrip` | 338 | réussies |
| `test_prompt_roundtrip` | 137 | réussies |
| `test_training_roundtrip` | 437 | réussies |
| **Total** | **1 396** | **1 396 réussies, 0 échec, 0 ignoré** |

**Sous-tests** (comptés à part des méthodes) : matrice du stockage **169** combinaisons (13 champs × 13 valeurs : absent, `null`, `[]`, `{}`, `false`, `true`, `0`, `7`, `1.5`, `""`, `"abc"`, liste non vide, objet non vide) ; matrice de `WorkspaceManager.open()` **169** ; chemins à indices non nuls **5** ; cas hors périmètre de la Mission 179 : **4**. Dans chaque matrice : **52 acceptées, 117 refusées** avec le message exact (chemin, type attendu, type trouvé), fichier et dossier inchangés ; au niveau du gestionnaire, projet précédent toujours actif et aucun événement publié.

**Tests complémentaires** : plusieurs personnages, datasets, LoRA et entraînements ; un seul défaut signalé dans l'ordre fixe ; `settings` avant les personnages ; ordre des clés sans effet ; refus de la Mission 179 prioritaire et inchangé ; projets aux conteneurs absents ou `null` ; éléments mal typés toujours traités comme avant (format ancien des images en texte accepté) ; aller-retour sauvegarde-réouverture identique ; projet créé par l'application.

**Contrôle de sensibilité** : sur l'ancien code (fichier de stockage du commit précédent), les **117 refus** échouent dans chacune des deux matrices (dont 18 par la `TypeError` d'origine) ; les tests de compatibilité passent dans les deux versions.

**Vérification explicite** : les trois cas retirés du test de la Mission 179 sont refusés avec un message exact ; les quatre cas conservés sont acceptés ; un défaut de premier niveau de la Mission 179 reste signalé en premier, avec son message inchangé.

**Projet réel** : une **copie** du `project.json` du projet d'essai, placée dans un dossier temporaire, s'ouvre (5 datasets, 2 LoRA, 7 prompts, 4 entraînements, 7 jobs) ; l'original est inchangé.

## 8. Exception de tests `MainWindow` (propre à cette mission)

Accordée par l'architecte pour la seule Mission 190, afin de vérifier la propagation de l'erreur jusqu'à la fenêtre existante (`MainWindowNestedContainerErrorTest`, dans le nouveau module). Conditions respectées : processeur uniquement ; projets et fichiers temporaires ; `LOCALAPPDATA` et `USERPROFILE` redirigés vers un dossier temporaire (aucun réglage réel ni bibliothèque réelle de LoRA lus) ; `urllib.request.urlopen` et `subprocess.Popen` remplacés par des gardes qui feraient échouer le test (jamais appelées) ; aucun moteur, aucune génération, aucun entraînement ; fenêtre fermée et détruite ; aucun processus de test restant. Résultat : fenêtre « Erreur » appelée une fois avec le message exact, projet précédent toujours actif, fichiers inchangés. Cette exception ne modifie pas les règles générales de tests.

## 9. Limites, tests non exécutés et réserves

- **Compatibilité historique** : **un seul projet réel examiné** (le projet d'essai, conforme). La compatibilité avec l'ensemble des projets historiques **n'est pas vérifiée**.
- **Non exécutés** : suite complète (R1) ; L18 (R2) ; autres modules construisant `MainWindow` (non autorisés).
- **R9** : **traitée pour le type des 13 conteneurs**, actualisée et maintenue ouverte pour le reste (`name`, `version` et autres champs simples ; `RecursionError`, autres `ValueError`, fichier modifié pendant la lecture). La Mission 190 ne prétend résoudre ni le type des éléments ni le contenu métier.
- **Nouvelles réserves** : **R27** (`files` d'un LoRA mal typé dans le stockage de la bibliothèque centrale) ; **R28** (éléments non textuels des collections `files` de `project.json`, conservés tels quels) ; **R29** (point d'étude : règle permanente de `CLAUDE.md` qui fait ignorer les éléments mal formés, avec un risque de perte silencieuse à une sauvegarde ultérieure ; à prendre en compte dans les futurs audits de protection, sauvegarde et restauration des données). Aucune n'est corrigée par cette mission.
- **Aucune validation réelle des moteurs externes** n'est concernée ni réalisée ; aucune sollicitation du GPU.

## 10. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\RAPPORT_IMPACT_M190_R9_20261201.md` (audit, matrice mesurée de l'ancien comportement, inventaire des conteneurs) ; `COMPTE_RENDU_M190_20261201.md` (compte rendu d'implémentation) ; scripts de la matrice et du contrôle sur la copie du projet réel dans le scratchpad de session.

## 11. Fichiers du périmètre et statut

Production : `src/infrastructure/storage/workspace_storage.py`. Tests : `tests/integration/test_workspace_nested_collection_containers.py` (nouveau), `tests/integration/test_workspace_collection_containers.py` (modification ciblée). Documentation : ce document, `docs/PROJECT_CONTEXT.md`, `CHANGELOG.md`, `docs/archive/` (archivage de l'entrée de la Mission 180). `docs/blueprint/` et `CLAUDE.md` non modifiés. `graphify-out/` laissé intact (modifications locales préexistantes non commitées) ; index de pack orphelins non nettoyés.

## 12. Archivage documentaire

L'entrée de la Mission 180 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M180-M180.md` et `docs/archive/MANIFEST_M180.json` (octets, empreintes et plage de lignes dans le manifeste et dans `docs/archive/README.md`). L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. `docs/archive/CORRESPONDANCE.md` et les archives et manifestes existants ne sont pas modifiés.

## 13. Suite

Publication seulement sur autorisation explicite, **après** celles des Missions 187, 188 et 189. L'ordre indicatif des évolutions suivantes (EF-09, puis EF-08 en plusieurs missions, puis EF-10) sera réexaminé ; EF-03 (étape 3), EF-05, EF-06 et EF-07 restent en attente.
