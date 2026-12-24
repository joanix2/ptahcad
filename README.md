# PtahCAD

*A declarative language for parts, mechanisms, robots and their circuit boards: the text describes what is admissible, specialised solvers find the shape, and the compiler says what it could not do. Documentation in French.*

Conception déclarative de pièces, de mécanismes et de robots, de la description jusqu'aux fichiers de fabrication.

Un programme `.ptah` ne dessine pas une pièce : il décrit l'**ensemble des géométries admissibles** (paramètres, inconnues, contraintes, objectifs). Le compilateur vérifie le programme, délègue chaque problème à un solveur spécialisé (Z3, SymPy, SolveSpace, OpenCascade, MuJoCo), et dit explicitement ce qu'il n'a pas pu faire. Le texte reste la seule source de vérité : le code, les blocs, l'esquisse 2D et la vue 3D en sont des projections.

![Le bipède de l'exemple marche dans MuJoCo, avec ses pièces optimisées et sa marche apprise](docs/images/bipede-marche.gif)

*Un bipède de 15 servos écrit en PtahCAD, qui marche dans MuJoCo : pièces trouvées par optimisation topologique, marche apprise par renforcement. Les deux résultats sont livrés : [l'essayer sans rien recalculer](compiler/examples/mini_bipede/README.md).*

```
compiler/   Compilateur Python : DSL Lark typé avec unités, contraintes, esquisses SolveSpace,
            CAO build123d (STEP/STL), assemblages, simulation MuJoCo, boîtes à découpe laser (SVG),
            design génératif (FEM voxel + BESO, STL lissé).
backend/    API FastAPI du studio : vérification, résolution, maillages 3D, poses, blocs,
            esquisses, export de fabrication, agent LangGraph (Claude Opus 5.5).
frontend/   Studio web en Rust/Dioxus : éditeur, vue blocs, esquisse 2D contrainte,
            vue 3D (three.js), liaisons animées, planches laser, chat avec l'agent.
```

## Démarrer

Prérequis : [uv](https://docs.astral.sh/uv/), Rust stable avec la cible `wasm32-unknown-unknown`, et le CLI Dioxus (`cargo install dioxus-cli`, ou le binaire `dx` des releases Dioxus).

```sh
make setup
make dev-api      # API sur http://127.0.0.1:8000
make dev-front    # studio sur http://127.0.0.1:8080, /api relayé vers l'API
```

Ou un seul serveur pour l'API et le studio compilé : `make serve`, puis http://127.0.0.1:8000.

L'agent a besoin d'une clé : `export ANTHROPIC_API_KEY=...` avant `make dev-api`. Le modèle par défaut est `claude-opus-5-5` (variable `PTAHCAD_LLM_MODEL` pour en changer). Sans clé, tout le reste du studio fonctionne.

`make check` lance toutes les vérifications : compilateur (lint, types, architecture, tests, couverture), API (ruff, mypy, pytest) et front (rustfmt, clippy).

## Lancer dans un conteneur

`docker build -t ptahcad-studio .` puis `docker run -p 8000:8000 -e PTAHCAD_ADMIN_NAME=admin -e PTAHCAD_ADMIN_PASSWORD=... ptahcad-studio`. Klipper, xTool et le dossier de scans restent sur l'ordinateur local.

### La connexion

En ligne, le studio demande une connexion. Il n'y a pas d'inscription : l'administrateur ajoute chaque compte à la main, sur le serveur.

```sh
cd backend
uv run ptahcad-studio-users add alice --role admin   # demande le mot de passe (10 caractères au moins)
uv run ptahcad-studio-users add bob                  # un compte ordinaire
uv run ptahcad-studio-users list
uv run ptahcad-studio-users passwd bob               # change le mot de passe et ferme ses sessions
uv run ptahcad-studio-users remove bob               # supprime le compte et ferme ses sessions
PTAHCAD_HOST=0.0.0.0 make serve-online
```

`POST /api/auth/login` échange un nom et un mot de passe contre un jeton JWT (HS256, 12 h), que le studio envoie à chaque appel (`Authorization: Bearer …`). Sans jeton valide, toute route `/api/` répond 401, sauf `/api/health` et `/api/auth/login` ; les pages `/docs` et `/openapi.json` ne sont pas servies. Cinq échecs pour un même nom depuis une même adresse en 15 minutes bloquent les essais suivants jusqu'à la fin de la fenêtre. Derrière un proxy (Caddy, nginx), lancer uvicorn avec `--proxy-headers --forwarded-allow-ips <ip du proxy>` pour que la limite voie la vraie adresse.

| Variable | Rôle |
|---|---|
| `PTAHCAD_AUTH` | `on` (défaut) ou `off`. `make dev-api` et `make serve` le mettent à `off` : ils n'écoutent que cet ordinateur. Le serveur refuse `off` avec un `PTAHCAD_HOST` autre que `127.0.0.1`, `localhost` ou `::1`. |
| `PTAHCAD_AUTH_DIR` | Dossier des comptes (`users.json`, mots de passe hachés en scrypt) et de la clé de signature (`jwt-secret`, créée au premier démarrage). Défaut `~/.ptahcad`. À mettre sur un volume persistant. |
| `PTAHCAD_USERS_FILE` | Chemin du fichier des comptes, s'il n'est pas dans `PTAHCAD_AUTH_DIR`. |
| `PTAHCAD_JWT_SECRET` | Clé de signature fournie par l'environnement, à la place du fichier `jwt-secret`. La changer ferme toutes les sessions. |
| `PTAHCAD_JWT_TTL_HOURS` | Durée d'un jeton, 12 h par défaut. |
| `PTAHCAD_ADMIN_NAME`, `PTAHCAD_ADMIN_PASSWORD` | Premier administrateur, pour un serveur monté depuis son environnement (conteneur) : créé au démarrage seulement s'il n'existe pas, donc un mot de passe changé ensuite à la main reste. |

## Le studio

| | |
|---|---|
| ![Le programme et les fichiers qu'il produit](docs/images/programme.png) **Le programme**, et les fichiers qu'il produit | ![Un coffret à couvercle ouvert par un curseur](docs/images/assemblage.png) **L'assemblage** : chaque liaison a son curseur |
| ![Une esquisse entièrement contrainte](docs/images/esquisse.png) **L'esquisse** contrainte, résolue par SolveSpace | ![Un support colorié par contrainte](docs/images/design-generatif.png) **Le design génératif** : la matière qui travaille peu est retirée |
| ![Les composants d'une carte et leurs liaisons](docs/images/carte-placement.png) **La carte électronique** : liaisons et croisements | ![Les courbes de tension et de courant](docs/images/carte-simulation.png) **Sa simulation**, contrôlée par ngspice |

Ces captures viennent des exemples `two_servo_arm`, `coffret`, `support_tube` et `demo_board` de `compiler/examples/`.

L'écran a cinq onglets (Scan, Modélisation, Optimisation, Simulation, Usinage) et, à droite, l'agent (comme un copilote).

| Onglet | Ce qu'il fait |
|---|---|
| **Scan** | Le premier onglet : un objet réel entre dans le studio. Un scan 3D (STL, OBJ, PLY), importé ou pris dans le dossier où le logiciel du scanner exporte (`PTAHCAD_SCAN_INBOX`, par défaut `~/PtahCAD/scans`), est réparé en solide fermé (unité, axes, dessous non scanné, poussières, 4 000 triangles au plus) et mis d'aplomb. On pointe sur le scan les trous de fixation, le repère de montage et les zones à laisser libres (prises, sortie d'air) ; l'objet rejoint la Bibliothèque avec sa masse. Posé sur le robot, `ptahcad build` signale ce qui entre dans ses zones libres ([ADR-030](compiler/docs/adr/ADR-030-scanned-objects.md)). |
| **Modélisation** | À gauche, l'arbre du modèle façon FreeCAD : paramètres, contraintes, esquisses, pièces avec leurs opérations (union, différence, extrusion…), assemblages, boîtes laser, design génératif. Le clic change la vue centrale : une esquisse ouvre l'éditeur 2D contraint (SolveSpace, degrés de liberté et contradictions affichés), une pièce ou une étape de son arbre montre sa 3D, un assemblage montre ses liaisons avec un curseur chacune, une boîte laser montre ses planches. Le bouton **DSL** montre le script et la liste des fichiers générés. Les propriétés de l'élément choisi se modifient sous l'arbre : chaque champ réécrit exactement son morceau de texte. |
| **Bibliothèque** | Dans la colonne de gauche de Modélisation : objets de référence aux cotes relevées (SG90, MG996R, NEMA 17, Raspberry Pi 4, caméra Pi v2, Jetson Orin Nano Super, 18650, roulement 608), chacun avec la source de ses cotes. On le regarde en 3D, puis on l'insère : son texte s'ajoute au programme, et son enveloppe sert de zone à garder ou interdite dans un design génératif. Les fichiers sont dans `compiler/library/`. |
| **Optimisation** | **Design génératif** : un bloc `generate` décrit le domaine, les zones à garder et interdites, les appuis et les charges ; le calcul (éléments finis sur voxels + BESO) retire la matière qui travaille peu, itération par itération, puis lisse la forme et la colore par contrainte ; STL à télécharger. **Dimensions** : inconnues, exigences et objectifs résolus par Z3, avec la raison de chaque valeur. **Électronique** : les composants d'une carte placés pour que ses liaisons soient courtes et se croisent le moins possible ; la page montre la carte telle qu'elle est, avec chaque croisement, puis la proposition, et dit laquelle est la meilleure. |
| **Simulation** | Un assemblage envoyé à MuJoCo : masses, centres de gravité, stabilité au repos, modèle MJCF. **Électronique** : tensions, courants et autonomie d'une carte, puis une **carte virtuelle** : son vrai programme tourne sur une puce simulée, on bouge ses servos, on change ses mesures, on la penche, et on voit ce qui l'arrête. La même page parle à la vraie carte quand elle est branchée à l'ordinateur du serveur. |
| **Usinage** | **Mécanique** : les fichiers de chaque machine (imprimante 3D, découpeuse laser). **Électronique** : une carte préparée pour l'usine en une à trois minutes. Les pistes sont tracées, la carte est relue, son programme essayé ; la page donne le verdict en français, le prix, les vraies pistes, la carte en 3D et le dossier à envoyer. Rien n'est commandé ni payé depuis le studio. Il faut KiCad, Java et Freerouting sur le serveur (`ptahcad doctor` dit comment les installer) ; sans eux, la page dit ce qui manque ([ADR-033](compiler/docs/adr/ADR-033-electronics-chain.md)). |
| **Agent** | Un agent LangGraph (Claude Opus 5.5) qui écrit et modifie le programme : il formule ses hypothèses, vérifie chaque proposition avec le compilateur, corrige les diagnostics et ne remplace jamais une contrainte en silence. Rien ne change sans « Appliquer ». |

**Exporter la fabrication** produit une archive avec `impression-3d/` (STL et STEP par pièce), `decoupe-laser/` (SVG par planche), le programme et le rapport de construction.

## Imprimer sur une imprimante Klipper

L'onglet **Usinage** a un panneau **Imprimante Klipper** : on y tape l'adresse de Mainsail (ou de Fluidd, ou le port 7125 de Moonraker), puis **Connecter**. Le panneau montre l'état de Klipper, les températures et l'impression en cours, avec Pause, Reprendre et Annuler. L'API du studio relaie chaque appel à Moonraker : elle doit tourner sur un ordinateur du même réseau que l'imprimante.

Klipper imprime du G-code. Chaque pièce STL de l'onglet a deux boutons, **Envoyer** (tranchée puis déposée dans `gcodes/ptahcad/`, sans lancer) et **Imprimer** (tranchée, déposée et lancée, après confirmation, et seulement si Klipper est prêt et qu'aucune impression n'est en cours). Le tranchage passe par le trancheur installé sur l'ordinateur, avec le profil exporté pour cette imprimante :

| Variable | Rôle |
|---|---|
| `PTAHCAD_KLIPPER_URL` | Adresse proposée par défaut (ex. `http://voron.local`) |
| `PTAHCAD_SLICER` | Chemin du trancheur, si ce n'est pas PrusaSlicer, SuperSlicer ou OrcaSlicer dans `/Applications` ou le `PATH` |
| `PTAHCAD_SLICER_CONFIG` | Profil de l'imprimante : le `.ini` de PrusaSlicer (Fichier, Exporter, Exporter la configuration), ou pour OrcaSlicer les `.json` machine et procédé séparés par `;` |
| `PTAHCAD_SLICER_FILAMENT` | OrcaSlicer : le `.json` du filament |

Sans profil, rien n'est tranché (les réglages par défaut sont ceux d'une autre machine) ; **Envoyer un G-code…** dépose alors un fichier tranché ailleurs. Si Moonraker demande une clé d'API, elle se colle dans le panneau.

## Utiliser un casque VR

La vue 3D a deux boutons quand le navigateur sait faire du WebXR (Meta Quest, Pico…) : **Casque VR** et **Passthrough** (le modèle posé dans la pièce). Le reste du studio (éditeur, arbre, agent) reste dans la fenêtre du navigateur du casque, comme sur un écran.

Dans le casque :

| Geste | Effet |
|---|---|
| Gâchette, poignée ou pincement (mains nues) sur le modèle | Le saisir et le déplacer |
| Deux mains qui saisissent | Tourner et zoomer, comme une photo |
| Joystick | Gauche/droite : tourner ; haut/bas : zoomer |
| A / X | Taille réelle (1:1) ou maquette (~45 cm) |
| B / Y | Remettre le modèle devant soi |
| Pointer une pièce | Son nom s'affiche sur le panneau |
| Panneau flottant | Un curseur par liaison (le programme est résolu comme à l'écran), Taille réelle, Recentrer, Quitter |

Le casque n'ouvre la VR que sur une page `https://` ou `http://localhost`. Le plus simple : `make serve` sur l'ordinateur, le casque branché en USB (mode développeur), puis `adb reverse tcp:8000 tcp:8000` et http://localhost:8000 dans le navigateur du casque. Sans câble, servir le studio en HTTPS (`uvicorn ... --ssl-keyfile key.pem --ssl-certfile cert.pem --host 0.0.0.0`) et accepter le certificat dans le casque. Sur une page non sécurisée, le bouton affiche « VR indisponible ».

## Envoyer une découpe à la xTool

L'agent peut préparer une découpe dans xTool Studio, par le serveur MCP communautaire [xtool-studio-mcp](https://github.com/will-17173/xtool-studio-mcp) (MIT, non affilié à xTool, M2 pris en charge). Ce serveur tourne sur l'ordinateur où xTool Studio est installé, donc l'API du studio aussi. Il n'a aucune commande qui lance la découpe : l'agent écrit les planches, en fait des projets `.xcs` pour la machine, les ouvre dans Studio avec l'aperçu, et c'est vous qui vérifiez puis appuyez sur Démarrer.

Installation, une fois (Node.js 18+ et pnpm 10.34.3), en gardant le commit qu'on a relu :

```sh
git clone https://github.com/will-17173/xtool-studio-mcp ~/outils/xtool-studio-mcp
cd ~/outils/xtool-studio-mcp && git checkout b8fcad4
pnpm install --frozen-lockfile && pnpm build
export PTAHCAD_XTOOL_MCP="node $HOME/outils/xtool-studio-mcp/packages/stdio/dist/index.js"
export PTAHCAD_LASER_DIR=~/PtahCAD/laser   # facultatif : où écrire les planches
make dev-api
```

Sur macOS, autorisez l'application qui lance l'API à contrôler « Événements système » et donnez-lui l'accès Accessibilité (Réglages Système, Confidentialité et sécurité). L'adaptateur macOS du serveur n'a pas encore été vérifié sur un Mac par son auteur ; la conversion SVG vers `.xcs` ne dépend pas de Studio.

L'agent ne reçoit qu'une partie des outils du serveur (liste `ALLOWED` dans `backend/src/studio_api/agent/xtool.py`) : catalogue des machines et réglages conseillés, conversion de fichiers (toujours vers un nouveau fichier), lecture de l'état de Studio, ouverture d'un projet et de l'aperçu. Les outils qui ferment les onglets de Studio ou modifient le projet ouvert restent dehors. Le convertisseur donne la même opération à tout un fichier : chaque planche est donc exportée en deux fichiers sur le même plan, la découpe et, s'il y en a, la gravure (à passer en premier, sans bouger la plaque). Les étiquettes de texte sont retirées, le convertisseur n'acceptant que des tracés. Sans `PTAHCAD_XTOOL_MCP`, ou si le serveur ne démarre pas, l'agent fonctionne comme avant.

## Feuille de route

1. Cartes électroniques pour JLCPCB (Gerber, perçage, BOM, placement) décrites dans le même langage : [ADR-019](compiler/docs/adr/ADR-019-pcb-jlcpcb.md).
2. Design génératif : cas de charges multiples, contraintes d'impression (porte-à-faux), contrôle CalculiX du résultat ([ADR-020](compiler/docs/adr/ADR-020-generative-design.md)).
3. Contraintes d'assemblage résolues, esquisses paramétrées par les inconnues du solveur, plusieurs contours par esquisse.

Les décisions sont dans [compiler/docs/adr](compiler/docs/adr/README.md), dont [ADR-018](compiler/docs/adr/ADR-018-studio-web.md) pour l'architecture du studio.

## Licence

Licence : Apache-2.0. L'extra `sketch` du compilateur (python-solvespace) est sous GPL-3.0 et l'API du studio l'installe : voir [ADR-016](compiler/docs/adr/ADR-016-sketches-solvespace.md) avant toute distribution binaire.
