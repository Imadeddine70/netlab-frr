"""Génère les configurations FRR et le docker compose à partir de la topologie."""
import shutil
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from netlab import topology

HERE = Path(__file__).parent


def _env():
    return Environment(
        loader=FileSystemLoader(HERE / "templates"),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def interfaces_of(topo, node):
    """Interfaces d'un noeud, déduites des liens qui le touchent."""
    result = []
    for link in topo["links"]:
        if node not in link["ends"]:
            continue
        peer = next(n for n in link["ends"] if n != node)
        result.append({
            "link": link["name"],
            "type": link["type"],
            "ip": link["ends"][node],
            "cost": link.get("cost", 10),
            "peer": peer,
            "peer_ip": link["ends"][peer],
            "peer_asn": topo["routers"].get(peer, {}).get("asn"),
        })
    return result


def router_context(topo, name):
    cfg = topo["routers"][name]
    ifaces = interfaces_of(topo, name)
    ebgp = [i for i in ifaces if i["type"] == "ebgp"]
    ospf_ifaces = [i for i in ifaces if i["type"] in ("ospf", "lan")]
    site_asn = topo["bgp"]["site_asn"]
    return {
        "name": name,
        "router_id": cfg["router_id"],
        "asn": cfg["asn"],
        "ifaces": ifaces,
        "ospf_ifaces": ospf_ifaces,
        "runs_ospf": bool(ospf_ifaces),
        "ebgp": ebgp,
        "is_border": bool(ebgp) and cfg["asn"] == site_asn,
        "is_isp": bool(ebgp) and cfg["asn"] != site_asn,
        "ospf": topo["ospf"],
        "site_prefix": topo["bgp"]["site_prefix"],
        "loopbacks": [cfg["router_id"] + "/32"] + cfg.get("extra_loopbacks", []),
    }


def generate(topo, out_dir):
    out = Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    (out / "common").mkdir(parents=True)
    for static in (HERE / "static").iterdir():
        shutil.copy(static, out / "common" / static.name)
    env = _env()
    routers = []
    for name in topo["routers"]:
        ctx = router_context(topo, name)
        routers.append(ctx)
        (out / name).mkdir()
        (out / name / "frr.conf.tpl").write_text(
            env.get_template("frr.conf.j2").render(**ctx), encoding="utf-8")
    hosts = []
    for name, cfg in topo.get("hosts", {}).items():
        hosts.append({"name": name, "gateway": cfg["gateway"],
                      "ifaces": interfaces_of(topo, name)})
    links = [dict(link, gateway=str(topology.gateway_of(link["subnet"])))
             for link in topo["links"]]
    compose = env.get_template("docker-compose.yml.j2").render(
        project=topo["project"], frr_image=topo["frr_image"],
        host_image=topo["host_image"], routers=routers, hosts=hosts, links=links)
    (out / "docker-compose.yml").write_text(compose, encoding="utf-8")
    return out
