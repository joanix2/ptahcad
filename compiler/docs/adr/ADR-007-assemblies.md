# ADR-007 — Assemblages dans le DSL

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A3, A1, A0

## Décision
- Syntaxe : `component` (acheté, géométrie facultative), `interface NOM = genre(...)` dans les parties, `assembly { instance, ground, joint }`. Six nouveaux mots réservés (`component`, `interface`, `assembly`, `instance`, `ground`, `joint`). `origin` et `axis` restent des noms d'arguments ordinaires ; les genres d'interfaces et de liaisons sont des noms réservés de fonctions intégrées, pas des mots-clés.
- Les références `instance.interface` sont une expression `member` de la grammaire, refusée hors de `ground` et `joint` (`E_MEMBER_OUTSIDE_ASSEMBLY`).
- Le vérificateur valide noms, parties, interfaces, genre de liaison, arguments et dimension des limites, avec des spans. La cohérence mécanique (genres compatibles, interface réutilisée, instance non rattachée, boucle non fermée) reste la responsabilité du **System IR** (IR-001) ; ses diagnostics reçoivent le span de la déclaration concernée.
- `ptahcad.assembly` abaisse le programme typé vers le System IR après résolution : les repères d'interface sont évalués avec les valeurs des inconnues ; l'axe Z est aligné sur `axis` par l'arc le plus court (Rx(π) pour −Z, comme dans IR-001).
- Interférences : volume d'intersection entre instances de corps rigides différents, au repos puis à chaque borne de chaque liaison seule (2n + 1 poses). Signalées par `W_ASM_INTERFERENCE` (avertissement : un contact voulu donne un volume nul, pas une interférence).

## Résultats
- Cas 3 (`examples/hinge.ptah`) : 1 DDL, extrémité du bras en (75, 0, 15) mm au repos et (0, 75, 15) mm à 90°, aucune interférence sur 3 poses, STEP d'assemblage de 2 solides.
- EXP-001 dans le DSL (`examples/two_servo_arm.ptah`) : 2 DDL, axe du coude en (85,35 ; 0 ; 56,4) mm, identique à l'API Python du System IR ; 4 solides, aucune interférence sur 5 poses × 5 paires.

## Limites
Une partie n'est pas paramétrable par instance (deux instances d'une même partie sont identiques). La grille de poses ne combine pas les liaisons entre elles. Pas de contrainte d'assemblage résolue par un solveur (les positions viennent des repères, pas d'un système d'équations).
