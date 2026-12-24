# ADR-023 — Design génératif : solveur multigrille sans matrice, cas de charges, symétrie, contrôle CalculiX

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : A0 (besoin du projet : « en version qui fonctionne », captures CalculiX, BESO, PyTorch + GPU), en attente de relecture A1
- Complète : [ADR-020](ADR-020-generative-design.md)

## Contexte
ADR-020 a livré la chaîne complète (bloc `generate`, FEM voxel, BESO, lissage, STL), mais à une résolution de 2,4 mm (12 000 voxels) : le solveur assemblait la matrice et reconstruisait la hiérarchie AMG (PyAMG) à chaque itération, 4,6 s pour un seul calcul de 27 600 voxels. ADR-020 listait aussi à faire : contrôle CalculiX du résultat, cas de charges multiples, accélération GPU.

## Problème
Résoudre des grilles de 50 000 à 200 000 voxels en un temps raisonnable sur un portable sans GPU, profiter d'un GPU quand il y en a un, et donner un contrôle indépendant du résultat.

## Alternatives
1. Garder l'AMG assemblé (PyAMG) et réutiliser la hiérarchie d'une itération à l'autre : la matrice change à chaque itération (des voxels partent), la hiérarchie devient fausse.
2. **Multigrille géométrique sans matrice** sur la grille entière : `K u` = somme sur les voxels de `rho_e Ke u_e`, rassemblé par huit tranches de tableaux ; opérateurs grossiers de Galerkin calculés voxel par voxel ; lissage de Chebyshev ; résolution directe sur la grille la plus grossière.
3. Multigrille re-discrétisé (densité moyenne des huit enfants) : essayé, échoue sur des structures trouées (400 itérations de CG sans converger).
4. Déléguer à CalculiX à chaque itération (`calculix/beso`) : binaire externe, fichiers, 6 à 18 s par itération dans le prototype TOPO.

## Critères de décision
Même réponse que le solveur assemblé (vérifiable) ; itérations de CG bornées sur des structures trouées ; mémoire linéaire ; même code sur CPU et GPU ; aucune dépendance obligatoire nouvelle.

## Décision
Option 2, dans `ptahcad.topology.multigrid` :

- Disposition des tableaux par composante, `(3, nx+1, ny+1, nz+1)`, pour que le rassemblement et la dispersion soient des copies contiguës (4 fois plus rapides que la disposition par nœud, mesuré).
- Opérateur grossier de Galerkin exact : avec un transfert trilinéaire entre grilles emboîtées, `P^T K P` est une somme sur les voxels grossiers de leurs huit enfants passés par huit matrices fixes 24 × 24 ; au premier niveau c'est un produit `(n, 8) @ (8, 576)`.
- Lissage de Chebyshev de degré 3 sur `D^-1 K` (le Jacobi amorti à 0,6 diverge : la plus grande valeur propre de `D^-1 K` vaut environ 4,9 pour un hexaèdre à ν = 0,35, mesuré), borne réestimée à chaque nouvelle hiérarchie par itérations de puissance (× 1,2) ; si le CG cale, la borne est élargie (× 1,6) et le CG repart de là où il en était, deux fois au plus. Mesuré : une borne gardée depuis la première itération (pièce pleine) sous-estime le spectre quand la pièce s'amincit, et le CG cale à 400 itérations sur certaines itérations BESO ; réestimée, il reste entre 7 et 15 itérations.
- Préconditionneur en simple précision, gradient conjugué en double.
- Nœuds sans matière et nœuds fixés gelés à zéro à tous les niveaux ; grille complétée par du vide jusqu'à un multiple de 2^(niveaux-1).
- Hiérarchie gardée en cache tant que les voxels ne changent pas (cas de charges multiples) ; départ du CG depuis la solution de l'itération précédente.
- Tableaux numpy par défaut ; `backend="torch"` (ou `auto`, qui prend PyTorch seulement s'il voit un GPU CUDA) exécute opérateur, lissage et transferts en tenseurs.

DSL, deux champs du bloc `generate` :

```text
generate support {
    ...
    cases = [[(collier, (0N, 0N, -150N))],      // cas 1 : poids
             [(collier, (0N, 60N, 0N))]]        // cas 2 : poussée latérale
    symmetry = [Y]                              // plan(s) de symétrie par leur normale
}
```

- `cases` remplace `loads` (les deux ensemble : `E_GENERATE_DUPLICATE_FIELD`). Chaque cas est une charge ou une liste de charges qui agissent ensemble ; les cas agissent un par un. BESO additionne les sensibilités : la forme minimise la somme des souplesses.
- `symmetry` : `X`, `Y`, `Z` ou une liste ; plans passant par le milieu de la boîte du domaine. Les sensibilités sont moyennées avec leur image miroir, les égalités triées par orbite, et la sélection finale symétrisée.

Contrôle CalculiX (`ptahcad.topology.calculix`, `api.generate(..., verify=True)`) : les voxels finaux sont écrits en C3D8I (modes incompatibles, bien meilleurs en flexion que les hexaèdres à 8 nœuds de l'optimisation), mêmes appuis et forces nodales, un `*STEP` par cas (`*CLOAD, OP=NEW`). Retour : souplesse, déplacement max et von Mises max aux points de Gauss, par cas. Sans `ccx` installé : un avertissement, rien d'autre.

## Arguments favorables
- Mesuré : sur une structure trouée de 65 536 voxels (63 % plein), le CG multigrille converge en 34 itérations, 3,7 s, contre 43 itérations et 12,7 à 14,7 s pour l'AMG assemblé ; souplesses identiques à 1e-12 près.
- Mesuré : opérateur grossier égal à `P^T K P` assemblé à 4e-16 près ; transferts transposés l'un de l'autre.
- Mesuré : CalculiX en C3D8 redonne la souplesse de notre solveur à 1e-8 près (console 20 × 4 × 4) ; en C3D8I la console est 4 % plus souple, plus près de la théorie des poutres (5,98 contre 5,95 N·mm).
- Mesuré : PyTorch (CPU, float64) donne la même souplesse que numpy ; le GPU n'a pas pu être mesuré ici (ni le conteneur ni la machine de développement n'en ont).

## Risques
- Le multigrille travaille sur toute la grille, vide compris : à 25 % de volume, les trois quarts du calcul portent sur des zéros. Un découpage en blocs actifs le réduirait.
- Sans GPU et en numpy, une partie des opérations reste mono-cœur.
- Le contrôle CalculiX porte sur les voxels, pas sur la surface lissée : il ne voit ni les congés ni les formes exactes ajoutées.
- La symétrie suppose un domaine, des zones et des charges symétriques ; sinon la forme est symétrique mais les zones ne le sont pas.

## Conséquences
- Studio : case « Vérifier avec CalculiX » (désactivée sans `ccx`), solveur et appareil affichés (`/api/generate/capabilities`), souplesse par cas de charge, tableau CalculiX avec l'écart au modèle voxel.
- Résolution par défaut inchangée (environ 15 000 voxels) pour garder une minute de calcul ; `voxel = 1.2mm` donne environ 100 000 voxels.
- À faire : blocs actifs, contrainte de porte-à-faux pour l'impression, extra `gpu` (PyTorch) mesuré sur une vraie carte.
