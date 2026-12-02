# 清老账：把历史重复块标成 inactive

> ⚠️ **这个脚本会直接修改数据库，而且不能撤销。**
>
> - 它改的是 `~/.local/share/billion-context/sessions/index.db`（你的私人会话数据）；
> - 它只把「已被完全覆盖」的旧块的 `active` 从 1 改成 0，**不删数据**（`payload_json` 保留）；
> - 但**任何写数据库的操作都有风险**；
> - **先跑 `--dry-run`**，看清楚它打算动多少条，再决定要不要真改；
> - 真改之前，确认它自动备份出来的 `index.db.bak-<时间戳>` 真的存在。
>
> 不用这个脚本也完全可以：补丁本身照常工作，只是**历史**那批重复块清不掉。

---

## 它解决的是什么

第 4 处补丁（`__deactCovered`）只对**它装上之后**新产生的块生效。

在补丁之前，插件已经叠了一批：同一段消息被压进多个块，旧块一直 `active=1`。这批历史包袱只能一次性清掉。

实测（540 块）：

| 指标 | 清之前 | 清之后 |
|---|---|---|
| 重复覆盖的消息 | 20.7%（补丁前最坏 40.1%） | **0.2%** |
| 最深覆盖层数 | 30 层 | **2 层** |
| 会被退场的块 | — | 59 块 |

## 怎么用

```bash
# 1) 先看，不改
python tools/cleanup_db.py --dry-run

# 2) 确认数字合理，再真改（会自动备份数据库）
python tools/cleanup_db.py

# 3) 改完重启一次 DSH，让插件重新从库里加载状态
```

数据库路径默认自动探测：

- Windows：`%USERPROFILE%\.local\share\billion-context\sessions\index.db`
- 其它平台：`~/.local/share/billion-context/sessions/index.db`

探测不到就用 `--db <路径>` 手动指定。

## 它到底做了什么

1. 读出所有块 `(block_id, session_id, start_seq, end_seq, created_at, active)`；
2. 对每个块 A，找是否存在另一个**同一会话**的块 B，满足：
   - B 还是 active；
   - B 的 `[start_seq, end_seq]` **完全包含** A 的区间；
   - B 的 `created_at` **不早于** A（即 A 是被后来的块盖住的）；
3. 满足就 `UPDATE blocks SET active=0 WHERE block_id=?`；
4. 打印改前/改后的三个数（块数、active 数、重复覆盖数、最深层级）。

## 怎么回滚

- 脚本在改之前会用 SQLite 的 `backup()` 生成一份 `index.db.bak-<时间戳>`，放在同一目录；
- 回滚 = 关掉 DSH，把那份备份拷回 `index.db`（连同 `-wal`/`-shm` 一起删掉，让它重建）。

## 边界

- 它**不**判断「这段内容是否值得保留」，只判断「有没有被完全覆盖」；
- 它**不**碰 `payload_json`，但如果你手动删过块，`decompress` 会取不到内容——那不是这个脚本干的；
- 样本同样只有一台机器、一个项目，**没有对照组**。
