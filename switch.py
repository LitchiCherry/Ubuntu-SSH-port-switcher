#!/usr/bin/python3
"""Ubuntu 22.04 及以上系统的 SSH 端口切换工具

一键下载并交互运行
curl -fsSL https://raw.githubusercontent.com/LitchiCherry/Ubuntu-SSH-port-switcher/main/switch.py -o switch.py && sudo python3 switch.py

已下载脚本后，可直接指定端口
sudo python3 switch.py 2222
sudo python3 switch.py --add 2222
sudo python3 switch.py --delete 22
"""
import argparse
import fcntl
import os
from pathlib import Path
import re
import select
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

BACKUPS = Path('/var/backups/ssh-port-switcher')
MAIN = Path('/etc/ssh/sshd_config')
DROP = Path('/etc/systemd/system/ssh.socket.d/zzzz-port-switcher.conf')
SSHD = '/usr/sbin/sshd'
MARK = '# Managed by Ubuntu-SSH-port-switcher\n'


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, check=True):
    p = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if check and p.returncode:
        raise RuntimeError(f"{' '.join(args)}: {p.stderr or p.stdout}")
    return p.stdout.strip()


def system(*args, **kwargs):
    return run('systemctl', *args, **kwargs)


def port(value):
    if not re.fullmatch('[1-9][0-9]{0,4}', value) or int(value) > 65535:
        raise argparse.ArgumentTypeError('端口必须为 1–65535 的整数')
    return int(value)


def config(original, ports):
    body = re.sub(r'(?im)^[ \t]*port(?:[ \t]+|=)[^\n]*\n?', '', original)
    return ''.join(f'Port {p}\n' for p in ports) + body


def override(ports, dual=False):
    return MARK + '[Socket]\nListenStream=\n' + ''.join(
        f'ListenStream={addr}{p}\n' for p in ports
        for addr in (('0.0.0.0:', '[::]:') if dual else ('',)))


def atomic(path, data, template=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_bytes(data)
        if template:
            st = template.stat()
            os.chown(tmp, st.st_uid, st.st_gid)
            shutil.copystat(template, tmp)
        else:
            tmp.chmod(0o644)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def effective():
    run(SSHD, '-t')
    output = run(SSHD, '-T')
    ports = [int(x) for x in re.findall(r'^port (\d+)$', output, re.M)]
    addresses = re.findall(r'^listenaddress (.+)$', output, re.M)
    expected = {f'{addr}:{p}' for p in ports for addr in ('0.0.0.0', '[::]')}
    require(set(addresses) == expected, '检测到绑定地址限制，拒绝扩大监听范围')
    return sorted(ports)


def listeners(p):
    return run('ss', '-Hlnpt', f'sport = :{p}')


def choose_port(current):
    while True:
        rows = run('ss', '-Hlnt').splitlines()
        # ss -Hlnt: State Recv-Q Send-Q LocalAddress:Port PeerAddress:Port
        occupied = {int(row.split()[3].rsplit(':', 1)[1]) for row in rows}
        blocked = occupied | set(current)
        print(f'当前 SSH 端口：{current}   TCP 端口范围：1–65535（建议 1024–65535）')
        print('不可选端口（当前 SSH 及其他 TCP 监听）：' +
              '、'.join(map(str, sorted(blocked))), flush=True)
        try:
            candidate = port(input('新 SSH 端口：').strip())
        except argparse.ArgumentTypeError as error:
            print(error)
            continue
        if candidate in blocked or listeners(candidate):
            print(f'端口 {candidate} 已占用，请重新选择。')
            continue
        return candidate


def probe(p):
    with socket.create_connection(('127.0.0.1', p), timeout=2) as conn:
        with conn.makefile('rb') as stream:
            require(stream.readline(256).startswith(b'SSH-2.0-'), 'SSH 握手失败')


def verify(ports, closed=None):
    for attempt in range(10):
        try:
            for p in ports:
                require(listeners(p), f'{p} 未监听')
                probe(p)
            if closed:
                require(not listeners(closed), f'{closed} 仍在监听')
            return
        except (OSError, RuntimeError):
            if attempt == 9:
                raise
            time.sleep(0.5)


def activate(sock):
    if sock:
        system('daemon-reload')
        system('stop', 'ssh.service', 'ssh.socket')
        system('start', 'ssh.socket')
    else:
        system('restart', 'ssh.service')


def confirm():
    print('请保留当前会话，在另一终端登录成功后，300 秒内输入 YES 确认。', flush=True)
    ready, _, _ = select.select([sys.stdin], [], [], 300)
    require(ready and sys.stdin.readline().strip() == 'YES', '超时或取消')


def socket_ports(listen):
    pattern = r'(\S+):(\d+) \(Stream\)'
    groups = {}
    for host, number in re.findall(pattern, listen):
        groups.setdefault(port(number), []).append(host)
    require(groups and not re.sub(pattern, '', listen).strip(),
            f'无法解析 socket 监听 {listen}')
    modes = {tuple(sorted(hosts)) for hosts in groups.values()}
    pair = ('0.0.0.0', '[::]')
    require(len(modes) == 1 and next(iter(modes)) in (pair, ('[::]',), ('*',)),
            f'端口使用不同绑定方式或限制了监听地址，保留原配置 {listen}')
    return sorted(groups), pair in modes


def select_source(current, requested, unattended, verb="替换"):
    require(current, '没有可替换的 SSH 端口')
    if requested is not None:
        require(requested in current, f'指定的旧端口不在 SSH 监听列表 {current}')
        return requested
    if len(current) == 1:
        return current[0]
    print(f'当前 SSH 监听端口：{current}')
    require(not unattended and sys.stdin.isatty(),
            '多个 SSH 端口，请明确指定旧端口')
    while True:
        value = input(f'请选择要{verb}的旧端口（其他端口保留）：').strip()
        if value in map(str, current):
            return int(value)
        print('请输入列表中的端口号。')


def plan(args, current):
    action = args.action
    if not action and (args.port or args.from_port):
        action = 'replace'
    if not action:
        require(not args.yes and sys.stdin.isatty(), '请指定操作和端口')
        print(f'当前 SSH 监听端口：{current}')
        options = {'1': 'add', '2': 'replace', '3': 'delete'}
        while not action:
            value = input('1 新增   2 替换   3 删除   0 退出：').strip()
            require(value != '0', '已退出')
            action = options.get(value)
    require(not args.yes or args.port, '无人值守模式必须提供端口')
    if action == 'delete':
        require(not args.ufw, '删除监听不修改防火墙，请省略 --ufw')
        require(len(current) > 1, '不能删除最后一个 SSH 端口')
        return select_source(current, args.port, args.yes, '删除'), None
    old = None
    if action == 'replace':
        old = select_source(current, args.from_port, args.yes)
    return old, args.port or choose_port(current)


def switch(args):
    sock = system('is-active', 'ssh.socket', check=False) == 'active'
    unit = 'ssh.socket' if sock else 'ssh.service'
    require(system('is-active', unit) == 'active' and
            system('is-enabled', unit) == 'enabled', f'{unit} 必须运行且已永久启用')
    require(system('show', 'ssh.service', '-p', 'KillMode', '--value') == 'process',
            '非标准 KillMode，无法安全保留现有会话')
    require(MAIN.is_file() and not MAIN.is_symlink(), '主配置必须是普通文件')
    original = MAIN.read_bytes().decode()
    dual = False
    if sock:
        require(not DROP.is_symlink() and
                (not DROP.exists() or DROP.read_text().startswith(MARK)), '覆盖文件冲突')
        listen = system('show', unit, '-p', 'Listen', '--value')
        current, dual = socket_ports(listen)
        # Wake socket-activated sshd before checking its configuration.
        verify(current)
        configured = effective()
        if configured != current:
            print(f'sshd 配置端口 {configured} 与 socket 不同，将按实际 socket 监听列表切换。')
    else:
        current = sorted(set(effective()))
        verify(current)
    old, new = plan(args, current)
    if new is not None:
        if new == old:
            print(f'{old} 已生效，SSH 响应正常')
            return
        require(new not in current and not listeners(new), f'端口 {new} 被占用')
    final = sorted([p for p in current if p != old] + ([new] if new else []))
    ufw = shutil.which('ufw') and 'Status: active' in run('ufw', 'status')
    print(f'{unit}  {current} → {final}    UFW {"已启用" if ufw else "未启用"}')
    if new:
        print(f'请先检查云安全组和防火墙。验证命令 ssh -p {new} 用户名@服务器')
    else:
        print(f'删除前请通过保留端口登录，例如 ssh -p {final[0]} 用户名@服务器')
    if args.check:
        return
    if new and ufw and not args.ufw:
        print('保留现有 UFW 规则，请确保已放行新端口。')
    if not args.yes:
        require(sys.stdin.isatty(), '需要交互式终端')
        if new:
            require(input('开始验证新端口？[y/N] ').lower() == 'y', '取消')
        else:
            confirm()

    base = BACKUPS
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    backup = Path(tempfile.mkdtemp(dir=base))
    paths = [MAIN, DROP] if sock else [MAIN]
    for path in paths:
        if path.exists():
            atomic(backup / path.name, path.read_bytes(), path)
    print(f'备份目录 {backup}', flush=True)
    rule = ['allow', f'{new}/tcp', 'comment', f'ssh-switch-{backup.name}']
    added = False
    changed = False

    def apply(ports):
        nonlocal changed
        changed = True
        atomic(MAIN, config(original, ports).encode(), backup / MAIN.name)
        require(effective() == sorted(ports), '有效端口不符，请检查 Include 配置')
        if sock:
            atomic(DROP, override(ports, dual).encode())
        activate(sock)
        verify(ports, old if old not in ports else None)

    try:
        if new:
            require(not listeners(new), f'端口 {new} 被占用')
        if ufw and args.ufw:
            status = run('ufw', 'show', 'added')
            require(not re.search(rf'^ufw .*\b{new}\b', status, re.M),
                    '已存在相关 UFW 规则，请检查后省略 --ufw')
            run('ufw', *rule)
            added = True
        if new:
            apply(current + [new])
            if not args.yes:
                confirm()
        if old:
            apply(final)
        require(system('is-enabled', unit) == 'enabled', '开机启动检查失败')
    except BaseException:
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, signal.SIG_IGN)
        print('切换中止，正在恢复…', file=sys.stderr)
        try:
            if changed:
                for path in paths:
                    src = backup / path.name
                    if src.exists():
                        atomic(path, src.read_bytes(), src)
                    else:
                        path.unlink(missing_ok=True)
                activate(sock)
                verify(current, new)
            if added:
                run('ufw', '--force', 'delete', *rule)
        except Exception as error:
            raise RuntimeError(f'恢复未完成，请通过控制台检查 {backup}，{error}') from error
        raise
    print(f'当前 SSH 监听端口 {final}，旧防火墙规则保留。')


def interrupted(*_):
    raise RuntimeError('收到终止信号')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('port', nargs='?', type=port)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--add', dest='action', action='store_const', const='add', help='新增端口')
    modes.add_argument('--delete', dest='action', action='store_const', const='delete', help='删除端口')
    modes.add_argument('--from-port', type=port, help='指定要替换的旧 SSH 端口')
    parser.add_argument('--check', action='store_true', help='仅预检')
    parser.add_argument('--yes', action='store_true', help='跳过人工登录确认')
    parser.add_argument('--ufw', action='store_true', help='允许所有来源访问新端口')
    args = parser.parse_args()
    require(os.geteuid() == 0, '请使用 sudo')
    release = dict(line.split('=', 1) for line in Path('/etc/os-release').read_text().splitlines()
                   if '=' in line)
    require(shlex.split(release['ID']) == ['ubuntu'] and
            int(release['VERSION_ID'].strip('"').split('.')[0]) >= 22, '仅支持 Ubuntu 22+')
    os.environ.update(PATH='/usr/sbin:/usr/bin:/sbin:/bin', LC_ALL='C')
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, interrupted)
    with open('/run/ssh-port-switcher.lock', 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        switch(args)


if __name__ == '__main__':
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        sys.exit(f'操作失败：{exc}')
