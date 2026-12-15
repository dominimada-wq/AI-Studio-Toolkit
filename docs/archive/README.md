# docs/archive — archives exactes de la documentation courante

Ce dossier conserve, **sans modification**, des contenus historiques retirés de `docs/PROJECT_CONTEXT.md`, de `CHANGELOG.md` et de `README.md` par la consolidation documentaire (Mission 183), lorsque leur conservation exacte est vérifiée par empreinte.

Ces archives ne décrivent pas l'état courant : elles décrivent l'état **à leur date** (commit de base de la consolidation : `cd86418dacf3cd6c332dc9259d8d0883c6365774`). La [table de correspondance](CORRESPONDANCE.md) indique, partie par partie, ce qui est conservé, déplacé, résumé ou corrigé. L'état courant est dans [`docs/PROJECT_CONTEXT.md`](../PROJECT_CONTEXT.md) ; l'historique par mission est dans [`docs/missions/`](../missions/) et dans l'index de [`CHANGELOG.md`](../../CHANGELOG.md#index-des-missions).

## Maintenance : ce qui est immuable, ce qui s'actualise

- **Immuables** : les **contenus archivés** (`project_context/`, `changelog/`, `readme/`) et leurs **manifestes de référence** (`MANIFEST.json`, `CORRESPONDANCE.md`). On n'y modifie jamais un fichier existant.
- **Un archivage ultérieur** crée de **nouveaux** fichiers d'archive avec **leur propre manifeste** (par exemple pour les entrées du journal qui sortent des dix dernières missions) ; il ne touche pas aux archives précédentes.
- **Actualisables** : les **index de navigation** — ce `README.md` (pour référencer de nouvelles archives, sans changer les lignes existantes), l'[index des missions](../../CHANGELOG.md#index-des-missions) du journal courant et l'index des anciennes sections de [`PROJECT_CONTEXT.md`](../PROJECT_CONTEXT.md) — peuvent être mis à jour pour pointer vers de nouvelles archives.
- **Hors archive** : les règles permanentes (`CLAUDE.md`, `AGENTS.md`) et les parties du `README.md` réécrites (statut, fonctionnalités, tests, mentions de Kohya_ss) **ne sont pas archivées ici** : leurs anciennes formulations se retrouvent dans l'historique Git (commit de base ci-dessus et diff de la mission), pas dans ce dossier.

## Définition de l'exactitude et vérification

- Les sources sont les **blobs Git du commit de base** (fins de ligne LF). `MANIFEST.json` consigne, pour chaque fichier d'archive, ses octets et son empreinte SHA-256, et, pour chaque entrée du journal, sa plage de lignes d'origine et son empreinte.
- **Journal du projet (`project_context/`).** Les fichiers `PC_01` à `PC_11` sont des **tranches contiguës** de l'ancien `docs/PROJECT_CONTEXT.md` : leur concaténation, dans l'ordre des numéros, redonne le document d'origine octet pour octet (les lignes vides de frontière entre deux tranches sont portées en tête du fichier suivant, afin qu'aucun fichier d'archive ne se termine par une ligne vide ; les plages de lignes du tableau ci-dessous sont celles des sections d'origine). Vérification : `cat docs/archive/project_context/PC_*.md | sha256sum` doit donner `3f951f28a75ee97c5b2f1b7e6aa63c795e045b8f51af53252a38a4b9adcc41c6` (empreinte du blob d'origine, `git show cd86418dacf3cd6c332dc9259d8d0883c6365774:docs/PROJECT_CONTEXT.md | sha256sum`).
- **Journal des versions (`changelog/`).** Chaque fichier commence par une introduction ajoutée et par le **Sommaire d'origine**, repris mot pour mot pour ses entrées (ses ancres restent valides dans le fichier), puis contient les entrées **à l'identique**. Les entrées du `CHANGELOG.md` courant (hors l'entrée de la Mission 183, ajoutée par la consolidation) et celles des archives, mises bout à bout dans l'ordre d'origine, redonnent la zone des entrées du journal d'origine octet pour octet ; les Sommaires, mis bout à bout, redonnent le Sommaire d'origine. Les empreintes par entrée sont dans `MANIFEST.json`.
- **README (`readme/`).** Les sections « Roadmap des prochaines missions » et « Structure du dépôt » du `README.md` d'origine, retirées et reproduites à l'identique dans des blocs de code (liens inactifs), précédées d'une courte introduction ajoutée.

## Fichiers

### `project_context/` (source : `docs/PROJECT_CONTEXT.md`, 1059844 octets, SHA-256 `3f951f28a75e…`)

| Fichier | Lignes d'origine | Octets | SHA-256 | Contenu |
|---|---|---|---|---|
| `PC_01_en-tete_et_etat_actuel.md` | 1–28 | 193352 | `217b9290503a…` | En-tête, bandeaux de statut et « État actuel du projet » |
| `PC_02_architecture_actuelle.md` | 29–111 | 35236 | `ca70daf4cfa3…` | « Architecture actuelle » (Domain, Managers, Infrastructure, Engines, UI, EventBus) |
| `PC_03_tests_enumeration_historique.md` | 112–115 | 105569 | `ad74f74c3d0f…` | « Tests » (énumération historique par fichier) |
| `PC_04_fonctionnalites_terminees.md` | 116–151 | 37543 | `6fc46a51e0b4…` | « Fonctionnalités terminées » |
| `PC_05_decisions_fichiers_dependances.md` | 152–209 | 24309 | `38fed199c670…` | « Décisions techniques importantes à retenir », « Fichiers et répertoires structurants », « Dépendances importantes » |
| `PC_06_problemes_connus_dettes.md` | 210–325 | 78218 | `9c7b3cdb881a…` | « Problèmes connus / dettes » |
| `PC_07_besoins_futurs.md` | 326–489 | 147452 | `2327d0121da5…` | « Besoins futurs identifiés par l'usage réel » |
| `PC_08_orientation_et_travaux_en_attente.md` | 490–522 | 40659 | `d2fd388974f2…` | « Orientation architecturale validée » et « Travaux encore en attente » |
| `PC_09_derniere_mission_terminee.md` | 523–654 | 207770 | `aac02945532a…` | « Dernière mission terminée » |
| `PC_10_head_commit_tag.md` | 655–666 | 13449 | `7b9bc1e63277…` | « HEAD du repository », « Dernier commit de mission », « Dernier tag de mission » |
| `PC_11_prochaine_mission_prevue.md` | 667–676 | 176287 | `789a8b44796d…` | « Prochaine mission prévue » |

### `changelog/` (source : `CHANGELOG.md`, 1153617 octets, SHA-256 `ac19b1f7aa9f…`)

| Fichier | Contenu | Octets | SHA-256 |
|---|---|---|---|
| `CHANGELOG_M173-M149.md` | Missions 149 à 173 (26 entrées) | 230829 | `ff8f720c23d2…` |
| `CHANGELOG_M148-M124.md` | Missions 124 à 148 (25 entrées) | 156727 | `fa698a52eed7…` |
| `CHANGELOG_M123-M084.md` | Missions 084 à 123 (40 entrées) | 237784 | `761839c6c567…` |
| `CHANGELOG_M083-M042.md` | Missions 042 à 083 (42 entrées) | 220146 | `473fda75393e…` |
| `CHANGELOG_M041-M001.md` | Missions 001 à 041 (41 entrées) | 221273 | `225c63918e88…` |

Les dix dernières missions (Missions 174 à 183) restent en texte intégral dans [`CHANGELOG.md`](../../CHANGELOG.md). Lorsque de nouvelles missions les en feront sortir, leurs entrées seront archivées dans de **nouveaux** fichiers de ce dossier (par exemple `CHANGELOG_M182-M174.md`), sans modifier les fichiers existants, et l'index de `CHANGELOG.md` sera mis à jour.

### `readme/`

- `README_roadmap_avant_consolidation.md` : sections « Roadmap des prochaines missions » et « Structure du dépôt » du README d'origine.

### Archivage complémentaire de la Mission 184

- `changelog/CHANGELOG_M174-M174.md` : entrée de la Mission 174, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 184 a porté à onze le nombre d'entrées intégrales (fichier : 11460 octets, SHA-256 `b70baa2afc2b…` ; entrée seule : 10110 octets, SHA-256 `f8547d093b4a…`, lignes 406 à 422 du `CHANGELOG.md` au commit de base `c452233ee401ba66126e1183fc92729cee4a5d3c`).
- `MANIFEST_M174.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` sans le modifier. Depuis la Mission 184, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 175 à 184 ; la phrase ci-dessus sur les Missions 174 à 183 décrit l'état de la Mission 183 et n'est pas modifiée.
- Vérification de l'exactitude de l'entrée : `git show c452233ee401ba66126e1183fc92729cee4a5d3c:CHANGELOG.md | sed -n '406,422p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M174-M174.md | sha256sum` doivent donner la même empreinte, `f8547d093b4a8fe7137983cfbafa67e6bf47cf9669c267665f10dc0d1ba222c3`.

### Archivage complémentaire de la Mission 185

- `changelog/CHANGELOG_M175-M175.md` : entrée de la Mission 175, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 185 a porté à onze le nombre d'entrées intégrales (fichier : 11819 octets, SHA-256 `d75e0fb83418…` ; entrée seule : 10460 octets, SHA-256 `f39f102bff1d…`, lignes 407 à 421 du `CHANGELOG.md` au commit de base `c2afe5abd5c9d377769eed2fae2f6b268e06c4e1`).
- `MANIFEST_M175.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` et `MANIFEST_M174.json` sans les modifier. Depuis la Mission 185, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 176 à 185 ; les phrases ci-dessus sur les Missions 174 à 183 et 175 à 184 décrivent l'état des Missions 183 et 184 et ne sont pas modifiées.
- Vérification de l'exactitude de l'entrée : `git show c2afe5abd5c9d377769eed2fae2f6b268e06c4e1:CHANGELOG.md | sed -n '407,421p' | sha256sum` et `tail -n 15 docs/archive/changelog/CHANGELOG_M175-M175.md | sha256sum` doivent donner la même empreinte, `f39f102bff1d492d6bbcc3734b5fe1e7ff8e869a8e252785431947c40d3c9842`.

### Archivage complémentaire de la Mission 186

- `changelog/CHANGELOG_M176-M176.md` : entrée de la Mission 176, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 186 a porté à onze le nombre d'entrées intégrales (fichier : 13730 octets, SHA-256 `ac7fcbf4fba5…` ; entrée seule : 12377 octets, SHA-256 `eb78c3e1aaf7…`, lignes 408 à 422 du `CHANGELOG.md` au commit de base `9c668079c21afb0b24752c3289f1e43e77d67aac`).
- `MANIFEST_M176.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json`, `MANIFEST_M174.json` et `MANIFEST_M175.json` sans les modifier. Depuis la Mission 186, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 177 à 186 ; les phrases ci-dessus sur les Missions 174 à 183, 175 à 184 et 176 à 185 décrivent l'état des Missions 183, 184 et 185 et ne sont pas modifiées.
- Vérification de l'exactitude de l'entrée : `git show 9c668079c21afb0b24752c3289f1e43e77d67aac:CHANGELOG.md | sed -n '408,422p' | sha256sum` et `tail -n 15 docs/archive/changelog/CHANGELOG_M176-M176.md | sha256sum` doivent donner la même empreinte, `eb78c3e1aaf7b50d971c99d298d75560c6242280903a21dc79252395a868bb7f`.

### Archivage complémentaire de la Mission 187

- `changelog/CHANGELOG_M177-M177.md` : entrée de la Mission 177, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 187 a porté à onze le nombre d'entrées intégrales (fichier : 12317 octets, SHA-256 `2d905841cec8…` ; entrée seule : 10785 octets, SHA-256 `77ca3a159b45…`, lignes 415 à 431 du `CHANGELOG.md` au commit de base `bca5cfc6a3ea49c70614366bed70a442a9ecbc86`).
- `MANIFEST_M177.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json`, `MANIFEST_M174.json`, `MANIFEST_M175.json` et `MANIFEST_M176.json` sans les modifier. Depuis la Mission 187, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 178 à 187 ; les phrases ci-dessus sur les Missions 174 à 183, 175 à 184, 176 à 185 et 177 à 186 décrivent l'état des Missions 183, 184, 185 et 186 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show bca5cfc6a3ea49c70614366bed70a442a9ecbc86:CHANGELOG.md | sed -n '415,431p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M177-M177.md | sha256sum` doivent donner la même empreinte, `77ca3a159b45b40159ed3882b2133cf24d24823d91a3ec5f667c768f02d2316d`.

### Archivage complémentaire de la Mission 188

- `changelog/CHANGELOG_M178-M178.md` : entrée de la Mission 178, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 188 a porté à onze le nombre d'entrées intégrales (fichier : 9036 octets, SHA-256 `a63751a5efe2…` ; entrée seule : 7560 octets, SHA-256 `048bb49e4b59…`, lignes 416 à 432 du `CHANGELOG.md` au commit de base `65d60e778c96c1e60669b50e49850eeb5439f216`).
- `MANIFEST_M178.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json`, `MANIFEST_M174.json`, `MANIFEST_M175.json`, `MANIFEST_M176.json` et `MANIFEST_M177.json` sans les modifier. Depuis la Mission 188, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 179 à 188 ; les phrases ci-dessus sur les Missions 174 à 183, 175 à 184, 176 à 185, 177 à 186 et 178 à 187 décrivent l'état des Missions 183, 184, 185, 186 et 187 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show 65d60e778c96c1e60669b50e49850eeb5439f216:CHANGELOG.md | sed -n '416,432p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M178-M178.md | sha256sum` doivent donner la même empreinte, `048bb49e4b594f936095f386a17e2747a0c875d2460ca1894e27143caaa3c383`.

### Archivage complémentaire de la Mission 189

- `changelog/CHANGELOG_M179-M179.md` : entrée de la Mission 179, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 189 a porté à onze le nombre d'entrées intégrales (fichier : 10305 octets, SHA-256 `dfaff8e11281…` ; entrée seule : 8813 octets, SHA-256 `0c5654b3a65c…`, lignes 417 à 433 du `CHANGELOG.md` au commit de base `77c6300744337c44e5276de6d136103e4a36db44`).
- `MANIFEST_M179.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json`, `MANIFEST_M174.json`, `MANIFEST_M175.json`, `MANIFEST_M176.json`, `MANIFEST_M177.json` et `MANIFEST_M178.json` sans les modifier. Depuis la Mission 189, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 180 à 189 ; les phrases ci-dessus sur les Missions 174 à 183, 175 à 184, 176 à 185, 177 à 186, 178 à 187 et 179 à 188 décrivent l'état des Missions 183 à 188 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show 77c6300744337c44e5276de6d136103e4a36db44:CHANGELOG.md | sed -n '417,433p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M179-M179.md | sha256sum` doivent donner la même empreinte, `0c5654b3a65c9a10906fde050322fa9b49eca76aea2a002208c04c862c9f6d00`.

### Archivage complémentaire de la Mission 190

- `changelog/CHANGELOG_M180-M180.md` : entrée de la Mission 180, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 190 a porté à onze le nombre d'entrées intégrales (fichier : 11621 octets, SHA-256 `8a51d9ab4262…` ; entrée seule : 10128 octets, SHA-256 `d5a837b3c0fc…`, lignes 418 à 434 du `CHANGELOG.md` au commit de base `9c641b0cf7ccbccc09a697c14ead75abad1b7e1e`).
- `MANIFEST_M180.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` et `MANIFEST_M174.json` à `MANIFEST_M179.json` sans les modifier. Depuis la Mission 190, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 181 à 190 ; les phrases ci-dessus sur les Missions 174 à 183 jusqu'aux Missions 180 à 189 décrivent l'état des Missions 183 à 189 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show 9c641b0cf7ccbccc09a697c14ead75abad1b7e1e:CHANGELOG.md | sed -n '418,434p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M180-M180.md | sha256sum` doivent donner la même empreinte, `d5a837b3c0fc189cdf9fd76e030c79d340339a8d81c1cce9f57aeaebfa2bb53f`.

### Archivage complémentaire de la Mission 191

- `changelog/CHANGELOG_M181-M181.md` : entrée de la Mission 181, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 191 a porté à onze le nombre d'entrées intégrales (fichier : 9944 octets, SHA-256 `22f209f17fd3…` ; entrée seule : 8425 octets, SHA-256 `fe4437f1d055…`, lignes 419 à 435 du `CHANGELOG.md` au commit de base `3219691fd28dcc7156ac204923234b219679fee8`).
- `MANIFEST_M181.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` et `MANIFEST_M174.json` à `MANIFEST_M180.json` sans les modifier. Depuis la Mission 191, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 182 à 191 ; les phrases ci-dessus sur les Missions 174 à 183 jusqu'aux Missions 181 à 190 décrivent l'état des Missions 183 à 190 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show 3219691fd28dcc7156ac204923234b219679fee8:CHANGELOG.md | sed -n '419,435p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M181-M181.md | sha256sum` doivent donner la même empreinte, `fe4437f1d05567ce53b7825deadafb0fa0bf91d583a4e128a4946f31228944fd`.

### Archivage complémentaire de la Mission 192

- `changelog/CHANGELOG_M182-M182.md` : entrée de la Mission 182, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 192 a porté à onze le nombre d'entrées intégrales (fichier : 11306 octets, SHA-256 `07c542282e07…` ; entrée seule : 9820 octets, SHA-256 `ff5832e3272b…`, lignes 420 à 436 du `CHANGELOG.md` au commit de base `c6f4fbeb719811d76e2a432e721a7d7c934b1485`).
- `MANIFEST_M182.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` et `MANIFEST_M174.json` à `MANIFEST_M181.json` sans les modifier. Depuis la Mission 192, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 183 à 192 ; les phrases ci-dessus sur les Missions 174 à 183 jusqu'aux Missions 182 à 191 décrivent l'état des Missions 183 à 191 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show c6f4fbeb719811d76e2a432e721a7d7c934b1485:CHANGELOG.md | sed -n '420,436p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M182-M182.md | sha256sum` doivent donner la même empreinte, `ff5832e3272be288da30d6cafc15bfdaef64951cb705d7f886682ee072227ab3`.

### Archivage complémentaire de la Mission 193

- `changelog/CHANGELOG_M183-M183.md` : entrée de la Mission 183, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 193 a porté à onze le nombre d'entrées intégrales (fichier : 6899 octets, SHA-256 `3af43761fbb5…` ; entrée seule : 5365 octets, SHA-256 `1236342fbe7f…`, lignes 447 à 463 du `CHANGELOG.md` au commit de base `250cd1fb8d537906cc6b21e8fc713fe0d989d5dd`).
- `MANIFEST_M183.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` et `MANIFEST_M174.json` à `MANIFEST_M182.json` sans les modifier. Depuis la Mission 193, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 184 à 193 ; les phrases ci-dessus sur les Missions 174 à 183 jusqu'aux Missions 183 à 192 décrivent l'état des Missions 183 à 192 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show 250cd1fb8d537906cc6b21e8fc713fe0d989d5dd:CHANGELOG.md | sed -n '447,463p' | sha256sum` et `tail -n 17 docs/archive/changelog/CHANGELOG_M183-M183.md | sha256sum` doivent donner la même empreinte, `1236342fbe7f6001257f362e96749b19f62f5e050f4962dbfeb9d9db3c5933cf`.

### Archivage complémentaire de la Mission 194

- `changelog/CHANGELOG_M184-M184.md` : entrée de la Mission 184, sortie de `CHANGELOG.md` quand l'ajout de l'entrée de la Mission 194 a porté à onze le nombre d'entrées intégrales (fichier : 7857 octets, SHA-256 `22ed3e03b08a…` ; entrée seule : 6339 octets, SHA-256 `3869e1260846…`, lignes 446 à 464 du `CHANGELOG.md` au commit de base `cb8c8e9cf4edaf0a844051af532151f8b169cb9c`).
- `MANIFEST_M184.json` : manifeste propre à cet archivage ; il complète `MANIFEST.json` et `MANIFEST_M174.json` à `MANIFEST_M183.json` sans les modifier. Depuis la Mission 194, les dix dernières missions en texte intégral dans `CHANGELOG.md` sont les Missions 185 à 194 ; les phrases ci-dessus sur les Missions 174 à 183 jusqu'aux Missions 184 à 193 décrivent l'état des Missions 183 à 193 et ne sont pas modifiées. `CORRESPONDANCE.md` (manifeste de référence de la Mission 183) n'est pas modifié par cet archivage.
- Vérification de l'exactitude de l'entrée : `git show cb8c8e9cf4edaf0a844051af532151f8b169cb9c:CHANGELOG.md | sed -n '446,464p' | sha256sum` et `tail -n 19 docs/archive/changelog/CHANGELOG_M184-M184.md | sha256sum` doivent donner la même empreinte, `3869e1260846f763ebae885f8e2be59b558bde09f6502a85afbc8c4106d2ee85`.
