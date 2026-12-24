# ADR-025 — Simulation des circuits : modèles en DSL, solveur nodal, contrôle ngspice

- Statut : Proposé
- Date : 2026-12-21
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
ADR-024 décrit les cartes (composants, placements, nets) sans rien dire de leur comportement électrique. Il faut simuler les circuits. La question à laquelle elle doit répondre : la carte tient-elle sa tension de 3,3 V, combien consomme-t-elle, combien de temps tient la batterie quand le moteur tourne, et quelles broches sont oubliées.

## Problème
Donner à chaque composant un modèle électrique écrit dans le langage, assembler le circuit d'une carte à partir de ses nets, le résoudre (point de repos et transitoire) et vérifier le résultat contre un simulateur de référence, sans rendre ngspice obligatoire.

## Alternatives
1. Exporter la netlist SPICE et laisser ngspice tout faire (ngspice devient une dépendance de la simulation).
2. Modèles comportementaux dans `stdlib/pcb/circuit.ptah` (enregistrements `{kind, nodes, values}`), un solveur nodal modifié (MNA) en Python dans le compilateur, et la même netlist écrite pour ngspice qui recalcule le point de repos quand il est installé.
3. PySpice ou une bibliothèque de simulation Python complète.

## Critères de décision
Modèles en DSL (rien de natif hormis la lecture des enregistrements) ; erreurs à la ligne ; résultat identique à ngspice à 1 mV près sur le point de repos ; pas de dépendance obligatoire au-delà de numpy ; une petite carte simulée en moins de 5 s.

## Décision
Alternative 2.
- Unités : une cinquième dimension de base, le courant (I). Types `Current`, `Voltage`, `Resistance`, `Capacitance`, `Inductance`, `Power`, `Charge`, `Frequency` ; unités `A mA uA nA`, `V mV kV`, `ohm kohm Mohm Ω kΩ MΩ`, `F uF nF pF`, `H mH uH nH`, `W mW uW`, `C mAh Ah`, `Hz kHz MHz`, `us ns h`.
- `stdlib/pcb/circuit.ptah` : `resistor`, `capacitor`, `inductor`, `voltage`, `pulse`, `step`, `current`, `diode`, `regulator` (LDO avec chute de tension et courant de repos), `charger` (chargeur Li-ion à courant constant), `switch` (interrupteur commandé par une tension), `load`, `bridge` (pont en H de quatre interrupteurs), `battery` (source et résistance interne, capacité), `motor` (résistance et bobine), `transient(stop, step)`. Chaque élément nomme ses nœuds par le nom d'une broche du composant ; `"~x"` est un nœud interne.
- `pcb.chip(..., model = [...])` porte le modèle d'une puce ; `pcb.put(..., model = ...)` le remplace pour une instance. Les résistances, condensateurs et LED de `pcb.parts` prennent leur valeur (`r`, `c`, `vf`).
- Bloc `board` : deux champs facultatifs, `circuit` (éléments propres à la carte : batterie, moteur, stimuli) et `simulate` (le transitoire à jouer).
- Solveur `ptahcad.circuit` : MNA, Newton avec limitation des pas de tension et repli par montée progressive des sources, jacobienne par différences finies locales, transitoire par Euler implicite. Diagnostics `E_CIRCUIT_*` (élément mal formé, pas de masse, système singulier, non-convergence) et `W_CIRCUIT_*` (nœud en l'air, régulateur en chute, écart avec ngspice).
- Ajouts du 2026-12-22 pour la carte des moteurs du bipède : `converter` (la puissance passe, au rendement près), `limiter` (fusible électronique : une résistance qui sature à son courant), et une continuation du point de repos quand Newton échoue : les interrupteurs sont d'abord résolus avec un seuil très doux, puis de plus en plus raide. Sans elle, un transistor qui commute l'alimentation de sa propre grille (protection des batteries) ne converge pas.
- Rapport : tensions des nets, courant et puissance de chaque élément, sources avec autonomie (capacité divisée par le courant moyen du transitoire), courbes du transitoire, netlist SPICE et écart maximal avec ngspice.
- Studio : `POST /api/circuit`, onglet Simulation > Électronique.

## Arguments favorables
- Mesuré sur une carte d'essai (32 éléments) : 3,299 V sur V3V3, écart maximal avec ngspice 0,06 mV, simulation en 2,5 s avec un transitoire de 2 ms au pas de 1 µs.
- Un nouveau composant ne touche pas le compilateur : son modèle est une liste d'éléments en DSL.
- Carte des moteurs du bipède (132 éléments, 128 composants) : écart avec ngspice sur le point de repos affiché à 0,0000 mV ; marche, court-circuit et arrêt d'urgence joués en 40 ms au pas de 50 µs.
- Les oublis du schéma remontent comme diagnostics (une broche reliée à une seule résistance, par exemple).

## Arguments défavorables
- Modèles comportementaux simples : pas de modèle SPICE des fabricants, pas de capacités parasites, pas de modèle thermique.
- Le transitoire en Euler implicite amortit les oscillations ; il ne convient pas à l'analyse de stabilité d'une boucle.
- Les régulateurs et le chargeur sont modélisés par des sources commandées lissées : leur comportement près de la coupure est approché.

## Conséquences
- Le placement automatique (fil d'optimisation électronique) pourra pondérer les nets par leur courant simulé.
- ngspice reste facultatif ; sans lui le rapport le dit et donne la netlist.

## Conditions de réévaluation
- Un circuit qui demande des modèles SPICE de fabricants (.lib) ou de l'analyse fréquentielle (AC, bruit) : passer à l'alternative 1 pour ces analyses.
- Un écart avec ngspice supérieur à 1 mV sur un exemple réel.
