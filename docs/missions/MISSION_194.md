# Mission 194 — Distinguer un délai dépassé d'une connexion impossible dans le client ComfyUI (réserve R20)

> **STATUT (2026-12-15) : Mission 194 réalisée et vérifiée localement ; un commit fonctionnel local, non poussé ; documentation commitée ; suite complète non validée ; ni publiée ni close. La réserve R20 est fermée par cette mission, sur la base de délais simulés et de la revue du code ; R21 et R22 restent ouvertes.** Aucun moteur, aucune génération ni aucun test de la suite complète n'ont été lancés.

## 1. Objet

R20 (registre de `docs/PROJECT_CONTEXT.md`, issue de la Mission 184) : `ComfyUIEngine` regroupait `URLError` et `OSError` sous « ComfyUI server unreachable at … : timed out » lorsque le délai d'une requête était dépassé. Un délai dépassé ne prouve ni que le serveur est injoignable, ni que son travail s'est arrêté : une génération peut continuer. Le même défaut avait été corrigé pour Forge seulement (Mission 184, décision de l'architecte). Cette mission applique à ComfyUI la même distinction, sans autre changement.

## 2. Décisions de l'architecte

- **R20 retenue comme Mission 194** (2026-12-15) ; rapport d'impact validé le même jour, avec :
  - **D1** : `_is_timeout` copié localement dans `ComfyUIEngine` (même pratique que Forge et Ollama ; aucun module commun, aucun couplage entre moteurs) ;
  - **D2** : R20 fermée après réussite des tests ciblés et revue du diff, **sur preuve simulée** ;
  - **D3** : test de l'étiquette du test de connexion dans `test_settings_page.py` ;
  - **D4** : `test_main_window_comfyui_settings` autorisé dans l'environnement isolé, à condition qu'il ne démarre aucun moteur et ne contacte aucun serveur ComfyUI.
- **Revue du code favorable**, avec une demande de complément avant le commit : un cas où `urlopen` réussit mais où `response.read()` lève `TimeoutError`, pour `_request_json` et `download_output` (section 6).
- `test_comfyui_lifecycle_manager` peut rester non exécuté (section 8).
- Commit fonctionnel autorisé en local, sans push, tag ni Release ; documentation dans un commit séparé ; `graphify-out/` exclu.

## 3. Constat par lecture (avant modification)

Deux endroits de `src/engines/comfyui_engine.py` regroupaient les erreurs :

| Point | Requêtes concernées |
|---|---|
| `_request_json` | `submit` (`POST /prompt`), chaque interrogation de `wait_for_result` (`GET /history/<id>`), `upload_image` (`POST /upload/image`), `list_checkpoints`, `list_loras`, `list_samplers`, `list_schedulers` (`GET /object_info/…`), `check_connection` |
| `download_output` | `GET /view?filename=…` |

Aucun consommateur de `src/` ne lit le texte de l'erreur : `GenerationManager`, `comfyui_lifecycle_manager`, `comfyui_readiness_worker` et `settings_page` interceptent la **classe** `ComfyUIEngineError`. Seule l'étiquette du test de connexion de Paramètres (`settings_page.py`, délai de 5 s) affiche le texte tel quel.

## 4. Modification

Un seul fichier de production, `src/engines/comfyui_engine.py` (+31 lignes) :

- `_is_timeout(error)` (méthode statique privée) : **délai dépassé** si l'erreur est une `TimeoutError` (`socket.timeout` en est un alias depuis Python 3.10), ou une `URLError` dont l'attribut `reason` est lui-même une `TimeoutError`. Décision **par le type**, sans lire aucun texte et sans récursion : une `URLError` dont la raison est la simple chaîne « timed out » n'est pas un délai.
- `_timeout_message(secondes, cible)` : message commun.
- Une branche « délai » dans chacun des deux blocs `except (URLError, OSError)`. `HTTPError` reste traitée avant (c'est une sous-classe d'`URLError`).
- **Messages** :
  - requêtes JSON (cible = `request.selector`) : `ComfyUI did not respond within {N:g} s for {chemin} (request timed out). The Toolkit abandoned this request; whether ComfyUI is still processing it is unknown.`
  - téléchargement : `… for /view ({filename}) …`, même suite.
- **Inchangés** : « ComfyUI server unreachable at {base_url}: {error} » pour toute autre erreur réseau ; messages HTTP ; URL invalide ; JSON invalide ; plafond « Timed out waiting for ComfyUI result for prompt … » ; classe d'exception (pas de sous-classe) ; délai de 600 s ; **aucune relance automatique**. Aucun changement de Domain, de Manager, de stockage ni d'UI.

**Cas vérifiés dans la bibliothèque standard installée (Python 3.11.9)** : dans `do_open`, une erreur d'envoi ou de connexion est enveloppée dans `URLError` ; l'attente de la réponse et la lecture du corps laissent passer la `TimeoutError` brute. Le code Windows 10060 donne une `TimeoutError` ; 10061, 10054 et 10053 donnent des erreurs de connexion qui n'en sont pas, et 11001 une simple `OSError`.

**Limite assumée, identique à Forge** : un délai pendant la connexion et un délai pendant l'attente de la réponse reçoivent le même message.

## 5. Effet visible

Au test de connexion de Paramètres, un ComfyUI qui ne répond pas dans les 5 s affiche « ComfyUI did not respond within 5 s for /object_info/CheckpointLoaderSimple … » au lieu de « ComfyUI server unreachable … : timed out ». Pendant une génération, un délai de 600 s ne se lit plus comme un plantage de ComfyUI. Un refus de connexion garde « server unreachable ».

## 6. Validation automatique

**12 méthodes de test créées** : dix dans `test_comfyui_engine` (classe `ComfyUIEngineTimeoutReportTest`) et deux dans `test_settings_page`. Aucune assertion existante n'est modifiée ni retirée.

- Message exact pour quatre formes de délai (`TimeoutError`, `socket.timeout`, `URLError` enveloppant une `TimeoutError`, `TimeoutError` Windows 10060) sur les huit requêtes JSON et sur le téléchargement ; exception chaînée ; une seule requête ; aucun fichier écrit après un délai de téléchargement.
- **Complément demandé par la revue** : `urlopen` réussit mais `response.read()` lève `TimeoutError` (trois formes ; celle qui enveloppe une `URLError` est exclue, `urllib` ne l'utilise qu'à la connexion ou à l'envoi) : `_request_json` (huit requêtes) et `download_output` ; message exact, exception chaînée, une seule lecture, réponse fermée, dossier de sortie vide.
- Délai nommé selon l'appel (5 s, 0,5 s) ou l'instance (120 s, 600 s) ; message qui n'affirme ni « injoignable » ni « arrêté ».
- Huit erreurs qui ne sont pas des délais (dont `URLError` à raison en chaîne et `URLError` imbriquée), sur les deux points : message « unreachable » exact, inchangé.
- Erreurs HTTP 408, 500 et 504 : messages HTTP inchangés, jamais « did not respond ».
- JSON invalide, plafond d'attente (message identique), URL invalide : inchangés ; la règle lit le type, jamais le texte.
- `test_settings_page` : avec le vrai moteur (seul `urlopen` simulé), l'étiquette montre « did not respond within 5 s for /object_info/CheckpointLoaderSimple » pour un délai et « ComfyUI server unreachable at … » pour un refus.

**Exécution** (2026-12-15, sur autorisation, **un processus par module**, dossiers utilisateur et réglages redirigés, Qt hors écran, réseau, programmes externes et ouverture de fichiers refusés, empreinte des deux fichiers de réglages réels relevée avant et après : inchangée) :

| Module | Avant | Après |
|---|---|---|
| `test_comfyui_engine` | 122 | **132** réussis |
| `test_settings_page` | 99 | **101** réussis |
| `test_generation_manager` | 85 | 85 réussis |
| `test_comfyui_readiness_worker` | 23 | 23 réussis |
| `test_main_window_comfyui_settings` (construit `MainWindow`) | 6 | 6 réussis |
| `test_comfyui_download_local_name` | 32, 1 erreur | 32, la même erreur |
| `test_diagnostic_protocol_errors` | 61, 6 erreurs | 61, les mêmes erreurs |

Les modules sans erreur n'ont eu aucun accès refusé. **D4** : `test_main_window_comfyui_settings` n'a eu aucun accès refusé (ni connexion, ni résolution de nom, ni processus, ni ouverture de fichier) ; `MainWindow` ne fait que construire les gestionnaires de cycle de vie, sans les démarrer, et les trois tests de la Mission 184 simulent `urlopen` : aucun moteur démarré, aucun ComfyUI contacté.

**Mutations de contrôle** (appliquées sans commit, fichier restauré à l'identique à chaque fois) : branche du point 1 retirée (34 échecs dans le module du moteur, 1 dans `test_settings_page`) ; branche du point 2 retirée (5) ; règle lue dans le texte (28) ; règle trop large, toute erreur réseau (73 ; 2 dans `test_settings_page`) ; chemin du message faux (29 ; 1) ; délai de l'instance au lieu de celui de l'appel (1). Après le complément de la revue, les deux mutations de point font échouer chacune le test de lecture correspondant. **Toutes détectées.**

## 7. Revue du diff

Revue du code par l'architecte (2026-12-15) : favorable ; seul complément demandé, les cas de lecture du corps (section 6), ajouté avant le commit.

## 8. Limites de couverture

1. **Sept erreurs dues au lanceur, identiques avant et après la modification** (le lanceur refuse volontairement le réseau et les programmes) : **6 erreurs** dans `test_diagnostic_protocol_errors` (cinq tests qui ouvrent un petit serveur local sur 127.0.0.1 ; refus « network bind ») et **1 erreur** dans `test_comfyui_download_local_name` (`cmd /c mklink /J` ; refus « child process »). Ces sept cas ne sont **pas exercés**, ni avant ni après : la non-régression de ces deux modules est établie sur des ensembles d'erreurs identiques, pas sur un succès complet.
2. **`test_comfyui_lifecycle_manager` (57 tests) non exécuté** : il démarre de vrais processus fils (un faux script, pas ComfyUI) avec `QProcess`, que le lanceur ne bloque pas, alors que l'autorisation donnée prévoyait « programmes refusés ». Le changement ne touche que le traitement des erreurs réseau et la classe d'exception est inchangée : décision de l'architecte de le laisser non exécuté pour cette mission.
3. **Délais simulés.** Tous les délais sont produits par `urlopen` simulé et par des réponses factices. **Aucun délai réel de ComfyUI n'a été observé** (la réserve précisait déjà : occurrence non observée pour ComfyUI). R22 (expiration réelle à 600 s non testée) reste ouverte.
4. Un délai pendant la connexion et un délai pendant l'attente de la réponse ne sont pas distingués (comme pour Forge). Une `URLError` imbriquée, qu'`urllib` ne produit pas, n'est pas reconnue comme délai. Un délai TLS n'est pas couvert (`http://` en boucle locale).
5. Modules construisant `MainWindow` : un seul lancé (`test_main_window_comfyui_settings`) ; les autres restent non lancés. Pas de suite complète, L18 non exécuté.

## 9. Fermeture de R20

**R20 est fermée par cette mission et retirée du registre de `docs/PROJECT_CONTEXT.md`**, qui garde une ligne de traçabilité sous le tableau. Conditions du rapport d'impact, toutes remplies : (1) les deux points distinguent un délai dépassé d'une autre erreur réseau avec les messages ci-dessus ; (2) erreurs HTTP, URL invalide, JSON et plafond d'attente inchangés ; (3) aucun test de non-régression en échec en dehors des sept erreurs identiques avant et après, six mutations toutes détectées ; (4) aucune relance automatique ; (5) diff validé par l'architecte.

**Base de la fermeture (décision D2)** : délais **simulés** et revue du code. **Elle n'établit pas** ce qu'un vrai ComfyUI fait lors d'un vrai délai. **R21** (limites de conception des délais de génération : délai partagé, pas d'annulation, fermeture bloquée) et **R22** (limites de la validation de la Mission 184, dont l'expiration réelle à 600 s) **restent ouvertes et inchangées**.

## 10. Observation hors périmètre (non traitée)

Le contrôle préalable au démarrage de ComfyUI (`comfyui_lifecycle_manager.py`, Mission 170) traite toute `ComfyUIEngineError` comme « rien n'écoute sur ce port », y compris un délai dépassé. **Comportement conservé** : la classe d'exception ne change pas. La nouvelle distinction rendrait possible de les séparer un jour ; ce serait une autre mission, avec son rapport d'impact. Sans numéro de réserve.

## 11. Non implémenté / différé

- Relance automatique, annulation d'une génération, délai propre à chaque requête (R21).
- Distinction entre délai de connexion et délai d'attente de la réponse.
- Séparation « délai » / « rien n'écoute » dans le contrôle préalable au démarrage (section 10).
- Essai réel d'un délai de ComfyUI (moteur et 600 s d'attente : hors périmètre, R22).
- Publication, tag, Release et clôture de la Mission 194 : non décidés.

## 12. Commits

- **Commit fonctionnel** (Engines et tests, local, non poussé) : `cb8c8e9cf4edaf0a844051af532151f8b169cb9c` (`Add a distinct report for ComfyUI request timeouts`), trois fichiers : `src/engines/comfyui_engine.py` (+31), `tests/integration/test_comfyui_engine.py` (+262), `tests/integration/test_settings_page.py` (+25). Il suit le commit documentaire de la Mission 193 (local, non poussé).
- Le commit documentaire de cette mission n'est pas référencé ici (non-auto-référence).

## 13. Preuves hors dépôt (jamais versionnées)

`J:\Projets\Notes-AI-Studio-Toolkit\` : `RAPPORT_IMPACT_M194_R20_20261215.md`. Diff du code et des tests soumis à la revue, journaux des exécutions isolées et des mutations : dossier de session de l'agent, non conservé.

## 14. Archivage documentaire

L'entrée de la Mission 184 sort de `CHANGELOG.md` (onzième entrée intégrale) : `docs/archive/changelog/CHANGELOG_M184-M184.md` et `docs/archive/MANIFEST_M184.json` (octets, empreintes et plage de lignes dans le manifeste et dans `docs/archive/README.md`). L'index de `CHANGELOG.md` et `docs/archive/README.md` sont actualisés ; les archives et manifestes existants ne sont pas modifiés.
