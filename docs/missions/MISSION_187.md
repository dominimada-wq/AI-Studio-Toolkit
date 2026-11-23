# Mission 187 — Choisir la taille de sortie d'une génération avec une image de référence et enregistrer la taille réellement reçue (EF-04)

> **STATUT (2026-11-23) : Mission 187 implémentée et testée automatiquement (validation ciblée de douze modules : les neuf modules de la mission et, avec la dérogation `MainWindow` accordée par l'architecte, trois modules qui construisent `MainWindow`) ; six commits locaux non poussés ; vérification manuelle par l'architecte en attente, à commencer par ComfyUI en « taille de la référence » ; suite complète non validée ; ni publiée ni close. Réserve R24 inscrite.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé.

## 1. Objectif et limites

Avec une image de référence, la taille de sortie n'était pas choisissable et n'était pas toujours celle qu'on croyait (section 3). Cette mission (EF-04) permet de la choisir, l'affiche **avant** la génération (« Taille de sortie prévue ») et enregistre, à la place de la valeur demandée, **la taille lue dans l'image reçue**.

Fonctionnement :

- **« Taille de la référence »** (défaut) : la sortie a la taille de la référence **après son orientation EXIF**, avec un **recadrage au multiple de 8** : 0 à 7 pixels sont retirés de chaque côté (la moitié, arrondie vers le bas, du reste côté haut/gauche ; le reste côté bas/droite). C'est un **recadrage**, jamais un redimensionnement ni un arrondi : les pixels conservés ne sont pas rééchantillonnés. Exemple : 941 × 1672 donne 936 × 1672 en retirant 5 colonnes (2 à gauche, 3 à droite).
- **« Taille personnalisée »** : largeur et hauteur choisies (multiples de 8, de 64 à 2048 px), avec « Recadrer au centre » (défaut ; recadrage aux proportions demandées puis mise à l'échelle) ou « Étirer » lorsque les proportions diffèrent. Les marges avec remplissage sont hors périmètre.
- **Limites de l'interface** : une référence de moins de 64 px ou de plus de 2048 px sur un côté impose la taille personnalisée, avec un avertissement. 2048 px est une limite de l'interface, **pas une garantie** qu'une taille inférieure tienne dans la mémoire vidéo ; aucune référence n'est jamais redimensionnée en silence. Une petite référence lisible reste utilisable en taille personnalisée, avec l'adaptation annoncée (« agrandie ×… »).
- **Référence illisible** : erreur claire, génération impossible ; aucun choix de taille n'y change rien.
- **Image reçue illisible** : erreur (avec le chemin du fichier), rien n'est enregistré, l'acceptation est impossible, le fichier reçu est conservé tel quel pour diagnostic. Aucun enregistrement à 0 × 0.
- **Fichier de référence original** : jamais modifié (lu seulement ; ComfyUI reçoit une copie, Forge reçoit des octets en mémoire).

Hors périmètre (explicitement non implémenté) : marges avec remplissage ; mémorisation du choix entre deux lancements de l'application (`ApplicationSettings`) ; affichage, copie et réutilisation des paramètres d'une image (EF-03) ; correction rétroactive des images ou des métadonnées existantes ; plusieurs références ; autres VAE ou architectures.

## 2. Décisions de l'architecte (2026-11-23)

Rapport d'impact présenté et complété, puis validation : **D-A** recadrage pur en mémoire pour Forge, sans rééchantillonnage en mode « taille de la référence », fichier original préservé ; **D-B** quatre champs additifs de métadonnées (`size_mode`, `aspect_mode`, `requested_width`, `requested_height`) avec lecture compatible des anciens projets ; **D-C** changements de comportement acceptés (dimensions personnalisées avec référence ; limites de l'interface) ; **D-D** archivage de l'entrée M177 en principe, périmètre et contrôles présentés puis validés. Corrections demandées : une référence illisible empêche la génération (la taille personnalisée ne la résout pas) ; une sortie reçue illisible n'est pas une génération réussie et n'est jamais enregistrée à 0 × 0. L'orientation EXIF est appliquée **une seule fois**. Dans les explications destinées à l'utilisateur, le mode référence est un « **recadrage au multiple de 8** », jamais un redimensionnement. Autorisations de tests : les neuf modules de la mission, puis, avec dérogation `MainWindow`, trois modules supplémentaires ; L18 et la suite complète exclus.

## 3. Constat initial (lecture du code installé de ComfyUI et de Forge, et mesures en lecture seule)

- **ComfyUI avec référence** : le graphe `LoadImage → VAEEncode` ne reçoit aucune taille ; l'encodeur du VAE **recadre** l'image autour du centre au multiple de 8 (`vae_encode_crop_pixels` : décalage `reste // facteur`). 941 → 936 retire 5 colonnes (2 puis 3) ; ce n'est pas un arrondi ni un redimensionnement (la fiche EF-04 disait « arrondie » : à rectifier).
- **Forge avec référence** : la page envoyait toujours `width`/`height` des champs, sans `resize_mode` ; Forge applique alors son mode 0 : la référence est **étirée** à `width × height` (les champs grisés gardaient leur dernière valeur, 512 × 512 par défaut). Déduit du code ; l'étirement n'a pas été constaté visuellement.
- **Orientation EXIF** : ComfyUI (`LoadImage`) et Forge (décodage de l'API) l'appliquent tous deux, une fois.
- **Métadonnées** (11 images du projet d'essai, en-têtes PNG lus en lecture seule) : les trois images ComfyUI avec référence 941 × 1672 enregistraient 512 × 512 pour des fichiers de 936 × 1672 ; Forge enregistrait la valeur envoyée, cohérente avec le fichier mais obtenue en étirant la référence ; sans référence, enregistré et réel concordaient. Ces images ne sont pas corrigées.

## 4. Implémentation (six commits locaux, un par objectif)

| Commit | Couche | Contenu |
|---|---|---|
| `686ceab60335879df7a4385d2ada1dc57c0ec330` | Domain | `GenerationMetadata` : quatre champs additifs, constantes de modes, lecture défensive. |
| `8ef7d414ee3e2a341866385bfc2309ada3c11d47` | Engines | `output_size_plan.py` (calcul pur : modes, plans, textes) ; `reference_image.py` (lecture de la taille orientée, recadrage pur en mémoire pour Forge, PNG sans balise d'orientation) ; nœud natif `ImageScale` (lanczos, `crop` centre ou désactivé) inséré entre `LoadImage` et `VAEEncode` pour une taille personnalisée ; charge utile Forge (`width`, `height`, `resize_mode` 0 ou 1). Le graphe ComfyUI du mode référence reste identique octet pour octet. |
| `6303877c4da52c3d510f2513e042eabde3c3a3f8` | Manager | `GenerationManager.generate(size_plan=...)` : le plan n'est transmis que s'il existe ; la référence est relue avant tout envoi et refusée si elle a changé, est illisible ou absente ; un plan sans référence est refusé. |
| `f5b93fbf1cfa2c7d51415f80c2172d7f57808848` | UI | Bloc « Taille de sortie » (mode, proportions), ligne « Taille de sortie prévue », avertissements, taille lue dans le fichier reçu, écart prévu/obtenu affiché, image reçue illisible refusée ; `GenerationWorker` transmet le plan. |
| `a4265b4d9d886f1ed5be36ea83ee7f4ca0e65fda` | Tests | Les fixtures de génération contrôlée de trois modules `MainWindow` écrivent une vraie image. |
| `bca5cfc6a3ea49c70614366bed70a442a9ecbc86` | Engines (texte) | La ligne prévue du mode référence nomme le « recadrage au multiple de 8 ». |

## 5. Valeurs des quatre champs de métadonnées

| Cas | `size_mode` | `aspect_mode` | `requested_width` / `requested_height` | `width` / `height` |
|---|---|---|---|---|
| Sans référence | `""` | `""` | valeurs des champs Largeur/Hauteur | taille du fichier reçu |
| Référence, « taille de la référence » | `"reference"` | `""` (aucun choix de proportions n'y est appliqué) | taille de la référence recadrée au multiple de 8 | taille du fichier reçu |
| Référence, « taille personnalisée » | `"custom"` | `"crop"` ou `"stretch"` | taille personnalisée | taille du fichier reçu |
| Images antérieures | `""` | `""` | 0 (« non enregistré ») | inchangés : aucune migration, aucune correction |

Une valeur inconnue ou mal typée dans un `project.json` modifié à la main est relue comme `""` ou 0. `width`/`height` valent toujours la taille **lue dans le fichier reçu** (0 = inconnue, jamais un chiffre inventé). Ces champs **conservent les choix de taille** ; ils ne garantissent pas à eux seuls un rejeu complet à l'identique (le fichier de référence, le checkpoint et le LoRA ne sont pas revalidés).

## 6. Tests

**+134 tests nouveaux** (décomptes statiques avant, confirmés par les exécutions après) : `test_output_size_plan` 45 (nouveau module : calcul pur, textes, et lecture/recadrage de vraies images avec les huit orientations EXIF dont les quatre miroirs, comparés pixel à pixel à une table écrite d'après la spécification EXIF, sans s'appuyer sur Pillow lui-même) ; `test_comfyui_workflows` +11 ; `test_comfyui_engine` +5 ; `test_forge_engine` +11 ; `test_generation_manager` +11 ; `test_generation_worker` +3 ; `test_image_roundtrip` +8 ; `test_workspace_roundtrip` +2 ; `test_inference_page` +38.

**Tests existants modifiés** (relus un par un, pas remplacés mécaniquement) : les fixtures de génération de `test_inference_page` écrivent de vraies images et un faux moteur recrée le fichier à la demande ; quatre appels exacts de `generate()` avec référence portent le plan attendu ; le test qui acceptait une image reçue illisible est remplacé par son contraire (erreur, rien d'en attente, bouton Accepter inactif) ; un test d'erreur rapide écrit désormais un vrai fichier ; les aides de sélection de référence créent une vraie image. Un contrôle de sensibilité (scratchpad, hors dépôt) a montré que les tests d'orientation échouent bien si l'orientation n'est pas appliquée ou l'est de façon inversée.

## 7. Validation automatique ciblée : ce qui a été exécuté

Exécutions du 2026-11-23, sur autorisation de l'architecte (neuf modules, puis trois modules avec dérogation `MainWindow`). **Aucune mesure n'a été exécutée avant la modification pour les neuf modules** : les décomptes « avant » sont des dénombrements statiques de `def test_` (731), cohérents avec les totaux obtenus, et ne sont pas une exécution.

| Module | Tests réussis |
|---|---|
| `test_output_size_plan` (nouveau) | 45 |
| `test_comfyui_workflows` | 65 |
| `test_comfyui_engine` | 122 |
| `test_forge_engine` | 69 |
| `test_generation_manager` | 85 |
| `test_generation_worker` | 20 |
| `test_image_roundtrip` | 23 |
| `test_workspace_roundtrip` | 159 |
| `test_inference_page` | 277 |
| **Total des neuf modules** | **865, tous réussis** |

Trois modules supplémentaires (dérogation `MainWindow`, mesurés **avant et après** la correction des fixtures, l'état d'origine étant celui du commit précédent exécuté depuis une copie hors dépôt) :

| Module | Avant (état d'origine) | Après |
|---|---|---|
| `test_main_window_close_event` | 47 tests, **6 échecs signalés (4 tests distincts)** : le résultat reçu, octets quelconques, ouvre désormais le dialogue d'erreur | 47 réussis |
| `test_main_window_new_project` | 47 réussis | 47 réussis |
| `test_main_window_rename_project` | 27 tests, **6 échecs signalés (4 tests distincts)** | 27 réussis |

La correction des fixtures de `test_main_window_new_project` n'était pas nécessaire pour que ce module réussisse ; elle rend la fixture conforme à un résultat de génération réussie. Les assertions sur la fermeture, la création et le renommage du projet sont inchangées et aucun dialogue d'erreur n'est masqué.

Après la reformulation du texte de la ligne prévue : `test_output_size_plan` (45) et la classe `InferencePageOutputSizeTest` (38 tests) relancés, réussis ; les neuf modules n'ont pas été relancés en entier pour cette modification de texte.

Deux exécutions de `test_inference_page` ont dépassé leur délai pendant la mise au point (dialogue modal sur un résultat dont le fichier n'existait plus) ; les processus de test en cause ont été arrêtés après vérification de leur ligne de commande, sans toucher aux processus Forge et Toolkit de l'architecte.

**Ce n'est pas une suite complète** : L18 et la suite complète n'ont pas été lancés ; les autres modules construisant `MainWindow` n'ont pas été exécutés.

## 8. Propriétés vérifiées et non vérifiées

- **Vérifié par exécution (tests)** : calcul des tailles et des textes ; recadrage pur de Forge sur de vrais pixels (huit orientations) ; copie sans balise d'orientation ; octets d'origine envoyés tels quels si rien n'est à retirer ; position du nœud de mise à l'échelle avant l'encodage VAE dans le graphe ; graphe du mode référence strictement inchangé ; fichier de référence inchangé (empreinte et date) ; taille enregistrée = taille du fichier reçu ; erreur et conservation du fichier pour une image reçue illisible ; relecture des anciens projets ; aller-retour des quatre champs dans un projet temporaire.
- **Vérifié par lecture du code installé (pas par exécution)** : le recadrage centré du VAE de ComfyUI (facteur 8 pour SD/SDXL) ; l'étirement du mode 0 de Forge ; l'application unique de l'orientation EXIF par les deux moteurs.
- **Non vérifié** : le comportement réel de `ImageScale`, du VAE de ComfyUI et du redimensionnement de Forge (aucune génération lancée) ; l'effet d'un autre facteur de compression du VAE ; l'effet du réglage `upscaler_for_img2img` de Forge ; l'équivalence visuelle ou pixel à pixel entre les deux moteurs en taille personnalisée (rééchantillonneurs différents, jamais présentée comme identique).

## 9. Limites connues et réserve R24

**R24** (limite de couverture) est inscrite au registre : comportement réel de ComfyUI et de Forge non observé (validation manuelle en attente) ; facteur de compression supposé 8 ; copie téléversée dans le dossier `input` de ComfyUI hors du contrôle des tests ; `upscaler_for_img2img` de Forge non piloté ; seule la première image d'un fichier animé est lue pour la taille ; limites de 64 et 2048 px propres à l'interface ; changements de comportement (références hors de 64–2048 px imposant la taille personnalisée, y compris pour ComfyUI qui n'avait aucune limite ; fin de l'étirement de Forge vers des champs grisés) ; images déjà enregistrées non corrigées. Aucune réserve existante n'est fermée.

## 10. Vérification manuelle (en attente, réalisée par l'architecte)

Procédure courte hors dépôt (`J:\Projets\Notes-AI-Studio-Toolkit\PROCEDURE_MANUELLE_M187_20261123.md`), cas par cas, en commençant par **ComfyUI en « taille de la référence »** avec la référence 941 × 1672 du projet d'essai. Attendu : ligne prévue « 936 × 1672 … recadrage au multiple de 8 : 5 px retirés en largeur (2 à gauche, 3 à droite), sans rééchantillonnage », image obtenue 936 × 1672, métadonnées `size_mode = reference`, empreinte et date de la référence inchangées. Les cas limites déjà couverts par des tests automatisés n'exigent pas de générations supplémentaires. Les résultats seront consignés ici par un commit documentaire ultérieur ; **ils ne le sont pas à ce jour**.

## 11. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\RAPPORT_IMPACT_M187_EF04_20261123.md` (rapport d'impact complété) ; `PROCEDURE_MANUELLE_M187_20261123.md` ; scripts de mesure et journaux du scratchpad de session (mesures avant/après des trois modules `MainWindow`, contrôle de sensibilité EXIF, relevé en lecture seule des métadonnées).

## 12. Fichiers du périmètre et statut

Production : `src/domain/generation_metadata.py`, `src/engines/output_size_plan.py` (nouveau), `src/engines/reference_image.py` (nouveau), `src/engines/workflows/comfyui_workflows.py`, `src/engines/comfyui_engine.py`, `src/engines/forge_engine.py`, `src/managers/generation_manager.py`, `src/ui/generation_worker.py`, `src/ui/pages/inference_page.py`. Tests : `tests/integration/test_output_size_plan.py` (nouveau) et onze modules existants modifiés (les huit autres de la mission et les trois modules `MainWindow`). Documentation : ce document, `docs/PROJECT_CONTEXT.md`, `CHANGELOG.md`, `docs/archive/` (archivage de M177). `docs/blueprint/` et `CLAUDE.md` non modifiés. `graphify-out/` laissé intact (aucune mise à jour du graphe lancée).

## 13. Archivage documentaire

L'entrée de la Mission 177 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M177-M177.md` (12317 octets, SHA-256 `2d905841cec896087cfef909cf09d1feee53de5e032cbac51ab9ab67130289c0` ; entrée seule : 10785 octets, SHA-256 `77ca3a159b45b40159ed3882b2133cf24d24823d91a3ec5f667c768f02d2316d`, lignes 415 à 431 du `CHANGELOG.md` au commit de base `bca5cfc6a3ea49c70614366bed70a442a9ecbc86`) et `docs/archive/MANIFEST_M177.json`. L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. **`docs/archive/CORRESPONDANCE.md` n'est pas modifié** : la règle de maintenance de `PROJECT_CONTEXT.md` le range parmi les manifestes de référence qui ne se modifient jamais ; l'archivage est consigné dans le README d'archive, comme pour M174 à M176. Les archives et manifestes existants sont inchangés.

## 14. Suite

Validation manuelle par l'architecte (section 10), puis, sur décision séparée, clôture documentaire des résultats ; publication (audit pré-push, tag, push, Release) seulement sur autorisation explicite. EF-02, EF-03 (affichage et réutilisation des paramètres, qui pourra lire `size_mode`, `aspect_mode` et `requested_*`) et EF-05 restent en attente, sans mission sélectionnée.
