# ADR-009 — Unités et dimensions physiques

- Statut : Accepté
- Date : 2026-10-25
- Décideurs : A1, A2, A3

## Contexte
Le brief exige une vérification statique des dimensions et des unités canoniques internes. Il impose aussi que `longueur + angle` soit une erreur.

## Problème
Quel modèle de dimension et quelle représentation numérique utiliser ?

## Alternatives
1. Pint ou astropy.units à l'exécution.
2. Vecteur de dimensions propre, vérifié statiquement, avec conversion SI exacte.

## Critères de décision
Vérification avant toute évaluation, exactitude (le cas 2 doit donner 41 mm exactement), aucune dépendance lourde dans le noyau.

## Décision
Option 2, dans `ptahcad.units`.
- Les dimensions de base sont la longueur, la masse, le temps et **l'angle plan**, avec des exposants rationnels (`Fraction`). L'angle est une dimension à part entière pour que `1mm + 1deg` soit refusé. En conséquence, `sin`, `cos` et `tan` exigent un `Angle` et retournent un `Scalar`.
- Les types nommés sont `Scalar`, `Length`, `Area`, `Volume`, `Mass`, `Angle`, `Time`, `Force`, `Torque`, `Pressure` et `Density`.
- Les unités canoniques sont celles du SI (m, kg, s, rad). Chaque facteur de conversion vaut `rationnel × π^k`, ce qui rend les degrés exacts en symbolique (`45deg → π/4`). Le pliage de constantes passe en `float` dès qu'un π apparaît.
- `x ^ e`, quand `x` a une dimension, exige un exposant écrit avec des littéraux numériques, pour que la dimension du résultat ne dépende pas de la valeur d'un paramètre (que l'on pourra surcharger).

## Arguments favorables
Les erreurs sont détectées avant toute exécution. Les conversions sont exactes. Aucune dépendance n'est ajoutée.

## Arguments défavorables
Le couple et l'énergie ont la même dimension et ne sont pas distingués. Les unités composées ne supportent qu'un seul `/` et pas de `*` (`Nm` est une unité atomique).

## Conséquences
Les comparaisons de constantes non exactes utilisent une tolérance **purement relative** de 1e-12. Une tolérance absolue exprimée en SI dépendrait de la dimension : 1e-15 m³ n'est pas négligeable pour un micro-volume. Conséquence : `cos(90deg) == 0` est faux, car il vaut 6e-17. Une égalité exacte n'est garantie que pour des valeurs rationnelles.

## Conditions de réévaluation
Ajouter le courant et la température quand les actionneurs et capteurs (jalon 5) en auront besoin.
