# Getting online for the extras (cuore D120). The configurator sources this when
# extras are picked and there's no connection; test/unit/connect-test.sh drives
# it with fake commands. A cable connects by itself (systemd-networkd); Wi-Fi
# goes through iwd, which the live system runs.

# The mirror the extras come from; reaching it is what "online" means here.
CUORE_ONLINE_URL=${CUORE_ONLINE_URL:-https://geo.mirror.pkgbuild.com/}

cuore_online() {
  curl --silent --head --max-time 6 --output /dev/null "$CUORE_ONLINE_URL"
}

# The first Wi-Fi interface, if there is one.
cuore_wifi_device() {
  iw dev 2>/dev/null | awk '$1 == "Interface" { print $2; exit }'
}

# Visible networks as "name|security|signal", strongest first, as iwd lists
# them. Names may contain spaces; the security column is the last word before
# the signal stars.
cuore_wifi_networks() {
  local device=$1
  iwctl station "$device" scan >/dev/null 2>&1 || true
  sleep "${CUORE_WIFI_SCAN_WAIT:-3}"
  iwctl station "$device" get-networks 2>/dev/null |
    sed -E 's/\x1b\[[0-9;]*m//g' |
    awk '
      NF < 3 { next }
      $(NF - 1) ~ /^(psk|open|8021x|wep|owe)$/ && $NF ~ /^\*+$/ {
        name = ""
        start = ($1 == ">") ? 2 : 1
        for (i = start; i < NF - 1; i++) name = name (name == "" ? "" : " ") $i
        if (name != "" && name != "Network") print name "|" $(NF - 1) "|" length($NF)
      }
    '
}

# Connects to a network, with its password unless it's open.
cuore_wifi_connect() {
  local device=$1 name=$2 security=$3 password=${4:-}
  if [[ $security == open ]]; then
    iwctl station "$device" connect "$name" >/dev/null 2>&1
  else
    iwctl --passphrase "$password" station "$device" connect "$name" >/dev/null 2>&1
  fi
}

# Waits up to $1 seconds for the mirror to answer.
cuore_wait_online() {
  local seconds=${1:-15} i
  for ((i = 0; i < seconds; i += 3)); do
    cuore_online && return 0
    sleep 3
  done
  cuore_online
}
