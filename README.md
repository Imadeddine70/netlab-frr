# netlab-frr : un réseau multi-sites décrit en code

Un petit réseau d'entreprise à deux sites, simulé sur un seul PC avec des routeurs
**FRRouting** (logiciel de routage réel) dans des conteneurs Docker. Un seul fichier,
`topology.yml`, décrit le réseau ; les configurations des routeurs et le `docker compose`
sont **générés** (Jinja2), puis **vérifiés et mesurés** par des scripts.

## Schéma

```
                    isp (AS 65000)  203.0.113.1 = "Internet" simulé
                   /               \  eBGP
        (hosta)--ra ------10------ rb--(hostb)        AS 65001, OSPF zone 0
         10.0.1.0/24 \             /  10.0.2.0/24
                      20  rc  20
```

- `ra`–`rb` : lien direct (coût OSPF 10). `ra`–`rc`–`rb` : chemin de secours (coût 20 + 20).
- `ra` et `rb` parlent BGP avec `isp` : ils annoncent l'agrégat `10.0.0.0/16`, reçoivent une
  route par défaut, et la redistribuent dans OSPF.
- Filtres BGP (prefix-lists) : on n'accepte que la route par défaut, on n'annonce que l'agrégat.

## Utilisation

```powershell
pip install -r requirements-dev.txt
python -m pytest                 # tests du générateur (sans Docker)
python -m netlab up              # génère, démarre, attend la convergence
python -m netlab check           # vérifie OSPF, BGP, routes, pings
python -m netlab converge        # coupe ra-rb pendant un ping et mesure la coupure
python -m netlab status          # voisins, sessions et tables de routage
python -m netlab down
```

## Ce qui est vérifié

| Niveau | Quoi | Comment |
|---|---|---|
| Sans Docker | topologie cohérente (adresses, sous-réseaux, passerelles), configs générées, compose | `pytest` (24 tests) |
| Avec Docker | adjacences OSPF Full, sessions BGP établies, routes apprises par le bon protocole, pings de bout en bout | `netlab check` |
| Avec Docker | temps de coupure quand le lien direct tombe | `netlab converge` |

## Résultats mesurés

`python -m netlab check` : adjacences OSPF Full, sessions BGP établies, routes apprises par le
bon protocole, pings de bout en bout (dont vers l'« Internet » simulé).

`python -m netlab converge` : on coupe le lien direct `ra`–`rb` pendant deux pings continus
(`hosta` vers `hostb` et l'inverse, un paquet toutes les 0,1 s). 3 essais par scénario,
Docker Desktop sous Windows, FRR 10.2.1.

| Panne | Coupure observée | Pourquoi |
|---|---|---|
| Interface mise `down` sur `ra` (détectée) | 0 à 0,1 s | `ra` le sait tout de suite et l'annonce par `rc` (LSA) : `rb` n'attend pas ses timers |
| Paquets émis jetés, interface `up` (silencieuse) | 0,6 à 0,8 s | seule l'expiration des hello (dead interval 1 s) révèle la panne |

Dans les deux cas le chemin bascule de `ra`→`rb` (direct) vers `ra`→`rc`→`rb`.
`results/convergence.json` contient la dernière exécution (ici la panne silencieuse, relancée
seule après une première série complète) ; un `python -m netlab converge` complet le régénère.

Lecture honnête : la résolution est de 0,1 s (intervalle de ping), le laboratoire tourne sur
une seule machine (pas de délai de propagation réel), et ces temps dépendent des timers
volontairement agressifs (`dead-interval minimal`). Avec les timers par défaut d'OSPF (40 s),
la panne silencieuse durerait plus de 30 s.

## Choix de conception

- **Un seul fichier source** : on ne retouche jamais une config de routeur à la main.
- **Nom d'interface résolu au démarrage** (`entry.sh`) : Docker ne garantit pas l'ordre
  `eth0/eth1`, la config repose donc sur des adresses IP.
- **OSPF rapide** : `dead-interval minimal` + `hello-multiplier 3` (détection en ~1 s).
  C'est un choix de laboratoire ; BFD serait la solution de production.
- **OSPF en unicast** : le réseau Docker laisse passer l'unicast mais pas le multicast entre
  conteneurs (constaté avec tcpdump : les hello `224.0.0.5` de l'autre routeur n'arrivent jamais).
  Les voisins sont donc déclarés (`point-to-multipoint non-broadcast` + `neighbor`). Sur du matériel
  réel, on resterait en multicast.
- **Réseaux Docker non `internal`** : un réseau `internal` jette tout paquet dont la source
  n'est pas dans son sous-réseau, ce qui casse le routage entre sites (constaté : OSPF/BGP
  fonctionnent, mais aucun paquet ne traverse un routeur). On les déclare normaux, avec le NAT
  désactivé (`enable_ip_masquerade: false`) pour que rien ne sorte vers Internet.
- **Panne simulée** : `ip link set <interface> down` dans le routeur, pas une suppression de
  conteneur, pour que l'autre côté ne la détecte que par expiration des hello.

## Limites (honnêtes)

- Les conteneurs reproduisent bien le routage, pas les **commutateurs** : pas de VLAN ni de
  spanning-tree réels ici.
- La mesure de coupure a une résolution de 0,1 s (intervalle de ping) et inclut le trajet aller
  et retour.
- Phase 1 seulement : la segmentation (nftables, DMZ), le tunnel WireGuard et la détection
  d'intrusion viendront ensuite.
