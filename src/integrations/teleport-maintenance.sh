#!/usr/bin/env bash
# Local maintenance for the independent, rp-installed Teleport deployment.

teleport_config_fields() {
  python3 -I - /etc/teleport.yaml "$1" <<'TP_FIELDS'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as stream:
    config = json.load(stream)
if sys.argv[2] == "cluster":
    proxy = config["proxy_service"]
    keypair, = proxy["https_keypairs"]
    values = (proxy["public_addr"], keypair["cert_file"], keypair["key_file"],
              config["teleport"]["nodename"])
else:
    values = (config["teleport"]["proxy_server"],)
for value in values:
    if not value or any(char in value for char in "\r\n\0"):
        raise ValueError("invalid Teleport configuration field")
    print(value)
TP_FIELDS
}

teleport_validate_keypair() {
  local proxy=$1 cert=$2 key=$3 dir=$4
  [[ -f $cert && -f $key ]] &&
    openssl verify -purpose sslserver -verify_hostname "$proxy" -untrusted "$cert" "$cert" >/dev/null &&
    openssl pkey -in "$key" -passin pass: -pubout >"$dir/key.pub" &&
    openssl x509 -in "$cert" -noout -pubkey >"$dir/cert.pub" &&
    cmp -s "$dir/key.pub" "$dir/cert.pub"
}

teleport_cert_warning() {
  local -a fields=()
  [[ -r /var/lib/teleport-rp/role && $(</var/lib/teleport-rp/role) == cluster ]] || return 0
  mapfile -t fields < <(teleport_config_fields cluster 2>/dev/null)
  if ((${#fields[@]} != 4)) || ! openssl x509 -in "${fields[1]}" -noout -enddate >/dev/null 2>&1; then
    printf '%s\n' 'Teleport: не удалось прочитать сертификат прокси.'
  elif ! openssl x509 -in "${fields[1]}" -noout -checkend 1814400 >/dev/null 2>&1; then
    printf '%s\n' 'Teleport: сертификат истёк или истекает в ближайшие 21 день.'
  fi
}

teleport_cert_timer() {
  install -d -m 755 /usr/local/libexec || return 1
  {
    printf '#!/usr/bin/env bash\nset -uo pipefail\n'
    declare -f teleport_config_fields teleport_cert_warning
    printf 'teleport_cert_warning\n'
  } > /usr/local/libexec/teleport-rp-cert-check || return 1
  chmod 755 /usr/local/libexec/teleport-rp-cert-check || return 1
  cat > /etc/systemd/system/teleport-rp-cert-check.service <<'TP_CERT_SERVICE' || return 1
[Unit]
Description=Check the Teleport proxy certificate expiry

[Service]
Type=oneshot
ExecStart=/usr/local/libexec/teleport-rp-cert-check
SyslogLevel=warning
TP_CERT_SERVICE
  cat > /etc/systemd/system/teleport-rp-cert-check.timer <<'TP_CERT_TIMER' || return 1
[Unit]
Description=Daily check of the Teleport proxy certificate

[Timer]
OnCalendar=daily
RandomizedDelaySec=10m
Persistent=true

[Install]
WantedBy=timers.target
TP_CERT_TIMER
  restorecon /usr/local/libexec/teleport-rp-cert-check /etc/systemd/system/teleport-rp-cert-check.{service,timer} &&
    systemctl daemon-reload && systemctl enable --now teleport-rp-cert-check.timer
}

teleport_ping_version() {
  local address=$1 location=${2:-remote}
  local -a resolve=()
  if [[ $location == local ]]; then resolve=(--resolve "$address:127.0.0.1"); fi
  curl -fsS --noproxy '*' --connect-timeout 5 --max-time 8 "${resolve[@]}" "https://$address/webapi/ping" |
    python3 -I -c 'import json,re,sys
v=json.load(sys.stdin).get("server_version", "").removeprefix("v")
if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v): sys.exit(1)
print(v)'
}

teleport_version_allowed() {
  python3 -I -c 'import re,sys
versions=sys.argv[1:]
if not all(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", v) for v in versions): sys.exit(1)
agent,cluster=(tuple(map(int, v.split("."))) for v in versions)
sys.exit(agent > cluster)' "$1" "$2"
}

teleport_status() {
  local role=$1 local_version cluster_version='' epoch end notice
  local -a fields=()
  local_version=$(rpm -q --qf '%{VERSION}\n' teleport 2>/dev/null) || local_version='нет пакета'
  printf 'Teleport  %s\nСлужба  %s\n' "$role" "$(systemctl is-active teleport 2>/dev/null || true)"
  mapfile -t fields < <(teleport_config_fields "$role" 2>/dev/null)
  if [[ $role == cluster ]]; then
    printf 'Пакет кластера  %s\n' "$local_version"
    if ((${#fields[@]} == 4)); then
      cluster_version=$(teleport_ping_version "${fields[0]}" local 2>/dev/null) || cluster_version='недоступен'
      end=$(openssl x509 -in "${fields[1]}" -noout -enddate 2>/dev/null) || end=
      epoch=${end#notAfter=}
      printf 'Версия работающего кластера  %s\nСертификат действует до  %s\n' \
        "$cluster_version" "${epoch:-неизвестно}"
      notice=$(teleport_cert_warning)
      [[ -z $notice ]] || printf '%s\n' "$notice"
      tctl nodes ls --format=json 2>/dev/null | python3 -I -c 'import json,re,sys
try: nodes=json.load(sys.stdin)
except ValueError: sys.exit(1)
versions=set()
for node in nodes:
    spec=node.get("spec", {})
    if spec.get("hostname") == sys.argv[1]: continue
    version=spec.get("version", "").removeprefix("v")
    if re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version): versions.add(version)
print("Версии подключённых агентов  " + (", ".join(sorted(versions)) or "нет данных"))' "${fields[3]}" ||
        printf '%s\n' 'Версии подключённых агентов  нет данных'
    fi
  else
    printf 'Пакет агента  %s\n' "$local_version"
    if ((${#fields[@]} == 1)); then
      cluster_version=$(teleport_ping_version "${fields[0]}" 2>/dev/null) || cluster_version='недоступен'
      printf 'Версия работающего кластера  %s\n' "$cluster_version"
      if [[ $cluster_version != недоступен ]] && ! teleport_version_allowed "$local_version" "$cluster_version"; then
        printf '%s\n' 'Предупреждение  версия агента выше версии кластера или неизвестна.' >&2
      fi
    fi
  fi
  printf '%s\n' 'Порядок обновления  сначала VPS-1, затем VPS-2. На VPS-2 выбирайте версию не выше версии кластера.'
}


teleport_acl_rules() {
  python3 -I - "$@" <<'TP_ACL'
import ipaddress
import re
import sys

try:
    agent = ipaddress.ip_address(sys.argv[1]) if sys.argv[1] else None
    unfiltered = len(sys.argv) > 3 and sys.argv[3] == 'all'
    networks = [ipaddress.ip_network(agent)] if agent else []
    networks.extend(ipaddress.ip_network(word, strict=True)
                    for word in re.split(r"[,\s]+", sys.argv[2].strip()) if word)
    if any(network.prefixlen == 0 or "%" in str(network) for network in networks):
        raise ValueError
except ValueError:
    sys.exit("Введите отдельные IP-адреса или сети CIDR.")
if agent:
    print(f'# rp-teleport-agent {agent}')
print("""add table inet teleport_rp_acl
delete table inet teleport_rp_acl
table inet teleport_rp_acl {
  chain ingress {
    type filter hook prerouting priority -160; policy accept;
    iifname "lo" return
    fib daddr type != local return""")
if not unfiltered and networks:
    for network in dict.fromkeys(networks):
        family = "ip" if network.version == 4 else "ip6"
        print(f"    {family} saddr {network} tcp dport 4443 return")
    print("    tcp dport 4443 counter drop")
print("  }\n}")
TP_ACL
}

teleport_install_acl() (
  local source=$1 rules=/etc/teleport/rp-acl.nft
  local unit=/etc/systemd/system/teleport-rp-acl.service
  local dropin=/etc/systemd/system/teleport.service.d/90-rp-acl.conf
  local nft_bin
  nft_bin=$(command -v nft) || return 1
  [[ ! -e $rules && ! -e $unit && ! -e $dropin ]] || return 1
  "$nft_bin" -c -f "$source" || return 1
  trap 'rm -f -- "$rules" "$unit" "$dropin"; systemctl daemon-reload' EXIT
  install -d -m 755 /etc/systemd/system/teleport.service.d &&
    install -m 600 "$source" "$rules" || return 1
  cat >"$unit" <<EOF_TP_ACL || return 1
[Unit]
Description=Teleport TCP/4443 source addresses
Before=teleport.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$nft_bin -f $rules
ExecStop=$nft_bin delete table inet teleport_rp_acl
EOF_TP_ACL
  cat >"$dropin" <<'TP_ACL_DROPIN' || return 1
[Unit]
BindsTo=teleport-rp-acl.service
After=teleport-rp-acl.service
TP_ACL_DROPIN
  restorecon "$rules" "$unit" "$dropin" && systemctl daemon-reload || return 1
  trap - EXIT
)

teleport_access() (
  local action=${1:-show} allowed=${2:-} tmp rules=/etc/teleport/rp-acl.nft
  local agent='' requested_agent=${3:-}
  local unit=teleport-rp-acl.service unitfile=/etc/systemd/system/teleport-rp-acl.service
  local dropin=/etc/systemd/system/teleport.service.d/90-rp-acl.conf
  if [[ -r $rules ]]; then
    agent=$(awk '$1=="#" && $2=="rp-teleport-agent" && NF==3 {print $3; exit}' "$rules")
  fi
  case $action in
    show)
      if [[ -r $rules ]] && grep -Fq 'tcp dport 4443 counter drop' "$rules"; then
        awk '/saddr .*tcp dport 4443 return/ {print $3}' "$rules"
      else
        note "Веб-вход Teleport TCP/4443 открыт для всех адресов."
      fi
      return 0 ;;
    set)
      [[ $allowed =~ [0-9A-Fa-f] ]] || { err "Укажите разрешённые IP или сети через запятую."; return 2; }
      if [[ $requested_agent == clear ]]; then agent=; elif [[ -n $requested_agent ]]; then agent=$requested_agent; fi ;;
    all)
      [[ -z $allowed && -z $requested_agent ]] || return 2
      yesno "Открыть TCP/4443 для всех адресов?" n || return 0
      [[ -e $rules ]] || return 0 ;;
    *) err "rp teleport access show | set СПИСОК [IP_VPS2|clear] | all"; return 2 ;;
  esac
  tmp=$(mktemp -d /etc/teleport/.rp-acl.XXXXXXXX) || return 1
  trap 'rm -rf -- "$tmp"' EXIT
  teleport_acl_rules "$agent" "$allowed" "$action" >"$tmp/rules" && nft -c -f "$tmp/rules" || return 1
  if [[ $action == set ]]; then
    yesno "Применить список к TCP/4443? Убедитесь, что ваш адрес разрешён." n || return 0
  fi
  if [[ -e $rules || -e $unitfile || -e $dropin ]]; then
    [[ -f $rules && ! -L $rules && -f $unitfile && ! -L $unitfile && -f $dropin && ! -L $dropin ]] &&
      grep -Fxq 'Description=Teleport TCP/4443 source addresses' "$unitfile" &&
      grep -Fxq 'BindsTo=teleport-rp-acl.service' "$dropin" ||
      { err "Правила доступа Teleport не принадлежат rp либо установка неполна."; return 1; }
    cp -p -- "$rules" "$tmp/previous" && restorecon "$tmp/rules" && mv -T -- "$tmp/rules" "$rules" || return 1
    if ! restorecon "$rules" || ! nft -f "$rules"; then
      if ! mv -T -- "$tmp/previous" "$rules"; then
        trap - EXIT
        err "Предыдущий список сохранён в $tmp/previous"
      fi
      return 1
    fi
  else
    # Refuse to take over a table created by the operator outside this installer.
    if nft list table inet teleport_rp_acl >/dev/null 2>&1; then
      err "Обнаружено стороннее правило Teleport. Изменения отменены."
      return 1
    fi
    teleport_install_acl "$tmp/rules" || return 1
    if ! systemctl start "$unit"; then
      rm -f -- "$rules" "$unitfile" "$dropin"
      nft delete table inet teleport_rp_acl >/dev/null 2>&1 || true
      systemctl daemon-reload
      return 1
    fi
  fi
  ok "Список доступа Teleport обновлён."
)

teleport_cluster_owned() {
  local marker=/var/lib/teleport-rp/role
  local -a fields=()
  [[ -f $marker && ! -L $marker && $(stat -c '%u:%a' "$marker") == 0:600 && $(<"$marker") == cluster &&
     -f /etc/teleport.yaml && ! -L /etc/teleport.yaml && $(stat -c '%u:%a' /etc/teleport.yaml) == 0:600 ]] || return 1
  mapfile -t fields < <(teleport_config_fields cluster 2>/dev/null)
  ((${#fields[@]} == 4)) || return 1
  local proxy=${fields[0]%:4443} cert_dir=${fields[1]%/*}
  teleport_domain_ok "$proxy" && [[ ${fields[0]} == "$proxy:4443" ]] || return 1
  [[ $cert_dir =~ ^/etc/teleport/rp-certificates/(initial|set\.[a-zA-Z0-9]+)$ &&
     ${fields[1]} == "$cert_dir/fullchain.pem" && ${fields[2]} == "$cert_dir/key.pem" ]] || return 1
  teleport_cluster_config "$proxy" "${fields[3]}" "${fields[1]}" "${fields[2]}" |
    python3 -I -c 'import json,sys
with open("/etc/teleport.yaml", encoding="utf-8") as installed:
    sys.exit(json.load(installed) != json.load(sys.stdin))'
}

teleport_cluster_policy_owned() {
  local policy=/etc/firewalld/policies/teleport-rp.xml
  [[ -e $policy || -L $policy ]] || return 0
  [[ -f $policy && ! -L $policy && $(stat -c '%u' "$policy") == 0 ]] || return 1
  python3 -I - "$policy" <<'TP_POLICY'
import sys
import xml.etree.ElementTree as ET

root = ET.parse(sys.argv[1]).getroot()
children = {child.tag: child for child in root}
assert root.tag == 'policy' and root.get('target', 'CONTINUE') == 'CONTINUE'
assert len(root) == 3 and set(children) == {'ingress-zone', 'egress-zone', 'port'}
assert set(children['ingress-zone'].attrib) == {'name'} and children['ingress-zone'].get('name')
assert children['egress-zone'].attrib == {'name': 'HOST'}
assert children['port'].attrib == {'port': '4443', 'protocol': 'tcp'}
assert not any(len(child) for child in root)
TP_POLICY
}

teleport_remove_generated_service() {
  local unit=/usr/lib/systemd/system/teleport.service checksum
  # The signed Teleport 19.0.1 and 19.0.2 packages generate this unit outside
  # the RPM manifest. Their uninstall hook can leave it behind after unlinking
  # the binary. Match the complete file and leave modified or owned units alone.
  [[ -f $unit && ! -L $unit && $(stat -c '%u:%a' "$unit") == 0:644 ]] || return 0
  rpm -qf "$unit" >/dev/null 2>&1 && return 0
  checksum=$(sha256sum -- "$unit") || return 1
  [[ ${checksum%% *} == c06fc20ec16d0bbce2419b51d9cb560e19e59bfa553dd7ae9126b06831873091 ]] || return 0
  if systemctl is-active --quiet teleport.service; then return 1; fi
  rm -f -- "$unit" && systemctl daemon-reload
}

teleport_cluster_remove() (
  teleport_cluster_owned && teleport_cluster_policy_owned || {
    err "Конфигурация кластера или файрвола отличается от установки rp. Удаление отменено."
    return 1
  }
  local policy=/etc/firewalld/policies/teleport-rp.xml
  local cert_timer=/etc/systemd/system/teleport-rp-cert-check.timer
  local cert_unit=/etc/systemd/system/teleport-rp-cert-check.service
  local cert_check=/usr/local/libexec/teleport-rp-cert-check
  local acl=/etc/teleport/rp-acl.nft
  local acl_unit=/etc/systemd/system/teleport-rp-acl.service
  local dropin=/etc/systemd/system/teleport.service.d/90-rp-acl.conf
  local archive path rc
  for path in /var/lib/teleport /var/lib/teleport-rp /etc/teleport /etc/teleport/rp-certificates \
      "$cert_timer" "$cert_unit" "$cert_check" "$acl" "$acl_unit" "$dropin"; do
    [[ ! -L $path ]] || { err "В установке найдена внешняя ссылка. Удаление отменено."; return 1; }
  done
  if [[ -e $acl || -e $acl_unit || -e $dropin ]]; then
    [[ -f $acl && -f $acl_unit && -f $dropin ]] &&
      grep -Fxq 'Description=Teleport TCP/4443 source addresses' "$acl_unit" &&
      grep -Fxq 'BindsTo=teleport-rp-acl.service' "$dropin" || return 1
  fi
  if [[ -e $cert_timer || -e $cert_unit || -e $cert_check ]]; then
    [[ -f $cert_timer && -f $cert_unit && -f $cert_check ]] &&
      grep -Fxq 'Description=Daily check of the Teleport proxy certificate' "$cert_timer" &&
      grep -Fxq 'ExecStart=/usr/local/libexec/teleport-rp-cert-check' "$cert_unit" &&
      grep -Fxq 'teleport_cert_warning' "$cert_check" || return 1
  fi
  yesno "Остановить кластер и удалить пакет Teleport? Ключи и база будут сохранены в закрытом каталоге." n || return 0
  archive=$(mktemp -d /var/lib/teleport-removed.XXXXXXXX) || return 1
  note "Архив кластера: $archive"
  systemctl disable --now teleport.service || return 1
  if [[ -f $cert_timer ]]; then
    systemctl disable --now teleport-rp-cert-check.timer &&
      systemctl stop teleport-rp-cert-check.service || return 1
  fi
  if [[ -f $acl_unit ]]; then systemctl stop teleport-rp-acl.service || return 1; fi
  if [[ -f $policy ]]; then
    install -m 600 "$policy" "$archive/firewalld.xml" || return 1
    if systemctl is-active --quiet firewalld; then
      rc=0
      firewall-cmd --policy=teleport-rp --query-port=4443/tcp >/dev/null || rc=$?
      case $rc in
        0) firewall-cmd --policy=teleport-rp --remove-port=4443/tcp >/dev/null || return 1 ;;
        1) : ;;
        *) return 1 ;;
      esac
      firewall-cmd --permanent --delete-policy=teleport-rp >/dev/null || return 1
    else
      firewall-offline-cmd --delete-policy=teleport-rp >/dev/null || return 1
    fi
  fi
  if rpm -q teleport >/dev/null 2>&1; then rpm -e teleport || return 1; fi
  teleport_remove_generated_service || return 1
  for path in "$cert_timer" "$cert_unit" "$cert_check" "$acl" "$acl_unit" "$dropin" \
      /etc/teleport/rp-certificates /etc/teleport.yaml /var/lib/teleport /var/lib/teleport-rp; do
    if [[ -e $path ]]; then mv -T -- "$path" "$archive/${path##*/}" || return 1; fi
  done
  systemctl daemon-reload || return 1
  ok "Кластер удалён. Службы и настройки rp сохранены."
)

teleport_rotate_cert() (
  local cert=$1 key=$2 dir backup candidate proxy expected served
  local -a fields=()
  mapfile -t fields < <(teleport_config_fields cluster 2>/dev/null)
  ((${#fields[@]} == 4)) && [[ ${fields[0]} == *:4443 ]] || return 1
  proxy=${fields[0]%:4443}
  # An expired certificate can prevent the installed proxy from starting at all.
  teleport_domain_ok "$proxy" && systemctl cat teleport.service >/dev/null 2>&1 || return 1
  [[ -f $cert && -f $key ]] || { err "Укажите файлы сертификата и закрытого ключа."; return 1; }
  install -d -m 700 /etc/teleport/rp-certificates /var/lib/teleport-rp/cert-backups || return 1
  dir=$(mktemp -d /etc/teleport/rp-certificates/set.XXXXXXXX) || return 1
  backup=; candidate=; local changed=0 committed=0
  trap '
    if ((changed && ! committed)); then
      if install -m 600 "$backup/config" "$candidate" && restorecon "$candidate" &&
         mv -T -- "$candidate" /etc/teleport.yaml && systemctl restart teleport &&
         teleport_wait_cluster "$proxy" 10; then
        warn "Прежняя конфигурация Teleport восстановлена."
      else
        err "Автоматический запуск прежней конфигурации не удался. Копия находится в $backup."
        changed=2
      fi
    fi
    if ((! committed && changed != 2)); then rm -rf -- "$dir"; fi
    if [[ -n $candidate ]]; then rm -f -- "$candidate"; fi
  ' EXIT
  trap 'exit 130' INT TERM
  install -m 600 "$cert" "$dir/fullchain.pem" && install -m 600 "$key" "$dir/key.pem" &&
    teleport_validate_keypair "$proxy" "$dir/fullchain.pem" "$dir/key.pem" "$dir" ||
    { err "Проверьте имя прокси, цепочку доверия и пару сертификат/ключ."; return 1; }
  rm -f -- "$dir/key.pub" "$dir/cert.pub"
  backup=$(mktemp -d /var/lib/teleport-rp/cert-backups/set.XXXXXXXX) &&
    install -m 600 /etc/teleport.yaml "$backup/config" &&
    install -m 600 "${fields[1]}" "$backup/fullchain.pem" &&
    install -m 600 "${fields[2]}" "$backup/key.pem" || return 1
  candidate=$(mktemp /etc/.teleport.yaml.rp.XXXXXXXX) || return 1
  python3 -I - "$candidate" "$dir" <<'TP_ROTATE' || return 1
import json
from pathlib import Path
import sys

path, directory = map(Path, sys.argv[1:])
config = json.loads(Path("/etc/teleport.yaml").read_text())
config["proxy_service"]["https_keypairs"] = [
    {"cert_file": str(directory / "fullchain.pem"), "key_file": str(directory / "key.pem")}
]
path.write_text(json.dumps(config, indent=2) + "\n")
TP_ROTATE
  restorecon -R "$dir" && restorecon "$candidate" && teleport configure --test="$candidate" >/dev/null || return 1
  expected=$(openssl x509 -in "$dir/fullchain.pem" -noout -fingerprint -sha256) || return 1
  changed=1
  if ! mv -T -- "$candidate" /etc/teleport.yaml || ! restorecon /etc/teleport.yaml ||
     ! systemctl restart teleport || ! teleport_wait_cluster "$proxy" 15; then
    err "Teleport не прошёл проверку HTTPS после замены."
    return 1
  fi
  served=$(timeout 8 openssl s_client -connect 127.0.0.1:4443 -servername "$proxy" \
    -verify_hostname "$proxy" -verify_return_error -showcerts </dev/null 2>/dev/null |
    openssl x509 -noout -fingerprint -sha256) || return 1
  [[ $served == "$expected" ]] || { err "Прокси не предъявил новый сертификат."; return 1; }
  # shellcheck disable=SC2034 # observed by the EXIT trap
  committed=1
  teleport_cert_timer || { warn "Сертификат активен. Ежедневную проверку включить не удалось."; return 1; }
  ok "Teleport предъявил новый сертификат. Прежний сохранён в $backup."
)
