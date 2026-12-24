# ADR-014 — System IR d'abord, DSL gelé

- Statut : Remplacé (le gel du DSL est levé ; le System IR est conservé)
- Date : 2026-10-25
- Décideurs : A0

## Contexte
L'étude des projets proches ([related-work](../research/2026-10-25-related-work.md)) montre que la génération CAO par LLM (text-to-cad, Zoo KCL) et l'assemblage robotique par agent (RobotCAD) existent déjà. En revanche, aucun de ces projets ne déduit la géométrie et la cinématique d'exigences résolues par des solveurs.

## Problème
Faut-il continuer à investir dans le DSL Lark avant d'avoir démontré la valeur du modèle mécatronique ?

## Alternatives
1. Poursuivre le DSL (jalons 2 à 4 tels que prévus).
2. Geler le DSL, construire le System IR avec une API Python déclarative, et le mesurer sur EXP-001.
3. Abandonner le langage et adopter KCL comme front-end.

## Décision
Option 2.
- Le parser et l'analyseur du jalon 1 restent dans le dépôt, testés, mais ne reçoivent plus de nouvelles constructions.
- Les modules `units`, `diagnostics` et `symbolic` sont des fondations du System IR.
- Le front-end initial du System IR est une API Python de dataclasses immuables (composants, interfaces, corps, articulations, contraintes), exécutable par un LLM sans parser.
- Le DSL sera réévalué après EXP-001 : il ne sera repris que si une mesure montre qu'il réduit les erreurs des LLM ou qu'il rend possible une vérification que l'API Python ne permet pas.

## Conséquences
La feuille de route est réordonnée (ROADMAP.md) : System IR, puis interfaces de composants, articulations et contraintes d'assemblage, puis build123d, puis export URDF/MJCF.

## Conditions de réévaluation
Résultats d'EXP-001, ou moteur KCL exécutable localement.
