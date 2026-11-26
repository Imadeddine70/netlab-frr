"""Chargement et validation de topology.yml."""
import ipaddress
from pathlib import Path

import yaml


class TopologyError(ValueError):
    pass


def load(path="topology.yml"):
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    validate(data)
    return data


def gateway_of(subnet):
    """Première adresse utilisable : réservée à la passerelle Docker."""
    return next(ipaddress.ip_network(subnet).hosts())


def validate(topo):
    nodes = set(topo["routers"]) | set(topo.get("hosts", {}))
    if set(topo["routers"]) & set(topo.get("hosts", {})):
        raise TopologyError("un nom est utilisé à la fois pour un routeur et un hôte")
    networks = []
    seen_ips = {}
    names = set()
    for link in topo["links"]:
        name = link["name"]
        if name in names:
            raise TopologyError(f"lien en double : {name}")
        names.add(name)
        net = ipaddress.ip_network(link["subnet"])
        for other_name, other in networks:
            if net.overlaps(other):
                raise TopologyError(f"sous-réseaux qui se chevauchent : {name} et {other_name}")
        networks.append((name, net))
        if link["type"] not in ("ospf", "ebgp", "lan"):
            raise TopologyError(f"{name} : type inconnu {link['type']}")
        ends = link["ends"]
        if len(ends) != 2:
            raise TopologyError(f"{name} : un lien relie exactement deux noeuds")
        if link["type"] in ("ospf", "ebgp") and not all(n in topo["routers"] for n in ends):
            raise TopologyError(f"{name} : un lien {link['type']} relie deux routeurs")
        for node, ip in ends.items():
            if node not in nodes:
                raise TopologyError(f"{name} : noeud inconnu {node}")
            addr = ipaddress.ip_address(ip)
            if addr not in net:
                raise TopologyError(f"{name} : {ip} n'est pas dans {net}")
            if addr == gateway_of(link["subnet"]):
                raise TopologyError(f"{name} : {ip} est réservée à la passerelle Docker")
            if ip in seen_ips:
                raise TopologyError(f"adresse {ip} utilisée deux fois ({seen_ips[ip]}, {name})")
            seen_ips[ip] = name
    for host, cfg in topo.get("hosts", {}).items():
        if not any(host in link["ends"] for link in topo["links"]):
            raise TopologyError(f"hôte {host} sans lien")
        if cfg["gateway"] not in seen_ips:
            raise TopologyError(f"hôte {host} : passerelle {cfg['gateway']} inconnue")
    for rname, cfg in topo["routers"].items():
        if not any(rname in link["ends"] for link in topo["links"]):
            raise TopologyError(f"routeur {rname} sans lien")
        ipaddress.ip_address(cfg["router_id"])
