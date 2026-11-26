import ipaddress
import re

import pytest
import yaml

from netlab import parse, render, topology


@pytest.fixture(scope="module")
def topo():
    return topology.load("topology.yml")


@pytest.fixture(scope="module")
def build(topo, tmp_path_factory):
    return render.generate(topo, tmp_path_factory.mktemp("build") / "out")


def conf(build, name):
    return (build / name / "frr.conf.tpl").read_text()


def test_topology_is_valid(topo):
    assert set(topo["routers"]) == {"ra", "rb", "rc", "isp"}


def test_every_router_gets_a_config(topo, build):
    for name in topo["routers"]:
        assert (build / name / "frr.conf.tpl").exists()


def test_router_ids_are_in_configs(topo, build):
    for name, cfg in topo["routers"].items():
        assert f"router-id {cfg['router_id']}" in conf(build, name)


def test_ospf_interface_count(topo, build):
    ra = conf(build, "ra")
    # ra : 2 liens OSPF (rb, rc) + 1 LAN passive
    assert ra.count("ip ospf network point-to-multipoint non-broadcast") == 2
    assert ra.count("ip ospf passive") == 1
    assert "dead-interval minimal hello-multiplier 3" in ra


def test_link_costs_prefer_direct_path(build):
    ra = conf(build, "ra")
    block = ("description ra-rb\n ip ospf area 0\n"
             " ip ospf network point-to-multipoint non-broadcast\n")
    assert block + " ip ospf cost 10" in ra
    assert "ip ospf cost 20" in ra


def test_only_border_routers_run_bgp_as_site(build):
    assert "router bgp 65001" in conf(build, "ra")
    assert "router bgp 65001" in conf(build, "rb")
    assert "router bgp" not in conf(build, "rc")
    assert "router bgp 65000" in conf(build, "isp")


def test_ospf_neighbors_are_declared_for_unicast_hellos(build):
    # Docker ne transporte pas le multicast entre conteneurs : hello en unicast
    ra = conf(build, "ra")
    assert " neighbor 10.255.1.3\n" in ra   # rb
    assert " neighbor 10.255.2.3\n" in ra   # rc
    assert " neighbor 198.51.100" not in ra.split("router ospf")[1].split("router bgp")[0]


def test_isp_does_not_run_ospf(build):
    assert "router ospf" not in conf(build, "isp")


def test_border_routers_originate_default_and_filter_bgp(build):
    for name in ("ra", "rb"):
        text = conf(build, name)
        assert "default-information originate" in text
        assert "prefix-list DEFAULT-IN in" in text
        assert "prefix-list SITE-OUT out" in text
    assert "default-information" not in conf(build, "rc")


def test_isp_filters_what_it_accepts(build):
    text = conf(build, "isp")
    assert "prefix-list SITE-IN in" in text
    assert "ip prefix-list SITE-IN seq 5 permit 10.0.0.0/16" in text


def test_interface_markers_match_router_addresses(topo, build):
    for name in topo["routers"]:
        mine = {i["ip"] for i in render.interfaces_of(topo, name)}
        markers = set(re.findall(r"@IF\(([0-9.]+)\)@", conf(build, name)))
        assert markers <= mine
        if name == "isp":  # aucune interface OSPF : pas de repère
            assert not markers
        else:
            assert markers


def test_compose_has_all_services_and_networks(topo, build):
    compose = yaml.safe_load((build / "docker-compose.yml").read_text())
    assert set(compose["services"]) == set(topo["routers"]) | set(topo["hosts"])
    assert set(compose["networks"]) == {link["name"] for link in topo["links"]}
    for net in compose["networks"].values():
        # pas "internal" : Docker y jetterait les paquets routés (source hors sous-réseau)
        assert not net.get("internal")
        assert net["driver_opts"]["com.docker.network.bridge.enable_ip_masquerade"] == "false"


def test_compose_service_networks_match_links(topo, build):
    compose = yaml.safe_load((build / "docker-compose.yml").read_text())
    for name in list(topo["routers"]) + list(topo["hosts"]):
        expected = {i["link"]: i["ip"] for i in render.interfaces_of(topo, name)}
        got = {n: cfg["ipv4_address"] for n, cfg in compose["services"][name]["networks"].items()}
        assert got == expected


def test_hosts_use_their_router_as_gateway(topo, build):
    compose = yaml.safe_load((build / "docker-compose.yml").read_text())
    cmd = compose["services"]["hosta"]["command"][-1]
    assert "default via 10.0.1.254" in cmd


def test_isp_has_extra_loopback(build):
    compose = yaml.safe_load((build / "docker-compose.yml").read_text())
    assert "203.0.113.1/32" in compose["services"]["isp"]["environment"]["LOOPBACKS"]


@pytest.mark.parametrize("mutation, message", [
    (lambda t: t["links"][1].update(subnet="10.255.1.0/29"), "chevauchent"),
    (lambda t: t["links"][0]["ends"].update(rb="10.255.1.2"), "deux fois"),
    (lambda t: t["links"][0]["ends"].update(rb="10.255.1.1"), "passerelle"),
    (lambda t: t["links"][0]["ends"].update(rb="10.99.0.3"), "n'est pas dans"),
    (lambda t: t["links"][0]["ends"].update(zz="10.255.1.4"), "exactement deux"),
])
def test_invalid_topologies_are_rejected(mutation, message):
    topo = yaml.safe_load(open("topology.yml"))
    mutation(topo)
    with pytest.raises(topology.TopologyError, match=message):
        topology.validate(topo)


def test_all_addresses_belong_to_their_subnet(topo):
    for link in topo["links"]:
        net = ipaddress.ip_network(link["subnet"])
        for ip in link["ends"].values():
            assert ipaddress.ip_address(ip) in net


def test_parse_ospf_neighbors():
    sample = {"neighbors": {"2.2.2.2": [{"nbrState": "Full/-"}],
                            "3.3.3.3": [{"nbrState": "Init/-"}]}}
    assert parse.count_full_neighbors(sample) == 1


def test_parse_bgp_peers():
    sample = {"ipv4Unicast": {"peers": {"198.51.100.2": {"state": "Established"},
                                        "198.51.100.10": {"state": "Active"}}}}
    assert parse.established_peers(sample) == {"198.51.100.2"}


def test_parse_best_route():
    sample = {"10.0.2.0/24": [
        {"protocol": "ospf", "selected": True, "nexthops": [{"ip": "10.255.1.3"}]},
        {"protocol": "bgp", "selected": False, "nexthops": [{"ip": "1.1.1.1"}]}]}
    assert parse.best_route(sample) == {"protocol": "ospf", "nexthops": ["10.255.1.3"]}
    assert parse.best_route({}) is None


def test_parse_ping_summary():
    text = "150 packets transmitted, 147 received, 2% packet loss, time 14900ms"
    assert parse.parse_ping(text) == (150, 147)
    assert parse.parse_ping("9 packets transmitted, 9 packets received, 0% packet loss") == (9, 9)
    with pytest.raises(ValueError):
        parse.parse_ping("rien")
