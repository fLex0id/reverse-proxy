#!/usr/bin/env bash
# Optional installer adapted from tp.sh 2.2.0. Teleport state belongs to Teleport.

teleport_domain_ok() {
  [[ ${#1} -le 253 && $1 =~ ^([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$ && ! $1 =~ ^[0-9.]+$ ]]
}

teleport_existing_guard() {
  if [[ -e /etc/teleport.yaml || -L /etc/teleport.yaml || -d /var/lib/teleport-rp ]] ||
     [[ -d /var/lib/teleport && -n $(ls -A /var/lib/teleport) ]] ||
     command -v teleport >/dev/null || systemctl cat teleport.service >/dev/null 2>&1; then
    err "Teleport уже установлен или сохранил настройки. Для обновления используйте dnf update."
    return 1
  fi
}

teleport_time_check() {
  [[ $(timedatectl show -p NTPSynchronized --value 2>/dev/null) == yes ]] && return 0
  warn "Синхронизация времени не подтверждена. Сейчас $(date -Is)"
  yesno "Продолжить, если время на сервере верное?" n
}

teleport_check_ports() {
  local p key
  local -a ports=(3022)
  if [[ $1 == cluster ]]; then
    ports+=(4443 3025)
    for key in RXH_PORT RXH2_PORT RTCP_PORT; do
      p=$(cf "$key")
      if [[ $p == 4443 || $p == 3022 || $p == 3025 ]]; then
        err "Порт TCP/$p указан в $key. Выберите свободные порты до установки Teleport."
        return 1
      fi
    done
  fi
  for p in "${ports[@]}"; do
    if [[ -n $(ss -Hlt "sport = :$p") ]]; then
      err "Порт TCP/$p занят. Настройки rp сохранены."
      return 1
    fi
  done
}

teleport_rp_port_free() {
  local p=$1 sockets
  [[ $p =~ ^[0-9]+$ ]] || return 0
  command -v teleport >/dev/null || return 0
  sockets=$(ss -Hltp "sport = :$p") || return 1
  if [[ $sockets == *'("teleport",'* ]] ||
     { [[ $p == 4443 || $p == 3022 || $p == 3025 ]] &&
       [[ -r /var/lib/teleport-rp/role && $(</var/lib/teleport-rp/role) == cluster ]] &&
       command -v teleport >/dev/null; }; then
    err "Порт TCP/$p уже занят Teleport. Выберите свободный порт для rp."
    return 1
  fi
}

teleport_install_package() {
  local dir=$1 version=$2
  local fingerprint=95AB1A0D022288C96B135E395D6220FDB9C74356
  local source=https://raw.githubusercontent.com/fLex0id/teleport/32c35df1ee93048f4a842b8c8232f66eac73eda7/install-repo.sh
  local checksum=00bd0203d6166924dc30a56684e039f3ed46d18b55f486cf5e37950ddd987581
  fetch "$source" "$dir/install-repo.sh" &&
    printf '%s  %s\n' "$checksum" "$dir/install-repo.sh" | sha256sum -c --status || {
      err "Не удалось получить проверенный установщик репозитория Teleport."
      return 1
    }
  run "Проверка GPG и настройка репозитория Teleport" env TELEPORT_REPO_EXPECTED_FPR="$fingerprint"     bash "$dir/install-repo.sh" || return 1
  run "Установка Teleport $version из подписанного репозитория fLex0id" \
    dnf -y repository-packages flex0id-teleport install "teleport-$version"
}

teleport_open_port() {
  local policy=teleport-rp iface zone
  systemctl is-active --quiet firewalld || return 0
  iface=$(ip -4 route show default | awk 'NR==1{for(i=1;i<NF;i++)if($i=="dev"){print $(i+1);exit}}')
  [[ -n $iface ]] || { err "Не удалось определить внешний интерфейс для TCP/4443."; return 1; }
  zone=$(firewall-cmd --get-zone-of-interface="$iface" 2>/dev/null) || zone=$(firewall-cmd --get-default-zone)
  [[ -n $zone && $zone != "no zone" ]] || return 1
  firewall-cmd --permanent --new-policy="$policy" >/dev/null || return 1
  if ! firewall-cmd --permanent --policy="$policy" --add-ingress-zone="$zone" >/dev/null ||
     ! firewall-cmd --permanent --policy="$policy" --add-egress-zone=HOST >/dev/null ||
     ! firewall-cmd --permanent --policy="$policy" --add-port=4443/tcp >/dev/null ||
     ! firewall-cmd --reload >/dev/null; then
    firewall-cmd --permanent --delete-policy="$policy" >/dev/null && firewall-cmd --reload >/dev/null
    return 1
  fi
}

teleport_cluster_config() {
  python3 -I - "$@" <<'CONFIG'
import json
import sys

proxy, node, cert, key = sys.argv[1:]
print(json.dumps({
    "version": "v3",
    "teleport": {"nodename": node},
    "auth_service": {"enabled": True, "cluster_name": proxy,
                     "authentication": {"type": "local", "second_factors": ["otp"]},
                     "listen_addr": "127.0.0.1:3025", "proxy_listener_mode": "multiplex"},
    "proxy_service": {"enabled": True, "web_listen_addr": "0.0.0.0:4443",
                      "public_addr": f"{proxy}:4443",
                      "https_keypairs": [{"cert_file": cert, "key_file": key}]},
    "ssh_service": {"enabled": True, "listen_addr": "127.0.0.1:3022"},
}, indent=2))
CONFIG
}

teleport_agent_config() {
  python3 -I - "$@" <<'CONFIG'
import json
import sys

proxy, node = sys.argv[1:]
print(json.dumps({
    "version": "v3",
    "teleport": {"nodename": node, "proxy_server": f"{proxy}:4443",
                 "auth_token": "/etc/teleport/join-token"},
    "auth_service": {"enabled": False},
    "proxy_service": {"enabled": False},
    "ssh_service": {"enabled": True, "listen_addr": "127.0.0.1:3022"},
}, indent=2))
CONFIG
}

teleport_wait_cluster() {
  local proxy=$1 attempts=${2:-45} n
  for ((n=0; n<attempts; n++)); do
    if systemctl is-active --quiet teleport && tctl status >/dev/null 2>&1 &&
      curl -4fsS --noproxy '*' --max-time 5 --resolve "$proxy:4443:127.0.0.1"         "https://$proxy:4443/webapi/ping" >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  err "Кластер не стал доступен по HTTPS. Проверьте journalctl -u teleport."
  return 1
}

teleport_admin() {
  local user='' login=''
  [[ -t 0 && -t 1 ]] || { err "Откройте интерактивный терминал для приглашения."; return 1; }
  tctl get cluster_auth_preference --format=json 2>/dev/null | python3 -I -c '
import json, sys
data=json.load(sys.stdin)
if isinstance(data, list): data, = data
spec=data["spec"]
factors=spec.get("second_factors") or []
legacy=spec.get("second_factor")
if (legacy in ("off", "optional") or
        not ((factors and all(factor in ("otp", "webauthn") for factor in factors)) or
             (not factors and legacy in ("on", "otp", "webauthn")))):
    sys.exit(1)
' || { err "Проверьте, что для локального входа Teleport обязателен второй фактор."; return 1; }
  ask user "Имя администратора Teleport" admin '^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$'
  ask login "Существующий пользователь Linux, которого вы хотите разрешить" "" '^[a-z_][a-z0-9_.-]{0,31}$'
  id "$login" >/dev/null || return 1
  tctl users add "$user" --roles=editor,access --logins="$login"
}

teleport_token() {
  local -a fields=()
  [[ -t 0 && -t 1 ]] || { err "Откройте интерактивный терминал для токена."; return 1; }
  mapfile -t fields < <(teleport_config_fields cluster)
  ((${#fields[@]} == 4)) || return 1
  note "На VPS-2 выполните sudo rp teleport agent. Имя прокси: ${fields[0]%:4443}"
  tctl tokens add --type=node --ttl=1h --format=text
}

teleport_agent_owned() {
  local marker=/var/lib/teleport-rp/role
  [[ -f $marker && ! -L $marker && $(stat -c '%u:%a' "$marker") == 0:600 && $(<"$marker") == agent ]] &&
    [[ -f /etc/teleport.yaml && ! -L /etc/teleport.yaml && $(stat -c '%u:%a' /etc/teleport.yaml) == 0:600 ]] || return 1
  python3 -I - <<'AGENT_OWNED'
import json
from pathlib import Path
import re

cfg = json.loads(Path('/etc/teleport.yaml').read_text())
agent = cfg['teleport']
assert set(cfg) == {'version', 'teleport', 'auth_service', 'proxy_service', 'ssh_service'}
assert cfg['version'] == 'v3'
assert cfg['auth_service'] == cfg['proxy_service'] == {'enabled': False}
assert cfg['ssh_service'] == {'enabled': True, 'listen_addr': '127.0.0.1:3022'}
assert set(agent) <= {'nodename', 'proxy_server', 'auth_token'}
assert re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}', agent['nodename'])
assert agent['proxy_server'].endswith(':4443')
assert agent.get('auth_token', '/etc/teleport/join-token') == '/etc/teleport/join-token'
AGENT_OWNED
}

teleport_agent_control() {
  local action=$1 proxy version cluster
  teleport_agent_owned 2>/dev/null || { err "Агент или его настройки не принадлежат установщику rp."; return 1; }
  case $action in
    agent)
      proxy=$(teleport_config_fields agent) && teleport_domain_ok "${proxy%:4443}" || return 1
      version=$(rpm -q --qf '%{VERSION}\n' teleport) || return 1
      cluster=$(teleport_ping_version "$proxy") && teleport_version_allowed "$version" "$cluster" ||
        { err "Прокси недоступен по проверенному TLS или версия агента выше версии кластера."; return 1; }
      systemctl enable --now teleport && systemctl is-active --quiet teleport ;;
    disconnect)
      yesno "Отключить самостоятельный канал Teleport VPS-2?" n || return 0
      systemctl disable --now teleport ;;
    remove)
      [[ -d /var/lib/teleport && ! -L /var/lib/teleport && ! -L /etc/teleport ]] || return 1
      yesno "Удалить агент, его пакет и его локальную регистрацию на VPS-2?" n || return 0
      version=$(rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' teleport) || return 1
      systemctl disable --now teleport && rpm -e teleport || return 1
      teleport_remove_generated_service || return 1
      dnf -y versionlock delete "teleport-$version" || warn "Снимите оставшееся закрепление DNF командой dnf versionlock delete teleport."
      rm -f -- /etc/teleport/join-token /etc/teleport.yaml /var/lib/teleport-rp/role &&
        rm -rf -- /var/lib/teleport || return 1
      rmdir /etc/teleport /var/lib/teleport-rp 2>/dev/null || true
      note "На VPS-1 отзовите неиспользованные токены. Службы и конфигурация rp сохранены." ;;
    *) return 2 ;;
  esac
}

cmd_teleport() (
  set +x
  umask 077
  local role=${1:-cluster} proxy='' node='' cert='' key='' token='' dir version cluster_version
  local deployment='' access='' allowed=''
  local LOG=/var/log/teleport-rp-install.log
  case $role in
    status|cert)
      [[ -r /var/lib/teleport-rp/role ]] || { err "Teleport не установлен через rp."; return 1; }
      read -r deployment </var/lib/teleport-rp/role || return 1
      if [[ $role == status && ( $deployment == cluster || $deployment == agent ) ]]; then
        teleport_status "$deployment"
      elif [[ $role == cert && $deployment == cluster && $# == 3 ]]; then
        teleport_rotate_cert "$2" "$3"
      else
        err "На VPS-1 используйте rp teleport cert <fullchain> <key>."
        return 2
      fi
      return ;;
    admin|token|access)
      [[ -r /var/lib/teleport-rp/role && $(</var/lib/teleport-rp/role) == cluster ]] ||
        { err "Сначала установите кластер Teleport."; return 1; }
      shift
      "teleport_$role" "$@"
      return ;;
    cluster) need_vps1 ;;
    agent|disconnect|remove)
      if [[ $role == remove && -n ${CONF:-} ]]; then
        need_vps1
        teleport_cluster_remove
        return
      fi
      [[ -s /etc/rp/rp2.conf ]] || { err "Сначала установите роль VPS-2."; return 1; }
      exec 8>/run/rp-vps2-mutation.lock || return 1
      flock -w 5 8 || { err "Другая операция VPS-2 уже выполняется."; return 1; }
      [[ ! -f $STATE/transaction/pending ]] || {
        err "Обновление VPS-2 не завершено. Сначала подтвердите его или выполните откат."
        return 1
      }
      if [[ $role != agent ]] || teleport_agent_owned 2>/dev/null; then
        if [[ $role == agent ]]; then
          warn "Агент использует прямое соединение VPS-2 с прокси TCP/4443 по исключению P0.1."
          yesno "Подключить установленный агент?" n || return 0
        fi
        teleport_agent_control "$role"
        return
      fi
      warn "Агент использует прямое соединение VPS-2 с прокси TCP/4443 по исключению P0.1." ;;
    *) err "rp teleport cluster|agent|disconnect|remove|admin|token|status|cert|access"; return 2 ;;
  esac
  os_check
  [[ $(uname -m) == x86_64 && -d /run/systemd/system ]] ||
    { err "Пакет Teleport требует x86_64 и systemd."; return 1; }
  teleport_existing_guard && teleport_check_ports "$role" || return 1
  if [[ $role == cluster ]] &&
     { [[ -e $STATE/link.firewall ]] || systemctl is-active --quiet rp-serve; }; then
    err "Дождитесь закрытия одноразовой ссылки rp и повторите установку."
    return 1
  fi
  dir=$(mktemp -d) || return 1
  trap 'rm -rf -- "$dir"' EXIT
  ask proxy "Имя прокси Teleport из сертификата" "" "" "Введите полное DNS-имя" teleport_domain_ok
  teleport_domain_ok "$proxy" || return 1
  ask node "Имя сервера в Teleport" "$(hostname -s)" '^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$'
  [[ $node =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,62}$ ]] || return 1
  fetch https://flex0id.github.io/teleport/current-release.txt "$dir/current-release" || return 1
  version=$(sed -E 's/^(teleport-v|v)//' "$dir/current-release")
  [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
  if [[ $role == cluster ]]; then
    ask cert "Абсолютный путь к fullchain PEM" "" '^/'
    ask key "Абсолютный путь к закрытому ключу PEM" "" '^/'
    [[ -f $cert && -f $key ]] &&
      install -m 600 "$cert" "$dir/fullchain.pem" && install -m 600 "$key" "$dir/key.pem" &&
      teleport_validate_keypair "$proxy" "$dir/fullchain.pem" "$dir/key.pem" "$dir" ||
      { err "Проверьте доверие к сертификату, имя прокси и соответствие ключа."; return 1; }
    choose access "Кому разрешить вход на TCP/4443?" all \
      "all|Открыть для всех|обычная установка" "list|Разрешить по списку|укажите адрес своего устройства"
    if [[ $access == list ]]; then
      ask allowed "Адреса или сети через запятую" "" '^[0-9A-Fa-f., :/]+$'
      [[ $allowed =~ [0-9A-Fa-f] ]] || return 1
      teleport_acl_rules '' "$allowed" >"$dir/acl.nft" || return 1
    else
      warn "TCP/4443 будет открыт для всех адресов."
    fi
    teleport_cluster_config "$proxy" "$node" /etc/teleport/rp-certificates/initial/fullchain.pem \
      /etc/teleport/rp-certificates/initial/key.pem >"$dir/config" || return 1
  else
    cluster_version=$(teleport_ping_version "$proxy:4443") ||
      { err "Прокси недоступен по HTTPS с проверкой сертификата."; return 1; }
    [[ ${cluster_version%%.*} == "${version%%.*}" ]] && teleport_version_allowed "$version" "$cluster_version" ||
      { err "Кластер $cluster_version должен быть обновлён до $version перед установкой агента."; return 1; }
    [[ -t 0 ]] || { err "Введите токен агента в интерактивном терминале."; return 1; }
    IFS= read -rs -p 'Токен подключения агента: ' token </dev/tty || return 1
    printf '\n'
    [[ $token =~ ^[a-zA-Z0-9_-]{16,256}$ ]] || { err "Неверный формат токена."; return 1; }
    teleport_agent_config "$proxy" "$node" >"$dir/config" || return 1
  fi
  teleport_time_check || return 1
  yesno "Установить Teleport $version для $node через отдельный TCP/4443?" n || return 0
  if [[ $role == agent ]]; then
    run "Установка защиты версии агента" dnf -y install 'dnf-command(versionlock)' || return 1
  fi
  teleport_install_package "$dir" "$version" || return 1
  [[ ! -e /etc/teleport.yaml && ! -L /etc/teleport.yaml ]] ||
    { err "Пакет создал /etc/teleport.yaml. Проверьте его перед продолжением."; return 1; }
  if [[ $role == agent ]]; then
    run "Закрепление версии Teleport на VPS-2" dnf -y versionlock add "teleport-$version" || return 1
    install -d -m 700 /etc/teleport && [[ ! -e /etc/teleport/join-token && ! -L /etc/teleport/join-token ]] ||
      return 1
    printf '%s' "$token" > /etc/teleport/join-token || return 1
    unset token
  else
    install -d -m 700 /etc/teleport/rp-certificates/initial &&
      install -m 600 "$dir/fullchain.pem" "$dir/key.pem" /etc/teleport/rp-certificates/initial/ &&
      restorecon -R /etc/teleport/rp-certificates || return 1
  fi
  teleport configure --test="$dir/config" || return 1
  install -m 600 "$dir/config" /etc/teleport.yaml || return 1
  restorecon /etc/teleport.yaml || return 1
  if [[ $role == agent ]]; then restorecon /etc/teleport/join-token || return 1; fi
  if [[ $access == list ]]; then teleport_install_acl "$dir/acl.nft" || return 1; fi
  run "Запуск Teleport" systemctl enable --now teleport || return 1
  if [[ $role == cluster ]]; then
    teleport_wait_cluster "$proxy" || { systemctl disable --now teleport; return 1; }
    teleport_open_port || { systemctl disable --now teleport; return 1; }
    ok "Кластер https://$proxy:4443 готов. В отдельном терминале выполните rp teleport admin или rp teleport token."
  else
    sleep 5
    systemctl is-active --quiet teleport || { err "Агент остановился. Проверьте journalctl -u teleport."; return 1; }
    ok "Агент запущен. На VPS-1 подтвердите его регистрацию командой tctl nodes ls."
  fi
  install -d -m 700 /var/lib/teleport-rp && printf '%s\n' "$role" > /var/lib/teleport-rp/role || return 1
  if [[ $role == cluster ]]; then teleport_cert_timer || return 1; fi
)
