"""Exercise the shipped shell branches in a disposable file tree, with no real process signals."""
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest

from ops.gateway_session_watchdog import SCRIPT


class IsolatedLiveActions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.events = self.root / 'actions'
        self.settings = self.root / 'sessions/settings_live'
        self.settings.mkdir(parents=True)
        (self.root / 'sessions/settings_paper').mkdir()
        for path in ('tmp', 'proc/1/fd', 'proc/net', 'proc/15', 'proc/16', 'proc/30', 'proc/31', 'scripts'):
            (self.root / path).mkdir(parents=True, exist_ok=True)
        # Substitute only the fixed container filesystem paths. Commands that can affect
        # a real process are intercepted even if a fixture accidentally names a real PID.
        shell = SCRIPT.read_text()
        tokens = {'/proc/': '@PROC@/', '/sessions/': '@SESS@/', '/tmp/': '@TMP@/'}
        for path, token in tokens.items():
            shell = shell.replace(path, token)
        for path, token in tokens.items():
            shell = shell.replace(token, str(self.root / path.strip('/')) + '/')
        self.script = r"""
pgrep() { case "$2" in java) printf '30\n31\n';; ibcstart.sh) printf '15\n16\n';; esac; }
ps() { case "${!#}" in 30) echo 15;; 31) echo 16;; esac; }
flock() { return 0; }
kill() { printf 'signal %s %s\n' "$1" "$2" >> "$EVENTS"; }
nohup() { printf 'forward %s %s %s\n' "$TRADING_MODE" "$SOCAT_PORT" "$API_PORT" >> "$EVENTS"; }
""" + shell
        self.env = dict(os.environ, TRADING_MODE='both', TWS_SETTINGS_PATH=str(self.root/'sessions/settings'),
                        IBC_PATH=str(self.root), IBC_INI=str(self.root/'ini'), EVENTS=str(self.events),
                        SCRIPT_PATH=str(self.root/'scripts'), SSH_TUNNEL='')
        def args(pid, *values):
            (self.root/f'proc/{pid}/cmdline').write_bytes(('\0'.join(values)+'\0').encode())
        for mode, parent, child in (('live', 15, 30), ('paper', 16, 31)):
            settings = self.root / ('sessions/settings_' + mode)
            ini = str(self.root / ('ini_' + mode))
            args(parent, str(self.root/'scripts/ibcstart.sh'), '--ibc-ini='+ini, '--tws-settings-path='+str(settings))
            args(child, 'ibcalpha.ibc.IbcGateway', ini, '-DjtsConfigDir='+str(settings), '-Dibcsessionid='+mode)
            (self.root/f'proc/{child}/environ').write_bytes(('TRADING_MODE='+mode+'\0').encode())
            (self.root/f'tmp/pid_{mode}').write_text(str(parent))
            Path(ini).write_text('TradingMode='+mode+'\n')
            (settings/'launcher.log').write_text('Authentication completed.\n')
        (self.root/'proc/net/tcp6').touch()
        self.relay = self.root/'scripts/run_socat.sh'
        self.relay.touch(mode=0o700)
        self.events.touch()

    def invoke(self, mode, pid, listening=True):
        (self.root/'proc/net/tcp').write_text('0: 00000000:0FA3 0 0A\n' if listening else '')
        return subprocess.run(['bash', '-c', self.script, 'watchdog', 'live-api', mode, pid],
                              env=self.env, capture_output=True, timeout=3).returncode

    def test_live_api_only_marks_and_signals_verified_live_child(self):
        self.assertEqual(self.invoke('live', '30'), 0)
        self.assertEqual(self.events.read_text(), 'signal -TERM 30\n')
        self.assertTrue((self.settings/'COLDRESTARTlive').exists())
        self.assertFalse(list((self.root/'sessions/settings_paper').glob('COLDRESTART*')))

    def test_peer_pid_and_wrong_mode_produce_no_action(self):
        self.assertNotEqual(self.invoke('live', '31'), 0)
        self.assertNotEqual(self.invoke('paper', '31'), 0)
        self.assertEqual(self.events.read_text(), '')
        self.assertFalse(list(self.root.rglob('COLDRESTART*')))

    def test_missing_listener_repairs_only_live_forwarder(self):
        self.assertEqual(self.invoke('live', '30', listening=False), 0)
        for _ in range(100):
            if self.events.stat().st_size:
                break
            time.sleep(.01)
        self.assertEqual(self.events.read_text(), 'forward live 4003 4001\n')
        self.assertFalse(list(self.root.rglob('COLDRESTART*')))
