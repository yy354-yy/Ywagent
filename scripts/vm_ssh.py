"""SSH 远程执行：命令从 stdin 读，argv[1]=超时秒（默认 600）"""
import sys
import paramiko

HOST, PORT, USER, PWD = "192.168.27.129", 22, "root", "Yuyang123."

def run(cmd: str, timeout: int = 600) -> None:
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(HOST, PORT, USER, PWD, timeout=10, banner_timeout=10, auth_timeout=10)
    _, o, e = c.exec_command(cmd, timeout=timeout)
    out = o.read().decode(errors="replace")
    err = e.read().decode(errors="replace")
    code = o.channel.recv_exit_status()
    if out:
        print(out)
    if err:
        print("[stderr]", err)
    print(f"[exit {code}]")
    c.close()

if __name__ == "__main__":
    run(sys.stdin.read(), int(sys.argv[1]) if len(sys.argv) > 1 else 600)
