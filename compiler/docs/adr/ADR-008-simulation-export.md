# ADR-008 — Masses, export MJCF et vérification MuJoCo

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A3, A1, A0

## Contexte
Jalon 5 du brief : matériaux, masses et inerties, géométrie de collision, export MJCF, exécution MuJoCo. Le numéro 008 était réservé à la « représentation cinématique », couverte en pratique par le System IR (ADR-014) et ADR-007 ; il sert ici à l'export de simulation, qui en est la suite directe.

## Décision
- **Matériaux dans le DSL** : `material = PLA` (constantes `PLA`, `PETG`, `ABS`, `ALUMINIUM`, densités nominales pleines), `material = density(1.1g/cm^3)` ou `material = lumped(9g)` (masse catalogue d'un composant, répartie uniformément dans son enveloppe). Le matériau est facultatif pour `check`, `build` et `kinematics`, obligatoire pour `sim` (`E_SIM_NO_MATERIAL`). Il ne peut pas dépendre d'une inconnue (`E_MATERIAL_NOT_CONSTANT`).
- **Masses** : volume, centre et matrice d'inertie mesurés sur le B-Rep par OpenCascade (`BRepGProp`), multipliés par la densité ; combinaison par corps rigide avec le théorème de Huygens-Steiner. Un composant `lumped` sans enveloppe devient une masse ponctuelle (`W_SIM_POINT_MASS`, inertie d'une sphère de 1 mm). Pas de modèle de remplissage (infill) : une pièce imprimée est supposée pleine.
- **MJCF** : un `<body>` par corps rigide, repère = placement au repos de son premier membre, imbrication en largeur depuis le corps au sol (fixé au monde). Chaque liaison est déclarée dans le corps qu'elle déplace, axe et ancre pris sur l'interface parente au repos ; si c'est le côté parent du System IR qui bouge, l'axe est inversé, de sorte que la coordonnée MuJoCo est **la même** que celle du System IR. `inertiafromgeom="false"` : les inerties viennent de nos calculs. Les maillages sont les STL de chaque partie (mm, `scale="0.001 …"`), utilisés pour la collision (enveloppe convexe dans MuJoCo). Sortie déterministe.
- **Servos** : une liaison qui utilise une interface `output` reçoit un actionneur `<position>` avec `kp` = 1 N·m/rad et `kv` = 0,01 N·m·s/rad par défaut, réglables (`--kp`, `--kv`). Ce sont des valeurs de stabilité, **pas** des données constructeur ; pas de limite de couple pour l'instant.
- **Vérifications exécutées par `ptahcad sim`**, chacune avec un diagnostic : poses MuJoCo (cinématique directe) comparées au System IR sur la grille 2n + 1 (`E_SIM_POSE_MISMATCH`, tolérance 1e-6) ; masse totale MuJoCo comparée au calcul (`E_SIM_MASS_MISMATCH`) ; simulation courte servos à 0, état fini (`E_SIM_UNSTABLE`).
- **Boucles fermées** : refusées avec `E_SIM_LOOP` (les contraintes d'égalité MJCF ne sont pas implémentées). Rien n'est supprimé en silence.
- Le paquet `ptahcad.sim` se place entre `api` et `assembly` dans les couches ; seul `ptahcad.sim.run` importe MuJoCo, à la demande (extra `sim`).

## Résultats mesurés (2026-10-25, MuJoCo 3.17.0)
- Bras de `hinge.ptah` : 4,96 g, centre (35 ; 0 ; 2,5) mm, Izz égal à m(L² + l²)/12 à 1e-9 près.
- Poses : écart max 2,2e-16 sur le cas 3, sur EXP-001 (5 poses) et sur un pendule dont la liaison est déclarée dans le sens inverse.
- Masse totale : 24,8 g (cas 3) et 24,324 g (EXP-001), identique dans MuJoCo.
- Pendule libre (bras PLA sur axe horizontal, lâché à l'horizontale) : période mesurée dans MuJoCo 0,45750 s pour 0,45751 s attendus (4·√(I/mgd)·K(sin 45°)), écart 2e-5, limité par le pas de 1 ms ; le test tolère 0,5 %.
- Servo qui tient le même bras contre la gravité (kp = 0,5) : affaissement final 1,8247 mrad, conforme à kp·q = m·g·d·cos q à 2e-6 près ; le test tolère 0,1 %.

## Limites
Pas de limite de couple ni de modèle de servo réel (bande morte, vitesse), pas de frottement articulaire, pas de capteurs, pas de boucles fermées, collision par enveloppes convexes des maillages, pas de sol. Les valeurs des SG90 de l'exemple sont illustratives.
