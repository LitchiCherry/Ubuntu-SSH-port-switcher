import argparse
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, Mock
import switch as s


class Tests(unittest.TestCase):
    def test_range(self):
        for value in ['0', '-1', '022', '65536', '22\nPort 33']:
            self.assertRaises(argparse.ArgumentTypeError, s.port, value)
        self.assertEqual(s.port('65535'), 65535)

    def test_rewrite(self):
        body = '#Port 22\nInclude a\nMatch User test\n  X11Forwarding no\n'
        data = '  PORT = 22\n' + body
        expected = 'Port 2222\n' + body
        self.assertEqual(s.config(data, [2222]), expected)
        self.assertEqual(s.config(expected, [2222]), expected)

    def exercise(self, sock=False, fail=False, busy=False, multi=False, action=None):
        with tempfile.TemporaryDirectory() as d:
            main = Path(d)/'sshd_config'
            drop = Path(d)/'ssh.socket.d'/'override.conf'
            main.write_text('#Port 22\n')
            main.chmod(0o600)

            def system(cmd, unit=None, *args, **kwargs):
                if cmd == 'is-active':
                    return 'active' if sock or unit == 'ssh.service' else 'inactive'
                if cmd == 'is-enabled':
                    return 'enabled'
                if cmd == 'show':
                    if multi and unit == 'ssh.socket':
                        return '\n'.join(f'{addr}:{p} (Stream)' for p in (10022, 22)
                                         for addr in ('0.0.0.0', '[::]'))
                    return '[::]:22 (Stream)' if unit == 'ssh.socket' else 'process'

            def effective():
                return sorted(int(line.split()[1]) for line in main.read_text().splitlines()
                        if line.startswith('Port ')) or [22]

            verify = Mock()
            with patch.multiple(s, MAIN=main, DROP=drop, BACKUPS=Path(d)/'backup',
                                system=system, effective=effective, verify=verify,
                                listeners=Mock(return_value=busy),
                                confirm=Mock(side_effect=RuntimeError('timeout'))), \
                    patch('shutil.which', return_value=None), patch('sys.stdin.isatty', return_value=True), patch('builtins.input', return_value='y'):
                args = argparse.Namespace(action=action, port=22 if action == "delete" else 2222, check=False, yes=not fail, ufw=False, from_port=22 if multi and not action else None)
                initial = [22, 10022] if multi else [22]
                final = [2222, 10022] if multi else [2222]
                if fail or busy:
                    with self.assertRaisesRegex(RuntimeError, 'timeout|占用'):
                        s.switch(args)
                    self.assertEqual(main.read_text(), '#Port 22\n')
                    self.assertFalse(drop.exists())
                    if fail and action == 'delete':
                        self.assertFalse(s.BACKUPS.exists())
                        verify.assert_called_once_with(initial)
                    elif fail:
                        verify.assert_called_with(initial, 2222)
                else:
                    s.switch(args)
                    if action == 'add':
                        final = sorted(initial + [2222])
                        verify.assert_called_with(initial + [2222], None)
                    elif action == 'delete':
                        final = [10022]
                        verify.assert_called_with(final, 22)
                    else:
                        verify.assert_any_call(initial + [2222], None)
                        verify.assert_called_with(final, 22)
                    self.assertEqual(effective(), final)
                    self.assertEqual(drop.exists(), sock)
                    if multi:
                        self.assertEqual(drop.read_text(), s.override(initial + [2222] if action == 'add' else final, True))
                    elif sock:
                        self.assertIn('ListenStream=\nListenStream=2222\n', drop.read_text())
                self.assertEqual(main.stat().st_mode & 0o777, 0o600)

    def test_service(self):
        self.exercise()

    def test_socket(self):
        self.exercise(sock=True)

    def test_timeout(self):
        self.exercise(sock=True, fail=True)

    def test_conflict(self):
        self.exercise(busy=True)

    def test_prompt(self):
        rows = ('LISTEN 0 128 [::]:443 [::]:*\n'
                'LISTEN 0 128 0.0.0.0:443 0.0.0.0:*\n'
                'LISTEN 0 10 127.0.0.1:80 0.0.0.0:*')
        choices = iter(['65536', '22', '443', '2222', '2223'])
        with patch.object(s, 'run', return_value=rows), \
                patch.object(s, 'listeners', side_effect=['busy', '']), \
                patch('builtins.print') as output:
            def answer(prompt):
                self.assertIn('1–65535', output.call_args_list[-2].args[0])
                self.assertEqual(output.call_args.args[0].split('：')[-1], '22、80、443')
                return next(choices)

            with patch('builtins.input', side_effect=answer):
                self.assertEqual(s.choose_port([22]), 2223)

    def test_two_dual_stack_ports(self):
        self.exercise(sock=True, multi=True)

    def test_restore_both_ports(self):
        self.exercise(sock=True, multi=True, fail=True)

    def test_source(self):
        with patch('sys.stdin.isatty', return_value=True), patch('builtins.input', side_effect=['99', '10022']):
            self.assertEqual(s.select_source([22, 10022], None, False), 10022)
        self.assertRaises(RuntimeError, s.select_source, [22, 10022], None, True)
        self.assertRaises(RuntimeError, s.select_source, [22, 10022], 80, False)

    def test_restricted_socket(self):
        self.assertRaises(RuntimeError, s.socket_ports, '[::]:22 (Stream) 127.0.0.1:10022 (Stream)')

    def test_add(self):
        self.exercise(sock=True, multi=True, action='add')
        self.exercise(action='add')

    def test_delete(self):
        self.exercise(sock=True, multi=True, action='delete')
        self.exercise(sock=True, multi=True, action='delete', fail=True)

    def test_menu(self):
        args = argparse.Namespace(action=None, port=None, from_port=None, yes=False, ufw=False)
        with patch('sys.stdin.isatty', return_value=True), patch('builtins.input', side_effect=['3', '22', '3']):
            self.assertEqual(s.plan(args, [22, 10022]), (22, None))
            self.assertRaisesRegex(RuntimeError, '最后一个', s.plan, args, [22])
