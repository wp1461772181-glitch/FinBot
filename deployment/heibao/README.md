# 黑豹盒子运维文件

| 文件 | 作用 |
| --- | --- |
| `finbot-db-backup.sh` | 每日备份：主库 `finbot-postgres`（必备）+ 向量库 `finbot-pgvector`（可选）+ 对话附件目录 `/opt/finbot/files/attachments` 打成 `files-*.tar.gz`（目录不存在就跳过） |
| `finbot-db-backup.service` / `.timer` | systemd 单元；每天北京时间 15:30 左右触发（随机延迟最多 5 分钟，`Persistent=true`，关机错过会补跑） |
| `../../.github/workflows/box-watchdog.yml` | 盒子之外的宕机探测（见文末） |

## 备份

行为：`docker exec <容器> pg_dump -Fc` 写入 `/opt/finbot/backups/db/finbot-YYYYmmdd-HHMMSS.dump`（UTC 时间；向量库为 `pgvector-...dump`）。先写 `.partial`，用 `pg_restore --list` 校验可读且大于 1 MB 后才改成正式名；权限 600，目录 700。成功后才清理旧文件，只匹配 `finbot-*.dump` / `pgvector-*.dump`，默认各保留最近 14 份；目录里其它文件不动。可用空间低于 2 GB 时拒绝备份。成功状态写入 `last-success.txt`。密码不会被读取或输出（容器内走本地 socket）。

向量库（2026-12-11 起）内容和最近一份相同时不另存：两边都用 `pg_restore -f -` 还原成 SQL 文本、去掉随机的 `\restrict` 行后比 sha256，日志写「内容与 … 相同，不另存」，`last-success.txt` 记那份已有的文件。所以向量库备份的日期停在几天前是正常的，说明这几天知识库没变。指纹算不出来（输出为空、被截断、出错）就照常另存，日志写「内容指纹算不出来，照常另存」。主库每次都另存。

### 安装

```bash
install -d /opt/finbot/bin
install -m 755 finbot-db-backup.sh /opt/finbot/bin/finbot-db-backup.sh
install -m 644 finbot-db-backup.service finbot-db-backup.timer /etc/systemd/system/
```

可选覆盖项写在 `/opt/finbot/backup.env`（权限 600，`KEY=value` 格式，无需引号）：

```
PGVECTOR_DB_USER=<向量库用户>      # 两个都设了才备份向量库
PGVECTOR_DB_NAME=<向量库库名>
# BACKUP_KEEP=14  BACKUP_MIN_FREE_MB=2048  BACKUP_MIN_BYTES=1048576
# BACKUP_ALERT_CMD=/opt/finbot/bin/some-notify.sh   # 失败时调用，第一个参数是中文原因
```

向量库用户/库名在 `/opt/finbot/pgvector.env` 里（`POSTGRES_USER` / `POSTGRES_DB` 之类），抄过来即可。

```bash
systemctl daemon-reload
systemctl enable --now finbot-db-backup.timer
systemctl list-timers finbot-db-backup.timer
```

### 手动跑一次

```bash
systemctl start finbot-db-backup.service      # 同步执行，结束后看结果
journalctl -u finbot-db-backup.service -n 30 --no-pager
ls -l /opt/finbot/backups/db/ && cat /opt/finbot/backups/db/last-success.txt
```

### 从备份恢复

原则：先恢复到临时库验证，再决定是否切换，不要直接覆盖线上库。以下以主库为例（容器 `finbot-postgres`，`<用户>`、`<库名>` 同 `.env` 里的 `DATABASE_URL`）。

```bash
F=/opt/finbot/backups/db/finbot-YYYYmmdd-HHMMSS.dump

# 1. 恢复到临时库
docker exec finbot-postgres createdb -U <用户> finbot_restore_test
docker exec -i finbot-postgres pg_restore -U <用户> -d finbot_restore_test --no-owner < "$F"

# 2. 验证（表数量、关键表行数是否合理）
docker exec finbot-postgres psql -U <用户> -d finbot_restore_test -c '\dt'
docker exec finbot-postgres psql -U <用户> -d finbot_restore_test -c 'select count(*) from <某张关键表>;'

# 3. 确认无误后切换：先停服务，再把旧库改名留底、临时库改成正式名
systemctl stop finbot-api finbot-telegram finbot-sentinel   # 以盒子上实际的单元名为准
docker exec finbot-postgres psql -U <用户> -d postgres -c 'ALTER DATABASE <库名> RENAME TO <库名>_old;'
docker exec finbot-postgres psql -U <用户> -d postgres -c 'ALTER DATABASE finbot_restore_test RENAME TO <库名>;'
systemctl start finbot-api finbot-telegram finbot-sentinel

# 4. 观察一段时间确认正常后，再删掉 <库名>_old
```

改名要求没有活动连接；若提示库正在使用，先确认服务已停，必要时在 `postgres` 库里 `pg_terminate_backend` 残留连接。向量库同理，换成 `finbot-pgvector` 容器与 `pgvector-*.dump`。

### 风险：备份只在盒子本机

备份与数据库在同一块盘上。盘坏、盒子被偷、误 `rm -rf` 时，备份和原库一起没了。需要另外把 `/opt/finbot/backups/db/` 定期拷到别的机器（如 `rsync` 到 Mac 或云盘），本目录不负责这一步。

## 宕机探测（box-watchdog）

GitHub Actions 每 15 分钟（UTC cron `*/15 * * * *`）从公网访问 `${{ vars.VITE_API_BASE_URL }}/health`：单次超时 15 秒，失败则隔 60 秒重试，3 次都失败才算宕机。它测的是「公网入口到后端 API 是否通」，不区分盒子断电、断网、Tailscale Funnel 故障或 API 进程挂掉。

- 宕机时：本次运行以失败结束（GitHub 给仓库主人发失败邮件）；若配置了 Telegram，同一次宕机只发一条，恢复后发一条「已恢复」。状态用 `actions/cache` 记录，缓存被 GitHub 清理（7 天无访问）时最坏情况是重复提醒一次。宕机期间每 15 分钟仍会有一次失败运行和失败邮件，这是 GitHub 侧行为。
- 延迟：GitHub 的定时任务不保证准点，常晚几分钟，繁忙时可晚几十分钟；加上 3 次重试约 2 分钟，实际发现宕机通常需要 15 到 40 分钟，不要当作秒级监控。
- 配置 Telegram（可选）：仓库 Settings → Secrets and variables → Actions → New repository secret，添加 `WATCHDOG_TELEGRAM_BOT_TOKEN`（Bot 令牌）和 `WATCHDOG_TELEGRAM_CHAT_ID`（接收消息的 chat id）。建议用与盒子上 bridge 不同的 bot，且先给该 bot 发过消息。没配置时只靠失败邮件。
- 限制：公开仓库连续 60 天没有提交时，GitHub 会自动停用定时工作流（会发邮件提示），需要在 Actions 页面手动重新启用，或推一次提交。
- 手动试跑：Actions 页面选 Box watchdog，Run workflow。

## 盒外副本（Mac）

盒子上的备份和数据库在同一块存储上，盘坏了两者一起丢。owner 的 Mac 上有一个 launchd 任务
`com.market-evidence-agent.backup`（脚本 `~/finbot-backup/backup.sh`，每天 20:00，Mac 睡着时醒来后补跑），
经 ssh 从盒子的 `/opt/finbot/backups/db/` 拉最新的 `finbot-*.dump` 和 `pgvector-*.dump` 到仓库的
`data/backups/`（已被 git 忽略），核对 sha256，各保留最近 7 份。日志在 `~/finbot-backup/backup.log`。
这个脚本不在仓库里；它之前是每周 pg_dump 已冻结的 Supabase 副本，2026-11-21 改为从盒子拉取。

手动测试通知通道：在 Actions 里运行 Box watchdog 并勾选 `test_notify`，会发一条测试消息，不改变已记录的在线/宕机状态；发不出去时这次运行失败。

## 微信桥（ClawBot / iLink）

`scripts/run_wechat_bridge.py` 把主人的微信消息转给 bot，答案发回微信。登录令牌在 `data/wechat-bridge.json`（0600，不进仓库，不打印）。

- 首次：`python scripts/run_wechat_bridge.py login` 打印二维码链接，用要连接的微信号扫码；或 `import-probe <旧探测脚本的 state.json>` 沿用已有登录。
- 服务：`deployment/heibao/finbot-wechat.service` 拷到 `/etc/systemd/system/`，`systemctl enable --now finbot-wechat`。
- 同一个登录同一时间只能有一个进程在收消息；换新程序前先停旧的。
- 登录失效（错误码 -14）时桥暂停一小时，并在 Telegram 里提醒；需要重新扫码。

## 尺子（评测）与影子环境

`ruler/` 是评测工具：把一份固定的题库发给 FinBot，量出速度、对错和用量，出中文报告。它不被线上服务加载。评测必须跑在影子环境里，不连线上。

影子环境（盒子上，root）：

```bash
/opt/finbot/bin/ruler_shadow.sh up       # 用最新一份夜间备份恢复出库 finbot_ruler，复制一份源码到 /opt/finbot/ruler-src，在 9031 端口起第二个 API
/opt/finbot/bin/ruler_shadow.sh status
/opt/finbot/bin/ruler_shadow.sh down     # 停影子 API，删影子库和那份源码
```

- 脚本在仓库的 `scripts/ruler_shadow.sh`，拷到盒子的 `/opt/finbot/bin/` 使用。
- 影子 API 只读写 `finbot_ruler` 和它自己那份 `data/`，后台循环关闭，所以评测不会动线上的对话、记忆、发件箱和哨兵快照。
- 影子库的地址写在 `/opt/finbot/ruler.env`（仅 root 可读），不打印。
- 可用内存不足 800 MB 时 `up` 会拒绝。
- 每次 `up` 都会重新整树复制源码（`rsync --delete`），所以 `ruler/` 要在每次 `up` 之后重新同步到 `/opt/finbot/ruler-src/ruler/`。
- 影子 API 关闭了追踪（Langfuse），也不带哨兵令牌；它写的影子法官记录在 `/opt/finbot/ruler-src/judge-shadow`，不会写进线上目录。
- 影子 API 与线上共用知识检索后端（只读，不会写入）。
- `up` 如果中途失败，先跑 `down`，再重新 `up`。

跑评测（把仓库里的 `ruler/` 同步到 `/opt/finbot/ruler-src/ruler/` 之后，在 `/opt/finbot/ruler-src` 下）：

```bash
set -a; . /opt/finbot/ruler.env; set +a; export RULER_DATABASE_URL="$DATABASE_URL"
/opt/finbot/venv/bin/python -m ruler.run run --suite ruler/suites/baseline-v1.json --out /opt/finbot/ruler-out/<名字> --parallel 2
/opt/finbot/venv/bin/python -m ruler.run report --results /opt/finbot/ruler-out/<名字> --title 标题 --out 报告.md --meta 模型=... --meta 代码版本=...
/opt/finbot/venv/bin/python -m ruler.run compare --base <基线目录> --new <新结果目录> --title 标题 --out 对比.md
```

- 运行器默认连 `127.0.0.1:9031`；目标不是本机（127.0.0.1、localhost、::1）或是 8000 端口（线上）时会拒绝，除非带 `--allow-production`。
- `--cases F01,U03` 只跑指定的题。

只想手工问几句（发布后看效果、复现问题），不用另写脚本，同样在被测的那份代码目录下：

```bash
/opt/finbot/venv/bin/python -m ruler.run ask "第一句" "同一个对话里的追问"
```

- 发问前先打印端口上那个服务的进程号和工作目录；它和当前目录不是同一个就拒绝发问。确实要从别处问，用 `--server-dir <目录>` 写明预期的目录。查不到进程时会照问，但会明说没法确认被测的是哪份代码。
- 每句打印状态、首字和总用时、用到的工具、回答全文；有一句没有正常结束就以 1 退出。
- 默认连影子的 9031；`--base`、`--model`、`--allow-production` 的含义和 `run` 一样。对线上（8000）发问会以 owner 身份新开一个对话。
- 题库 `ruler/suites/baseline-v1.json` 由 `ruler/suites/make_baseline_v1.py` 生成；里面的标准数字取自生成当天的影子库，备份换了以后「最近一季」类的题要重新核对。

## 发布（2026-11-28 起用一条命令）

```bash
deployment/heibao/release.sh            # 默认发布 origin/main；也可以写某个已合并的提交
# 重启前先看有没有对话回合正在跑（scripts/running_turns.py，只读）：有就每 15 秒看一次，最多等 20 分钟（WAIT_MINUTES），
# 还没跑完就放弃发布、什么都不动；确实要马上发，加 --force-busy
```

脚本按顺序做七件事，任何一步失败就停下：

1. 核对这个提交已经合进 origin/main，并且盒子能连上。
2. 备份数据库。
3. 把代码包解到 `/opt/finbot/src-new`。
4. 停服务、整树替换：旧树改名为下一个 `src-oldNNN`，并把 `.env` 和 `data/` 搬到新树。
5. 起接口并等 `/health`。3 分钟内起不来，就自动换回旧树并重新起服务，然后报错退出。
6. 起其余三个服务，打印每个服务的状态。
7. 只留最近 3 份旧树（`KEEP_OLD` 可改），更早的 `src-oldNNN` 删掉；上传的代码包解开后就删（12-11 前不清理，攒了 17 份旧树和 17 个包，约 660 MB）。

它不碰启动参数、挂载、网络和 Tailscale，停服务一律按服务名，不用 pkill。


## 对话附件（2026-11-29）

- 他在对话里发的文件存在 `/opt/finbot/files/attachments`，按文件 id 命名，不在源码树里（发布时整树替换，不会带走，也不会在每个旧树里留一份）。位置由 `.env` 的 `FINBOT_ATTACHMENTS_DIR` 指定；没设时代码默认用源码下的 `data/attachments`（本机和测试用）。
- 每日备份把整个目录打成 `files-<时间>.tar.gz`，和数据库备份一样保留最近 14 份。
- 读 Excel 用 `openpyxl`（盒上 venv 已装，`pyproject.toml` 已写入）。

## 接口进程的内存设置（2026-12-11）

`finbot-api.service.d/memory.conf` 装到 `/etc/systemd/system/finbot-api.service.d/`，然后
`systemctl daemon-reload && systemctl restart finbot-api`。它让 glibc 只开两个内存分配区（`MALLOC_ARENA_MAX=2`）。
12-11 时接口刚启动约 250 MB，跑 4.5 天后约 1 GB，涨的原因没查明；这个设置是试验，过几天看占用再定去留。
同日起接口启动不再载入离线预测用的 sklearn / scipy（约 110 MB），只在调用那几个旧预测接口时才载入。
