# 数据复盘：自动升档 / 低档试跑 / 小助手（评审第 3 批）

> 取数日期：2026-11-29（北京时间约 22:40–23:10 取数）。只读，没改任何行为、代码和数据。
> 取数窗口：每条查询都是 `created_at > now() - interval '14 days'`。第一条查询时 `now()` = 2026-11-29 14:42 UTC = 北京时间 22:42，所以窗口约为 UTC 2026-11-15 14:42 到 11-29 14:42，北京时间 11-15 22:42 到 11-29 22:42。后面几条查询晚了几分钟到半小时，窗口随之后移，不影响结论。
> 数据来源：生产盒 PostgreSQL，表 `agent_messages`（审计在 `tool_calls->'audit'`）、`answer_feedback`、`model_calls`（模型调用台账）。附录列出了全部 SQL。

## 一、先说结论

1. **三个机制都是真的在触发，但样本很小，质量好不好现在判断不了。** 「几乎不触发」这个说法，数字上对一半：升档 7 次完成加 1 次被重启打断，低档试跑 11 次，小助手 1 个回合 4 次。
2. **自动升档：留。** 全部 8 次都落在「写研究报告 / 多公司对比 / 深度研究」这类问题上，没有一次落在简单问答上。回答变得更长、更费时（平均 66 秒对 13 秒），有没有变好没有直接证据：7 次里没有一次被点赞、点踩，追问里也没有一次是纠正。
3. **低档试跑：改。** 11 次试跑，7 次作废（64%），只有 4 次被采用。作废的 7 次合计 64.0 秒（有记录的），其中 5 次是中途掐断，token 在两处记录里都是 0，真实花费没记下来。收益（省钱、省时）在现有数据里看不出来。
4. **小助手：留，记录要补。** 14 天里只有 1 个回合用过它（派了 4 个，3 个完整、1 个没写完），而这个回合被系统重启打断，没给出最终答案；重做的那一轮没再派小助手。所以它的报告没有进入任何一次送达的回答。审计里的 `helpers` 记录条数是 0，因为那条审计在回合结束时才写，回合被打断就丢了。
5. **「308 条」和我数到的不一样。** 窗口内有审计的助手消息是 306 条，但其中只有 111 条是新内核（`audit.engine = 'v2'`，最早一条 2026-11-24 10:25 北京时间），另 195 条是旧流水线，没有 `tier` 这些字段。下面凡是说「回合数」，分母都是新内核的 111 或有 `tier` 字段的 107，不是 308。

## 二、自动升档

### 机制是什么

- 模型调用 `escalate` 工具，选 `mid / high / max`，本回合的档位只升不降（`app/kernel/tiers.py` 的 `escalate`）。
- 回合起点默认 `mid`（11-28 起）；`max` 只在用户明说要深度研究时用，转后台，最多约 10 分钟。
- 审计字段：`tier`（结束时档位）、`start_tier`（起点，11-29 02:27 UTC 才开始写）、`escalated`（`tier != start_tier`）、`calls[].tier`（每次模型调用在哪一档）。

### 触发了几次

| 口径 | 数 | 来源 |
|---|---|---|
| 窗口内新内核回合（审计有 `engine='v2'`） | 111 | SQL-1 |
| 其中带 `tier` / `escalated` 字段的 | 107 | SQL-1（4 条是 11-24 早期，没有这两个字段） |
| `escalated = true` | **7** | SQL-1 |
| 助手消息里出现 `escalate` 工具调用 | **8** | SQL-3 |
| 起点是 `mid`（有 `start_tier`）的回合 | 35，其中升档 5（高 4、max 1），约 14% | SQL-1 |

8 与 7 差的那 1 次：11-29 12:24 北京时间的深度研究回合，调用了 `escalate(max)`，但回合被系统重启打断，没写审计（见第四节）。所以「升档 8 次」这个数是对的，但其中 1 次在审计里查不到，只能从工具调用记录里数出来。

升档到的档位：有审计的 7 次里 `high` 6 次、`max` 1 次；加上被打断的那次（`max`），`escalate` 的 8 次调用里 `depth=high` 6 次、`max` 2 次（SQL-3），两次 `max` 都是用户明说「开最高档」。

### 升档以后回答变好了吗

**先说这些指标有多弱：**

- 没有 A/B 对照：同一个问题没有「不升档」的版本可比。
- 答案点赞表 `answer_feedback` 一共只有 1 行（2026-11-29 18:24 北京时间，好评，对一条 `mid`、没升档的回答，SQL-4），升档的 7 条回答没有任何评分。所以「评分」这条指标在本窗口没有数据。
- 法官分数：库里没有专门的法官结果表（我查了表名里带 judge / claim / verdict / eval 的，只有 `forecast_evaluations_v2`，与此无关）。`model_calls` 里有 105 条 `purpose='judge'` 的调用，但只有耗时和 token，没有结论。**法官分数没法在库里取到**，待取数：到盒上看 `judge_schedule` 之后的结果落在哪里（审计的 `timeline` 或日志），本报告没有验证。
- 长度、工具调用数、耗时只能说明「做得更多」，不能说明「做得更对」。
- 「用户有没有纠正」：只看了回答后的下一条用户消息。下一条是别的话题，不等于满意；没追问，也不等于满意。

**能量出来的（SQL-2，只含窗口内带 `tier` 的 107 个回合，按「起点 → 终点」分组）：**

| 组 | 回合数 | 平均模型调用耗时（秒，对 `calls[].ms` 求和） | 平均 token（`token_usage`，含缓存上下文） | 平均回答字数 | 平均步数 | 平均工具调用 |
|---|---|---|---|---|---|---|
| mid → mid（没升档） | 30 | 13 | 111,809 | 428 | 1.9 | 1.2 |
| mid → high | 4 | 66 | 418,268 | 2,747 | 5.5 | 13.3 |
| mid → max | 1 | 646 | 2,520,750 | 7,136 | 12.0 | 79.0 |
| 起点未记录 → high | 2 | 72 | 255,139 | 3,032 | 5.5 | 13.0 |
| 起点未记录 → low / mid | 63 / 7 | 11 / 21 | 97,590 / 85,921 | 468 / 1,315 | 2.0 / 2.3 | 1.9 / 3.1 |

读法：升档的回合做得多得多（工具调用 13 对 1.2，回答长 6 倍），但这是问题本身更重造成的，不是升档的功劳。这张表只能说明「升档集中在重问题上」。

**7 条升档回答和用户后续（SQL-5，时间均为北京时间）：**

| 回答时间 | 档位 | 问题 | 回答开头 | 用户下一条（间隔） |
|---|---|---|---|---|
| 11-28 22:25 | 起点未记录 → high | 「你觉得下一个会有大量资金涌入的行业是什么？证据呢？」 | 「我的判断：下一个吸金的行业更可能是电力和电网设备……而不是又一轮半导体。这是我基于现有资料的判断，不是确定结论。」 | 无 |
| 11-28 23:00 | 起点未记录 → high | 「那刚刚的第三家公司也给我来一份这样全面的报告吧」 | 「Green Plains（GPRE）研究报告　结论先说：……靠低碳燃料的 45Z 税收抵免，2026 年前三季度扭亏并赚到约 1.86 亿美元……利润主要来自政策性税收抵免，这笔钱目前大部分还是应收账款，没有变成现金。」 | 「简单列举一下这两家公司的一些增长点呗」（8 分钟）：追问，不是纠正 |
| 11-29 10:31 | mid → high | 「我感觉擎天柱机器人有点意思，你帮我做一份比较详细的研究报告呗……」 | 「擎天柱是真实在推进的项目……但它目前没有披露产量、没有对外价格、没有外部客户，也没有收入……」 | 「Tesla 的赚钱能力怎么样？我看好像他的净利润不算很多呀，市盈率很高啊」（76 分钟）：新问题 |
| 11-29 12:07 | mid → high | 「那你做一下吧」 | 「我挑了三家美股电力设备的中小公司，拉了 SEC 申报和最新股价。擎天柱那条线我没做，原因在下面。」 | 「……量子计算，但是我不清楚这个是干嘛的」（15 分钟）：换话题 |
| 11-29 12:56 | mid → max | 「……你可以开最高档帮我好好研究一下」 | 「上一次这条没答成，这次补上完整的……我没法指着某一个行业说"就是它"……」 | 「就是说你的建议的现在最好就不要去追新行业对吧？……你推荐怎么去做呢？」（27 分钟）：顺着结论追问，最像「用了」 |
| 11-29 13:26 | mid → high | 「哇现在感觉股市很严峻啊……你能详细说说当前的股市形势吗？」 | 「先说结论：这不是崩盘，但确实是 2026 年最紧张的一个月……」 | 「你觉得恐慌从何而来呢？」（138 分钟）：顺着追问 |
| 11-29 18:26 | mid → high | 「深度研究一下当前币圈的走势吧……」 | 「比特币不是只跟美股走，也不是稳定的黄金替代品……以下是判断，不是预测。」 | 「市场的资金跑哪去了呢？……」（37 分钟）：顺着追问 |

7 条里 6 条有后续消息，没有一条是「不对」「重做」之类的纠正；这符合「没变差」，但证明不了「变好」。

**有没有该升没升的？** 同一窗口里没升档、却做得很重的回合（SQL-6：mid 档、工具调用 ≥5 或回答 >1500 字）里，有两条值得看：`14604a25`（用户要「详细的研究报告」，mid 档，15 次工具调用，回答 4,280 字，没升档）和 `8f099b17`（用户让「去网上搜集信息综合判断」，mid 档，回答 2,200 字，没升档）。模型在同类问题上有时升有时不升，这个不一致本身是个信号，但没法据此说哪边更好。

### 建议：**留**

- 数据：8 次升档全落在研究类问题；成本高但与问题轻重匹配；0/6 追问是纠正。
- 没有证据说它有害，也没有证据说它有用。**留，并把「判断它有没有用」的材料补齐**（做法在第六节）。不建议靠这批数据去关它或放宽它。

## 三、低档试跑

### 它到底是什么

升档以后，每一步查资料之后，先用低档（默认 `low`，`FINBOT_KERNEL_LOOKUP_TIER`）试一次，文字不上屏（`quiet`）：

- 如果这一步只是继续「查」（工具全在读取类里），这次试跑就采用，省下更高档的一次调用；
- 如果模型想写结论、动手写入、或者文字超过 160 个字符、或者用户这时插话，**这次试跑作废**，以回合自己的档位重新做这一步（`app/kernel/loop.py` 里 `_step`、`_lookup_tier_now`、`TryDropped`）。
- 作废两种：**中途掐断**（`TryDropped`，`calls` 里记 `kept:false, cut:true, tokens:0`），或**跑完才发现不是查资料**（记 `kept:false`，有 token）。
- 同一回合里只要作废一次（`lookup_redone`），后面不再试（11-28 的设计，原因是深度研究曾作废 5 次、白花 185 秒）。
- 作废的试跑算「一次模型调用」，不算「回合的一步」（`decision_steps` 减 1）。

### 数据（SQL-7、SQL-8）

| 项目 | 数 | 备注 |
|---|---|---|
| 试跑总次数 | 11 | 采用 4（`lookup_steps` 合计 4，分布在 3 个回合）+ 作废 7 |
| 作废次数 | **7** | 即 `lookup_redone` 合计 7，7 个回合各 1 次，恰好就是 7 个升档回合 |
| 作废占比 | 64%（7/11） | |
| 作废耗时合计 | **64.0 秒** | 来自 `calls[].ms` 中 `kept=false` 的 7 条：6.6、14.4、12.5、3.0、7.7、13.6、6.2 秒 |
| 作废 token 合计 | 260,990（只有 2 次有数） | 另 5 次中途掐断，`tokens=0`；台账 `model_calls` 里这 5 条也是 `ok=false, error='TryDropped', input/output/cost=0` |
| 每个受影响回合平均 | 约 9.1 秒、37,284 token（有数的算在内） | 64.0 / 7 |
| 占受影响回合模型调用总耗时 | 1.4%（64.0 / 4,704 秒） | 不含最长的 max 回合则为 2.6%（56.3 / 2,183 秒） |
| 采用的 4 次耗时合计 | 63.6 秒 | 5.8（11-29 12:07 那条）、32.9 + 16.0（max 回合）、8.9（11-28 23:00） |
| 作废的两种 | 中途掐断 5、跑完才作废 2 | 跑完才作废的两次 token 分别 80,095 和 180,895（含缓存上下文，不是纯输出） |

注意：5 次中途掐断的 token 没有记录，是「没记下来」，不是「零花费」。模型提供方一般会为已读入的上下文计费。台账里这 5 个回合相邻调用的 `cache_read_tokens` 在 2.3 万到 6 万之间，只能说「大概量级是每次几万缓存读取 token」，我没有算钱，因为缓存读取和未命中的价格差很大，也没有这几次的单价记录。**真实花费待取数**，做法见第六节。

### 值不值

- **作废率 64%，高于采用率 36%。** 设计假设是「查资料的步骤低档就够」，实际上低档模型在升档后的回合里，多半想直接开始写结论，被掐掉。
- **省时看不出来。** 4 次被采用的低档调用耗时 5.8 到 32.9 秒，同回合里高档的单步多是 3 到 6 秒，不能直接比（任务不同），但没有任何一条数据显示低档更快。
- **省钱无法衡量。** 台账 `model_calls` 没有记录「这次调用在哪一档」，只有模型和 token，没法按档位把花费分开。
- **作废的代价是用户看到的等待。** 5 次中途掐断的耗时在 6.2 到 13.6 秒之间，这段时间界面上没有任何新文字（`quiet`）。
- 样本小（7 次作废、4 次采用），加上全部落在一天内的 7 个回合，不能下定论。

### 建议：**改**

- 不建议现在关：4 次采用说明它能用，样本也太小，关了就再没数据了。
- 值得改的是**可测量性**，而不是阈值：让审计和台账记下「这次调用的档位」和「中途掐断时已读入的 token」，再用一两周数据判断留不留。
- 如果想先止血，临时办法是把 `FINBOT_KERNEL_LOOKUP_TIER` 设成 `same`（等于关）。**这是临时修补**，做不做由 owner 定；我不建议在没有测量之前这么做，因为那样就得不到「它到底省没省」的答案。

## 四、小助手

### 它是什么，怎么留痕

- `app/kernel/helper.py`：模型调用 `delegate(brief, tools?)`，开一个子运行，用读取类工具查资料，返回一份短报告和用到的 `[n]` 来源编号；工具结果是 `{"ok":true,"data":{"report":..., "sources":[...], "steps":N, "complete":true|false}}`。
- 留痕有三处：
  1. 回合结束时在 `audit.helpers[]` 写一行（模型、步数、token、`complete`、秒数、用到的工具），同时把子运行的模型调用数和 token 并入回合总数（`_record`）。
  2. `audit.timeline` 里有 `helper_start` / `helper_done`。
  3. 模型调用台账 `model_calls` 里 `purpose='helper'`，每次子运行的模型调用一行，有耗时、token、花费。
- 另外，`delegate` 的调用和结果本身作为 `agent_messages` 的助手消息 / 工具消息存着（工具消息的 `tool_call_id` 对得上），内容可以逐字读。
- 怎么判断「报告有没有被最终答案用上」：库里没有现成标记，只能比对报告内容和最终答案文本。

### 触发了几次

- `audit.helpers` 非空的回合：**0**（SQL-1）。
- 但 `agent_messages` 里有 `delegate` 工具调用的回合：**1 个**，共 4 个 `delegate`（SQL-5b、SQL-9）。这就是「小助手 4 次」。
  - 回合 `5a857e2b`，对话 `c75478e9`，用户 11-29 12:24（北京时间）说：「对的就是这个，就像之前零几年的房地产然后一几年的互联网和当前的 AI 行业我感觉都算是大爆的行业，所以我就像找到下一个大爆的行业，我感觉你可以开最高档帮我好好研究一下」。
  - 模型先 `escalate(max)`，在 12:27 一次派出 3 个 `delegate`（太空、储能/核能/材料、光互连/网络安全），12:31 再派 1 个（光互连/CRWD 等补查）。
  - 这个回合在 12:39 被系统重启打断，最后一条助手消息是「上一轮在 12:24 被系统重启打断了，没有答完；要我接着做吗？」，没有写审计，所以 `helpers` 记录为 0。
- 这就解释了「审计里 0 条，计划里说 4 次」：**4 次是从工具调用记录里数出来的，审计没有。**
- 14 天里新内核共 111 个回合，用过小助手的 1 个（0.9%）。

### 4 份报告是什么，用上了吗

| # | 主题 | 耗时（北京时间） | 结果 | 引用编号数 |
|---|---|---|---|---|
| 1 | 太空经济（SpaceX、Rocket Lab 等） | 12:27 → 12:29，约 144 秒（和 #2、#3 并行） | 完整，`steps=4, complete=true`，报告约 5,065 字符，大量写「没查到」 | 69 |
| 2 | 另一个主题，只返回「还没写总结，已拿到的资料见 [71]…」 | 同上 | **不完整**，`steps=3, complete=false`，只有来源编号列表（524 字符） | 无正文 |
| 3 | 储能 / 核能 / 关键矿产（FLNC、OKLO、LEU、MP 等） | 同上 | 完整，`steps=4, complete=true`，约 6,607 字符 | 87 |
| 4 | 光互连 / CPO、网络安全（LITE、COHR、CRWD 等） | 12:31 → 12:32，约 57 秒 | 完整，`steps=3, complete=true`，约 4,757 字符 | 51 |

台账：窗口内 `purpose='helper'` 共 16 行，合计 0.382 美元；其中 2 行是 `ok=false, error='cancelled'`（#2 那份没写完的，分别约 23 秒和 20 秒）（SQL-10）。

**最终答案用了吗：**

- 这个回合本身没有给出任何答案（上面那句重启提示是系统生成的）。
- 用户 12:42 重新问了同一句，新回合 `6ede6150` 在 12:56 给出了完整答案（`max` 档，13 次模型调用、79 次工具调用，`stop_reason = time_cap`）。**这个新回合没有调用 `delegate`**（SQL-9 无记录），自己查了资料。
- 我把 4 份报告和这个最终答案做了文字比对（`python3` 本地比对，数字取 3 位以上整数或带小数点的数）：
  - 太空报告：82 个数字里 16 个也出现在最终答案里，其中大部分是年份和 500、3500 这类通用数，少数是实质数字（如 SpaceX 三季度营收 145.75 亿、Kratos 营收 4.718 亿、Rocket Lab 营收 2.678 亿）。但最终答案里这些数字都带着它自己这个回合的 SEC 引用编号，来源是它自己查的，不是照抄报告；报告里写的是媒体转述，最终答案写的是 SEC。
  - 储能/核能：104 个里 13 个重合，同样是年份和价格；最终答案讲 Fluence、Oklo 都是自己的 SEC 数字，口径和报告不同。
  - 光互连/CRWD：103 个里 9 个重合，都是年份和通用数；最终答案里没有出现 CPO、Lumentum、Coherent 等任何一家。
  - 没写完的那份：无实质内容。
- **结论：没有证据显示任何一份报告进入了送达给用户的答案。** 这不是说新回合「没用」，而是它没有拿到这些报告（报告在前一个被打断的回合里，新回合里没有 `delegate`），也没法从文字上证明它参考过。如果新回合通过「历史上下文」读到了旧回合的工具结果，也无从区分，因为库里没有记录。

### 它值不值

- **用法：** 1 个回合、4 次，3 份完整报告（共约 1.6 万字符，带 ~200 个来源编号）加 1 份没写完。
- **问题 1：** 3 份报告里大量是「没查到 / 本地库里没有」，如实但信息量有限。
- **问题 2：** 唯一一次使用就碰上系统重启，小助手的活是否白做，取决于重启后的新回合能不能复用。现状是不能：新回合重来了一遍。
- **问题 3：** 审计里没有留痕（回合被打断就丢了），所以评审看审计会得出「0 次」。
- **没问题的地方：** 台账里 `purpose='helper'` 的记录是完整的，花费 0.38 美元，可以算账。

### 建议：**留**，另补一项记录

- 现在没有数据支持「关」：用得少，但没有出过错，成本也低。也没有数据支持「改行为」，样本只有 1 个回合。
- 要补的是**记录**，不是行为：把 `helper_start / helper_done` 和 `helpers` 行在每次 `delegate` 返回时就写进审计（或写进单独的行），而不是等回合结束，这样回合被打断也查得到。这是留痕，不改变任何回答行为。

## 五、给 owner 的三句话

- **升档：**留。它在该出手的问题上出手了，没有证据说它有害。
- **低档试跑：**改。64% 作废、至少浪费了 64 秒（还有没记下来的 token），收益看不出来；先补测量，再决定留不留。
- **小助手：**留。样本只有 1 个回合，且被重启打断；补上审计记录再看。

## 六、没测到的东西，以及怎么测

| 要回答的问题 | 为什么现在测不了 | 怎么测 |
|---|---|---|
| 升档后的回答是否比不升档更好 | 没有对照；点赞表只有 1 行；法官结果不在库里 | 用 `python -m ruler.run ask` 对同一批问题固定 `FINBOT_KERNEL_START_TIER=high`（影子环境）与默认各跑一遍，再人读；或收集点赞数据到每档 ≥30 条再比 |
| 法官分数 | 库里没有法官结果表 | 到盒上确认法官结论的落点（审计 `judge_schedule` 之后的字段，或日志），确认后加一条按 `tier` 分组的查询 |
| 作废试跑的真实 token 和花费 | 5 次中途掐断记 0 | 让 `TryDropped` 记录掐断时已读入的上下文 token，或在台账里加「档位」字段；然后用 `model_calls` 里 `error='TryDropped'` 的行汇总 |
| 低档到底省没省 | 台账不带档位 | 台账加档位后，对比同一类步骤在低档和高档的耗时和花费 |
| 小助手有没有被答案用上 | 无标记 | 在审计里记下最终答案引用了哪些 `[n]` 来自小助手的来源（`sources`），再与最终答案的引用求交集；这是代码侧的记录，不要推给模型 |
| `delegate` 被提供了多少次、模型没选它多少次 | 审计不记「是否提供」 | 记一个 `helper_offered` 布尔；盒上 `FINBOT_HELPER` 的当前值我没有读（不读环境文件） |
| 14 天更长窗口、更多样本 | 新内核只上线了 5 天，且 11-28 才改默认起点 | 一两周后用附录 SQL 原样重跑 |

## 附录：用到的全部 SQL

连接方式：`ssh -o BatchMode=yes heibao-ts 'docker exec -i -e PGOPTIONS="-c default_transaction_read_only=on" finbot-postgres sh -c "psql -U \$POSTGRES_USER -d \$POSTGRES_DB -At -F \"|\""'`，SQL 从标准输入进去。`tool_calls` 列是 `json` 类型，用 `::jsonb` 转后再用 `->`、`?` 等运算符。

**SQL-1 总体计数与分布（2026-11-29 约 22:45）**

```sql
with a as (select id, conversation_id, turn_id, created_at, content, (tool_calls::jsonb)->'audit' au
           from agent_messages
           where role='assistant' and (tool_calls::jsonb)->'audit' is not null
             and created_at > now()-interval '14 days')
select 'total', count(*)::text, min(created_at)::text, max(created_at)::text from a
union all select 'has_tier', count(*)::text, '', '' from a where au->>'tier' is not null
union all select 'escalated_true', count(*)::text, '', '' from a where au->>'escalated'='true'
union all select 'start='||coalesce(au->>'start_tier','null')||' end='||coalesce(au->>'tier','null'),
                 count(*)::text, '', '' from a group by au->>'start_tier', au->>'tier'
union all select 'helpers', count(*)::text, '', '' from a
          where jsonb_array_length(coalesce(au->'helpers','[]'::jsonb))>0
union all select 'lookup_redone>0', count(*)::text, '', '' from a where coalesce((au->>'lookup_redone')::int,0)>0
union all select 'lookup_steps>0', count(*)::text, '', '' from a where coalesce((au->>'lookup_steps')::int,0)>0;
-- 另：engine 分布
select (tool_calls::jsonb)->'audit'->>'engine', count(*), min(created_at) from agent_messages
 where role='assistant' and (tool_calls::jsonb)->'audit' is not null and created_at > now()-interval '14 days' group by 1;
```

**SQL-2 起点→终点分组的平均耗时、token、字数、步数、工具调用数**

```sql
with a as (select m.id, m.created_at, length(m.content) len, (m.tool_calls::jsonb)->'audit' au
           from agent_messages m
           where role='assistant' and (m.tool_calls::jsonb)->'audit'->>'engine'='v2'
             and created_at > now()-interval '14 days'),
b as (select * from a where au->>'tier' is not null)
select 'bytier '||(au->>'start_tier')||'>'||(au->>'tier'), count(*)::text,
       round(avg((select sum((c->>'ms')::int) from jsonb_array_elements(au->'calls') c))/1000)::text,
       round(avg((au->>'token_usage')::int))::text||' len='||round(avg(len))::text
         ||' steps='||round(avg((au->>'decision_steps')::int),1)::text
         ||' toolcalls='||round(avg((au->>'tool_calls')::int),1)::text
from b group by au->>'start_tier', au->>'tier';
```

**SQL-3 `escalate` 工具调用**

```sql
select left(m.id::text,8), left(m.turn_id::text,8), m.created_at, c->'function'->>'arguments'
from agent_messages m,
     jsonb_array_elements(coalesce((m.tool_calls::jsonb)->'calls','[]'::jsonb)) c
where m.role='assistant' and m.created_at > now()-interval '14 days'
  and c->'function'->>'name'='escalate' order by m.created_at;
```

**SQL-4 点赞表**

```sql
select count(*), min(created_at), max(created_at) from answer_feedback;
select verdict, count(*) from answer_feedback where created_at > now()-interval '14 days' group by 1;
select f.message_id, f.verdict, f.reason, f.created_at,
       (select (tool_calls::jsonb)->'audit'->>'tier' from agent_messages where id=f.message_id) from answer_feedback f;
```

**SQL-5 升档回合：问题、回答开头、用户下一条消息**

```sql
with e as (select m.id, m.conversation_id, m.turn_id, m.sequence, m.created_at, m.content
           from agent_messages m
           where role='assistant' and (m.tool_calls::jsonb)->'audit'->>'escalated'='true'
             and created_at > now()-interval '14 days')
select left(e.id::text,8), (e.created_at at time zone 'Asia/Shanghai'),
  (select content from agent_messages u where u.turn_id=e.turn_id and u.role='user' order by sequence limit 1),
  substr(e.content,1,300),
  (select n.created_at-e.created_at from agent_messages n
    where n.conversation_id=e.conversation_id and n.role='user' and n.sequence>e.sequence order by n.sequence limit 1),
  (select substr(n.content,1,120) from agent_messages n
    where n.conversation_id=e.conversation_id and n.role='user' and n.sequence>e.sequence order by n.sequence limit 1)
from e order by e.created_at;
```

**SQL-5b 含 `delegate` 调用的消息**

```sql
select id, created_at, role from agent_messages
 where created_at > now()-interval '14 days' and tool_calls::text like '%"delegate"%';
```

**SQL-6 没升档但做得重的回合**

```sql
with a as (select m.id, m.turn_id, length(m.content) len, (m.tool_calls::jsonb)->'audit' au
           from agent_messages m where role='assistant' and (m.tool_calls::jsonb)->'audit'->>'engine'='v2'
             and created_at > now()-interval '14 days' and (m.tool_calls::jsonb)->'audit'->>'tier' is not null)
select left(id::text,8), au->>'tier', au->>'tool_calls', len,
       (select substr(content,1,60) from agent_messages u where u.turn_id=a.turn_id and u.role='user' order by sequence limit 1)
from a where au->>'escalated'='false' and ((au->>'tool_calls')::int>=5 or len>1500);
```

**SQL-7 作废的试跑（`calls[].kept = false`）及合计**

```sql
with a as (select m.id, m.created_at, (m.tool_calls::jsonb)->'audit' au from agent_messages m
           where role='assistant' and (m.tool_calls::jsonb)->'audit'->>'engine'='v2'
             and created_at > now()-interval '14 days')
select left(a.id::text,8), a.created_at, ord, c->>'tier', c->>'ms', c->>'tokens', c->>'cut', c->>'kept', c->>'model'
from a, jsonb_array_elements(coalesce(au->'calls','[]'::jsonb)) with ordinality t(c,ord)
where c->>'kept'='false' order by a.created_at;
-- 合计
select count(*), sum((c->>'ms')::int), sum((c->>'tokens')::int)
from a, jsonb_array_elements(a.au->'calls') c where c->>'kept'='false';
```

**SQL-8 升档回合每次模型调用的档位、耗时、token（看被采用的低档试跑）**

```sql
with a as (select m.id, (m.tool_calls::jsonb)->'audit' au from agent_messages m
           where role='assistant' and (m.tool_calls::jsonb)->'audit'->>'escalated'='true'
             and created_at > now()-interval '14 days')
select left(id::text,8), ord, c->>'tier', c->>'ms', c->>'tokens', coalesce(c->>'kept','-'), coalesce(c->>'cut','-')
from a, jsonb_array_elements(au->'calls') with ordinality t(c,ord) order by id, ord;
```

**SQL-9 小助手回合：工具调用清单与结果**

```sql
-- 找出调用了 delegate 的助手消息和各调用的 id
select m.sequence, c->'function'->>'name', c->>'id'
from agent_messages m, jsonb_array_elements(coalesce((m.tool_calls::jsonb)->'calls','[]'::jsonb)) c
where m.id in ('5b955c6a-b975-493a-9ad7-0cb02ea4c4b8','bf77f714-38dc-41f6-86f2-c043290038ad') order by 1;
-- 取各 delegate 的结果（报告原文），tool_call_id 来自上一条
select sequence, tool_call_id, created_at, length(content), substr(content,1,1500)
from agent_messages where tool_call_id in ('toolu_017ksvYZkYHrUiJhfgzN8QR4','toolu_019FcvftzT97UJ3g5MBZ3vc7',
                                           'toolu_012ev5B3evFz657BbjcPUcyf','toolu_013j5brhn8qzKyJ6rZR4BUMF') order by sequence;
-- 重做回合的最终答案及其有无 delegate
select count(*) from agent_messages where turn_id='6ede6150-8169-4be9-aee7-b7f69aa45842' and tool_calls::text like '%"delegate"%';
```

**SQL-10 台账：小助手与作废试跑**

```sql
select purpose, count(*), round(sum(coalesce(cost_usd,0))::numeric,3), min(created_at)
  from model_calls where created_at > now()-interval '14 days' group by purpose order by 2 desc;
select created_at, left(turn_id::text,8), catalog_name, ok, coalesce(error,''), ms, input_tokens, output_tokens, cache_read_tokens, cost_usd
  from model_calls where purpose='helper' and created_at > now()-interval '14 days' order by created_at;
select ok, coalesce(error,''), count(*), round(sum(ms)/1000.0) from model_calls
  where purpose='chat' and created_at > now()-interval '14 days' group by 1,2;
```

SQL-9 的比对部分（报告与最终答案的数字重合）是把四份报告和最终答案取到本地后用 `python3 -I` 提取「带小数点的数或 3 位以上的整数」做集合交集，没有写进仓库。要复现，取数用上面 SQL-9 的第二条，再做同样的集合交集。
