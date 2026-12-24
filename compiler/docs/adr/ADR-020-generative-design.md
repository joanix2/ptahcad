# ADR-020 — Design génératif (optimisation topologique) dans le DSL

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : A0, en attente de relecture A1

## Contexte
Il faut, dans l'onglet Optimisation du studio, la chaîne vue dans « Generative design on your own PC » : zones à garder et zones interdites (accès barre, accès tube), appuis et charges, calcul par éléments finis, BESO, « simulate, trim, repeat », lissage des voxels, export STL. L'ancien dépôt Rust avait un noyau SIMP (M7) sans reconstruction de surface ni export ; le prototype TOPO de décembre (BESO numpy, contrôle CalculiX) convergeait mais prenait 6 à 18 s par itération pour 12 600 éléments (656 s au total).

## Problème
Décrire un problème de design génératif dans le texte (source de vérité), le résoudre en un temps compatible avec un usage interactif, et produire une pièce imprimable avec ce que le calcul garantit et ne garantit pas.

## Alternatives
1. Bloc `generate` à champs nommés, régions = expressions Solid ordinaires ; FEM voxel hexaédrique en numpy/scipy, gradient conjugué préconditionné par multigrille algébrique (PyAMG) avec les six modes rigides ; BESO à suppression franche ; marching cubes + lissage de Taubin + booléens Manifold.
2. CalculiX + `calculix/beso` en sous-processus : solveur de référence, mais binaire externe, fichiers .inp, et pas d'itérations visibles dans le navigateur.
3. PyTorch sur GPU : la machine de développement et le conteneur n'ont pas de GPU ; ajoute une dépendance lourde.

## Critères de décision
Fonctionne sans binaire externe ni GPU ; une itération en moins d'une seconde pour ~15 000 voxels ; résultat vérifiable (cas analytiques) ; diagnostics catalogués ; le texte reste la seule source.

## Décision
Option 1. Syntaxe :

```text
generate support {
    domain = espace                     // Solid : ce que la pièce peut occuper
    keep = [collier, pattes]            // Solid ou liste : toujours plein
    avoid = [tube, trous, acces]        // Solid ou liste : toujours vide
    fixed = pattes                      // appuis : nœuds bloqués
    loads = [(collier, (0N, 0N, -150N))]  // (région, force) ou liste
    volume = 0.25                       // fraction du domaine gardée
    voxel = 2mm  min_member = 6mm  modulus = 2.1GPa  poisson = 0.35
    material = PETG  iterations = 80
}
```

Couche `ptahcad.topology` (au niveau de `ptahcad.sim`, extra `topo`) : `fem.py` (Hex8, assemblage, AMG-CG, énergie, von Mises), `beso.py` (filtre de sensibilité en cône, moyenne avec l'itération précédente, taux d'évolution 3 %, admission 2 %, convergence sur 2 × 5 itérations à 0,2 %, morceaux détachés des appuis retirés), `surface.py` (voxélisation par parité de rayons, iso-surface au niveau qui conserve le volume, Taubin, booléens Manifold), `make.py` (du bloc typé au résultat). `api.generate(…, progress=…, dry_run=…)`.

## Arguments favorables
- Mesuré : traction d'un barreau (ν = 0, charges nodales cohérentes) : souplesse exacte à 1e-6 ; flexion d'une console 40 × 8 × 8 : à moins de 10 % de Timoshenko.
- Mesuré : console 48 × 16 × 16 voxels (12 288), volume 30 % : 65 itérations, 50 s, convergée ; 0,4 à 0,9 s par itération (contre 6 à 18 s pour le prototype à taille égale).
- Mesuré : `examples/support_tube.ptah` (12 000 voxels de 2,4 mm) : 56 itérations, 48 à 61 s, 25 % du volume, 42,9 cm³ (54 g de PETG).
- La surface lissée garde le volume des voxels à 2 % près et reste une variété fermée (contrôlée par Manifold).

## Risques
- Ce n'est pas un certificat de résistance : minimisation de la souplesse, matériau élastique linéaire isotrope, petits déplacements, contrainte estimée au centre des voxels. Affiché comme tel dans le studio.
- Résolution limitée (200 000 voxels au plus) ; les détails plus fins que le voxel viennent des formes exactes de `keep` et `avoid`.
- Une seule combinaison de charges par bloc ; pas de contrainte d'impression (porte-à-faux) ni de symétrie imposée.

## Conséquences
- Le studio lance le calcul en tâche de fond (`/api/generate/start`, suivi par interrogation), montre chaque itération et la forme finale colorée par von Mises, et télécharge le STL.
- À faire : contrôle CalculiX facultatif du résultat final, cas de charges multiples, contraintes de fabrication FDM, accélération GPU si un GPU est présent.
