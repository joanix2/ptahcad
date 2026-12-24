# Architecture Decision Records

Consulter les ADR existants avant toute proposition de changement architectural.

| ADR | Titre | Statut |
|---|---|---|
| [001](ADR-001-language-philosophy.md) | Philosophie du langage | Accepté |
| [002](ADR-002-parser-architecture.md) | Architecture du parser (Lark LALR) | Accepté |
| [003](ADR-003-typed-ast.md) | AST non typé puis AST typé | Accepté |
| [004](ADR-004-geometry-ir.md) | Geometry IR | Accepté |
| [005](ADR-005-build123d-backend.md) | Backend géométrique (build123d) | Accepté |
| [006](ADR-006-constraint-solving.md) | Solveurs de contraintes (Z3, SymPy) | Accepté |
| [007](ADR-007-assemblies.md) | Assemblages dans le DSL | Accepté |
| [008](ADR-008-simulation-export.md) | Masses, export MJCF et vérification MuJoCo | Accepté |
| [009](ADR-009-units-and-dimensions.md) | Unités et dimensions physiques | Accepté |
| [010](ADR-010-diagnostics.md) | Modèle d'erreurs et de diagnostics | Accepté |
| [011](ADR-011-dependency-licensing.md) | Licences des dépendances | Accepté (à compléter à chaque ajout) |
| [013](ADR-013-greenfield-python-compiler.md) | Nouveau compilateur Python à côté du PtahCAD Rust | Accepté |
| [014](ADR-014-system-ir-first.md) | System IR d'abord, DSL gelé | Remplacé |
| [016](ADR-016-sketches-solvespace.md) | Esquisses 2D contraintes, SolveSpace en extra | Proposé |
| [017](ADR-017-laser-boxes.md) | Boîtes à découpe laser décrites dans le DSL | Remplacé par ADR-022 |
| [018](ADR-018-studio-web.md) | Studio web : Dioxus, FastAPI, texte source de vérité | Proposé |
| [019](ADR-019-pcb-jlcpcb.md) | Cartes électroniques pour JLCPCB (à venir) | Remplacé par ADR-024 |
| [020](ADR-020-generative-design.md) | Design génératif (optimisation topologique) dans le DSL | Proposé |
| [021](ADR-021-laser-cut.md) | Pièces plates à découper au laser (`laser_cut`) | Proposé |
| [022](ADR-022-functions-and-libraries.md) | Fonctions pures, listes à la compilation, bibliothèque standard en DSL | Proposé |
| [023](ADR-023-topology-solver.md) | Design génératif : multigrille sans matrice, cas de charges, symétrie, contrôle CalculiX | Proposé |
| [024](ADR-024-pcb-in-the-dsl.md) | Cartes électroniques : bibliothèque `pcb` et bloc `board` | Proposé |
| [025](ADR-025-circuit-simulation.md) | Simulation des circuits : modèles en DSL, solveur nodal, contrôle ngspice | Proposé |
| [026](ADR-026-component-placement.md) | Placement automatique des composants d'une carte | Proposé |
| [028](ADR-028-wiring.md) | Câblage d'un assemblage : fiches, câbles et leurs validateurs | Proposé |
| [029](ADR-029-minimum-member-and-smoothing.md) | Épaisseur minimale imprimable (buse) et surfaces lisses des pièces générées | Proposé |
| [030](ADR-030-scanned-objects.md) | Objets scannés : `mesh(...)`, `keep_clear` vérifié dans les assemblages, onglet Scan | Proposé |
| [031](ADR-031-text.md) | Texte en relief ou gravé : `text`, contours livrés avec le compilateur | Proposé |
| [032](ADR-032-measured-scans.md) | Cotes mesurées sur un scan : faces, trous, échelle | Accepté |
| [033](ADR-033-electronics-chain.md) | De la carte à la commande : tracer, contrôler, exporter (`fab`, `review`, `facts`, `ptahcad order`) | Proposé |
| [035](ADR-035-board-program.md) | Le programme des cartes : un seul par puce, la carte dans un texte, essayé sur une puce simulée | Proposé |
| [036](ADR-036-placer-in-rust.md) | Le placement des cartes : un recuit en Rust, livré en WebAssembly | Proposé |

Chaque ADR est rédigé quand la décision doit réellement être prise, avec un essai exécutable à l'appui.

## Procédure

1. Copier [TEMPLATE.md](TEMPLATE.md) vers `ADR-NNN-titre-court.md`, avec le numéro libre suivant (ou le numéro réservé).
2. Remplir toutes les sections. Distinguer ce qui a été mesuré de ce qui est annoncé par la documentation d'une bibliothèque.
3. Statut `Proposé` tant que l'orchestrateur (A0) et l'architecte (A1) ne l'ont pas relu, puis `Accepté`.
4. Un ADR accepté ne se réécrit pas : on le marque `Remplacé par ADR-NNN`.
5. Ne pas écrire d'ADR pour une décision triviale ou facilement réversible.
