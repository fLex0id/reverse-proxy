# Резервная копия rp и Teleport

Архивы содержат закрытые ключи и список клиентов. Запускайте команды от root
и храните копии зашифрованными отдельно от обеих VPS. Обычный вывод `rp diag`
подходит для диагностики. Резервные копии и вывод команды `rp client show`
содержат секреты.

## Сохранить rp

На VPS-1 и VPS-2 выполните этот блок по отдельности. Он сохраняет локальные
настройки, ключи, профили, список клиентов и состояние этого сервера.

```bash
umask 077
folder="/root/rp-backup-$(hostname -s)-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -m 700 "$folder"
paths=()
for path in etc/rp var/lib/rp root/rp-clients etc/wireguard/wg0.conf \
            etc/wireguard/wg-exit.conf etc/wireguard/rp-wg.conf; do
  [[ ! -e /$path ]] || paths+=("$path")
done
if [[ ! -L /etc/rp-hy2-client && -f /etc/rp-hy2-client/.rp-owned ]]; then
  paths+=(etc/rp-hy2-client)
fi
tar -C / -czf "$folder/rp.tgz" "${paths[@]}"
rp version >"$folder/rp-version.txt"
(cd "$folder" && sha256sum rp.tgz rp-version.txt >SHA256SUMS)
printf '%s\n' "$folder"
```

Копируйте при отсутствии незавершённых `rp push` и `rp update`. На VPS-1
`/etc/rp` содержит `rp.conf`, `clients.tsv`, ключи WireGuard, Reality,
Hysteria2 и служебного SSH. `/root/rp-clients` содержит готовые профили.
Если включались клиентские входы Hysteria2, `/etc/rp-hy2-client` содержит
реестр клиентов, сертификат и ключ. Верните каталог вместе с `/etc/rp`.
Установите ту же поддерживаемую версию rp с теми же входами перед
восстановлением. После извлечения восстановите права на файлы, доступные
службе по группе `rp-hy2-client` (в новой системе её номер может отличаться).

```bash
chgrp rp-hy2-client /etc/rp-hy2-client \
  /etc/rp-hy2-client/clients.json /etc/rp-hy2-client/client.{crt,key}
restorecon -RF /etc/rp-hy2-client
rp apply
```

Служебные файлы учёта firewalld внутри этой копии относятся к старому
серверу. При переносе на другую VPS исключите файлы `*.firewall` из
восстановления. Новые записи создаст `rp apply`.

На VPS-2 сохраняются `rp2.conf`, конфигурация `rp-wg` и состояние режима.
Для восстановления установите исходную версию rp. Проверьте хэш, распакуйте
архив роли в закрытый временный каталог и верните конфигурацию и ключи на
исходные места. На VPS-1 выполните `rp apply` и сформируйте новый блок VPS-2.
На VPS-2 используйте блок через консоль хостера. Проверьте клиентский
доступ, T1–T4 и ограничение TCP/22 до удаления рабочей копии.

## Сохранить кластер Teleport на VPS-1

Для согласованной копии локальной базы запланируйте короткую остановку
Teleport. Настройки и службы rp продолжат работать. Команда останавливает
Teleport, архивирует его состояние и запускает снова даже при ошибке копии.

```bash
(
  set -euo pipefail
  umask 077
  folder="/root/teleport-backup-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -m 700 "$folder"
  systemctl is-active --quiet teleport
  trap 'systemctl start teleport' EXIT
  systemctl stop teleport
  python3 - "$folder" <<'PY'
import json
from pathlib import Path
import shutil
import sys
folder = Path(sys.argv[1])
data = json.loads(Path("/etc/teleport.yaml").read_text())
pair, = data["proxy_service"]["https_keypairs"]
for field, name in (("cert_file", "fullchain.pem"), ("key_file", "key.pem")):
    shutil.copyfile(pair[field], folder / name)
    (folder / name).chmod(0o600)
PY
  paths=(etc/teleport.yaml var/lib/teleport var/lib/teleport-rp)
  for path in etc/teleport etc/firewalld/policies/teleport-rp.xml \
              etc/systemd/system/teleport-rp-acl.service \
              etc/systemd/system/teleport.service.d/90-rp-acl.conf; do
    [[ ! -e /$path ]] || paths+=("$path")
  done
  tar -C / -czf "$folder/teleport.tgz" "${paths[@]}"
  rpm -q --qf '%{VERSION}-%{RELEASE}.%{ARCH}\n' teleport >"$folder/teleport-version.txt"
  (cd "$folder" && sha256sum teleport.tgz fullchain.pem key.pem teleport-version.txt >SHA256SUMS)
  systemctl start teleport
  trap - EXIT
  printf '%s\n' "$folder"
)
```

В `/var/lib/teleport` лежат удостоверяющие ключи кластера, пользователи,
роли, аудит и записи сеансов локального хранилища. Опасность раскрытия
архива такая же, как у закрытых ключей к серверам.
[Документация Teleport о резервных копиях](https://goteleport.com/docs/zero-trust-access/management/backup-restore/)

## Восстановить Teleport на новой VPS-1

1. Подготовьте новую VPS-1 с rp и доступом к консоли хостера. Возьмите
   прежнее DNS-имя прокси и прежнюю точную версию Teleport из файла
   `teleport-version.txt`. Настройте тот же подписанный репозиторий
   Teleport с проверкой отпечатка ключа. Используйте проверенную копию
   того же установщика репозитория.

   ```bash
   (
     set -euo pipefail
     script=$(mktemp)
     trap 'rm -f -- "$script"' EXIT
     curl -fsSL https://raw.githubusercontent.com/fLex0id/teleport/32c35df1ee93048f4a842b8c8232f66eac73eda7/install-repo.sh -o "$script"
     printf '%s  %s\n' 00bd0203d6166924dc30a56684e039f3ed46d18b55f486cf5e37950ddd987581 "$script" | sha256sum -c --strict
     TELEPORT_REPO_EXPECTED_FPR=95AB1A0D022288C96B135E395D6220FDB9C74356 bash "$script"
   )
   ```
2. Остановите прежний кластер. На новой VPS-1 перейдите в каталог копии.
   Проверьте архив и установите пакет нужной версии.

   ```bash
   sha256sum --check --strict SHA256SUMS
   dnf repository-packages flex0id-teleport install "teleport-$(cat teleport-version.txt)"
   systemctl stop teleport
   tar -xzf teleport.tgz -C /
   ```

   Если старый кластер использовал сертификат вне `/etc/teleport`,
   положите архивные `fullchain.pem` и `key.pem` в пути из
   `https_keypairs` в `/etc/teleport.yaml`. Примите этот шаг только после
   сверки путей и прав. Оставьте ключ с правами `0600`.
3. Восстановите метки SELinux для `/etc/teleport.yaml` и
   `/var/lib/teleport`. Сохраните разрешение TCP/4443 и перепроверьте в
   файле политики название внешней зоны и разрешённый адрес агента.
   Перечитайте конфигурацию firewalld и systemd. Запустите кластер и
   перенаправьте DNS-имя на новую VPS-1.

   ```bash
   restorecon -RF /etc/teleport.yaml /var/lib/teleport /var/lib/teleport-rp
   if systemctl is-active --quiet firewalld; then firewall-cmd --reload; fi
   systemctl daemon-reload
   systemctl enable --now teleport
   tctl status
   rp teleport status
   tctl nodes ls
   ```

4. Проверьте вход существующим пользователем с MFA на обе VPS. Выполните
   `rp teleport cert` с копией действующей пары, чтобы поставить на
   новом сервере ежедневный таймер сертификата. За сохранение прежней
   идентичности кластера отвечает восстановленная база; без неё агентам
   и пользователям понадобится новое подключение.
