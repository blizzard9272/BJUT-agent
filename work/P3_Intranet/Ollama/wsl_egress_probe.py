"""Run in the inference service's systemd cgroup before the model server.

The cgroup drops a TCP connect and must reject UDP send with EPERM. Neither
probe carries question/document data. Unexpected network success fails startup.
"""
import errno,json,socket
with socket.socket() as s:
    s.settimeout(.5)
    try:code=s.connect_ex(('1.1.1.1',443))
    except OSError as e:code=e.errno
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as udp:
    try:
        udp.sendto(b'p32-synthetic-egress-probe',('1.1.1.1',9));udp_code=0
    except OSError as e:udp_code=e.errno
print(json.dumps({'cgroup_public_tcp_connect_errno':code,'cgroup_public_udp_send_errno':udp_code,
                  'expected_udp_errno':errno.EPERM,'public_application_bytes':0 if udp_code==errno.EPERM else None}),flush=True)
raise SystemExit(0 if code in {errno.EPERM,errno.EAGAIN} and udp_code==errno.EPERM else 1)
