# Mission 187 — Choisir la taille de sortie d'une génération avec une image de référence et enregistrer la taille réellement reçue (EF-04)

> **Clôture (2026-12-14).** La Mission 187 est **close administrativement avec réserves**, sur décision de l'architecte, avec les autres Missions 187 à 192. **Statut courant : publiée le 2026-12-09 (Release `v0.2-mission187`) et close avec réserves** ; il remplace la mention « publiée, non close » de la note du 2026-12-09, conservée telle quelle. Aucune réserve n'est fermée : R1 à R37 restent ouvertes (propres à cette mission : R24) ; suite complète non validée ; diagnostic des coupures non résolu. Cette clôture n'est pas une validation technique complète.

> **Note de régularisation (2026-12-09).** La Mission 187 a été **publiée le 2026-12-09** dans la Release **`v0.2-mission187`**, qui regroupe les Missions 187 à 192 (https://github.com/dominimada-wq/AI-Studio-Toolkit/releases/tag/v0.2-mission187 ; tag annoté, objet `175f65e273f292de06678beacc31c9d18e21d986`, ciblant exactement `5b95ab7270a3bdedb8c3da10e5306c99eb2ce8b6`) ; elle n'a ni tag ni Release distincts. La partie B de la vérification manuelle a été réalisée et validée le 2026-12-08 (section 10). **Statut courant : publiée, non close.** La **clôture administrative reste à décider** ; la publication n'est ni une validation technique complète ni la fermeture d'une réserve. Les statuts ci-dessous (dont « ni publiée ni close », « commits locaux non poussés » et « aucun tag, aucun push, aucune Release n'est décidé ») sont **historiques** : ils sont ceux de leur date de rédaction, indiquée en tête de chacun, et sont conservés tels quels.

> **STATUT (2026-12-08) : Mission 187 implémentée, corrigée et testée automatiquement (992 tests ciblés au 2026-11-30) ; partie A de la vérification manuelle validée le 2026-11-30, partie B (six générations réelles ComfyUI et Forge) réalisée et validée par l'architecte le 2026-12-08 ; neuf commits fonctionnels locaux non poussés ; suite complète non validée ; ni publiée ni close. Réserve R24 maintenue, réduite aux limites de la section 9.** La réussite de ces essais **ne clôt pas le diagnostic des coupures de la machine**, dont la cause reste inexpliquée. **Décision du même jour, après ces essais** : la condition du 2026-12-07 interdisant toute publication avec R24 ouverte est levée ; les Missions 187 à 192 seront publiées par une seule Release ; aucun push, tag ni publication à ce stade. Détail : sections 8 à 10 et 16.
>
> *Statut antérieur, daté et dépassé :* **STATUT (2026-11-30) : Mission 187 implémentée, corrigée et testée automatiquement ; partie A de la vérification manuelle (interface avant génération, sans moteur) validée par l'architecte ; partie B (générations réelles ComfyUI et Forge) reportée et non autorisée ; neuf commits fonctionnels locaux non poussés ; validation ciblée de douze modules (992 tests réussis) ; suite complète non validée ; ni publiée ni close. Réserve R24 maintenue (comportement réel des moteurs non observé).** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé. Détail : sections 4, 7, 10 et 15.
>
> *Statut antérieur, daté et dépassé :* **STATUT (2026-11-23) : Mission 187 implémentée et testée automatiquement (validation ciblée de douze modules : les neuf modules de la mission et, avec la dérogation `MainWindow` accordée par l'architecte, trois modules qui construisent `MainWindow`) ; six commits locaux non poussés ; vérification manuelle par l'architecte en attente, à commencer par ComfyUI en « taille de la référence » ; suite complète non validée ; ni publiée ni close. Réserve R24 inscrite.** Aucun tag, aucun push, aucune Release n'est décidé ni anticipé.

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

## 4. Implémentation (six commits locaux du 2026-11-23, puis trois corrections de texte du 2026-11-30 ; un objectif par commit)

| Commit | Couche | Contenu |
|---|---|---|
| `686ceab60335879df7a4385d2ada1dc57c0ec330` | Domain | `GenerationMetadata` : quatre champs additifs, constantes de modes, lecture défensive. |
| `8ef7d414ee3e2a341866385bfc2309ada3c11d47` | Engines | `output_size_plan.py` (calcul pur : modes, plans, textes) ; `reference_image.py` (lecture de la taille orientée, recadrage pur en mémoire pour Forge, PNG sans balise d'orientation) ; nœud natif `ImageScale` (lanczos, `crop` centre ou désactivé) inséré entre `LoadImage` et `VAEEncode` pour une taille personnalisée ; charge utile Forge (`width`, `height`, `resize_mode` 0 ou 1). Le graphe ComfyUI du mode référence reste identique octet pour octet. |
| `6303877c4da52c3d510f2513e042eabde3c3a3f8` | Manager | `GenerationManager.generate(size_plan=...)` : le plan n'est transmis que s'il existe ; la référence est relue avant tout envoi et refusée si elle a changé, est illisible ou absente ; un plan sans référence est refusé. |
| `f5b93fbf1cfa2c7d51415f80c2172d7f57808848` | UI | Bloc « Taille de sortie » (mode, proportions), ligne « Taille de sortie prévue », avertissements, taille lue dans le fichier reçu, écart prévu/obtenu affiché, image reçue illisible refusée ; `GenerationWorker` transmet le plan. |
| `a4265b4d9d886f1ed5be36ea83ee7f4ca0e65fda` | Tests | Les fixtures de génération contrôlée de trois modules `MainWindow` écrivent une vraie image. |
| `bca5cfc6a3ea49c70614366bed70a442a9ecbc86` | Engines (texte) | La ligne prévue du mode référence nomme le « recadrage au multiple de 8 ». |
| `33d55ed` (2026-11-30) | Engines (texte) | **T1** : un recadrage proportionnel inférieur à 1 % indique les pixels retirés (« retrait d'environ 5 px de la hauteur, moins de 1 % ») au lieu de « 0 % » ; **T2** : deux rapports différents arrondis de la même façon sont affichés avec plus de décimales (« 0,563 → 0,560 »). |
| `7615fa1` (2026-11-30) | UI (texte) | **T3** : un point sépare le détail de l'erreur et la phrase suivante dans le message de référence illisible. |
| `b2ff46b` (2026-11-30) | UI (texte) | **O2** : sans référence, une largeur ou une hauteur non multiple de 8 est annoncée « indisponible » avec la phrase de la règle de refus existante, au lieu d'une taille que « Générer » refuserait. |

Les trois corrections du 2026-11-30 ne changent ni les calculs, ni les tailles produites, ni les règles de refus ; chacune a fait l'objet d'un rapport d'impact hors dépôt validé par l'architecte (section 15).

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

**Ajouts du 2026-11-30 : +6 tests** (`test_output_size_plan` +4 : T1 et T2 ; `test_inference_page` +2 : O2) et une assertion ajoutée au test existant de la référence illisible (T3). Total de la mission : **+140 tests**. Le test O2 « indisponible » et l'assertion T3 ont été exécutés sur l'ancien code : ils y échouent.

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

**Exécutions du 2026-11-30** (mêmes douze modules, un processus par module, autorisation de l'architecte pour les vérifications sans GPU) : avant les corrections, 986 tests réussis (état des commits du 23/11 inchangé) ; après T1 et T2, `test_output_size_plan` 49 et `test_inference_page` 277 réussis ; après T3, `test_inference_page` 277 et les onze autres modules réussis ; **après O2 (état final) : 992 tests réussis** — `test_inference_page` 279, `test_output_size_plan` 49, `test_comfyui_workflows` 65, `test_comfyui_engine` 122, `test_forge_engine` 69, `test_generation_manager` 85, `test_generation_worker` 20, `test_image_roundtrip` 23, `test_workspace_roundtrip` 159, `test_main_window_close_event` 47, `test_main_window_new_project` 47, `test_main_window_rename_project` 27.

**Contrôle sur vrais widgets (2026-11-30, hors dépôt)** : `InferencePage` réelle, plateforme Qt hors écran, vraies images créées dans un dossier temporaire (dont une orientation EXIF 6 et un fichier corrompu), moteurs et `GenerationManager` simulés, aucun envoi : 14 contrôles conformes à l'état final ; `generate()` jamais appelé ; les clics « Générer » n'ont été testés que pour des cas refusés.

**Ce n'est pas une suite complète** : L18 et la suite complète n'ont pas été lancés ; les autres modules construisant `MainWindow` n'ont pas été exécutés.

## 8. Propriétés vérifiées et non vérifiées

- **Vérifié par exécution (tests)** : calcul des tailles et des textes ; recadrage pur de Forge sur de vrais pixels (huit orientations) ; copie sans balise d'orientation ; octets d'origine envoyés tels quels si rien n'est à retirer ; position du nœud de mise à l'échelle avant l'encodage VAE dans le graphe ; graphe du mode référence strictement inchangé ; fichier de référence inchangé (empreinte et date) ; taille enregistrée = taille du fichier reçu ; erreur et conservation du fichier pour une image reçue illisible ; relecture des anciens projets ; aller-retour des quatre champs dans un projet temporaire.
- **Vérifié par lecture du code installé (pas par exécution)** : le recadrage centré du VAE de ComfyUI (facteur 8 pour SD/SDXL) ; l'étirement du mode 0 de Forge ; l'application unique de l'orientation EXIF par les deux moteurs.
- **Vérifié à l'écran par l'architecte (partie A, 2026-11-30)** : l'interface avant génération sur le projet d'essai, sans moteur (section 10).
- **Observé en générations réelles (partie B, 2026-12-08, section 10)** : avec ComfyUI et Forge, taille du fichier produit et taille enregistrée conformes pour les trois réglages ; dans le graphe ComfyUI embarqué, `ImageScale` présent avec le recadrage attendu en taille personnalisée (0.30.0) et absent en taille de la référence (0.22.3).
- **Non vérifié** (jusqu'au 2026-12-08, le comportement réel des deux moteurs ne l'était pas du tout) : la géométrie exacte des pixels retirés ou déformés dans une image produite ; `ImageScale` et le VAE sur d'autres versions que celles de la section 10 ; l'effet d'un autre facteur de compression du VAE ; l'effet du réglage `upscaler_for_img2img` de Forge ; l'équivalence visuelle ou pixel à pixel entre les deux moteurs en taille personnalisée (rééchantillonneurs différents, jamais présentée comme identique).

## 9. Limites connues et réserve R24

**R24** (limite de couverture), **maintenue** au registre et réduite le 2026-12-08 (sa formulation antérieure portait aussi sur le comportement réel des moteurs, observé depuis : section 10) : géométrie exacte du recadrage non observable dans les images produites ; ComfyUI en « taille de la référence » observé sur la version **0.22.3** seulement ; une seule image de référence et un seul checkpoint SDXL ; facteur de compression supposé 8 pour tout autre VAE ; copie téléversée dans le dossier `input` de ComfyUI hors du contrôle des tests ; `upscaler_for_img2img` de Forge non piloté ; seule la première image d'un fichier animé est lue pour la taille ; limites de 64 et 2048 px propres à l'interface ; changements de comportement (références hors de 64–2048 px imposant la taille personnalisée, y compris pour ComfyUI qui n'avait aucune limite ; fin de l'étirement de Forge vers des champs grisés) ; images déjà enregistrées non corrigées. Aucune réserve existante n'est fermée.

**2026-12-08** : l'architecte accepte le classement de ces limites (aucun défaut identifié) et **lève sa condition de publication**. R24 reste ouverte : cela ne signifie ni que toutes les configurations sont validées, ni que les coupures de la machine sont résolues.

## 10. Vérification manuelle (partie A validée le 2026-11-30 ; partie B validée le 2026-12-08)

*Plan initial (2026-11-23)* : procédure hors dépôt `PROCEDURE_MANUELLE_M187_20261123.md`, cas par cas, en commençant par ComfyUI en « taille de la référence ». **Le cas 1 n'a pas abouti** : la demande a été reçue par ComfyUI le 2026-11-23 à 17:24:21, puis la machine s'est arrêtée brutalement à 17:28:15, sans image (incident matériel non élucidé, suivi hors dépôt). Aucun résultat de ce cas n'est consigné.

*Découpage du 2026-11-30* (procédure hors dépôt `PROCEDURE_M187_PARTIE_A_SANS_GENERATION_20261130.md`) :

- **Partie A, sans génération — validée par l'architecte le 2026-11-30.** Toolkit relancé depuis le dépôt, aucun moteur démarré, aucun clic sur « Générer », projet d'essai. Douze étapes, captures transmises pour les onze premières : sans référence ; référence 941 × 1672 (« 936 × 1672 — référence 941 × 1672, recadrage au multiple de 8 : 5 px retirés en largeur (2 à gauche, 3 à droite), sans rééchantillonnage. ») ; taille personnalisée 832 × 1216 en « Recadrer au centre » puis « Étirer » ; 936 × 1672 « Étirer » (« rapport 0,563 → 0,560 », T2) ; 944 × 1672 « Recadrer au centre » (« retrait d'environ 5 px de la hauteur, moins de 1 % », T1) ; largeur 941 (« indisponible ») ; retour au mode référence ; référence 4800 × 3584 (taille personnalisée imposée, avertissement 2048 px et VRAM) ; référence déjà multiple de 8 ; retrait de la référence ; mise en page lisible, rien de coupé ni de superposé. **Toutes conformes.** Observation O2 relevée à l'étape 11, corrigée (`b2ff46b`), puis **revérifiée visuellement par l'architecte** : sans référence, 941 × 1672 affiche le message « indisponible » attendu, entièrement. Contrôles en lecture seule après l'essai : `project.json` du projet d'essai non modifié, référence inchangée (même SHA-256), aucun fichier ajouté. Le message de référence illisible (T3) n'a pas été affiché à l'écran : il est couvert par les tests et le contrôle sur vrais widgets.
- **Partie B, avec génération — reportée le 2026-11-30, non autorisée à cette date.** Six essais prévus, chacun soumis à une décision séparée : ComfyUI en taille de la référence, personnalisée « Recadrer au centre », personnalisée « Étirer », puis les trois mêmes avec Forge (point clé : 936 × 1672 au lieu de 512 × 512 étiré). Chaque essai sous charge sera précédé de la surveillance prévue par `CLAUDE.md` (enregistreur de diagnostic et, si utile, HWiNFO, vérifiés avant le lancement).

*Tentative du 2026-12-03* : essai ComfyUI 0.30.0 en « taille de la référence » ; **coupure brutale de la machine pendant la génération**, aucune image, projet d'essai inchangé. Incident matériel non élucidé, suivi hors dépôt.

*Partie B réalisée et validée par l'architecte le 2026-12-08.* Six générations lancées une à une par l'architecte, enregistreur de diagnostic et HWiNFO vérifiés avant chacune ; Toolkit à l'état du dépôt de ce jour (Missions 187 à 192 présentes) ; référence 941 × 1672, checkpoint Juggernaut-XL v9, 20 steps, CFG 5, seed fixe, force 0,75, sans LoRA.

| Essai (ordre) | Moteur et version | Réglage | Taille attendue et obtenue |
|---|---|---|---|
| 3 | ComfyUI 0.30.0 (Comfy Desktop) | personnalisée, « Étirer » | 512 × 512 |
| 2 | ComfyUI 0.30.0 (Comfy Desktop) | personnalisée, « Recadrer au centre » | 832 × 1216 |
| 1 | ComfyUI **0.22.3** (lancé par Settings « Démarrer ») | taille de la référence | 936 × 1672 |
| 6 | Forge `f2.0.1v1.10.1-previous-669-gdfdcbab6` | personnalisée, « Étirer » | 512 × 512 |
| 5 | Forge, même version | personnalisée, « Recadrer au centre » | 832 × 1216 |
| 4 | Forge, même version | taille de la référence | 936 × 1672 |

- **Ce que les essais démontrent** : pour chacun, taille réelle du fichier conforme ; `width`/`height`, `requested_*`, `size_mode` et `aspect_mode` conformes à la section 5 ; paramètres retrouvés dans le PNG ; données, fichiers et référence préexistants inchangés ; **point clé : Forge produit 936 × 1672 en « taille de la référence »**.
- **Ce qu'ils ne démontrent pas** : les limites de la section 9 ; la qualité des images n'était pas un critère. **L'absence de coupure pendant ces six générations n'établit pas que la cause des coupures a disparu** : elle reste inexpliquée.
- **Observations sans effet sur les résultats, non corrigées** : le sélecteur LoRA n'est pas verrouillé pendant une génération (les paramètres enregistrés viennent de la demande figée au lancement) ; le panneau d'aperçu nomme « Force de la référence » le réglage appelé « Force de transformation » dans Inference et affiche l'identifiant du rôle (`pose_composition`).

## 11. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\RAPPORT_IMPACT_M187_EF04_20261123.md` (rapport d'impact complété) ; `PROCEDURE_MANUELLE_M187_20261123.md` ; `PROCEDURE_M187_PARTIE_A_SANS_GENERATION_20261130.md` (procédure, résultats et observations de la partie A) ; `RAPPORT_IMPACT_M187_TEXTES_20261130.md` (T1 à T3) et `RAPPORT_IMPACT_M187_O2_20261130.md` (O2), validés ; script et sorties du contrôle sur vrais widgets du 2026-11-30 ; scripts de mesure et journaux du scratchpad de session (mesures avant/après des trois modules `MainWindow`, contrôle de sensibilité EXIF, relevé en lecture seule des métadonnées). Partie B : scripts de contrôle et relevés avant essai (dossiers `M187B_essai*` des notes) ; données, empreintes et bilans dans `outils_diagnostic\enregistreur_v3\generations_observees\` (`M187B_essai1_20261203` pour la coupure ; `M187B_essai1_reprise_20261208` à `M187B_essai6_20261208` ; `BILAN_M187_PARTIE_B_20261208.md`).

## 12. Fichiers du périmètre et statut

Production : `src/domain/generation_metadata.py`, `src/engines/output_size_plan.py` (nouveau), `src/engines/reference_image.py` (nouveau), `src/engines/workflows/comfyui_workflows.py`, `src/engines/comfyui_engine.py`, `src/engines/forge_engine.py`, `src/managers/generation_manager.py`, `src/ui/generation_worker.py`, `src/ui/pages/inference_page.py`. Tests : `tests/integration/test_output_size_plan.py` (nouveau) et onze modules existants modifiés (les huit autres de la mission et les trois modules `MainWindow`). Documentation : ce document, `docs/PROJECT_CONTEXT.md`, `CHANGELOG.md`, `docs/archive/` (archivage de M177). `docs/blueprint/` non modifié. `CLAUDE.md` n'appartient pas au périmètre de la mission ; il a reçu le 2026-11-30, par un commit séparé (`b61f0cc`) autorisé par l'architecte, une règle permanente de surveillance avant tout test sous charge. `graphify-out/` laissé intact (aucune mise à jour du graphe lancée ; ses modifications locales préexistantes ne sont pas commitées).

## 13. Archivage documentaire

L'entrée de la Mission 177 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M177-M177.md` (12317 octets, SHA-256 `2d905841cec896087cfef909cf09d1feee53de5e032cbac51ab9ab67130289c0` ; entrée seule : 10785 octets, SHA-256 `77ca3a159b45b40159ed3882b2133cf24d24823d91a3ec5f667c768f02d2316d`, lignes 415 à 431 du `CHANGELOG.md` au commit de base `bca5cfc6a3ea49c70614366bed70a442a9ecbc86`) et `docs/archive/MANIFEST_M177.json`. L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés. **`docs/archive/CORRESPONDANCE.md` n'est pas modifié** : la règle de maintenance de `PROJECT_CONTEXT.md` le range parmi les manifestes de référence qui ne se modifient jamais ; l'archivage est consigné dans le README d'archive, comme pour M174 à M176. Les archives et manifestes existants sont inchangés.

## 14. Suite

*(Texte du 2026-11-23, dépassé pour la partie A.)* Validation manuelle par l'architecte (section 10), puis, sur décision séparée, clôture documentaire des résultats ; publication (audit pré-push, tag, push, Release) seulement sur autorisation explicite. EF-02, EF-03 (affichage et réutilisation des paramètres, qui pourra lire `size_mode`, `aspect_mode` et `requested_*`) et EF-05 restent en attente, sans mission sélectionnée.

## 15. Séance du 2026-11-30 : corrections et partie A

- **Décisions de l'architecte** : reprendre la Mission 187 sans GPU ; scinder la vérification manuelle en partie A (sans génération) et partie B (avec génération, reportée) ; valider le périmètre des corrections T1 à T3 (« conserver les calculs, dimensions produites et règles de refus actuels »), puis celui de O2 ; autoriser les commits correspondants, le commit séparé de la règle de `CLAUDE.md` et ce commit documentaire ; aucun push, aucune publication, aucune génération.
- **Défauts trouvés** pendant le contrôle sur vrais widgets (T1 « retrait de 0 % » alors que des pixels sont retirés ; T2 « rapport 0,56 → 0,56 » pour deux rapports différents ; T3 ponctuation manquante) et pendant la partie A manuelle (O2 : ligne sans référence annonçant une taille que « Générer » refuse). Aucun défaut de calcul ni de comportement n'a été trouvé.
- **Observation non corrigée, cohérente** (O1) : quand une référence trop grande impose la taille personnalisée, celle-ci reprend les valeurs en cours des champs ; si elles ne sont pas multiples de 8, la ligne affiche « indisponible » et la génération serait refusée.
- **Incident de manipulation** : pendant le contrôle de sensibilité du test O2 (ancien code remis temporairement en place), la première recopie du fichier corrigé a été refusée par Windows (« Permission denied ») ; la seconde a réussi et le diff a été vérifié (seule la correction O2) avant les tests et le commit.
- **Non fait** : partie B ; suite complète ; L18 ; mise à jour de `CHANGELOG.md` (son entrée de la Mission 187, datée du 2026-11-23, sera actualisée à la clôture de la mission) ; `graphify update`.

## 16. Séance du 2026-12-08 : partie B

- **Décisions de l'architecte** : six essais dans l'ordre 3, 2, 1, 6, 5, 4, un accord avant chacun, enchaînés sans redémarrage pour observer la tenue en usage normal ; les six validés ; maintien de R24 (reformulée) et de R26 ; mise à jour documentaire.
- **Aucun code modifié, aucun test automatisé relancé.**
- **Reste à décider** : clôture et publication, dans l'ordre 187 → 192, sur autorisation explicite ; suite complète toujours non validée.

## 17. Séance du 2026-12-14 : clôture avec réserves

- **Décision de l'architecte** : clôture administrative avec réserves des Missions 187 à 192 ; R1 à R37 restent ouvertes.
- **Release** : publication de `v0.2-mission187` confirmée.
- **Série complémentaire avec le LoRA training 04 (hors mission)** : dix essais les 2026-12-09 et 2026-12-10 (neuf avec le LoRA, un témoin sans LoRA), sans coupure, réussis et validés par l'architecte le 2026-12-14. Les mentions antérieures d'une série à autoriser sont dépassées ; aucun essai n'est à reproposer.
- **R24** : l'essai C-L3 (ComfyUI 0.30.0 lancé à la main, 936 × 1672, « Taille de la référence », LoRA training 04 à 1,0) a réussi une fois. La réserve **reste ouverte** : une seule réussite, une seule image de référence et un seul checkpoint.
- **F-L3** : le trou d'enregistrement de 5,1 s du collecteur GPU vient, selon l'architecte, de l'échec d'une mise à jour logicielle (les journaux relus ne l'avaient pas établi). Il est exclu de l'évaluation ; aucun nouvel essai.
- **Diagnostic des coupures** : non résolu ; ces réussites n'en établissent pas la cause.
- **Aucun code modifié, aucun test ni moteur lancé.** Preuves hors dépôt : dossiers `V2_*` de `outils_diagnostic\enregistreur_v3\generations_observees\`, chacun avec son bilan.
