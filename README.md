# Ubuntu SSH 端口切换

面向 Ubuntu 22.04 及以上的标准 OpenSSH Server。使用系统 Python 3、systemd 和 ss，无需编辑配置文件。支持从 22 切到新端口、再次换端口以及切回 22。

## 一键运行

先在云安全组和防火墙放行新端口，保留当前 SSH 会话。以下命令会覆盖当前目录的同名脚本，运行后按提示输入新端口。

```bash
curl -fsSL https://raw.githubusercontent.com/LitchiCherry/Ubuntu-SSH-port-switcher/main/switch.py -o switch.py && sudo python3 switch.py
```

## 克隆仓库后运行

保留当前 SSH 会话，确保能使用云控制台救援。先在云安全组、路由器和主机防火墙允许管理端 IP 访问新 TCP 端口。以下以 2222 为例。

```bash
git clone https://github.com/LitchiCherry/Ubuntu-SSH-port-switcher.git
cd Ubuntu-SSH-port-switcher
sudo python3 switch.py 2222 --check
sudo python3 switch.py 2222
```

省略端口时，脚本会先显示当前 SSH 端口、TCP 端口范围（1–65535）和不可选端口列表。列表包含本机 IPv4 与 IPv6 的 TCP 监听端口，按数字排序并去重。输入越界或已占用的端口会提示重新选择。输入 y 后，脚本临时同时监听旧端口和新端口。在**另一终端**执行以下命令，替换账号和地址。

```bash
ssh -o ControlPath=none -p 2222 user@server
```

确认新会话可用后，在原终端 300 秒内输入大写 YES。随后脚本关闭旧监听并再次检查。建议再建立一次新连接，确认成功再退出原会话。取消、确认超时、常规终止信号或应用失败时会尝试恢复并验证原端口。

| 参数 | 行为 |
| --- | --- |
| --check | 预检系统、当前配置、当前 SSH 响应及新端口占用。可能唤醒待机服务，不写 SSH 配置 |
| --ufw | 若 UFW 已启用，为新端口添加允许所有来源的 TCP 规则。已有来源限制时请勿使用。保留旧规则，失败时尝试撤销新增规则 |
| --yes | 跳过两次人工确认。仅建议在有独立控制台且已确认外部网络可达时使用 |

## 多个 SSH 端口

如果 ssh.socket 同时监听 22 和 10022，交互模式会先询问要替换哪个旧端口。选择 22，再输入空闲端口 2222，验证期间监听 22、10022、2222，成功后保留 10022 和 2222。取消时尝试恢复原有两个端口。已监听的端口不能作为新端口。

```bash
sudo python3 switch.py --from-port 22 2222 --check
sudo python3 switch.py --from-port 22 2222
```

多个端口时，无人值守模式必须指定 --from-port。socket 模式以 systemd 的监听列表为准，主配置中的 Port 会同步为切换后的列表。请核对提示，尤其是原 sshd 配置与运行端口不同的情况。

## 持久化与恢复

脚本检查实际活动单元和永久启用状态，修改 /etc/ssh/sshd_config 全局 Port。使用 ssh.socket 时同步写入 /etc/systemd/system/ssh.socket.d/zzzz-port-switcher.conf，先清空继承的 ListenStream 再设置端口，并重新加载 systemd。参见 [Ubuntu 关于 socket 激活的说明](https://discourse.ubuntu.com/t/sshd-now-uses-socket-based-activation-ubuntu-22-10-and-later/30189)。

每阶段运行 sshd -t 和 sshd -T，检查 TCP 监听和本机 IPv4 SSH 协议标识。无法据此判断远程认证或外部网络可达性。仅支持各端口使用相同的标准双栈通配地址及 KillMode=process。特殊绑定、Include 中冲突的 Port 等配置可能被拒绝。切换时新连接可能短暂中断。

切回默认端口前先确保 22 可达，再运行 `sudo python3 switch.py 22`。备份在 /var/backups/ssh-port-switcher/ 各次独立目录。断电、强制杀进程或切换中重启可能留下中间配置。此时通过控制台检查，必要时从本次备份还原主配置和脚本管理的覆盖文件，若原先没有覆盖文件则移除本次新增文件，重新加载 systemd 并重启相应单元。外部配置管理工具仍可能覆盖本地文件。

## 验收

`python3 -B -m unittest -v` 运行模拟系统命令的单元测试。建议在可恢复的 Ubuntu 22.04 和 24.04 或更新虚拟机上分别验证服务与 socket 模式。先取消一次确认检查恢复，再完成切换。在维护窗口重启后，从客户端重新登录并在服务器运行以下命令。新端口应正常响应，22 不应再监听。

```bash
sudo python3 switch.py 2222 --check
sudo sshd -T | grep '^port '
sudo ss -lntp '( sport = :22 or sport = :2222 )'
```
