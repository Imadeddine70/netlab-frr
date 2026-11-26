"""Pilotage du laboratoire : générer, démarrer, vérifier, mesurer la reconvergence."""
import argparse
import json
import statistics
import subprocess
import time
from pathlib import Path

from netlab import parse, render, topology

BUILD = Path("build")
COMPOSE = BUILD / "docker-compose.yml"


def sh(cmd, check=True):
    """Exécute une commande, renvoie sa sortie texte."""
    res = subprocess.run(cmd, capture_output=True, text=True)
    if check and res.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}\n{res.stdout}{res.stderr}")
    return res.stdout


def vtysh(router, command):
    return sh(["docker", "exec", router, "vtysh", "-c", command])


def vtysh_json(router, command):
    return json.loads(vtysh(router, command))


def host_ip(topo, node):
    for link in topo["links"]:
        if node in link["ends"]:
            return link["ends"][node]
    raise KeyError(node)


def ifname_for(router, ip):
    """Nom réel de l'interface portant cette adresse dans le conteneur."""
    out = sh(["docker", "exec", router, "ip", "-o", "-4", "addr", "show"])
    for line in out.splitlines():
        fields = line.split()
        if fields[3].split("/")[0] == ip:
            return fields[1]
    raise RuntimeError(f"aucune interface {ip} sur {router}")


def expected_ospf_neighbors(topo, router):
    return sum(1 for link in topo["links"]
               if link["type"] == "ospf" and router in link["ends"])


def expected_bgp_peers(topo, router):
    return {link["ends"][next(n for n in link["ends"] if n != router)]
            for link in topo["links"] if link["type"] == "ebgp" and router in link["ends"]}


def wait_converged(topo, timeout=90):
    """Attend que toutes les adjacences OSPF soient Full et les sessions BGP établies."""
    deadline = time.time() + timeout
    while True:
        problems = []
        for router in topo["routers"]:
            want = expected_ospf_neighbors(topo, router)
            if want:
                got = parse.count_full_neighbors(
                    vtysh_json(router, "show ip ospf neighbor json"))
                if got != want:
                    problems.append(f"{router}: OSPF {got}/{want}")
            peers = expected_bgp_peers(topo, router)
            if peers:
                got = parse.established_peers(vtysh_json(router, "show bgp summary json"))
                if got != peers:
                    problems.append(f"{router}: BGP {len(got)}/{len(peers)}")
        if not problems:
            return
        if time.time() > deadline:
            raise TimeoutError("réseau non convergé : " + ", ".join(problems))
        time.sleep(2)


def ping(src, dst, count=3):
    res = subprocess.run(["docker", "exec", src, "ping", "-c", str(count), "-W", "1", dst],
                         capture_output=True, text=True)
    return res.returncode == 0


def cmd_generate(args):
    topo = topology.load(args.topology)
    render.generate(topo, BUILD)
    print(f"configurations générées dans {BUILD}/")


def cmd_up(args):
    cmd_generate(args)
    sh(["docker", "compose", "-f", str(COMPOSE), "up", "-d", "--force-recreate"])
    topo = topology.load(args.topology)
    print("démarrage... attente de la convergence")
    wait_converged(topo)
    print("réseau convergé")


def cmd_down(args):
    sh(["docker", "compose", "-f", str(COMPOSE), "down"])


def cmd_status(args):
    topo = topology.load(args.topology)
    for router in topo["routers"]:
        print(f"=== {router} ===")
        if expected_ospf_neighbors(topo, router):
            print(vtysh(router, "show ip ospf neighbor"))
        if expected_bgp_peers(topo, router):
            print(vtysh(router, "show bgp summary"))
        print(vtysh(router, "show ip route"))


def cmd_check(args):
    topo = topology.load(args.topology)
    sc = topo["scenarios"]
    a, b = sc["converge"]["src_host"], sc["converge"]["dst_host"]
    wait_converged(topo)
    results = []

    def record(name, ok):
        results.append(ok)
        print(("PASS  " if ok else "FAIL  ") + name)

    for router in topo["routers"]:
        if expected_ospf_neighbors(topo, router):
            n = parse.count_full_neighbors(vtysh_json(router, "show ip ospf neighbor json"))
            want = expected_ospf_neighbors(topo, router)
            record(f"{router} : {n} voisin(s) OSPF Full", n == want)
    for router in topo["routers"]:
        peers = expected_bgp_peers(topo, router)
        if peers:
            got = parse.established_peers(vtysh_json(router, "show bgp summary json"))
            record(f"{router} : BGP établi avec {', '.join(sorted(peers))}", got == peers)

    route = parse.best_route(vtysh_json("ra", "show ip route 10.0.2.0/24 json"))
    record("ra apprend 10.0.2.0/24 par OSPF", bool(route) and route["protocol"] == "ospf")
    route = parse.best_route(vtysh_json("ra", "show ip route 0.0.0.0/0 json"))
    record("ra apprend la route par défaut par BGP", bool(route) and route["protocol"] == "bgp")
    route = parse.best_route(vtysh_json("rc", "show ip route 0.0.0.0/0 json"))
    record("rc apprend la route par défaut par OSPF", bool(route) and route["protocol"] == "ospf")
    route = parse.best_route(vtysh_json("isp", "show ip route 10.0.0.0/16 json"))
    record("isp apprend l'agrégat 10.0.0.0/16 par BGP", bool(route) and route["protocol"] == "bgp")

    record(f"{a} -> {b}", ping(a, host_ip(topo, b)))
    record(f"{b} -> {a}", ping(b, host_ip(topo, a)))
    record(f"{a} -> Internet simulé ({sc['internet_target']})", ping(a, sc["internet_target"]))
    record(f"{b} -> Internet simulé ({sc['internet_target']})", ping(b, sc["internet_target"]))

    ok = all(results)
    print(f"\n{sum(results)}/{len(results)} vérifications réussies")
    return 0 if ok else 1


def start_ping(src, dst, interval, count):
    return subprocess.Popen(
        ["docker", "exec", src, "ping", "-i", str(interval), "-c", str(count), "-W", "1", dst],
        stdout=subprocess.PIPE, text=True)


def drop_tx(router, ifname, action, topo):
    """Jette tout ce que le routeur émet sur cette interface, sans la mettre 'down'.

    Un conteneur d'outils partage la pile réseau du routeur (--net container:...).
    OUTPUT couvre le trafic du routeur (OSPF), FORWARD le trafic qu'il fait suivre.
    """
    flag = "-D" if action == "clear" else "-I"
    script = (f"iptables {flag} OUTPUT -o {ifname} -j DROP && "
              f"iptables {flag} FORWARD -o {ifname} -j DROP")
    sh(["docker", "run", "--rm", "--net", f"container:{router}", "--cap-add", "NET_ADMIN",
        topo["host_image"], "sh", "-c", script])


def inject(topo, mode, router, ifname):
    if mode == "admin":
        sh(["docker", "exec", router, "ip", "link", "set", ifname, "down"])
    else:
        drop_tx(router, ifname, "set", topo)


def clear(topo, mode, router, ifname):
    if mode == "admin":
        sh(["docker", "exec", router, "ip", "link", "set", ifname, "up"])
    else:
        drop_tx(router, ifname, "clear", topo)


MODES = {"admin": "interface mise 'down' (panne détectée par le routeur)",
         "silent": "paquets émis jetés par iptables (panne silencieuse, vue par les timers)"}


def measure(topo, mode, args):
    sc = topo["scenarios"]["converge"]
    link = next(link for link in topo["links"] if link["name"] == sc["cut_link"])
    ifname = ifname_for(sc["cut_on"], link["ends"][sc["cut_on"]])
    src, dst = sc["src_host"], sc["dst_host"]
    dest_prefix = next(link["subnet"] for link in topo["links"] if dst in link["ends"])
    interval, count = 0.1, int(round(args.duration / 0.1))
    runs = []
    for n in range(1, args.runs + 1):
        wait_converged(topo)
        before = parse.best_route(vtysh_json(sc["observe_router"],
                                             f"show ip route {dest_prefix} json"))
        fwd = start_ping(src, host_ip(topo, dst), interval, count)
        rev = start_ping(dst, host_ip(topo, src), interval, count)
        time.sleep(args.cut_at)
        inject(topo, mode, sc["cut_on"], ifname)
        time.sleep(3)
        after = parse.best_route(vtysh_json(sc["observe_router"],
                                            f"show ip route {dest_prefix} json"))
        lost = {}
        for label, proc in (("aller", fwd), ("retour", rev)):
            out, _ = proc.communicate()
            sent, received = parse.parse_ping(out)
            lost[label] = sent - received
        clear(topo, mode, sc["cut_on"], ifname)
        worst = max(lost.values())
        run = {"run": n, "lost_forward": lost["aller"], "lost_reverse": lost["retour"],
               "outage_s": round(worst * interval, 2),
               "nexthop_before": before and before["nexthops"],
               "nexthop_after": after and after["nexthops"]}
        runs.append(run)
        print(f"  essai {n}: perdus aller={lost['aller']} retour={lost['retour']} "
              f"-> coupure ~ {run['outage_s']} s ; "
              f"chemin {run['nexthop_before']} -> {run['nexthop_after']}")
        time.sleep(2)
    outages = [r["outage_s"] for r in runs]
    return {"description": MODES[mode], "ping_interval_s": interval, "runs": runs,
            "min_s": min(outages), "median_s": statistics.median(outages),
            "max_s": max(outages)}


def cmd_converge(args):
    """Coupe un lien pendant deux pings continus (aller et retour) et mesure la coupure."""
    topo = topology.load(args.topology)
    modes = list(MODES) if args.mode == "both" else [args.mode]
    summary = {"link_cut": topo["scenarios"]["converge"]["cut_link"]}
    for mode in modes:
        print(f"[{mode}] {MODES[mode]}")
        summary[mode] = measure(topo, mode, args)
        res = summary[mode]
        print(f"  => min {res['min_s']} s, médiane {res['median_s']} s, max {res['max_s']} s "
              f"(résolution {res['ping_interval_s']} s)\n")
    Path("results").mkdir(exist_ok=True)
    Path("results/convergence.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print("détail dans results/convergence.json")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="netlab", description=__doc__)
    parser.add_argument("--topology", default="topology.yml")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, func in [("generate", cmd_generate), ("up", cmd_up), ("down", cmd_down),
                       ("status", cmd_status), ("check", cmd_check)]:
        sub.add_parser(name).set_defaults(func=func)
    conv = sub.add_parser("converge")
    conv.add_argument("--runs", type=int, default=3)
    conv.add_argument("--mode", choices=["both", "admin", "silent"], default="both")
    conv.add_argument("--duration", type=float, default=15.0, help="durée du ping (s)")
    conv.add_argument("--cut-at", type=float, default=4.0, help="instant de la coupure (s)")
    conv.set_defaults(func=cmd_converge)
    args = parser.parse_args(argv)
    return args.func(args) or 0
