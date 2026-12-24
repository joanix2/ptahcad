# ADR-033 — De la carte décrite dans le DSL à la commande : tracer, contrôler, exporter

- Statut : Proposé
- Date : 2026-12-23
- Décideurs : besoin du projet ; relecture A1 et A8 en attente

## Contexte
ADR-024 décrit une carte, ADR-025 la simule, ADR-026 la place. Restaient les pistes, les contrôles d'électronicien et les fichiers du fabricant : on ne pouvait rien commander. L'outil et l'agent doivent être autonomes pour quelqu'un qui ne connaît pas l'électronique. Et que le placement optimisé laissait beaucoup de liaisons qui se croisent : ADR-026 mesurait des longueurs, jamais des croisements.

## Problème
Donner, pour une carte écrite en `.ptah`, un verdict en français (« commandable », ou ce qui l'empêche) et le dossier à envoyer au fabricant, sans qu'un humain doive ouvrir KiCad, et sans que le verdict repose sur une règle cachée ou sur un contrôle qui n'a pas pu être fait.

## Alternatives
1. **Tracé** : (a) routeur écrit ici ; (b) Freerouting, programme GPL séparé, par fichiers DSN et SES ; (c) routeur en ligne (DeepPCB, service payant).
2. **Cuivre et règles de dessin** : (a) `pcbnew`, le Python de KiCad, dans un processus séparé ; (b) écrire notre remplissage et notre DRC ; (c) Gerber écrits à la main.
3. **Contrôles électriques** : (a) l'ERC de KiCad, qui ne connaît que des types de broches ; (b) les limites des fiches techniques, écrites avec chaque puce, comparées au circuit simulé et au cuivre réel ; (c) relecture par un modèle de langage.
4. **Croisements** : (a) les compter dans le coût du recuit ; (b) les laisser au routeur.

## Critères de décision
Ce qui sort est vérifié par un autre programme que celui qui l'a écrit ; chaque seuil est dans une bibliothèque `.ptah` ou un fichier de données, avec sa source ; tout marche hors ligne et gratuitement ; une carte de 130 pièces en quelques minutes ; un contrôle impossible est dit, jamais compté comme réussi.

## Décision
1b, 2a, 3b, 4a. Le paquet `ptahcad.electronics` ne connaît aucune puce, aucun fabricant, aucune carte.

- **Placement** : les croisements comptent dans le coût, mesurés entre pastilles sur l'arbre couvrant de chaque net (`pcb/ratsnest.py`). Les pastilles viennent des empreintes KiCad quand elles sont là. Le cuivre que demande chaque courant (longueur × largeur) compte aussi : les liaisons de puissance se raccourcissent d'abord. Sur deux couches, les alimentations sont de vraies liaisons, sans plan pour les porter.
- **Broches** : `choices` nomme les nets dont la broche importe peu et le motif des fonctions qui leur conviennent. Le recuit échange aussi ces broches ; chaque fonction ne sert qu'une fois.
- **Composant en plusieurs morceaux** : `piece` donne un nom commun aux supports d'un module ou à des puces en chaîne ; broches, fonctions et relecture se comptent alors sur l'ensemble. C'est ce qui permet à l'optimiseur de répartir 24 servos sur trois registres et les 26 broches d'un Pico sur ses deux supports.
- **Deux charges** : `worst` dimensionne le cuivre et les contacts, `lasting` la chaleur. Une carte de robot donne 11 A pendant une seconde, pas pendant une heure : dimensionner la chaleur sur la pointe demanderait un radiateur inutile.
- **Découplage** : le placeur donne à chaque groupe de pastilles d'alimentation son condensateur, le plus petit qui suffit, et le tire vers lui ; la relecture contrôle ensuite chaque groupe.
- **Deux faces** : une pastille qui traverse la carte gêne aussi les composants de l'autre face.
- **Le langage** gagne six champs de `board` : `fab` (ce que le fabricant sait faire et ses tarifs, `pcb.fab`), `review` (la sévérité du contrôle, `pcb.review`), `delivery` (port, droits et taxes d'un pays, `pcb.delivery`), `worst` (le cas de charge le plus dur, en éléments de circuit), `uses` (la fonction que prend chaque broche d'un microcontrôleur), `choices` (celles que le placeur peut changer). Une puce gagne `facts`, les limites de sa fiche technique (`pcb.datasheet` : `volts`, `amps`, `watts`, `heat`, `bypass`, `level`, `pull`, `can`, `swing`, `listens`, `mark`) et `rating`. Deux textes s'ajoutent avec `+`. Une dimension nouvelle, la température (`K`, `degC`), comptée depuis 0 °C.
- **Courants** : le pire cas est résolu (point de repos), puis chaque net reçoit son courant, broche par broche (`demand.py`).
- **Largeurs** : la plus grande de l'échauffement (IPC-2221) et de la chute de tension permise. Les gros courants passent par des plans, partagés entre nets par distance pondérée (`pour.py`), pas par des pistes.
- **Tracé** : quatre essais de Freerouting en parallèle, vraiment différents (`ways` dans `route.py`). Quatre couches : signaux dehors seulement, ou aussi sur la couche des alimentations, en pistes larges ou fines. Deux couches : pistes fines, trous moins chers, dessus en travers et dessous en long, pistes larges. Un routeur est un joueur : une pièce déplacée de 0,1 mm peut doubler la tension perdue, et l'essai qui relie le plus de pastilles n'est pas celui qui en perd le moins. Chaque essai qui en relie le plus est donc dessiné jusqu'au bout et jugé (pastilles sans liaison, règles, tension perdue, chaleur), et la meilleure carte est gardée. Sur deux couches, le dessous est un plan de masse partagé : une piste y coûte trois fois plus, et il arrive au routeur déjà rempli. Puis KiCad remplit les plans et contrôle ses règles ; les trous de couture qui ne joignent rien sont retirés.
- **Bords et vis** : le routeur ne connaît que l'écart entre deux pistes. Des bandes interdites le tiennent à la distance que le fabricant demande des bords et des trous, et hors des têtes de vis (`heads`).
- **Plans repris** : un plan de courant ne coupe jamais une pastille de la masse de son plan, un passage est rouvert autour des pistes. Après remplissage, une liaison qui perd encore trop de tension voit ses plans élargis, une ou deux fois, et le nouveau tracé n'est gardé que s'il perd moins.
- **Cuivre réel** : chaque net parcouru par un courant est résolu comme une feuille résistive (pas de 0,1 mm, toutes les couches, les trous métallisés) : tension perdue, watts, endroit le plus serré. Ces watts et ceux des puces donnent la température de la carte, plaque mince et air immobile (`copper.py`).
- **Contrôle** (`review.py`) : chaque limite de fiche comparée au repos, au pire cas et à toute la durée de la simulation ; découplage présent et assez près ; fonctions possibles et différentes pour les broches d'un microcontrôleur ; prise et stock de chaque pièce ; fichiers relus et comptés.
- **Machines** : l'écart entre deux pièces est comparé à ce que l'usine demande pour ces deux boîtiers (`spacing` de `fab`, la table publiée par JLCPCB). Trop serré, c'est un avertissement : l'usine pose souvent la pièce quand même, avec plus de défauts.
- **Démarrage** : le programme gravé dans une puce écoute certaines broches (note AN2606 pour les STM32) ; une prise sur l'une d'elles peut l'empêcher de recevoir un nouveau programme. `listens` le dit, le placeur évite ces broches et la relecture les signale.
- **Prix** (`price.py`) : pièces au prix du stock, circuits nus, montage (machines, main, références à installer, finition selon l'écart entre broches), port, droits et TVA. Tous les tarifs sont dans `pcb/fab.ptah` et `pcb/delivery.ptah`, avec leur source et leur date. Sans tarif, pas de prix : jamais un prix partiel donné pour entier.
- **Verdict** (`order.py`, `findings.py`) : `error`, `warning`, `note`. « Commandable » demande zéro `error` et que chaque étape ait pu être faite. Les phrases sont dans `words/fr.toml` et `words/en.toml`.
- **Noms imprimés** (`legend.py`) : chaque prise, bouton et voyant porte son nom, plus près de lui que de tout autre ; s'il est trop long, son repère (`J4`). Les + et - des alimentations passent avant tout le reste, et le placeur leur garde la place. Un signe n'est jamais plus près d'une autre pastille : lu de travers, il ferait brancher à l'envers. Un signe peut être un mot : `mark("NC_VBUS", "USB")` dit de quel côté va la prise d'un Pico posé sur ses deux supports, sur la carte et sur les images. Une prise qui entre dans les deux sens et dont rien d'imprimé ne dit le sens est un avertissement ; un signe au milieu exact ne compte pas, et celui d'une rangée suffit pour toute la rangée.
- **Fichiers** : Gerber et perçage par `kicad-cli`, nomenclature et positions pour JLCPCB, schéma et couches en image, `COMMANDER.md` (que faire sur le site), `report.json`.
- **Vue en 3D** (`solid.py`) : la carte routée sort en VRML par KiCad, avec ses vraies pistes et le solide de chaque pièce, puis devient un seul fichier `.glb` et une page HTML autonome (tourner, voir dessus et dessous, cacher les pièces, le nom de chaque prise et de la pièce sous la souris). Les solides de KiCad sont un paquet à part (`kicad-packages3d`) : une pièce sans solide est dessinée comme une boîte à ses vraies dimensions, prises de l'empreinte et de sa hauteur. La vue n'est jamais nécessaire pour commander : si KiCad échoue, c'est une remarque.
- `ptahcad place fichier.ptah`, `ptahcad order fichier.ptah`, `ptahcad doctor` (outils présents, commande pour installer les autres).
- **Simulation** : quatre façons de trouver le point de repos, la dernière étant une mise sous tension simulée ; les éléments linéaires forment une seule matrice (le contrôle complet de la grande carte passe de plus de 120 s à 7 s). Élément nouveau : la source de courant commandée. Une charge (`load`) ne tire rien tant qu'elle n'a pas de tension. Un pas de temps trop brusque (des fils inversés remis à l'endroit) se résout par les mêmes méthodes ; une simulation qui n'arrive pas au bout est une erreur du contrôle, jamais un silence.

## Arguments favorables
- Carte du mini bipède (130 pièces, 98 nets, 4 couches) : 0 liaison manquante, 0 règle enfreinte, 433 limites contrôlées, 56 mV perdus au plus, 73 °C au point le plus chaud (air à 40 °C, tous les fusibles à 95 % de leur courant), 42 références sur 42 en stock ; 3 à 4 minutes.
- Le solveur de cuivre redonne R = L/(σ·e·l) à 6 % près sur une piste droite, et l'échauffement moyen P/(h·S).
- Ce contrôle a trouvé de vrais défauts dans notre propre carte : une puce en rupture de stock, une référence qui n'existe plus, 6 liaisons laissées ouvertes, des broches sans niveau défini.

## Arguments défavorables
- KiCad et Freerouting (GPL) doivent être installés pour tracer et exporter. Ils restent des programmes séparés, appelés par fichiers ; le compilateur seul n'en dépend pas (ADR-011).
- Les limites des fiches sont recopiées à la main : une erreur de copie donne un contrôle faux. Chaque puce cite sa fiche, et une puce sans `facts` est signalée.
- Pas de contrôle de compatibilité électromagnétique, de l'impédance de l'USB (2 cm, 12 Mbit/s : sans objet ici), ni de vieillissement. La stabilité des alimentations repose sur les valeurs de leur fiche.
- La résistance thermique d'une puce sur notre cuivre est celle de sa fiche : la température de jonction est une estimation.
- Les tarifs sont recopiés de pages publiques, le port est celui de l'Allemagne faute d'un tarif pour la France, et le prix du site au moment de payer reste le seul qui compte.
- Le stock change tous les jours : un relevé de plus d'une semaine est signalé, et le site du fabricant reste le dernier juge.

## Conséquences
- Une carte qui n'a ni `fab` ni `review` ne se commande pas (`E_PCB_NO_RULES`).
- Toute puce nouvelle doit porter son numéro LCSC et ses `facts`.
- Commander et payer restent des gestes humains.

## Conditions de réévaluation
- Premier exemplaire fabriqué : comparer tensions et températures mesurées au rapport.
- Une carte qui demande une paire différentielle rapide ou plus de 6 couches.
- Freerouting abandonné, ou un routeur libre qui prend mieux en compte les plans.
