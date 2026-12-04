"""Run the installer through its configuration/key phase in an isolated fixture."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from rp_fixture import SINGLE

ROOT=Path(__file__).resolve().parents[1]

class Reinstall(unittest.TestCase):
    def test_fresh_hysteria_clients_have_secrets_before_ru_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            source = SINGLE.read_text().rsplit('main "$@"', 1)[0]
            Path(directory, 'functions.sh').write_text(source)
            script = r'''
source "$TEST_DIR/functions.sh"
ETC=$TEST_DIR; CONF=$ETC/rp.conf; CLIENTS=$ETC/clients.tsv
STATE=$TEST_DIR/state; LIB=$TEST_DIR/lib; ASSETS=$STATE/assets; BK_DIR=$STATE/backup
PUBLIC_IP=192.0.2.1; CLIENT_PROTOCOLS='wg hy2 hy2o'; WG_PORT=24566
HY2_MASQ_HOST=example.com; RXH_SNI=example.com; RXH2_SNI=example.net
os_check() { :; }; arch_map() { :; }; fw_kind() { echo none; }
systemctl() { :; }; chown() { :; }; teleport_rp_port_free() { :; }
yesno() { [[ $1 == 'Российские сайты'* || $1 == 'Начать установку?' ]]; }
sni_choose() { :; }; py_install() { :; }; ssh_key() { :; }; hy2_cert() { :; }
secrets_wg() { :; }; secrets_reality() { :; }
run() { if [[ $2 == ru_update ]]; then ru_update; fi; }
ru_update() {
  for key in HY2C_SOCKS_PASS HY2C_STATS_SECRET HY2CO_OBFS; do
    [[ $(cf "$key") =~ ^[0-9a-f]{36}$ ]] || return 1
  done
  exit 77
}
vps1_install
'''
            result = subprocess.run(['bash', '-c', script],
                                    env=dict(os.environ, TEST_DIR=directory, RP_ASCII='1'),
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 77, result.stdout + result.stderr)

    def test_existing_client_and_server_keys_preserved(self):
        with tempfile.TemporaryDirectory() as d:
            source=SINGLE.read_text().rsplit('main "$@"',1)[0]
            Path(d,'functions.sh').write_text(source)
            conf=Path(d,'rp.conf')
            keys='WG_PRIV WG_PUB EXIT_PRIV1 EXIT_PUB1 EXIT_PRIV2 EXIT_PUB2 EXIT_PSK RL_PRIV RL_PUB RL_SID RL_UUID_X RL_UUID_T RL_UUID_PX RL_UUID_PT HY2_PASS'.split()
            settings=dict(TRANSPORT_ORDER='reality-xhttp2 reality-xhttp',HY2_PORT='5443',HY2O_PORT='5444',
                          RXH_PORT='5445',RXH2_PORT='5446',WG_NET='10.67.0.0/24',WG_NET_GW='10.67.0.1',
                          WG_MTU='1280',EXIT_MTU='1060',DOORS='ssh=2222=127.0.0.1:22 extra=2223=127.0.0.1:80',
                          RU_GEOIP='0',DNS_RU='77.88.8.1',DNS_REMOTE='cloudflare',WATCH_MIN='21',WATCH_MAX='29',
                          DISABLE_IPV6='0',SNIFF='0',RL_FP='firefox')
            conf.write_text('ROLE="vps1"\n'+''.join(k+'="old-'+k+'"\n' for k in keys)+
                            ''.join(k+'="'+v+'"\n' for k,v in settings.items()))
            clients=Path(d,'clients.tsv');clients.write_text('existing-client\tprivate\tpublic\tpsk\t10.66.0.2\n')
            before=clients.read_bytes()
            script=r'''
source "$TEST_DIR/functions.sh"
ETC=$TEST_DIR; CONF=$ETC/rp.conf; CLIENTS=$ETC/clients.tsv
STATE=$TEST_DIR/state; LIB=$TEST_DIR/lib; ASSETS=$STATE/assets; BK_DIR=$STATE/backup
PUBLIC_IP=192.0.2.1; WG_PORT=24566; HY2_MASQ_HOST=example.com; RXH_SNI=example.com; RXH2_SNI=example.net
steps() { :; }
step() { [[ $1 != 'Списки РФ' ]] || exit 77; }
os_check() { :; }; arch_map() { :; }; fw_kind() { echo none; }
run() { :; }; systemctl() { :; }; chown() { :; }
yesno() { [[ $1 == 'Начать установку?' ]]; }
sni_choose() { :; }; py_install() { :; }; ssh_key() { :; }; secrets_extra() { :; }
secrets_wg() { conf_set WG_PRIV REPLACED; }
secrets_reality() { conf_set RL_PRIV REPLACED; }
hy2_cert() { :; }
vps1_install
'''
            r=subprocess.run(['bash','-c',script],env=dict(os.environ,TEST_DIR=d,RP_ASCII='1'),capture_output=True,text=True)
            self.assertEqual(r.returncode,77,r.stdout+r.stderr)
            self.assertEqual(clients.read_bytes(),before,'existing clients were erased')
            text=conf.read_text()
            for k in keys: self.assertIn(k+'="old-'+k+'"',text)
            for k,v in settings.items(): self.assertIn(k+'="'+v+'"',text,k+' reset on reinstall')

if __name__=='__main__': unittest.main()
