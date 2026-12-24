# ADR-028 — Câblage d'un assemblage : fiches, câbles et leurs validateurs

- Statut : Proposé
- Date : 2026-12-22
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
Un programme décrit un robot (`assembly`) et sa carte (`board`), sans rien dire du lien entre les deux. La carte du mini bipède a 5 prises et le robot 15 servos : le compte est bon, car les servos se suivent sur chaque câble, mais rien dans le programme ne le disait ni ne le vérifiait. Un servo oublié passait sans un mot.

## Problème
Que le compilateur refuse un robot dont un moteur, un ordinateur ou un capteur n'est branché nulle part, sans connaître ni servo ni carte particulière.

## Alternatives
1. Une assertion dans la bibliothèque du robot (5 + 5 + 2 + 2 + 1 = 15) : elle compare le programme à lui-même et ne nomme pas l'oubli.
2. Une fonction qui compte les instances d'un assemblage, à utiliser dans des `assert` : générale, mais elle ne voit ni les doublons, ni le sens des fils, ni le connecteur.
3. Une interface électrique sur les composants et des câbles entre elles, comme les interfaces mécaniques et les liaisons.

## Critères de décision
L'oubli est une erreur de `ptahcad check`, qui nomme les composants ; rien de propre aux servos dans le compilateur ; les programmes existants restent valides ; la liste de câblage sort du même texte.

## Décision
Alternative 3.
- `interface bus = pcb.plug(contacts, chained, current)` : un enregistrement de la bibliothèque, lu par le compilateur. Le catalogue donne les contacts de chaque servo et s'il se chaîne (Feetech STS : oui ; servos PWM : non).
- `cable NOM = [carte.J2, a.bus, b.bus]` dans l'assemblage, avec `cable` pour seul mot-clé nouveau. Les bouts sont des noms, pas des textes : une faute de frappe est signalée.
- `ptahcad.semantic.wiring` vérifie, dès le contrôle des types : tout est branché, une seule fois, contact sur contact dans le même ordre, sur des broches reliées, sans dépasser le courant du connecteur (`rating`).
- Un composant dont la sortie (`output`) entraîne une liaison est un moteur : sans fiche, il est signalé aussi. On ne peut donc pas échapper au contrôle en oubliant la fiche.
- Le rang d'un composant sur son câble est son adresse sur le bus : `ptahcad wiring` en donne la liste, à suivre pour numéroter les servos avant le montage.

## Arguments favorables
- Sur la version précédente du bipède, l'avertissement nomme les 15 moteurs. Sur la nouvelle, enlever un servo d'un câble ou en ajouter un seizième au robot est une erreur qui le nomme.
- Choisir un servo PWM dans le catalogue est refusé : il ne se chaîne pas et n'a pas de contact `DATA`.

## Arguments défavorables
- Les batteries ne sont pas des bouts de câble : leurs pastilles sont créées à partir du même nombre que le pack.
- La longueur des câbles et leur chemin ne sont pas vérifiés.
- Le courant comparé est celui en continu ; les pointes restent bornées par les fusibles de la carte et vérifiées par la simulation du circuit.

## Conséquences
- `cable` ne peut plus être un nom dans un programme.
- Un programme qui a une carte et un moteur mais aucun câble reçoit un avertissement.

## Conditions de réévaluation
- Un assemblage dont les câbles passent par des connecteurs intermédiaires ou se divisent en étoile.
