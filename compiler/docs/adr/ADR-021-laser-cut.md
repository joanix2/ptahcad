# ADR-021 — Pièces plates à découper au laser (`laser_cut`)

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : A0, en attente de relecture A1

## Contexte
Une pièce faite de deux plaques de PEHD de 4,9 mm qui s'emboîtent se décrivait par un script Python à part. `laser_box` ne sait faire que des boîtes. Il faut pouvoir écrire n'importe quelle pièce plate dans le DSL et obtenir le fichier de découpe.

## Problème
Passer d'une pièce du DSL (un solide CSG) à un contour de découpe compensé du trait laser, sans dupliquer la géométrie dans une seconde description 2D.

## Alternatives
1. Bloc `laser_cut` qui liste des `part` ordinaires ; chaque pièce est réalisée en CAO, tessellée et coupée à mi-épaisseur (manifold3d) ; kerf par décalage à onglets ; imbrication existante de `laser_box`.
2. Un type « profil 2D » avec ses propres opérations booléennes et une extrusion : deux langages de géométrie à maintenir.
3. Section exacte OpenCascade (arcs conservés) : plus précise, mais plus de code pour orienter les faces et relier les fils.

## Critères de décision
Le texte reste la seule source ; une seule géométrie pour la vue 3D, le STL et la découpe ; précision de découpe à mieux que 0,05 mm ; diagnostics explicites quand une pièce n'est pas une plaque.

## Décision
Option 1. Une pièce est une plaque si un côté de sa boîte englobante vaut `thickness` à 0,02 mm près (Z, puis Y, puis X). Une pièce en plusieurs morceaux est refusée. Lister une pièce deux fois la découpe deux fois. La couche `ptahcad.laser` reste sous les backends : l'API lui passe la fonction `realise` du backend build123d.

## Conséquences
Toute pièce plate du DSL se découpe. Les arcs deviennent des polylignes (tessellation à 0,01 mm).

Gravure (2026-12-22) : `engrave = {piece = solide}`. Le solide est coupé par le même plan que la pièce et sa section est gravée ; c'est le même geste qu'un outil soustrait à une plaque, sans type 2D ni calque de plus. La gravure est donnée à part, et non dans la `part`, parce qu'elle n'existe qu'à la fabrication : la pièce, son STL et sa masse ne changent pas. Le texte se grave en donnant `text(...)` à `engrave` ([ADR-031](ADR-031-text.md)).

Rangement serré (2026-12-23) : `tight = true` range les pièces par leur vraie forme (`ptahcad.laser.tight`). Chaque pièce devient un masque de cases de 1 mm, élargi de la moitié de l'écart ; une corrélation dit d'un coup toutes les places libres, dans les quatre sens, fenêtres comprises. Sans dépendance de plus, et déterministe. Les polygones de non-recouvrement seraient exacts, mais demandent bien plus de code pour gagner moins d'un millimètre par pièce. Le rangement par rectangles reste le défaut : ses planches ne changent pas.

## Risques
Tessellation grossière sur de très grands rayons ; décalage à onglets sur des angles très aigus (limité par `max(k, 0.1)`).

## Vérification prévue
Porte-téléphone : masses égales au générateur Python à 0,1 g près ; trous, copies, kerf, gravure et refus testés (`tests/integration/test_laser_cut.py`).
