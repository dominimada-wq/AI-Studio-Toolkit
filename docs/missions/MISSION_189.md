# Mission 189 — Afficher et copier les paramètres de génération d'une image dans son aperçu (EF-03, étapes 1 et 2)

> **Clôture (2026-12-14).** La Mission 189 est **close administrativement avec réserves**, sur décision de l'architecte, avec les autres Missions 187 à 192. **Statut courant : publiée le 2026-12-09 (Release `v0.2-mission187`) et close avec réserves** ; il remplace la mention « publiée, non close » de la note du 2026-12-09, conservée telle quelle. Aucune réserve n'est fermée : R1 à R37 restent ouvertes (propres à cette mission : R26) ; suite complète non validée ; diagnostic des coupures non résolu. Cette clôture n'est pas une validation technique complète.

> **Note de régularisation (2026-12-09).** La Mission 189 a été **publiée le 2026-12-09** dans la Release **`v0.2-mission187`**, qui regroupe les Missions 187 à 192 (https://github.com/dominimada-wq/AI-Studio-Toolkit/releases/tag/v0.2-mission187 ; tag annoté, objet `175f65e273f292de06678beacc31c9d18e21d986`, ciblant exactement `5b95ab7270a3bdedb8c3da10e5306c99eb2ce8b6`) ; elle n'a ni tag ni Release distincts. **Statut courant : publiée, non close.** La **clôture administrative reste à décider** ; la publication n'est ni une validation technique complète ni la fermeture d'une réserve. Les statuts ci-dessous (dont « ni publiée ni close », « commits locaux non poussés » et « aucun tag, aucun push, aucune Release n'est décidé ») sont **historiques** : ils sont ceux de leur date de rédaction, indiquée en tête de chacun, et sont conservés tels quels.

> **STATUT (2026-12-01) : Mission 189 implémentée et testée automatiquement (validation ciblée de huit modules, 801 tests réussis) ; vérification manuelle réalisée par l'architecte (sans moteur ni génération) ; deux commits fonctionnels locaux non poussés ; suite complète non validée ; ni publiée ni close.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé. Les Missions 187 (partie B reportée) et 188 attendent leur publication, la 187 en premier ; les commits de cette mission les suivent.

## 1. Objectif et limites

Demande de l'architecte du 2026-11-12 (EF-03, fiche hors dépôt), étapes 1 (affichage) et 2 (copie). Les paramètres enregistrés avec chaque image acceptée (`Image.generation_metadata`) n'étaient affichés nulle part. L'aperçu ouvert **depuis la page Images** (double-clic ou « Voir en grand ») présente désormais, à droite de l'image, un panneau en lecture seule « Paramètres de génération » et un bouton **« Copier les réglages »**.

- **Dimensions** : « Dimensions du fichier » (lues dans le fichier, orientation EXIF appliquée, comme à l'enregistrement depuis la Mission 187) et « Dimensions enregistrées dans les paramètres » sont **deux lignes distinctes** ; en cas de différence, la seconde porte « — différentes des dimensions du fichier ». Les dimensions enregistrées ne sont jamais présentées comme celles du fichier. Fichier absent ou illisible : « indisponibles (fichier introuvable ou illisible) », jamais remplacées par les dimensions enregistrées.
- **Champs** (dans cet ordre) : taille demandée au moteur, mode de taille, proportions, moteur, checkpoint, LoRA, force du LoRA, prompt, prompt négatif, seed, steps, CFG, sampler, scheduler, image de référence (chemin enregistré, provenance historique non revérifiée, avec son rôle), force de la référence.
- **Absence** : « non renseigné » (chaîne vide, valeur nulle, seed -1, steps 0, dimensions 0), sans déduction (un LoRA vide n'est pas « aucun LoRA »). Un CFG ou une seed à 0 sont des valeurs réelles, affichées. Une valeur inattendue est affichée telle quelle.
- **Image sans paramètres** (importée) : dimensions réelles du fichier, puis « Aucune information de génération enregistrée pour cette image. » ; copie inactive.
- **Copie** : le texte du panneau, précédé de « Paramètres de génération — <nom du fichier> », une ligne « Libellé : valeur » par champ, avertissement d'écart et mentions « non renseigné » compris. Message « Réglages copiés dans le presse-papiers. » sous le bouton.
- **Mise en page** : le texte défile dans le panneau (largeur bornée) ; « Plein écran (F11) » et « Copier les réglages » restent visibles ; l'image garde sa mise à l'échelle.
- Rien n'est écrit, rien n'est corrigé (`project.json`, métadonnées et fichiers inchangés).

Hors périmètre (explicitement non implémenté) : « Réutiliser ces réglages » (étape 3, audit dédié, après la clôture de la Mission 187) ; nouvelle action du menu contextuel ; panneau dans les aperçus de Datasets et d'Inference ; correction des anciennes données ; **EF-07** (fenêtre « Choisir depuis Images… » plus grande et redimensionnable), prévue plus tard.

## 2. Décisions de l'architecte (2026-12-01)

Choix préalables : panneau dans la fenêtre d'aperçu, sans action de menu ; bouton « Copier les réglages » avec des champs clairement nommés ; dimensions réelles et enregistrées séparées, écart simplement signalé ; « non renseigné » pour toute absence ; copie conservant ces distinctions ; aucune correction automatique ; préservation des pages Datasets et Inference à vérifier. Rapport d'impact validé avec quatre précisions : dimensions réelles affichées aussi pour une image importée ; dimensions indisponibles pour un fichier absent ou illisible, sans substitution ; panneau utilisable avec des prompts et chemins longs sans masquer les commandes ; avertissements et mentions conservés dans la copie. Autorisations : deux commits locaux et les tests utiles, sans moteur ni génération ; puis ce commit documentaire, avec l'archivage de l'entrée de la Mission 179.

## 3. Constat initial (lecture du code et des données, 2026-12-01)

- `ImagePreviewDialog` est partagée par trois pages (Images, Datasets, aperçu en attente d'Inference) et documentée comme visionneuse passive ne recevant qu'un chemin, jamais un objet du Domain, un Manager ou une page.
- Bornes de la page Inference : CFG minimum 0,0, steps minimum 1, seed minimum 0 (d'où les règles d'absence ci-dessus).
- Projet d'essai : 11 images avec paramètres, toutes antérieures à la Mission 187 ; trois images ComfyUI (`aea028cc…`, `2939756e…`, `d6d3212d…`) enregistrent 512 × 512 pour des fichiers de 936 × 1672 ; une image (`6151caf9…`) sans checkpoint enregistré.
- **Dimensions depuis la Mission 187** : confirmé par ses tests automatiques (moteurs simulés, fichiers réels écrits par les doubles) qu'une image acceptée enregistre la taille lue dans le fichier reçu et la taille demandée à part ; **non observé sur des générations réelles** (partie B de la Mission 187 reportée ; aucune image du projet d'essai ne porte encore ces champs). Le panneau compare donc toujours l'enregistrement au fichier, quelle que soit l'époque de l'image.

## 4. Implémentation (deux commits locaux, couche UI)

| Commit | Contenu |
|---|---|
| `4bc9267` | `src/ui/generation_parameters_text.py` (nouveau, sans widget ni accès fichier) : `build_generation_parameters(nom, dimensions du fichier ou None, GenerationMetadata ou None)` → `GenerationParametersView` (lignes libellé/valeur, présence de paramètres, mention), `as_text()` pour la copie. |
| `77c6300` | `ImagePreviewDialog` : paramètre facultatif `generation_parameters` (textes déjà formés, toujours aucun objet du Domain) ; sans lui, construction identique à l'existant. `ImagesPage._open_preview()` : retrouve les paramètres de l'image, lit ses dimensions (`read_oriented_size`), transmet la vue. Presse-papiers par `QApplication.clipboard().setText()`. |

Domain, Managers, stockage, `project.json`, EventBus inchangés ; `datasets_page.py` et `inference_page.py` non modifiés (leurs appels à l'aperçu sont identiques).

## 5. Tests

**+26 tests** : `test_generation_parameters_text` (nouveau, 16 : ordre des champs, libellés, écart signalé ou non, choix de taille anciens et récents, absences jamais devinées, CFG et seed à 0 réels, fichier absent sans substitution, image sans paramètres, valeurs inattendues, références multiples, texte copié, métadonnées non modifiées) ; `test_image_preview_dialog` +5 (aucun panneau ni bouton sans le paramètre, panneau complet, copie du texte entier, image sans paramètres, prompt et chemin très longs : défilement, boutons visibles dans la fenêtre, image affichée) ; `test_images_page` +5 (paramètres et dimensions réelles transmis, image importée, fichier absent ou illisible, aucune écriture ni correction). **Tests existants modifiés** : six assertions de `test_images_page` qui vérifiaient l'appel exact de l'aperçu acceptent le nouveau paramètre (`generation_parameters=ANY`) ; le chemin et la page restent vérifiés.

## 6. Validation automatique ciblée : ce qui a été exécuté

Exécutions du 2026-12-01, un processus par module, plateforme Qt hors écran :

| Module | Tests réussis |
|---|---|
| `test_generation_parameters_text` (nouveau) | 16 |
| `test_image_preview_dialog` | 23 |
| `test_images_page` | 95 |
| `test_datasets_page` | 108 |
| `test_inference_page` | 279 |
| `test_character_roundtrip` | 81 |
| `test_dataset_roundtrip` | 167 |
| `test_comfyui_download_local_name` | 32 |
| **Total** | **801, tous réussis** |

Les cinq derniers modules ont été relancés pour vérifier les effets du changement (aperçu partagé, page Images construite). Au premier passage de `test_images_page`, une sixième assertion d'appel exact (`assert_called_with`) a échoué ; elle a été adaptée comme les cinq autres, puis le module a réussi. **Ce n'est pas une suite complète** : L18, la suite complète et les modules construisant `MainWindow` n'ont pas été lancés.

**Contrôle sur données réelles (hors dépôt)** : panneau construit hors écran pour quatre images du projet d'essai lues par `json.load` (écart signalé, dimensions concordantes, checkpoint non renseigné, image importée) ; `project.json` inchangé.

## 7. Vérification manuelle (réalisée par l'architecte, 2026-12-01)

Procédure hors dépôt `PROCEDURE_MANUELLE_M189_EF03_20261201.md` ; Toolkit relancé depuis le dépôt, projet d'essai, sans moteur ni génération. Captures et textes collés transmis.

- `aea028cc…` : 936 × 1672 px pour le fichier, « 512 × 512 px — différentes des dimensions du fichier » enregistrés, taille demandée, mode et proportions « non renseigné » : **conforme**.
- `c188de5f…` (Forge) : 832 × 1216 des deux côtés, sans mention ; référence « non renseigné » : **conforme**.
- `6151caf9…` : « Checkpoint : non renseigné » : **conforme**.
- `img (3).png` (importée) : 4800 × 3584 px, « Aucune information de génération… », copie grisée : **conforme**.
- **Copie des paramètres** : texte collé pour `c188de5f…` puis pour `aea028cc…` ; ce dernier contient « Dimensions enregistrées dans les paramètres : 512 × 512 px — différentes des dimensions du fichier » et les mentions « non renseigné » : **copie avec l'avertissement sur les dimensions conforme**.
- **Plein écran (F11) et redimensionnement** : image, panneau et boutons visibles à plusieurs tailles et en plein écran : **conformes**.
- **Aperçu de la page Datasets** : image seule, sans panneau : **conforme**.
- `project.json` du projet d'essai inchangé après les essais (même empreinte SHA-256, dernière écriture le 2026-11-21 à 11:12:32).
- **Non observé à la main** : le **défilement d'un texte très long** (le texte tenait dans le panneau ; couvert par un test automatique) ; l'aperçu de la page Inference (il n'existe qu'après une génération ; couvert par ses tests, appel inchangé).

## 8. Limites connues et réserve R26

**R26** (limite de couverture) est inscrite au registre : défilement d'un texte très long vérifié par les tests seulement ; aperçu d'Inference non vu à la main ; aucune image du projet d'essai ne porte les champs de taille de la Mission 187 (affichage de ces champs vérifié par les tests seulement, en attendant la partie B) ; modules construisant `MainWindow` non lancés. Aucune réserve existante n'est fermée.

**Précision du 2026-12-14** : « modules construisant `MainWindow` non lancés » vaut pour la mission. Le 2026-12-08, 15 des 16 modules dont le texte construit `MainWindow` ont réussi lors de la vérification avant publication (`test_training_artifacts_dialog` non relancé ; `MISSION_192.md` section 16, preuves hors dépôt `campagne_32_modules_20261208`), sur le même code que la version publiée. Cela n'établit pas qu'ils exercent le panneau des paramètres ; R26 reste ouverte.

## 9. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\AUDIT_ET_RAPPORT_IMPACT_M189_EF03_20261201.md` (audit et rapport d'impact) ; `PROCEDURE_MANUELLE_M189_EF03_20261201.md` (procédure et résultats) ; `EVOLUTIONS_FUTURES_TOOLKIT.md` (fiches EF-03 et EF-07) ; script du contrôle sur données réelles dans le scratchpad de session.

## 10. Fichiers du périmètre et statut

Production : `src/ui/generation_parameters_text.py` (nouveau), `src/ui/dialogs/image_preview_dialog.py`, `src/ui/pages/images_page.py`. Tests : `tests/integration/test_generation_parameters_text.py` (nouveau), `tests/integration/test_image_preview_dialog.py`, `tests/integration/test_images_page.py`. Documentation : ce document, `docs/PROJECT_CONTEXT.md`, `CHANGELOG.md`, `docs/archive/` (archivage de l'entrée de la Mission 179). `docs/blueprint/` et `CLAUDE.md` non modifiés. `graphify-out/` laissé intact (aucune mise à jour du graphe lancée ; ses modifications locales préexistantes ne sont pas commitées).

## 11. Archivage documentaire

L'entrée de la Mission 179 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M179-M179.md` et `docs/archive/MANIFEST_M179.json` (octets, empreintes et plage de lignes dans le manifeste et dans `docs/archive/README.md`). L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. `docs/archive/CORRESPONDANCE.md` et les archives et manifestes existants ne sont pas modifiés.

## 12. Suite

Publication seulement sur autorisation explicite, **après** celles des Missions 187 et 188. « Réutiliser ces réglages » (EF-03 étape 3), EF-05, EF-06 et EF-07 restent en attente, sans mission sélectionnée.
