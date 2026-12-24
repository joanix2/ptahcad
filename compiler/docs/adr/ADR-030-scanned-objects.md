# ADR-030 — Objets scannés : `mesh(...)`, `keep_clear` et l'onglet Scan

- Statut : Proposé
- Date : 2026-12-22
- Décideurs : besoin du projet ; relecture A1 et A7 en attente

## Contexte
Il faut pouvoir partir d'un scanner 3D, scanner une pièce réelle (exemple : une carte d'ordinateur), l'ajouter à une bibliothèque avec ses contraintes, et voir comment elle se place sur le robot. Le studio doit avoir un onglet **Scan**, en premier.

Jusqu'ici, un objet du commerce est décrit par des primitives (`catalog.computers` : plaque, trous, blocs) dont les cotes viennent d'une fiche technique. Un scan est un nuage de triangles : souvent ouvert (le dessous posé sur le plateau n'est pas vu), bruité, avec des poussières, en mètres ou en millimètres, de travers, et de dizaines de milliers de triangles.

## Problème
1. Faire entrer une forme mesurée, et non dessinée, dans le langage sans casser « le texte est la seule source de vérité ».
2. Dire au compilateur ce qui compte pour le montage : où l'on visse, et les espaces que l'objet a besoin de garder libres (prises, sortie d'air, nappe), pour que l'assemblage les vérifie.
3. Rendre un scan brut utilisable : fermé, d'aplomb, léger, sans demander de logiciel tiers.

## Alternatives
1. Approcher le scan par des boîtes (ajustement) : texte pur, mais perd la forme et demande un algorithme de segmentation.
2. Un fichier de maillage référencé par le texte, réparé à l'import ; les contraintes restent du texte.
3. Le maillage écrit dans le `.ptah` (liste de sommets) : autonome, mais illisible et énorme.

Pour les contraintes : des `let` documentaires seulement, ou un champ du langage que l'assemblage vérifie.

## Critères de décision
Fidélité de l'enveloppe (jamais plus petite que l'objet), lisibilité du programme, déterminisme, temps (quelques secondes), aucune dépendance nouvelle ni service en ligne, diagnostics explicites.

## Décision
Alternative 2, plus un champ vérifié.

- **Langage** : `mesh(file: Text) -> Solid`, un maillage fermé en millimètres (STL binaire ou ASCII, OBJ, PLY ASCII ou binaire petit-boutiste), lu par la bibliothèque standard Python seule (`ptahcad.geometry.meshfile`). Le fichier est cherché dans `PTAHCAD_MESH_PATH`, puis la bibliothèque (`compiler/library`), puis le dossier courant ; `..` est refusé. Le nœud IR `MeshFile` porte le nom écrit et le SHA-256 du contenu : le même nom avec un autre contenu est un autre solide. Diagnostics : `E_MESH_FORMAT`, `E_MESH_NOT_FOUND`, `E_MESH_INVALID` (illisible, vide, triangles tournés vers l'intérieur), `E_MESH_NOT_CLOSED`.
- **build123d** : un triangle = une face plane, cousues en une coque puis un solide (mis en cache par contenu). Il passe partout où passe un solide : booléens, STEP, interférences, MuJoCo, régions de `generate`.
- **`keep_clear = Solide`** dans une `part` ou un `component`, dans son propre repère : l'espace que l'objet doit garder libre. `ptahcad build` place cette zone avec l'instance à chaque pose vérifiée et signale toute autre instance qui y entre (`W_ASM_KEEP_CLEAR`, volume en mm³), y compris une pièce du même corps rigide (le torse qui porte la carte). Le rapport d'assemblage a une liste `keep_clear`. `E_DUPLICATE_KEEP_CLEAR` si le champ est donné deux fois (réunir les zones avec `union`). `keep_clear` devient un mot réservé.
- **Studio, onglet Scan** (premier onglet) :
  1. *Récupérer* : importer un fichier, ou l'ouvrir dans le **dossier du scanner** (`PTAHCAD_SCAN_INBOX`, par défaut `~/PtahCAD/scans`) où le logiciel du scanner exporte. C'est la connexion générique : elle marche avec tout scanner qui exporte STL, OBJ ou PLY.
  2. *Mettre d'aplomb* (`studio_api.services.scan.prepare`, déterministe) : unité devinée (moins de 5 unités : mètres), axes principaux (le plus long selon X, le plus fin selon Z), côté non scanné (bords ouverts) en bas, quarts de tour demandés ; morceaux de surface de moins de 5 % de l'aire du plus grand retirés ; surface dessinée dans des voxels (1/200 de la plus grande dimension, 400 au plus), fermée, avec un couvercle d'un voxel sur l'empreinte du côté ouvert, intérieur rempli ; si c'est encore ouvert, remplissage par colonnes depuis le plateau (enveloppe majorante, signalée) ; plus gros morceau gardé ; iso-surface lissée (cubes marchants, Taubin), simplifiée par Manifold à 4 000 triangles au plus, posée sur le plan XY et centrée.
  3. *Contraintes* : outils Trou, Zone libre et Repère, en cliquant sur le scan ; valeurs modifiables au clavier. Le repère de montage est par défaut le centre des trous, dessous, axe −Z.
  4. *Bibliothèque* : `compiler/library/scans/<id>.stl` et `compiler/library/<id>.ptah` : `<id>_envelope = mesh(...)`, `<id>_holes` (dans le repère du montage), `<id>_hole_r`, `<id>_keep_clear`, et `component <id>` avec la masse pesée, `keep_clear` et `interface under`. Le repère du fichier est déplacé au point de montage. L'objet apparaît dans la Bibliothèque de Modélisation et s'insère comme les autres.
- API : `POST /api/scan/upload?name=` (octets du fichier), `GET /api/scan/inbox`, `POST /api/scan/inbox/{nom}`, `POST /api/scan/prepare`, `POST /api/scan/save`.

## Arguments favorables
- Mesuré sur un scan simulé de la Jetson Nano (modèle du catalogue, 25 000 triangles, dessous ouvert, bruit de 0,08 mm, en mètres, incliné, une poussière) : 100,6 × 81,1 × 29,8 mm pour 100 × 80 × 29, volume +6 % (trous de fixation comblés), 3 100 triangles, 3 s ; le solide build123d (cousu) se construit en 1,5 s pour 4 600 triangles, une intersection en 0,6 s.
- Le programme reste lisible : une ligne `mesh(...)`, et des contraintes en clair qui se relisent et se corrigent.
- `keep_clear` sert aussi hors des scans : la zone de câblage d'un servo, la sortie d'air d'un ventilateur.

## Arguments défavorables
- Précision de l'ordre du voxel (0,5 mm pour 100 mm), et le remplissage comble les trous et contre-dépouilles : c'est une enveloppe, pas une pièce de référence. Les trous viennent du clic, pas d'une détection : à vérifier au pied à coulisse.
- Le fichier STL est une dépendance du programme hors du texte ; le SHA-256 dans l'IR rend un changement visible, mais un programme copié sans son fichier ne compile plus (`E_MESH_NOT_FOUND`).
- Pas de pilote de scanner : la connexion est un dossier d'échange.

## Conséquences
- Les objets du catalogue peuvent recevoir un `keep_clear` (prises des cartes) sans scan.

## Conditions de réévaluation
- Un scanner précis : ajouter son pilote (SDK ou ligne de commande du constructeur) qui dépose les fichiers dans le dossier du scanner, ou lance la numérisation depuis le studio.
- Besoin de cotes exactes (trous, alésages) : détection des cercles et des plans sur le scan, puis approximation par primitives (alternative 1) pour les zones fonctionnelles.
- Scans de plus de 200 Mo ou pièces de plus de 3 m : résolution et mémoire à revoir.
