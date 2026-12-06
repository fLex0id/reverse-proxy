#!/usr/bin/env bash
# Independent Hysteria2 client ingress. The existing interserver services stay separate.

client_hy2_enabled() { [[ -n $1 && " $(cf CLIENT_PROTOCOLS wg) " == *" $1 "* ]]; }
client_hy2_present() { client_hy2_enabled hy2 || client_hy2_enabled hy2o; }
client_hy2_python() { python3 -I "$LIB/client_hy2.py" "$@"; }
client_hy2_port() {
  case $1 in hy2) cf HY2C_PORT 4443 ;; hy2o) cf HY2CO_PORT 5443 ;; *) return 2 ;; esac
}
client_hy2_service() { if [[ $1 == hy2 ]]; then echo rp-hy2-client; else echo rp-hy2o-client; fi; }

client_hy2_hop_key() {
  case $1 in hy2) echo HY2C_HOP_RANGE ;; hy2o) echo HY2CO_HOP_RANGE ;; *) return 2 ;; esac
}

client_hy2_hop_prompt() {
  local protocol=$2 key
  key=$(client_hy2_hop_key "$protocol") || return 2
  ask "$1" "Port Hopping ($protocol), диапазон UDP или off" "$(cf "$key" off)" \
    '^(off|[1-9][0-9]{3,4}-[1-9][0-9]{3,4})$' "Укажите диапазон, например 25000-25063, или off"
}

client_hy2_hopping() {
  local action=${1:-show} protocol=${2:-} range=${3:-} key previous
  case $action in
    show)
      for protocol in hy2 hy2o; do
        client_hy2_enabled "$protocol" || continue
        key=$(client_hy2_hop_key "$protocol")
        printf '%s %s\n' "$protocol" "$(cf "$key" off)"
      done ;;
    set)
      key=$(client_hy2_hop_key "$protocol") && client_hy2_enabled "$protocol" || {
        err "Port Hopping доступен только на включённом входе hy2 или hy2o."
        return 2
      }
      [[ $range =~ ^(off|[1-9][0-9]{3,4}-[1-9][0-9]{3,4})$ && $# == 3 ]] || {
        err "Использование: rp client hopping set hy2|hy2o ДИАПАЗОН|off"
        return 2
      }
      [[ $range != off ]] || range=
      previous=$(cf "$key")
      [[ $range != "$previous" ]] || return 0
      if [[ -n $range ]] && ! systemctl is-active --quiet "$(client_hy2_service "$protocol")"; then
        err "Клиентская служба $protocol остановлена. Проверьте rp apply."
        return 1
      fi
      conf_set "$key" "$range"
      if ! vps1_apply hopping-only; then
        conf_set "$key" "$previous"
        return 1
      fi
      ok "Port Hopping ($protocol): ${range:-off}" ;;
    *) err "Использование: rp client hopping show | set hy2|hy2o ДИАПАЗОН|off"; return 2 ;;
  esac
}

client_hy2_secrets() {
  client_hy2_present || return 0
  local key value
  local -a missing=()
  for key in HY2C_SOCKS_PASS HY2C_STATS_SECRET HY2CO_OBFS; do
    if [[ -z $(cf "$key") ]]; then
      value=$(openssl rand -hex 18) || return 1
      missing+=("$key" "$value")
    fi
  done
  if [[ $(cf HY2_CUSTOMER_GUARD) != 1 ]]; then missing+=(HY2_CUSTOMER_GUARD 1); fi
  if ((${#missing[@]})); then conf_set "${missing[@]}"; fi
}

client_hy2_prepare() {
  client_hy2_present || return 0
  local dir=/etc/rp-hy2-client proto unit port old pid sockets
  [[ ! -L $dir && ( ! -e $dir || -f $dir/.rp-owned ) ]] || {
    err "Каталог клиентских служб не принадлежит rp."
    return 1
  }
  for proto in hy2 hy2o; do
    client_hy2_enabled "$proto" || continue
    port=$(client_hy2_port "$proto")
    [[ $port =~ ^[0-9]{4,5}$ ]] && ((10#$port >= 1024 && 10#$port <= 65535)) || return 1
    unit=$(client_hy2_service "$proto")
    sockets=$(ss -Hlunp "sport = :$port") || return 1
    if [[ -n $sockets ]]; then
      pid=$(systemctl show "$unit" -p MainPID --value 2>/dev/null || true)
      [[ $pid =~ ^[1-9][0-9]*$ && $sockets == *"pid=$pid,"* ]] || {
        err "Клиентский UDP/$port уже занят. Конфигурация не применена."
        return 1
      }
    fi
  done
  if [[ ! -d $dir ]]; then
    for unit in rp-hy2-client-auth rp-hy2-client rp-hy2o-client; do
      if [[ $(systemctl show "$unit.service" -p LoadState --value) != not-found ]]; then
        err "Служба $unit уже существует и не принадлежит rp."
        return 1
      fi
    done
    install -d -m 700 "$dir" || return 1
    if ! install -m 600 /dev/null "$dir/.rp-owned"; then rmdir "$dir"; return 1; fi
  fi
  id rp-hy2-client >/dev/null 2>&1 || useradd -r -s /sbin/nologin -M rp-hy2-client || return 1
  install -d -m 750 -o root -g rp-hy2-client "$dir" || return 1
  if [[ ! -e $dir/clients.json ]]; then
    install -m 640 -g rp-hy2-client /dev/null "$dir/clients.json" || return 1
    printf '{}\n' >"$dir/clients.json" || return 1
  fi
  client_hy2_secrets || return 1
  (umask 077
    printf '%s\n' "$(cf HY2C_STATS_SECRET)" >"$dir/stats-secret.new" &&
      mv -T -- "$dir/stats-secret.new" "$dir/stats-secret" &&
      printf '%s\n' "$(cf HY2CO_OBFS)" >"$dir/salamander-secret.new" &&
      mv -T -- "$dir/salamander-secret.new" "$dir/salamander-secret"
  ) || return 1
  if [[ ! -f $dir/client.crt && ! -f $dir/client.key ]]; then
    old=$(cf PUBLIC_IP)
    [[ $old =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}$ ]] || return 1
    if ! (umask 077; openssl req -x509 -newkey rsa:2048 -nodes -days 365 -subj "/CN=$old" \
        -addext "subjectAltName=IP:$old" -keyout "$dir/client.key.new" -out "$dir/client.crt.new" >/dev/null 2>&1); then
      rm -f -- "$dir/client.key.new" "$dir/client.crt.new"
      return 1
    fi
    chgrp rp-hy2-client "$dir/client.key.new" "$dir/client.crt.new" &&
      chmod 640 "$dir/client.key.new" "$dir/client.crt.new" &&
      mv -T -- "$dir/client.key.new" "$dir/client.key" && mv -T -- "$dir/client.crt.new" "$dir/client.crt" || return 1
  fi
  [[ -s $dir/client.crt && -s $dir/client.key ]] || return 1
  restorecon -R "$dir" || return 1
  [[ -x $HY2_BIN ]] || hy2_install "$(cf HY2_VER "$HY2_PINNED")" || return 1
  client_hy2_units
}

client_hy2_units() {
  local unit
  cat >/etc/systemd/system/rp-hy2-client-auth.service <<EOF_AUTH || return 1
[Unit]
Description=rp: Hysteria2 client admission

[Service]
User=rp-hy2-client
Group=rp-hy2-client
LogNamespace=rp
ExecStart=/usr/bin/python3 -I $LIB/client_hy2.py serve
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF_AUTH
  for unit in rp-hy2-client rp-hy2o-client; do
    cat >"/etc/systemd/system/$unit.service" <<EOF_HY2 || return 1
[Unit]
Description=rp: independent Hysteria2 client listener
After=network-online.target rp-xray.service rp-hy2-client-auth.service
Wants=network-online.target rp-xray.service
BindsTo=rp-hy2-client-auth.service

[Service]
User=rp-hy2-client
Group=rp-hy2-client
LogNamespace=rp
Environment=HYSTERIA_LOG_LEVEL=error
Environment=HYSTERIA_DISABLE_UPDATE_CHECK=1
ExecStart=$HY2_BIN server -c /etc/rp-hy2-client/$unit.json
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
RestrictAddressFamilies=AF_UNIX AF_INET AF_NETLINK
Restart=on-failure

[Install]
WantedBy=multi-user.target
EOF_HY2
  done
  systemctl daemon-reload
}

client_hy2_firewall() {
  local proto=$1 port=$2 scope marker previous zone tool rc
  local -a opts
  for scope in permanent runtime; do
    marker=/etc/rp-hy2-client/$proto.$scope.firewall
    previous=; zone=
    if [[ -r $marker ]]; then read -r zone previous <"$marker" || return 1; fi
    tool=firewall-cmd; opts=()
    if [[ $(fw_kind) == firewalld ]]; then
      if [[ $scope == permanent ]]; then opts+=(--permanent); fi
    elif [[ $scope == permanent ]]; then
      tool=firewall-offline-cmd
    else
      rm -f -- "$marker" || return 1
      continue
    fi
    if [[ -n $previous && $previous != "$port" ]]; then
      [[ $zone =~ ^[a-zA-Z0-9_-]+$ && $previous =~ ^[0-9]{4,5}$ ]] || return 1
      rc=0
      "$tool" "${opts[@]}" --zone="$zone" --query-port="$previous/udp" >/dev/null || rc=$?
      case $rc in
        0) "$tool" "${opts[@]}" --zone="$zone" --remove-port="$previous/udp" >/dev/null || return 1 ;;
        1) : ;;
        *) return 1 ;;
      esac
      rm -f -- "$marker" || return 1
      zone=
    fi
    [[ -n $port && $tool == firewall-cmd ]] || continue
    if [[ -z $zone ]]; then zone=$(firewall-cmd --get-default-zone) || return 1; fi
    rc=0
    firewall-cmd "${opts[@]}" --zone="$zone" --query-port="$port/udp" >/dev/null || rc=$?
    case $rc in
      0) continue ;;
      1) : ;;
      *) return 1 ;;
    esac
    firewall-cmd "${opts[@]}" --zone="$zone" --add-port="$port/udp" >/dev/null || return 1
    if ! (umask 077; printf '%s %s\n' "$zone" "$port" >"$marker.new" && mv -T -- "$marker.new" "$marker"); then
      firewall-cmd "${opts[@]}" --zone="$zone" --remove-port="$port/udp" >/dev/null || true
      return 1
    fi
  done
}

client_hy2_sync() {
  local dir=/etc/rp-hy2-client proto unit port
  [[ -f $dir/.rp-owned && ! -L $dir ]] || return 0
  if client_hy2_present; then
    systemctl enable --now rp-hy2-client-auth.service >/dev/null || return 1
  fi
  for proto in hy2 hy2o; do
    unit=$(client_hy2_service "$proto")
    port=
    if client_hy2_enabled "$proto"; then
      port=$(client_hy2_port "$proto")
      systemctl enable --now "$unit.service" >/dev/null || return 1
    else
      systemctl disable --now "$unit.service" >/dev/null 2>&1 || true
      if systemctl is-active --quiet "$unit.service"; then return 1; fi
    fi
    client_hy2_firewall "$proto" "$port" || return 1
  done
  if ! client_hy2_present; then
    systemctl disable --now rp-hy2-client-auth.service >/dev/null 2>&1 || true
    if systemctl is-active --quiet rp-hy2-client-auth.service; then return 1; fi
  fi
  return 0
}

client_hy2_uninstall() (
  [[ -f /etc/rp-hy2-client/.rp-owned && ! -L /etc/rp-hy2-client ]] || return 0
  CFG[CLIENT_PROTOCOLS]=wg
  client_hy2_sync || return 1
  rm -f -- /etc/systemd/system/rp-hy2-client-auth.service \
    /etc/systemd/system/rp-hy2-client.service /etc/systemd/system/rp-hy2o-client.service
)

client_hy2_check() {
  client_hy2_present || return 0
  local proto
  unit_up rp-hy2-client-auth.service || return 1
  for proto in hy2 hy2o; do
    if client_hy2_enabled "$proto"; then
      unit_up "$(client_hy2_service "$proto").service" || return 1
    fi
  done
}

client_hy2_names() {
  [[ -e /etc/rp-hy2-client/clients.json ]] || return 0
  client_hy2_python list
}

client_hy2_has() { client_hy2_names | cut -f1 | grep -Fxq "$1"; }

client_hy2_show() {
  local name=$1 info kind pin port file uri key path=/root/rp-clients
  info=$(client_hy2_names | awk -F '\t' -v n="$name" '$1==n && $3=="active" {print $2}')
  [[ $info == hy2 || $info == hy2o ]] || { err "Нет активного клиента $name"; return 1; }
  kind=$info
  port=$(client_hy2_port "$kind")
  key=$(client_hy2_hop_key "$kind")
  pin=$(openssl x509 -in /etc/rp-hy2-client/client.crt -noout -fingerprint -sha256) || return 1
  pin=${pin#*=}
  install -d -m 700 "$path" || return 1
  file=$(mktemp "$path/.hy2-profile.XXXXXXXX") || return 1
  local -a args=(profile "$name" "$(cf PUBLIC_IP)" "$port" "$(cf PUBLIC_IP)" "$pin")
  if client_hy2_enabled "$kind" && [[ -n $(cf "$key") ]]; then
    args+=(--hop-range "$(cf "$key")")
  fi
  if ! client_hy2_python "${args[@]}" --obfs-file /etc/rp-hy2-client/salamander-secret >"$file" ||
     ! mv -T -- "$file" "$path/$name.hysteria.yaml"; then
    rm -f -- "$file"
    return 1
  fi
  uri=$(client_hy2_python "${args[@]}" --format uri --obfs-file /etc/rp-hy2-client/salamander-secret) || return 1
  printf '%s\n' "$uri"
  file=$(mktemp "$path/.hy2-uri.XXXXXXXX") || return 1
  if ! printf '%s\n' "$uri" >"$file" || ! mv -T -- "$file" "$path/.$name.hysteria.uri"; then
    rm -f -- "$file"
    return 1
  fi
  py qr "$path/.$name.hysteria.uri" || note "QR не построен — используйте URI или файл."
  note "Профиль сохранён в $path/$name.hysteria.yaml"
}

client_hy2_add() {
  local name=$1 protocol=$2
  client_hy2_enabled "$protocol" || { err "Этот вход отключён. Проверьте rp client protocols."; return 1; }
  systemctl is-active --quiet "$(client_hy2_service "$protocol")" || return 1
  if ! vps2_read 'test ! -e /var/lib/rp/transaction/pending &&
      test ! -e /var/lib/rp/transaction/installing &&
      grep -Fxq '\''HY2_CUSTOMER_GUARD="1"'\'' /etc/rp/rp2.conf'; then
    err "На VPS-2 ещё нет правил защиты для новых клиентов. Выполните rp push."
    return 1
  fi
  client_hy2_python add "$name" "$protocol" && client_hy2_show "$name"
}

client_hy2_del() {
  local name=$1 kind unit
  local -a options=()
  kind=$(client_hy2_names | awk -F '\t' -v n="$name" '$1==n {print $2}') || return 1
  [[ $kind == hy2 || $kind == hy2o ]] || return 1
  unit=$(client_hy2_service "$kind")
  # A disabled and stopped listener cannot have any active sessions to kick.
  if ! client_hy2_enabled "$kind" &&
     [[ $(systemctl show "$unit.service" --property=ActiveState --value) == inactive ]]; then
    options+=(--inactive)
  fi
  client_hy2_python revoke "$name" "${options[@]}" &&
    rm -f -- "/root/rp-clients/$name.hysteria.yaml" "/root/rp-clients/.$name.hysteria.uri"
}

client_protocols_valid() {
  local protocol seen=" "
  local -a protocols
  [[ $1 =~ ^(wg|hy2|hy2o)(\ (wg|hy2|hy2o)){0,2}$ ]] || return 1
  read -r -a protocols <<<"$1"
  for protocol in "${protocols[@]}"; do
    [[ $seen != *" $protocol "* ]] || return 1
    seen+="$protocol "
  done
  [[ $seen == *' wg '* || -z $(client_names) ]] || return 1
}

client_hy2_protocols() {
  local action=${1:-show} values
  case $action in
    show) cf CLIENT_PROTOCOLS 'wg'; printf '\n' ;;
    set)
      shift
      values="$*"
      client_protocols_valid "$values" || { err "Укажите wg, hy2 и/или hy2o. WireGuard нужен, пока есть клиенты WG."; return 2; }
      vps1_set CLIENT_PROTOCOLS "$values" || return 1
      note "После изменения состава Hysteria2 выполните rp push перед выдачей новых профилей." ;;
    *) err "rp client protocols show | set ПРОТОКОЛ..."; return 2 ;;
  esac
}
