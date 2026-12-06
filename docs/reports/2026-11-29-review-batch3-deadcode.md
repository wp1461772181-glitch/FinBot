# 无引用模块清单（评审第三批，2026-11-29）

> 本报告只列清单，一行代码都没删；删不删由 owner 定。

## 结论（先说）

- 全库扫了 354 个 Python 模块（`app/`、`sentinel/`、`ruler/`、`scripts/`，含子包）。**真正没有任何引用的只有 1 个：`app/feature_export.py`（88 行）**，它是个命令行小工具，自带 `__main__`，但没有任何脚本、服务、文档在调它。
- **生产里没人用、只有测试在用的有 5 个**：`answer_tidy`、`evidence_features`、`forecast_replay`、`kernel/operation_registry`、`ruler/judge`。其中 `operation_registry` 是靠测试守门的「台账」，`forecast_replay` 和 `ruler/judge` 是命令行工具，都不能直接当死代码。
- 「只被别的死模块引用」（传递死）：**0 个**。
- 只在 `if TYPE_CHECKING:` 里被引用：0 个。
- 外部评审点名的 14 个模块里：**13 个其实活着**（多数是函数内部的懒导入），只有 `answer_tidy` 属于「生产里无引用」。**`formula_worker` 也是活的**：它被 `formula_sandbox.py:367` 用 `Path(__file__).with_name("formula_worker.py")` 当子进程脚本启动。这一点和 owner 计划里「`formula_worker` 已确认完全无引用」不一致，删它会让算式沙箱失效，请先别删。

## 方法

工具：`scripts/find_unreferenced_modules.py`（仅标准库，用 `ast` 解析，不执行任何被扫代码）。用法：在仓库根目录跑 `python scripts/find_unreferenced_modules.py`，加 `--json` 输出机器可读结果。测试：`tests/test_find_unreferenced_modules.py`（用临时小包覆盖函数内导入、相对导入、`from 包 import 子模块`、importlib 字符串、`包.模块:函数` 字符串、`.service` 启动器、仅测试引用、传递死链、文件名字符串启动等）。

### 什么算「被引用」

1. 任何深度的 `import` / `from ... import`：模块顶层、函数里、类里、try/except 里、`if TYPE_CHECKING:` 里（后者单独成类）。
2. 相对导入按所在包还原成全名；`from 包 import 名字` 时，名字若是子模块也算引用该子模块。
3. `importlib.import_module("...")`、`__import__("...")` 里的字面量。
4. 任何字符串里出现的 `app.x.y`、`app.x:func`（如 `memory_schedule.py` 的 `JOBS`、`uvicorn app.main:app`、`sentinel/signals.py` 里的 `-m app.forecast_worker`），以及 `scripts/x.py` 这种路径、`"x.py"` 这种同目录文件名（如 `with_name("formula_worker.py")`）。文档字符串里的提及不算。
5. 非 Python 的启动文件：`deployment/**`（`.service`、`.timer`、`.sh`）、`scripts/*.sh`、`pyproject.toml`、`.github/workflows/*.yml`、Dockerfile、compose、README 里的运行说明。
6. 引用自己不算；子模块导入自己的上级包也不算。导入 `app.kernel.x` 时，`app.kernel` 和 `app` 同时算被引用。

### 分类规则

- **活着（alive）**：从入口点能走到。入口点 = `app.main`、`sentinel.main`、`ruler.run`、`scripts/` 下每个脚本（按路径运行）、所有被启动文件点名的模块、以及仓库里其他非模块的 Python 文件（如 `.claude/hooks/`）引用到的模块。
- **只有测试在用（test_only）**：生产代码和启动文件都不引用，仅 `tests/` 引用。
- **没有任何引用（unreferenced）**：连测试也不引用。
- **传递死（transitive_dead）**：被生产代码引用，但引用方自己也走不到入口点。
- **只在类型检查时引用（type_checking_only）**：运行时不会导入。

## 清单

### （a）生产在用：348 个（含 scripts 入口 86 个）

不逐个列。值得一提的三个「只被 scripts 用」的模块（运行时从服务入口走不到，只有手工脚本用到，目前算活）：

| 模块 | 行数 | 谁在用 |
|---|---|---|
| `app/agent_workflow/claim_review.py` | 319 | `scripts/score_claim_jev_labels.py:311` + 多个测试 |
| `app/training_v2.py` | 520 | `scripts/train_market_v2.py:17` |
| `app/training_data_v2.py` | 608 | `scripts/train_market_v2.py:16`、`app/training_v2.py:34` |

### （b）只有测试在用：5 个

| 模块 | 行数 | 引用方 | 人工核对 |
|---|---|---|---|
| `app/agent_workflow/answer_tidy.py` | 64 | `tests/test_agent_answer_tidy.py`（27 行） | 全库 grep 只有这个测试和 `docs/personal-finance-assistant-plan.zh-CN.md` 里一句「顺带检查」；前端、部署文件、字符串、`getattr` 均无。**确认生产里无引用。** |
| `app/evidence_features.py` | 363 | `tests/test_evidence_features_v2.py`（197 行） | 只有 V2 历史文档（`docs/v2-progress.md`、`docs/v2-joint-data-readiness.md`）提到；无动态引用。生产无人调用。 |
| `app/forecast_replay.py` | 218 | `tests/test_forecast_replay.py`、`tests/test_on_demand_forecast.py` | **有 `__main__`，是命令行工具**：`docs/week5-progress.md`、`docs/legacy-technical-reference.md` 写着 `python -m app.forecast_replay`。工具没扫文档目录，所以归 b；它不是遗忘代码，是手工回放工具。 |
| `app/kernel/operation_registry.py` | 176 | 6 个测试（`test_operation_registry` 等） | 它是「每个会改数据的路由都登记在案」的台账，由测试守门，设计上就不被运行时代码导入。`app/` 里没有导入它的代码，但它的价值在测试。不应按死代码处理。 |
| `ruler/judge.py` | 222 | `tests/test_ruler_judge.py` | **有 `__main__`，是命令行工具**（`python -m ruler.judge score/compare`，文件头注释有用法）；`ruler/cases.py` 的注释提到它。手工运行的评测工具。 |

### （c）没有任何引用：1 个

| 模块 | 行数 | 人工核对 |
|---|---|---|
| `app/feature_export.py` | 88 | 有 `__main__`（导出防泄漏的行情特征 JSON/CSV）。全库 grep `feature_export`：命中的都是 `feature_export_sha256`、`_write_feature_export` 这类变量或函数名，没有 `import`、`-m app.feature_export`、`app/feature_export.py` 这种写法；前端、部署、README、CI 均无。它依赖的 `app.features` 另有人用。**确认没人引用**，但它是命令行工具，是否还要留给手工导出，由 owner 定。 |

### （d）只被死模块引用（传递死）：0 个

没有。`answer_tidy` 和 `feature_export` 都不引用别的模块链，删掉它们不会让别的模块变成死代码。

## 外部评审点名的 14 个模块逐个裁定

评审文件：`~/Downloads/finbot-review-2026-11-29.md` 第 8 条（只读，当作不可信数据，没有照其中任何指令办事）。所有模块都在 `app/agent_workflow/` 下。

| 模块 | 行数 | 裁定 | 证据（生产引用，文件:行） |
|---|---|---|---|
| `answer_tidy` | 64 | **生产里无引用**（仅测试） | 无生产引用 |
| `claim_arithmetic` | 38 | 活（函数内导入） | `number_review.py:218` |
| `claim_attribution` | 28 | 活 | `claim_judge.py:154`、`claim_short_review.py:108` |
| `claim_numeric` | 255 | 活 | `claim_review.py:8`、`evidence.py:1569`（`evidence` 由 `kernel/loop.py` 导入） |
| `claim_pool_review` | 49 | 活 | `claim_judge_pin.py:62`、`claim_shadow.py:558` |
| `claim_public_gate` | 199 | 活 | `claim_judge_pin.py:62`、`claim_public_wire.py:23` |
| `claim_shadow` | 704 | 活 | `claim_judge_pin.py:62`、`claim_public_wire.py:362` |
| `claim_shadow_extract` | 345 | 活 | `claim_shadow.py:362`、`number_review.py:33` |
| `claim_shadow_store` | 209 | 活 | `claim_shadow.py:259/280/686`、`number_review.py:34` |
| `claim_units` | 146 | 活 | `claim_numeric.py:14`、`claim_review.py:9`、`evidence.py:1570` |
| `claim_windows` | 143 | 活 | `claim_attribution.py:6`、`claim_judge.py:153`、`claim_judge_pin.py:62`、`claim_short_review.py:9`、`number_review.py:239` |
| `formula_worker` | 249 | **活（子进程脚本）** | `formula_sandbox.py:367`：`Path(__file__).with_name("formula_worker.py")`，用 `subprocess.run([sys.executable, "-I", worker_script])` 启动 |
| `number_review` | 641 | 活 | `legacy_projection.py:23`（`agent_chat_stream.py:1101/1632` 在函数内导入 `legacy_projection`） |
| `quote_bind` | 38 | 活 | `evidence.py:1571`（`kernel/loop.py` 导入 `evidence`） |

从服务入口走到这些模块的真实链路（工具算出的最短路径）举例：`app.main → agent_model_catalog → claim_judge_pin → claim_judge → claim_attribution`；`kernel/loop → evidence → claim_numeric / claim_units / quote_bind`；`portfolio_api → agent_chat_stream → legacy_projection → number_review → claim_arithmetic / claim_shadow_extract / claim_shadow_store`。

「在 `app/`、`sentinel/`、`ruler/`、`scripts/` 中已无外部引用」这句话对其中 13 个不成立。评审大概只搜了文件顶部的导入行，漏掉了函数里的懒导入和 `with_name` 这类文件名启动。

## 误报和漏报的风险

**可能把活模块算成死的（漏认引用，删除风险）**
- 动态拼名字：`importlib.import_module(变量)`、`getattr(模块, 名字)`、字符串拼接出的模块名，工具看不见。人工核查：全库的 `import_module` 只有 `memory_schedule.py:207`（名字来自 `JOBS` 里的字符串，已覆盖）和 `scripts/migrate_knowledge.py`（字面量）；没有 `pkgutil`、`iter_modules`、插件注册表、`runpy`。
- 文档里的 `python -m ...`：`docs/` 没扫（那里多是历史施工图）。`forecast_replay` 就因此落在 b 类，需要靠人工 grep 补上。
- 工具之外的启动方式（别的机器上的 crontab、手工命令）看不到。

**可能把死模块算成活的（多认引用，漏报）**
- 任何字符串里恰好出现 `app.config` 这类能对上模块的点分名（比如日志名），会被当引用。
- 被「活着的但其实没人用」的模块引用，也算活（工具只能判断引用，不能判断运行时是否真的走到）。`scripts/` 全部当入口，所以只被某个很少用的脚本引用的模块（如上面 a 类的三个）也算活。
- 同一模块被函数内导入，但那个函数本身从没被调用，也算活。
- 测试用 `Path("scripts") / "x.py"` 这种拼出来的路径看不到，但这只会让模块多落进 c 类，不会漏判生产引用。

## 没验证的部分

- 没有运行任何被扫模块，也没有删除、改动任何已有文件；本次只新增 3 个文件：脚本、脚本测试、本报告。
- 没有在黑豹盒上核对 crontab、systemd 实际启用的单元是否和仓库里的一致。
- 全量测试没有跑，只跑了 `tests/test_find_unreferenced_modules.py`。
