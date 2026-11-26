#!/bin/sh
# Prépare un routeur FRR au démarrage du conteneur :
#  0. supprime la route par défaut posée par Docker ;
#  1. ajoute les adresses de loopback (identifiant du routeur, cibles de test) ;
#  2. remplace les repères @IF(<ip>)@ de la config par le vrai nom d'interface,
#     car Docker ne garantit pas l'ordre eth0/eth1/... ;
#  3. lance FRR comme le fait l'image officielle.
set -eu

# Docker installe une route par défaut vers sa passerelle (qui ne mène nulle part ici) :
# elle masquerait celle que BGP apprend, on la retire.
ip route del default 2>/dev/null || true

for lb in ${LOOPBACKS:-}; do
    ip addr add "$lb" dev lo
done

cp /templates/daemons /etc/frr/daemons
cp /templates/vtysh.conf /etc/frr/vtysh.conf
cp /templates/frr.conf.tpl /etc/frr/frr.conf

for ip in $(grep -o '@IF([0-9.]*)@' /etc/frr/frr.conf | sort -u | sed 's/@IF(\(.*\))@/\1/'); do
    ifname=$(ip -o -4 addr show | awk -v ip="$ip" '{split($4, a, "/"); if (a[1] == ip) print $2}')
    if [ -z "$ifname" ]; then
        echo "entry.sh : aucune interface pour $ip" >&2
        exit 1
    fi
    esc=$(echo "$ip" | sed 's/\./\\./g')
    sed -i "s/@IF($esc)@/$ifname/g" /etc/frr/frr.conf
done

chown frr:frr /etc/frr/daemons /etc/frr/frr.conf
chown frr:frrvty /etc/frr/vtysh.conf
chmod 640 /etc/frr/frr.conf

exec /sbin/tini -- /usr/lib/frr/docker-start
