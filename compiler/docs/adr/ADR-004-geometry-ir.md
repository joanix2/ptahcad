# ADR-004 — Geometry IR

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A1, A4, A0

## Contexte
Le jalon 2 doit produire des solides à partir des parties du programme typé, sans lier le compilateur à un noyau CAO.

## Décision
- `ptahcad.geometry.ir` : nœuds immuables `Box`, `Cylinder`, `Sphere`, `Union`, `Intersection`, `Difference`, `Translate`, `Rotate`, en SI exact (`Fraction`) quand la source est rationnelle. Les primitives sont centrées sur l'origine ; les cylindres suivent Z (sémantique des built-ins du jalon 1).
- Chaque nœud garde son span source, exclu de l'égalité, pour localiser les erreurs.
- `ptahcad.geometry.lower` interprète l'arbre typé par filtrage de motifs, sans `eval`/`exec`. Les inconnues prennent leur valeur dans une affectation (solution d'un solveur, ou `--set`) ; sans valeur, `E_GEOM_UNRESOLVED_UNKNOWN`.
- Volume analytique des primitives et boîte englobante calculables sans backend. La boîte est marquée `exact=False` dès qu'une opération CSG ou une rotation quelconque la rend seulement englobante.
- JSON versionné (`GEOMETRY_FORMAT_VERSION = 1`), valeurs exactes sous forme de chaînes (`"1/25"`).
- import-linter interdit `build123d` et `OCP` dans `ptahcad.geometry`.

## Conséquences
Un autre backend (CadQuery, OpenSCAD, un noyau maillé) consommera le même IR. Les opérations futures (congés, chanfreins, extrusions d'esquisses) seront de nouveaux nœuds, chacun avec un diagnostic `E_BACKEND_UNSUPPORTED` explicite côté backend.
