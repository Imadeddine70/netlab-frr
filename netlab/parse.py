"""Lecture des sorties de FRR (vtysh ... json) et de ping. Pur Python, testable sans Docker."""
import re


def _walk(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from _walk(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _walk(item)


def count_full_neighbors(ospf_json):
    """Nombre de voisins OSPF à l'état Full dans 'show ip ospf neighbor json'."""
    return sum(1 for d in _walk(ospf_json)
               if str(d.get("nbrState", "")).startswith("Full"))


def established_peers(bgp_json):
    """Adresses des voisins BGP Established dans 'show bgp summary json'."""
    peers = set()
    for d in _walk(bgp_json):
        table = d.get("peers")
        if isinstance(table, dict):
            for addr, info in table.items():
                if isinstance(info, dict) and info.get("state") == "Established":
                    peers.add(addr)
    return peers


def route_entries(route_json):
    """Liste à plat des routes dans 'show ip route <prefix> json'."""
    entries = []
    for value in route_json.values():
        if isinstance(value, list):
            entries.extend(v for v in value if isinstance(v, dict))
    return entries


def best_route(route_json):
    """Route sélectionnée (protocole, prochains sauts) ou None."""
    for entry in route_entries(route_json):
        if entry.get("selected"):
            hops = [n.get("ip") for n in entry.get("nexthops", []) if n.get("ip")]
            return {"protocol": entry.get("protocol"), "nexthops": hops}
    return None


PING_RE = re.compile(r"(\d+) packets transmitted, (\d+) (?:packets )?received")


def parse_ping(text):
    """(envoyés, reçus) depuis le résumé d'iputils ping."""
    match = PING_RE.search(text)
    if not match:
        raise ValueError("résumé de ping introuvable")
    return int(match.group(1)), int(match.group(2))
