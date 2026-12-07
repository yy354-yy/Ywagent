"""SFTP 上传：python vm_put.py 本地文件 远程路径"""
import sys
import paramiko

HOST, PORT, USER, PWD = "192.168.27.129", 22, "root", "Yuyang123."

c = paramiko.SSHClient()
c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
c.connect(HOST, PORT, USER, PWD, timeout=10)
sftp = c.open_sftp()
sftp.put(sys.argv[1], sys.argv[2])
print(f"uploaded {sys.argv[1]} -> {sys.argv[2]}")
sftp.close()
c.close()
