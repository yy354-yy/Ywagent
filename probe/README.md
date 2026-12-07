# ywprobe（YW Agent Python 探针）

独立制品：**不 import `backend`**；依赖白名单仅 `psutil`、`httpx`、`PyYAML`（03 §10.2）。

## 命令行

```text
ywprobe --config /etc/ywprobe/probe.yaml   # 指定配置（默认 DEFAULT_CONFIG_PATH）
ywprobe --check                             # 自检：配置 / 凭证 / 连通性 / 缓冲状态，退出码 0=OK 1=DEGRADED 2=配置错误
ywprobe --version                           # 输出版本号（如 ywprobe 0.1.0）后退出
ywprobe --register                          # 交互输入一次性凭证，注册本机并写入 credential（0600）
ywprobe --once                              # 跑一轮心跳+采集后退出（调试用）
```

`--check` 输出示例：

```text
config: https://ops.example.com ca=(系统信任库) collect=15s heartbeat=60s
credential: 已配置
connectivity: OK（clock_skew_s=0）
buffer: pending=0 dropped=0
overall: OK
```

## 采集与本地阈值（M0-PB-02）

- 采集项：CPU、内存、磁盘使用率与 inode、网络收发与错误/丢包计数、进程存活、
  可选日志关键字（`/var/log/messages` 最近 2000 行）。
- 阈值在探针本地判断：`cpu_percent`/`mem_percent`/`disk_percent`/`disk_inode_percent`
  配置 `warn_pct`，越线发 `ALERT`、回落发 `RECOVERY`；`process` 配置
  `{名称: pid}`（0 表示按进程名匹配），进程消失/恢复同样产生 ALERT/RECOVERY。
- 网络是计数器采集项，平台按采集序列计算增量，探针不自定义速率阈值。
- 告警 payload 带 `alert_type=probe_<metric>`、`host`、`environment`、`labels`，
  服务端转换为标准告警（`source=probe:{public_id}`）。

压测/验证脚本：

```bash
python probe/tools/stress_cpu.py --simulate             # 95%→20% 模拟快照，断言 ALERT→RECOVERY
python probe/tools/stress_cpu.py --seconds 60 --threshold 70   # 真实 CPU 负载 + 恢复观察
```

## 断网缓冲与补传（M0-PB-03）

- 每条上报先写 SQLite `outbox(seq PK, kind, captured_at, payload, created_at)` 取 seq，
  再尝试实时 `reports`；心跳失败/时钟偏差超限/请求异常都只留缓冲。
- 心跳带 `pending`、`dropped_count`、`clock_skew_reported_ms`、`seq`（本地最后分配序号）
  与 `load_summary`；平台以最高 `dropped_count` 对账。
- 恢复后先按 seq 升序 `backfill`（批次 ≤500，带 `batch_no`），收到 FIRST/DUPLICATE
  删除本地行；PROBE-1004（同 seq 异内容）删除本地行并记错误日志；缺失确认的行保留重传。
- seq 持久化在 `meta.last_seq`，缓冲清空后不回绕，重传由平台
  `(probe_id, seq)` 唯一键判 DUPLICATE，记录不缺不重。
- 上限默认 10000 条/500MB，超限丢最旧并累计 `dropped_count`。

## 日志与轮转（M4-01）

- 默认只写 stdout，由 systemd/journald 负责持久化与轮转；`ywprobe --check` 显示
  `log: journald/stdout level=INFO`。
- 需要独立日志文件时在 `probe.yaml` 配置：

```yaml
log_file: /var/lib/ywprobe/ywprobe.log   # 目录须在 systemd ReadWritePaths 内
log_level: INFO                          # DEBUG/INFO/WARNING/ERROR/CRITICAL
log_max_bytes: 10485760                  # 10MB
log_backup_count: 5
```

- 文件模式使用 `RotatingFileHandler`：单文件超过 `log_max_bytes` 自动轮转为
  `ywprobe.log.1`、`.2`…，最多保留 `log_backup_count` 个；同时保留 stdout。
- `log_level` 非法、`log_max_bytes <= 0`、`log_backup_count < 1` 时 `--check`/启动
  以配置错误退出（退出码 2）。

## 构建

两种制品，任选其一；`probe/bundle.py::resolve_artifact` 优先原生二进制，缺失时
自动回落到便携运行时包。

### 方式一：便携 Python 运行时（推荐，任意机器可构建）

```bash
python scripts/build_probe_runtime.py --arch all
# 首次会自动从阿里云镜像下载 python-build-standalone 3.12.14；也可用
# --python-tar /path/to/x86_64.tar.gz 指定离线包
```

- 产出 `probe/dist/ywprobe-runtime-{x86_64,aarch64}.tar.gz`（约 34MB / 29MB）；
- 包内顶层 `runtime/`（CPython）、`wheels/`（离线依赖）、`src/`（探针源码）；
- **Windows / macOS / Linux 都能构建**，目标机无需预装 Python；
- 目标机安装：`bash packaging/install.sh --runtime /path/ywprobe-runtime-x86_64.tar.gz --config probe.yaml`，
  解压到 `/opt/ywprobe`，`/usr/local/bin/ywprobe` 是调用该运行时的包装脚本；
- Windows 无法解压 CPython 包内的符号链接，脚本用 tarfile 流式重打包（`python/` → `runtime/`）。

### 方式二：原生二进制（体积小、启动快，需 Linux 构建机）

```bash
bash scripts/build_probe.sh          # PyInstaller --onefile（入口 launcher，避免相对导入失败）
# 或
bash probe/packaging/build.sh
```

- x86_64：本机构建，产出 `probe/dist/ywprobe-x86_64`；
- aarch64（麒麟）：须在 ARM 实机构建（M0-PB-04 待办）。x86_64 上脚本检测
  binfmt_misc + qemu-aarch64-static，未启用则输出 `SKIP` 说明；
- PyInstaller **不能**从 Windows 交叉编译到 Linux，Windows 上请用方式一；
- 制品 sha256 清单：`probe/dist/SHA256SUMS`。

## 安装 / 卸载（M0-PB-04，x86_64 部分）

```bash
# 便携运行时
sudo bash probe/packaging/install.sh --runtime probe/dist/ywprobe-runtime-x86_64.tar.gz
# 或原生二进制
sudo bash probe/packaging/install.sh --binary probe/dist/ywprobe-x86_64
sudo bash probe/packaging/uninstall.sh            # 保留配置与缓冲
sudo bash probe/packaging/uninstall.sh --purge    # 连配置/缓冲/运行时/系统用户一起删除
```

- systemd unit：`probe/packaging/ywprobe.service`（`User=ywprobe` 非 root、
  `ProtectSystem=strict`、仅 `/var/lib/ywprobe` 可写、`Restart=always`）；
- 安装后先编辑 `/etc/ywprobe/probe.yaml`，再 `ywprobe --register`；
- 验收：`ywprobe --check`。ARM 麒麟实机安装/卸载/重启待验收。

### 内网 HTTP 部署（默认支持）

`platform_base_url` 可以直接写 `http://`，**默认就可用**，不需要任何额外开关：

```yaml
platform_base_url: http://192.168.27.129:8000
allow_insecure_http: true      # 默认值即 true，可省略；写 false 即强制 https
# ca_file 在 http 下会被自动忽略（明文链路不校验证书，不会报错）
```

- 需要强制加密（例如已挂 HTTPS 反代）时写 `allow_insecure_http: false`，
  此时 `http://` 地址会直接报配置错误（退出码 2）；
- `ywprobe --check` 在 http 下会多打一行
  `security: WARNING 明文 http（不加密/不校验证书），仅限受信内网；需要加密请改用 https 并设 allow_insecure_http: false`；
- 明文链路无加密，建议用防火墙/ACL 把"探针 → 平台 8000"限制在受信网段；
- 服务端不需要任何改动：探针只是把 `base_url` 换成 http，注册/心跳/上报接口一致。

## 测试

```bash
python -m pytest probe/tests/ -q
```

覆盖：配置校验、seq 单调与裁剪、阈值 ALERT/RECOVERY、进程存活、采集项完整性、
心跳字段、断网 10 分钟补传不缺不重、时钟偏差只缓冲、应答丢失重传判重。
