#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
user=tunnel-bzk-sg
if ! id "$user" >/dev/null 2>&1; then
    useradd -m -s /usr/sbin/nologin "$user"
fi
test "$(getent passwd "$user" | cut -d: -f6-7)" = "/home/$user:/usr/sbin/nologin"
install -d -m 700 -o "$user" -g "$user" "/home/$user/.ssh"
ssh-keygen -lf id_ed25519.pub
grep -Eq '^ssh-ed25519 [A-Za-z0-9+/=]+ bzk-sg-tunnel$' id_ed25519.pub
test "$(wc -l < id_ed25519.pub)" = 1
if ! grep -Fqx 'Include /etc/ssh/bzk-tunnel-sg.conf' /etc/ssh/sshd_config; then
    cp -p --no-clobber /etc/ssh/sshd_config /etc/ssh/sshd_config.pre-bzk-sg
    install -m 644 sg-ssh.conf /etc/ssh/bzk-tunnel-sg.conf
    printf '\nInclude /etc/ssh/bzk-tunnel-sg.conf\n' >> /etc/ssh/sshd_config
    if ! /usr/sbin/sshd -t; then
        cp -p /etc/ssh/sshd_config.pre-bzk-sg /etc/ssh/sshd_config
        exit 1
    fi
    systemctl reload ssh
fi
config=$(/usr/sbin/sshd -T -C "user=$user,addr=::1,host=localhost")
for check in 'allowtcpforwarding remote' 'permitlisten 127.0.0.1:18511' 'gatewayports no' 'maxsessions 0'; do
    grep -Fx "$check" <<<"$config"
done
file="/home/$user/.ssh/authorized_keys"
printf 'restrict,port-forwarding,permitlisten="127.0.0.1:18511" %s\n' "$(cat id_ed25519.pub)" > authorized_keys.sg
install -m 600 -o "$user" -g "$user" authorized_keys.sg "$file"
