# Mission 188 — Ouvrir une image de la galerie dans un autre logiciel depuis un menu contextuel (EF-02)

> **Clôture (2026-12-14).** La Mission 188 est **close administrativement avec réserves**, sur décision de l'architecte, avec les autres Missions 187 à 192. **Statut courant : publiée le 2026-12-09 (Release `v0.2-mission187`) et close avec réserves** ; il remplace la mention « publiée, non close » de la note du 2026-12-09, conservée telle quelle. Aucune réserve n'est fermée : R1 à R37 restent ouvertes (propres à cette mission : R25) ; suite complète non validée ; diagnostic des coupures non résolu. Cette clôture n'est pas une validation technique complète.

> **Note de régularisation (2026-12-09).** La Mission 188 a été **publiée le 2026-12-09** dans la Release **`v0.2-mission187`**, qui regroupe les Missions 187 à 192 (https://github.com/dominimada-wq/AI-Studio-Toolkit/releases/tag/v0.2-mission187 ; tag annoté, objet `175f65e273f292de06678beacc31c9d18e21d986`, ciblant exactement `5b95ab7270a3bdedb8c3da10e5306c99eb2ce8b6`) ; elle n'a ni tag ni Release distincts. **Statut courant : publiée, non close.** La **clôture administrative reste à décider** ; la publication n'est ni une validation technique complète ni la fermeture d'une réserve. Les statuts ci-dessous (dont « ni publiée ni close », « commits locaux non poussés » et « aucun tag, aucun push, aucune Release n'est décidé ») sont **historiques** : ils sont ceux de leur date de rédaction, indiquée en tête de chacun, et sont conservés tels quels.

> **STATUT (2026-11-30) : Mission 188 implémentée et testée automatiquement (validation ciblée de cinq modules, 382 tests réussis) ; vérification manuelle réalisée par l'architecte (sans moteur ni génération) ; deux commits fonctionnels locaux non poussés ; suite complète non validée ; ni publiée ni close.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé. La Mission 187 reste ouverte (partie A validée, partie B reportée) : ses commits précèdent ceux de cette mission, et elle devra être publiée la première.

## 1. Objectif et limites

Demande de l'architecte du 2026-11-12 (EF-02, fiche hors dépôt) : depuis la page Images, envoyer une image vers un autre logiciel. Un clic droit sur une image ouvre un menu de **quatre actions, directement dans le menu (sans sous-menu)**, qui agissent sur **l'image sous le curseur**, même si une autre image est sélectionnée :

- **« Ouvrir avec… »** : la fenêtre Windows « Ouvrir avec » (`SHOpenWithDialog` de `shell32`) liste les logiciels capables d'ouvrir l'image et permet d'en chercher un autre sur l'ordinateur ; l'option « toujours utiliser cette application » est masquée : les associations de fichiers de l'utilisateur ne sont jamais modifiées. Fermer la fenêtre sans choisir n'est pas une erreur.
- **« Ouvrir avec l'application par défaut »** (`QDesktopServices.openUrl`).
- **« Copier l'image »** : le **contenu** de l'image (pas son chemin) est placé dans le presse-papiers, pour être collé dans un autre logiciel.
- **« Afficher dans l'Explorateur »** : l'Explorateur s'ouvre sur le dossier de l'image, l'image sélectionnée (syntaxe documentée `explorer.exe /select,"<fichier>"`, exécutable désigné par son chemin complet).

Un fichier introuvable affiche « Image introuvable » et rien n'est lancé ; une image illisible n'est pas copiée. Aucun interpréteur de commandes n'est utilisé. **Les actions du Toolkit n'écrivent rien** (ni `project.json`, ni le fichier de l'image) et **rien n'est envoyé sur le réseau** par le Toolkit ; en revanche, un logiciel externe ouvert par ces actions peut modifier l'original si l'utilisateur y enregistre des changements. « Ouvrir avec… » et « Afficher dans l'Explorateur » dépendent de Windows et ne sont pas proposés ailleurs.

Hors périmètre (explicitement non implémenté) : liste de logiciels mémorisée dans les réglages ; envoi direct ou téléversement vers Claude, ChatGPT ou un autre service ; action sur plusieurs images à la fois ; menu dans les pages Datasets, LoRA et Inference ; autres systèmes que Windows pour les deux actions propres à Windows. **EF-07** (fenêtre « Choisir depuis Images… » d'Inference plus grande et redimensionnable, nombre de colonnes adapté à sa largeur), enregistrée hors dépôt le même jour, est une amélioration distincte **différée**, prévue après la clôture de la Mission 187.

## 2. Décisions de l'architecte (2026-11-30)

Audit préalable et rapport d'impact hors dépôt présentés, puis validation : la fenêtre Windows « Ouvrir avec » **remplace, pour cette mission,** une liste de logiciels mémorisée ; pour Claude et ChatGPT, le **copier-coller** convient, **sans envoi direct ni téléversement** ; les quatre actions **directement dans le menu**, sans sous-menu « Envoyer vers » ; « Copier l'image » copie le **contenu** ; le menu agit sur l'image **sous le curseur** ; vérification des chemins avec espaces et caractères accentués ; la procédure manuelle distingue les actions du Toolkit (aucune écriture) de celles d'un logiciel externe. Autorisations : deux commits locaux et les tests adaptés, sans moteur ni génération ; puis ce commit documentaire, avec l'archivage de l'entrée de la Mission 178 du journal.

## 3. Constat initial (lecture du code et de la machine, 2026-11-30)

- La page Images n'avait **aucun menu contextuel** ; c'est le premier menu contextuel du projet (un commentaire de la Mission 086 relevait l'absence de tout `QMenu`). Aucune ouverture de fichier dans un logiciel externe n'existait.
- `ApplicationSettings` ne contient aucune liste : mémoriser des logiciels aurait demandé un nouveau champ (Domain, stockage, Manager, page Settings).
- Machine de l'architecte (lecture seule) : GIMP non installé ; XnView, Paint et Photos installés ; application de bureau Claude installée ; aucune application de bureau ChatGPT, mais l'application OpenAI Codex est installée. Aucune réception d'un fichier passé en argument n'est établie pour Claude ou ChatGPT.
- Aucune interaction de code avec la Mission 187 : `images_page.py`, les miniatures et l'aperçu n'ont pas été modifiés par celle-ci.

## 4. Implémentation (deux commits locaux, un objectif chacun)

| Commit | Couche | Contenu |
|---|---|---|
| `ef755d6` | Infrastructure | `src/infrastructure/external_open.py` (nouveau, sans Qt ni objet du Domain) : `show_open_with_dialog()` (`SHOpenWithDialog` par `ctypes`, drapeaux `OAIF_EXEC` et `OAIF_HIDE_REGISTRATION`, annulation distinguée d'un échec), `reveal_in_explorer()` et `explorer_command_line()`, `is_supported()` ; fichier absent refusé avant tout appel. |
| `65d60e7` | UI | `ImagesPage` : menu contextuel (`Qt.CustomContextMenu`), quatre actions, messages d'erreur ; presse-papiers par `QClipboard.setImage()`. |

Le choix d'appeler ce petit module sans état directement depuis la page (comme la page Inference appelle `reference_image` depuis la Mission 187) figure dans le rapport d'impact validé. Domain, Managers, stockage, EventBus et `project.json` inchangés ; signature de `ImagesPage` inchangée.

## 5. Tests

**+25 tests** : `test_external_open` (nouveau module, 12 tests : chemin exact avec espaces et accents, drapeaux sans modification des associations, annulation, échec de Windows, fichier absent ou dossier refusés avant tout appel, ligne de commande de l'Explorateur, exécutable désigné par son chemin complet, fichier inchangé, résolution de la fonction de `shell32` sans l'appeler) ; `test_images_page` +13 (classe `ImagesPageContextMenuTest` : quatre actions dans l'ordre et sans sous-menu, deux seulement hors de Windows, action sur l'image sous le curseur malgré une autre sélection, aucun menu hors des images, chemins transmis exacts, URL locale exacte, contenu de l'image copié comparé pixel à pixel, image illisible non copiée, fichier absent signalé sans rien lancer, `project.json` inchangé). Tous les effets externes sont remplacés par des doubles : aucune fenêtre « Ouvrir avec », aucun Explorateur, aucune application ni aucun presse-papiers réels pendant les tests.

**Incident pendant la mise au point** : remplacer `QMenu.exec` au niveau de la classe ne remplace pas la méthode de PySide6 ; un test a ouvert un vrai menu modal et s'est bloqué. Le lancement a été arrêté (aucun processus de test restant, vérifié par sa ligne de commande), puis le test a été réécrit pour remplacer le menu entier par un double.

## 6. Validation automatique ciblée : ce qui a été exécuté

Exécutions du 2026-11-30, un processus par module, plateforme Qt hors écran :

| Module | Tests réussis |
|---|---|
| `test_images_page` | 90 |
| `test_external_open` (nouveau) | 12 |
| `test_character_roundtrip` | 81 |
| `test_dataset_roundtrip` | 167 |
| `test_comfyui_download_local_name` | 32 |
| **Total** | **382, tous réussis** |

Les trois derniers modules construisent `ImagesPage` (contrôle de non-régression). **Ce n'est pas une suite complète** : L18, la suite complète et les modules qui construisent `MainWindow` (qui construit `ImagesPage`) n'ont pas été lancés.

**Contrôle réel de l'Explorateur (hors dépôt)** : `reveal_in_explorer()` appelé sur un fichier temporaire « Kaëlya essai (1) é.png » d'un dossier « essai explorer é » ; la fenêtre ouverte, lue par l'objet `Shell.Application`, montrait ce dossier et ce fichier sélectionné, puis elle a été refermée. Une première lecture, trop rapide, ne montrait aucune sélection ; la seconde, après six secondes, l'a confirmée.

## 7. Vérification manuelle (réalisée par l'architecte, 2026-11-30)

Procédure hors dépôt `PROCEDURE_MANUELLE_M188_EF02_20261130.md` ; Toolkit relancé depuis le dépôt, projet d'essai, page Images, sans moteur ni génération.

- **Confirmé par l'architecte** : « Ouvrir avec… » → **Photos** ouvre l'image ; « Ouvrir avec l'application par défaut » fonctionne ; « Afficher dans l'Explorateur » sélectionne l'image cliquée (l'architecte précise qu'une nouvelle capture, non transmise dans la conversation, le montre et lève la réserve d'une capture précédente) ; fermer « Ouvrir avec… » sans choisir n'affiche aucun message ; un clic droit dans une zone vide n'ouvre aucun menu.
- **Captures transmises** : le menu montre les quatre actions dans l'ordre prévu, sans sous-menu ; une image copiée par « Copier l'image » apparaît en tant qu'image après collage.
- **Presse-papiers, destination réellement testée** : « Copier l'image » dans le Toolkit, puis collage dans une **conversation Codex** (application OpenAI Codex) : le contenu de l'image s'affiche correctement. **Parcours validé : Toolkit → presse-papiers → Codex.** Ce n'est **pas** un test de l'application ou du site ChatGPT, ni de l'application Claude : **le collage dans ChatGPT et dans Claude n'est pas vérifié séparément** (réserve non bloquante). Une première mention « collage de ChatGPT confirmé » visait en réalité Codex.
- **Contrôles en lecture seule après les essais** : `project.json` du projet d'essai et `Kaëlya Dia Identité (4).png` ont les mêmes empreintes SHA-256 qu'avant les essais (`ec5defef…8c27` et `d154e5e0…127f`) ; dernière écriture de `project.json` toujours le 2026-11-21 à 11:12:32 ; onze fichiers dans `images`. Les logiciels externes ont été fermés sans enregistrer.
- **Non vérifié à la main** : le message « Image introuvable » (fichier supprimé du disque), couvert par les tests seulement ; un logiciel tiers choisi dans « Ouvrir avec… » autre que Photos (XnView, Paint).

## 8. Limites connues et réserve R25

**R25** (limite de couverture) est inscrite au registre : collage vérifié vers Codex seulement (ChatGPT et Claude non vérifiés séparément) ; contenu de la fenêtre « Ouvrir avec » propre à Windows et dépendant des logiciels installés ; « Ouvrir avec… » et l'Explorateur propres à Windows (non proposés ailleurs, non testés hors de Windows) ; modules construisant `MainWindow` non lancés ; « Image introuvable » vérifié par les tests seulement. Aucune réserve existante n'est fermée.

**Précision du 2026-12-14** : « modules construisant `MainWindow` non lancés » vaut pour la mission. Le 2026-12-08, 15 des 16 modules dont le texte construit `MainWindow` ont réussi lors de la vérification avant publication (`test_training_artifacts_dialog` non relancé ; `MISSION_192.md` section 16, preuves hors dépôt `campagne_32_modules_20261208`), sur le même code que la version publiée. Cela n'établit pas qu'ils exercent le menu contextuel ; R25 reste ouverte.

## 9. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\AUDIT_ET_RAPPORT_IMPACT_EF02_20261130.md` (audit et rapport d'impact) ; `PROCEDURE_MANUELLE_M188_EF02_20261130.md` (procédure, empreintes, résultats) ; `EVOLUTIONS_FUTURES_TOOLKIT.md` (fiches EF-02 et EF-07) ; script du contrôle réel de l'Explorateur dans le scratchpad de session.

## 10. Fichiers du périmètre et statut

Production : `src/infrastructure/external_open.py` (nouveau), `src/ui/pages/images_page.py`. Tests : `tests/integration/test_external_open.py` (nouveau), `tests/integration/test_images_page.py`. Documentation : ce document, `docs/PROJECT_CONTEXT.md`, `CHANGELOG.md`, `docs/archive/` (archivage de l'entrée de la Mission 178). `docs/blueprint/` et `CLAUDE.md` non modifiés par cette mission. `graphify-out/` laissé intact (aucune mise à jour du graphe lancée ; ses modifications locales préexistantes ne sont pas commitées).

## 11. Archivage documentaire

L'entrée de la Mission 178 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M178-M178.md` et `docs/archive/MANIFEST_M178.json` (octets, empreintes et plage de lignes dans le manifeste et dans `docs/archive/README.md`). L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. `docs/archive/CORRESPONDANCE.md` et les archives et manifestes existants ne sont pas modifiés.

## 12. Suite

Publication (audit pré-push, tag, push, Release) seulement sur autorisation explicite, **après** celle de la Mission 187, dont la partie B reste reportée. EF-07, EF-03, EF-05 et EF-06 restent en attente, sans mission sélectionnée.
