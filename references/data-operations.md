# 数据源、脚本与运行加速

## 数据与脚本

执行时的工作目录 = 本仓库根（含 `SKILL.md` 的目录）。Cursor、WorkBuddy 或其他 Agent 都用这个根，不写死盘符或用户名。skill 目录若是指向仓库的联接，那就是同一个目录。

```bash
python fetch_market.py 601233 --out data/601233.json
python fetch/fetch_ashare.py 688222 --out data/688222.json --n 300   # 东财被阻断时的 A 股备用源（新浪，不复权）
python fetch_market.py CF --out data/cf.json
python rule123.py CF --data data/cf.json
python fetch/snapshot_from_tdx.py raw_tdx.json --out data/301015.json   # 通达信 tdx_kline 返回 → 统一快照（rule123/probe 都吃它）
python fetch/snapshot_from_tdx.py --batch raw_multi.json                 # 批量：一段含多个 tdx 返回的文本 → data/tdx/<code>.json
python bars_source.py --stat                                      # 看数据缓存命中 / 市场时钟 / 清理：--clear
python hithink_api.py ping                                      # 同花顺金融数据自检（key 在 .env.local）
python hithink_api.py quote 600519 000001                       # 行情快照（同花顺官方口径）
python hithink_api.py kline 600519 --start 2026-06-01 --end 2026-12-17 --adjust none
python hithink_api.py search 茅台 --limit 5                     # 代码 / 中文名消歧
python hithink_api.py valuation 600519,000001                   # PE/PB/PS/PCF 快照
python hithink_api.py limit-up --size 20                        # 涨停池（也支持 limit-down / limit-break / ladder）
python screener/ak_store.py 600519 920522 --start 2026-12-01   # akshare 盘后日线（em→tx→sina 自动降级）
python screener/bao_store.py --refresh --source akshare           # 全市场前复权库走 akshare（与 baostock 互补）
python watch/watch_cn.py --snap-dir data/tdx                            # 复盘全离线：只吃 Agent 落的快照
python rule123.py 300207 --data data/300207.json --eod --out out.json
python probe_intraday.py 002961 --qty 1500                    # 收盘后：次日预案单 + 次级观察位
python probe_intraday.py 002961 --asof 2026-09-16 --replay --until 10:25   # 盘中/回放：量能突变三档
python probe_intraday.py ILMN --us-account 5000               # 美股：盘前/盘中（含关键位突破）
python probe_intraday.py ILMN --us-account 5000 --date 2026-09-15   # 美股回放：验证当日信号
python watch/watch_cn.py --save                      # A股股池每日复盘（逐票 + 情绪温度计）并存档 reports/
python watch/watch_cn.py 688758 300759               # 只复盘指定代码
```

`--eod`：丢弃今日未收盘末根。`--out`：写出 JSON（默认不写 CWD）。

**A 股股池每日复盘（`watch_cn.py` + `watch_cn.json`，2026-09-19 建）**：全市场扫描解决「有没有票」，解决不了「**我池子里这几只今天怎么了**」。池子是人工选的（自己看得懂、流动性好、强势），单独维护：
- `pool` = **交易候选**（2026-09-19 建池 9 只：赛分科技 688758 / 康龙化成 300759 / 东富龙 300171 / 正帆科技 688596 / 圣邦股份 300661 / 英杰电气 300820 / 德福科技 301511 / 海星股份 603115 / 德邦科技 688035），每只带 `theme`、可选 `pos`（qty/cost/stop）与 `flag`（已知雷/事件）。
- `sentiment` = **只读情绪温度计**：**中际旭创 300308 = 科技情绪**（它强 → 科技/算力风险偏好高、池内半导体·AI 材料线顺风；它破位 → 池内高 beta 先减）、**中国银行 601988 = 防守情绪**（它强 = 资金避险、成长线要警惕；它弱 = 风险偏好在、成长顺风）。**这两只只用来读情绪，不产生买卖信号、不入池（用户 2026-09-19 明确）。**
- 输出四节：①市场温度（3 大指数 + 2 温度计）②**持仓 —— 今天破止损了吗**（收盘 vs 两档止损、浮盈亏、引擎结构止损 vs 用户自己止损的口径差）③**池内候选 —— 今天进买区了吗**（regime / mode / 现价落在买区哪一段）④可执行明细（买区 + 两档止损与执行口径 + 目标 + 突破埋伏单）。
- **判读铁律：「在买区内」≠「现价是好买点」。** 用 `zone_pos`（0=下沿/低吸位，1=上沿/追高位）定位 —— 回踩类必须**靠近下沿**才算低吸，近上沿就是追高。另有一条自动告警：**现价距结构止损 <0.25×ATR（噪声带）时提示「现在买＝贴着止损买，应等回到买区下沿 X」**（2026-09-18 实测触发：东富龙 0.09×ATR、德福科技 0.05×ATR、海星股份 0.20×ATR）。
- 每个交易日收盘后跑一次；`--save` 存档到 `reports/cn_YYYY-MM-DD.md` + `.json`。数据源新浪（与同花顺价格一致，涨幅基准偶尔有差）。

**美股股池每日复盘（`pool_us.py` + `pool_us.json`，2026-09-19 建）**：与 A 股版分工相同（逐票收盘复盘），但**规则前提有三处不同**，必须记住：
- 池子构成：`pool` = 交易候选 9 只（SNDK 闪迪 / MU 美光 / SKHY SK海力士ADR / MRVL 迈威尔 / INTC 英特尔 / NBIS NEBIUS / HPE 慧与 / BE Bloom Energy / PURR Hyperliquid）；`watch` = **观察位** 4 只（TEM / ILMN / SDGR / TWST —— AI+医疗，**已突破过远，只跟踪不追**）；`sentiment` = 只读温度计 **^VIX 风险温度**；`indices` = QQQ 纳指100 / SOXX 费半；`manual` = 韩股 000660 / 005930（**数据源拿不到，富途自看**，美股侧用 SKHY ADR 代 SK 海力士）。2026-09-18 起建池时美股**空仓**。
- **致富证券既无 buy-stop 也无条件单**（2026-09-19 用户确认，纠正了本文档早先的说法）—— 别把「美股市场支持 stop 单」当成「你的券商能挂」。实际能力 = **只有限价单 + 市价单**：
  → 买点在现价**下方**（回踩/低吸买）→ 限价单可**隔夜预挂** ✓，睡觉也能成交；
  → 买点在现价**上方**（突破买）→ 限价挂出会立即撮合（等于市价 + 价格上限），想「等上行触发」**只能盯盘** ✗ —— 而美股盘中在你的深夜，**实际做不了**。
  ⇒ **美股只有「回踩买」是可执行的**；`pre_breakout` 突破单在美股同样**不可预挂**，只能标为「需盯盘」。这与 A 股是**同一个约束**（不是相反）。
  ⇒ **选标的时这是一个硬维度**：同一逻辑里优先做「买点在下方」的那只。
- **且券商不能挂止损单**（2026-08-26 确认）—— 不能盯盘时**硬止损档失效，真实敞口 = 隔夜跳空**。
  → 因此 **仓位上限按「最坏跳空」反推，不按止损宽度**。脚本对每只票自动给两栏：常规 `−2×ATR`（预算 `risk_pct`=1.5%）与跨财报 `−12%` 跳空（预算 3%），**取更严的一栏**。
  → **连 1 股都超预算时输出「装不下」**：这只票在现有账户上做不了仓位管理（2026-09-18 实测：SNDK 1 股 = 账户 38%、2×ATR = 4.97% → 装不下；MU 1 股可行）。
- **信号冲突自动告警**：`mode=wait`（不追）但突破埋伏单 `dist_atr < 0.25`（几乎贴现价）→ 提示「下一个交易日开盘就可能触发，两个结论互斥，须二选一」。这是「**大阳当日不追**」与「**突破买**」的正面冲突 —— ILMN 9/15 踏空正是出在这个分支。
- 数据源 `fetch_market.fetch_us`（Nasdaq → stooq → 新浪；**Yahoo 已于 2026-12-21 剔除**，本机直连 403/代理 502）；**stooq 源可能只有 ~127 根**，Nasdaq 275 根。上市短的新股/ADR 可单独放宽门槛（`min_bars`，SKHY=45）。
- 盘前盘后价（2026-12-21）：`fetch_market.fetch_us_cnbc()`（CNBC `ExtendedMktQuote`，真实盘口成交 + CTA 量 + 秒级时间戳）与 `fetch_us_tencent()`（腾讯 qt 收盘快照 + 估值）。两者 bars 为空，**只作快照不入日线降级链**。
- 账户 `account`=**4694.80**（2026-09-18 结算后）、`risk_pct`=1.5。存档 `reports/us_YYYY-MM-DD.md|json`。

**股池跨设备同步（`sync_library.py`，2026-09-19 建）**：资料库（WorkBuddy 云端 space）是**跨设备真源**（换电脑/换会话都能看），本地 json 是**引擎真源**（离线可跑、无鉴权依赖）。这个脚本是两者之间唯一的桥：
- A 股：`watch_cn.json` ⇄ 资料库「A股股池 / 股池配置」（`eLKj7AvdWJyFmHYP6bCmku`）
- 美股：`pool_us.json` ⇄ 资料库「美股股池 / 美股股池配置」（`5ezNsvqYiC8iFY89HaFzHc`）
- `--preview-pull`（只打印不写）/ `--pull`（资料库 → 本地）/ `--push`（本地 → 资料库；**保留快照日/快照收盘**，那是数据不是配置）
- **token 会话级 1800s**，由 agent 换票后经 `--token` 传入 —— 不能写进自动化长期持有，所以同步是**按需手动触发**，不是自动任务。
- 两张表结构统一 11 列：标的（代码+名称合并）/ 类别 / 持仓数量 / 成本 / 止损价 / 止损执行 / 状态 / 已知雷·备注 / 快照日 / 快照收盘 / 板块主题。

`probe_intraday.py` 实现「盘中先手（Probe）」：`--account` 默认 50000 —— **股数由风险预算法自动算，`--qty` 已不需要**（传了也忽略）；`--asof/--replay/--until` 用于 A 股复盘回放，**美股复盘用 `--date YYYY-MM-DD`**（只用该日之前的日线定结构，杜绝用到未来数据）。预案单额外输出 **买入上限 `P_max`**（盈亏比闸门）与 **T+1 高开处置** 两行 —— 执行时以这两行为准。

**量价研判（2026-09-17 兆龙互连案例固化）**：判买（买区有效）时，A 股输出第四节、美股第五节，用近 **20 个已完成交易日**的量价确认筹码处于收集还是派发，**防买在派发阶段**。口径：**涨跌量比 = 阳线日均量 / 阴线日均量**（`VP_COLLECT_RATIO=1.30` 以上 → 涨放跌缩，收集特征；`VP_DISTRIB_RATIO=0.80` 以下 → 跌放涨缩，⚠ 派发特征），辅以**量能趋势**（近 5 日均量 / 前 15 日均量，<1 = 回调缩量）、**末根行为**（缩量刺破 MA5 收回 = 洗盘特征）与**区间涨幅**。**证伪位 = 窗口最低价：放量（≥`VP_VOL_SPIKE`=1.5×窗口均量）收盘破 = 派发确认，预案单作废**。verdict 只提示不否决 —— 能否决交易的只有硬约束。兆龙互连 300913（9/16 收盘）实测：涨跌量比 1.51×、近 20 日 +26.1% → 「收集·洗盘，可按预案执行」。

第四节「关键位突破」的锚点 K 由 `rule123.key_break_level(bars, atr_v, last_c)` 给出：近期整理上沿（`bars[-4:-1]` 最高价）与摆动前高（`pivots`）取低者，且须落在现价上方 **0.2–1.5×ATR**；候选一天然 ≥2 根之前形成，排除「昨天刚创的高点」。

`backtest_yang_pullback.py`：可复跑的证据脚本（全新浪链路，避开东财限流）。扫全市场大阳样本，统计「挂在不同高度」的 T+1 / 5 日内成交率、永久踏空率、按高开分层，以及「踏空后追高 vs 等回踩」对照。改 `BANDS` / 最低涨幅即可重验。

`backtest_intraday.py`：**盘中通道的样本外体检**（全新浪 5 分钟链路 + 本地 `cache/`）。对「标的 × 交易日」逐根回放，用 `probe_intraday` 的**同一批常量**判定通道 A/B/C 与突破预案单，输出 R 口径与**账户口径（含双边成本）**两套结果；`--sweep` 做参数敏感性扫描，`--portfolio` 做**组合层模拟**（主力 5 万 + 备用 5 万的额度分配）。结论可 `python research/backtest_intraday.py` 复跑，最要紧的几条：
- **判策略只看净账户%**：预案单 T+0 的 `+0.27R / PF 1.56` 在价格口径下只有 −0.019%/笔，因为 27% 的单子止损距 <0.5%（跌 1% 就是 −5R）。R 只适合比同一策略的不同参数。
- **A 股 T+1 是结构问题**：四条通道 T+1 净账户全负，换成「日线结构位 + 收盘破」也只改善了 0.001%–0.023%/笔，仍未转正；持有期放到日线级（最长 5 日）反而更差。
- **通道 A 改定义后活了，但仍无边**：旧定义 903 个标的日只触发 3 次；改成「前 5 根均量 × 2.0」后触发 266–657 次，可 T+0 净账户恒在 −0.001% ~ −0.014%（≈扣成本后归零）。
- **额度才是真约束**：552 条候选里只有 13.4% 拿得到钱；主力 5 万 ÷ 单笔上限 1.5 万 = **最多同时 3 笔**。
- **一批参数是非约束的**：`BREAK_DMAX_ASH`（0.40~1.00 结果几乎一样）、`BURST_MA_BARS`（3/5/10 接近）、`PULLBACK_VOL_MULT` 实测改了结果基本不变。别再调这些数字，边际收益在「通道有效性」本身。
  ⚑ 例外（2026-10-16）：`PRE_AMP_MAX` 固定 2.5% 形态已废弃，改 `amp_gate_max(op, atr)=max(2.5%, 1.0×ATR/开盘价)`（CN_PRE_AMP_ATR 对齐美股）—— 利元亨 688499 2026-10-16 11:00 量能突变 3.1× 被 2.5% 误杀（启动前振幅 4.53% > 2.5%，高波动票永远过不了闸）。口径变更非调参。
- **`--diagnose` 的三个判决（2026-09-17）**：① 突破预案单唯一的正数 `+0.029%/笔` 活不过 0.30% 成本，且样本外观察期 +0.070% → 验证期 −0.015% **翻负 —— 是 in-sample 幻觉**；② **买点分位必须用「截至信号那一刻」的口径**（`bpu`）—— 全日区间含未来信息，会把「买完就跌」机械地记成「买在高位」（预案单高位胜率 0% 是假的，真值 9.3%）；且梯度**按信号类型反向**：回踩类高位≈死（−0.198%/笔），量能突变高位反而最好（+0.014%/笔）；③ 通道A 对通道B/C/突破单是**负过滤器**（−0.085~−0.133%/笔）—— 它触发说明票已在拉升，此时再追更危险。组合过滤器（分位≤2/3 + 缺口<+1% + 通道A 只认早盘）能把 21 日合计从 −9 元拉到 +14 元（5 万账户）≈ 零：**纪律的收益是止损于亏损，不是创造盈利**。

`rule123` 除 `mode` / `buy_zone` 外必须带：
- `stop_plan`：`struct` + `hard` + 锚名 + `trigger`（两档止损，禁止合成一个价）+ `struct_exec` / `hard_exec`（各自执行口径）+ `hard_dist_atr` / `hard_noise`（距买区下沿的 ATR 数、是否落进噪声带，**仅突破类**）+ 可选 `hard_note`（换锚留痕）
- `pre_breakout`（预备突破单，与 `mode` **并存**）：`order=buy-stop` / `level` / `trigger` / `hard_stop` / `risk_per_share` / `dist_atr`，`anchor=down_tl` 表示斜线挂法、缺省为活平台沿（2026-09-18 起两种同时够格取更近的那条）
- `targets`：`target1` / `target2` / `rr_target1`
- 平台突破 `anchor=platform_lip`（活平台沿，不是死 R1）
- 突破类可执行三档：买区内（≤1.0×ATR）`recommend=True`；出上沿但 ≤2×ATR `recommend=True` 且 `chase_only=True`（只挂回踩单、禁市价追）；>2×ATR `recommend=False`

**新字段必须同时落进全市场报表**：`scan_all/scanner.py`（写 `results.jsonl`）+ `scan_all/report.py`（渲染 HTML）。只改 `rule123.py` 的话，CLI 与 probe 能打印、**全市场扫描报表看不到 —— 而报表才是扫描结果唯一的消费口**（`pre_breakout` / 两档执行口径 / 盘中口径曾连续三轮只活在 CLI 里，2026-09-18 补齐）。报表列：买区（回踩等待位）与预案单（buy-stop 挂价位）**分列**，别合成一格 —— 它们是两条腿、先到先做。

ATR：Wilder ATR14。

**数据源与降级链**（实测口径，2026-09-16）：

| 市场 | 主源 | 降级 | 备注 |
|---|---|---|---|
| A 股 | 东方财富 | **新浪 `fetch_ashare.py`** | HTTPS 被中间设备阻断时自动降级 HTTP（`fetch_json_fallback`）。若 https / http **双双 `RemoteDisconnected`**（2026-09-18 实测：东财 `push2` 与 `push2his` 直连全挂），**停止重试**，直接跑 `python fetch/fetch_ashare.py <code> --out data/<code>.json --n 300` —— 输出与 `rule123.py` 兼容。注意：新浪日 K 为**不复权**价（分红缺口可能含噪）；批量抓 ~180 只后返回 HTTP 456 限流 |
| 美股 | Nasdaq 官方 API | 东财 http → Yahoo → stooq | Nasdaq 独有**盘前价/盘前量/市场状态**；东财 http 独有**分钟级带量 K 线** |

- 美股 `session` 字段由 Nasdaq 直接给出（`Pre-Market` / `Open` / `Closed` / `After-Hours`），**不要自行判断夏令时/冬令时**。
- 美股日线源（Nasdaq historical）**只含已收盘交易日**，盘中取到的末根仍是昨日。因此 `rule123.py` / `probe_intraday.py` 在 `session=Open` 时**会用 Yahoo 5 分钟线合成一根「今日未收盘」bar 并并入结构**（`merge_intraday_bar`），模式与买区随盘中刷新 —— 否则突破当天引擎看不见突破，买区会一直停在昨收的回踩位（INTC 2026-09-17：已破平台 107.57，买区却还是 99.45~104.03）。输出里 `intraday=true` 即此口径，`confirm_at` 给出尾盘复核时点。
- **盘前 / 盘后不合成**（成交稀疏，不能当「收盘站上」）；`session=Closed` 时日线本身完整，也不合成。
- 合成 bar 的 `v` 是**量比口径**（盘中累计量按已走时段折算成预计全日量），`v_raw` 才是当日累计量 —— 半天量直接比整日均量会把放量突破误读成「缩量」。
- `spot_quote` 仍是 Nasdaq 原始实时价，可与合成 bar 的收盘价互相校验（差值为 5 分钟线最后一根的滞后）。
- **分钟线的代理默认不探、不用（2026-09-21，用户反馈驱动）**：Yahoo 直连 403，经代理才通；但旧实现会在 `rule123._proxy_list()` 里硬编码去连 `127.0.0.1:7897 / 7890 / 7891 / 10809 / 1080`，而 7897 / 7890 正是 Clash / Clash Verge 的默认端口，且没有直连兜底、每次等 20s 超时 —— 等于脚本反复去连**用户自己的代理客户端**，用户反馈「干扰到了我的 clash verge 代理」。现在默认只直连，代理只能显式配置：`WB_US_PROXY=http://127.0.0.1:<端口>`（可逗号分隔多个）或仓库根目录 `us_proxy.txt`（一行一个 URL，`#` 为注释）；关闭用 `WB_US_PROXY=off` / `WB_NO_PROXY=1`；旧的自动探端口行为需显式 `WB_US_PROXY_AUTOPROBE=1` 才开启，**不要默认打开**。回归测试 `test_performance_paths.test_proxy_never_probes_local_ports_by_default` 钉死这条。
- ★ **今日真实高低只能靠分钟线；`/info` 根本不带它（2026-09-22 实测）**：`rule123.nasdaq_info()` 只取 `primaryData.lastSalePrice`（实时价）/ `secondaryData.lastSalePrice`（昨收）/ `marketStatus`，**没有今日高低**；而 Nasdaq 日线盘中又不含当日 bar。两者一叠加 ⇒ **分钟线一断，当日区间就整个缺失**。此时 `bars_source.us_quote()` 返回的 `open/high/low` 仍是**上一交易日**的值（实测 2026-09-22 盘中给的是 09-21 的 `251.4/261.18/244.985`），拿它当今日高低会直接得出「今天只回踩到 X」这类**错误结论**。本环境（`https_proxy` 指向沙箱代理）实测 Yahoo 5m 报 `Tunnel connection failed: 502`，而默认直连又是 403 ⇒ 两头不通时必须有兜底源：
  - `GET https://api.nasdaq.com/api/quote/<SYM>/realtime-trades?assetclass=stocks&limit=20` → `data.topTable.rows[0].todayHighLow`（形如 `"$264.25/$254.00"`，同表 `nlsVolume` 为当日累计量）。该接口 `description` 明文：**仅常规时段更新，不含盘前盘后**。
  - `GET https://api.nasdaq.com/api/quote/<SYM>/info?assetclass=stocks` → `data.keyStats.dayrange.value`（同值，便于单发）。
  - ⚠️ 别用 `/chart` 的 `previousClose`（滞后一整天，见 `bars_from_nasdaq` docstring），也别把 `/info` 的 `primaryData` 当区间源（它**没有当日开盘价**）。
  - ★ **已修（2026-09-22，`fetch_market.fetch_us_nasdaq` + 新增 `_nasdaq_day_range()`）**：盘中单发 realtime-trades，把 `open/high/low/volume` 换成**当日**口径，并新增 `day_high` / `day_low` / `ohlc_basis` 三字段（`today` / `unavailable` / `last_closed`）。Nasdaq 无当日开盘价 ⇒ `open=None`（宁缺勿假）；当日区间取不到时四个字段**一律 None**，不再沿用昨天的值冒充。同时修掉昨收 fallback 的 off-by-one：Nasdaq 已把 `secondaryData` 改为 `null` ⇒ 旧代码退到 `bars[-2]`，把**前天**的收盘当昨收（实测交出 244.25，真值 257.38，误差 −2.8%）。**盘中 `bars[-1]` 才是昨收**。
  - 下游注意：`open/high/low` 读到 `None` 时**不要退到 `bars[-1]`**（那是上一交易日）；先看 `ohlc_basis` 判断口径。回归钉在 `tests/data/test_fetch_market_us.py`（19 项断言，自带 `main`，无需 pytest）。
- 美股盘中时段 = 北京时间 21:30–04:00（夏令时）。

### 美股拆股前复权（2026-12-04 老罗要求「修正拆股」· 必修）

**铁律：美股四个源（nasdaq / yahoo / stooq / sina）返回的都是未复权原始价，出源前必须统一做拆股前复权；否则跨拆股日的均线、R、涨跌幅全部错到判反方向。**

实测 SOXX（2024-03-07、2026-11-05 各做过 3:1 拆股）未复权的后果：

| 指标 | 未复权（错） | 前复权（对） |
|---|---|---|
| MA50 | **381.50** | **162.66** |
| 20 日涨跌 | **−69.64%** | −8.93% |
| 距 250 日高 | **−78.48%** | −35.44% |

⇒ 同一组数据会被读成「崩了 70%」或「涨回趋势」，两个结论完全相反。**任何跨拆股日的判断在复权前一律作废。**

**实现（两处，漏一处就有一条链路失真）**：

| 位置 | 函数 | 覆盖 |
|---|---|---|
| `fetch_market.py` | `_apply_us_split_adjust()`，在 `fetch_us()` 每个源出源前调用 | `bars_source.us_quote` → battle_analyze / us_session_decide / us_short / pool_us |
| `rule123.py` | `_us_split_adjust()`，在 `bars_from_us()` 返回前调用 | probe_intraday / watch_us（**独立链路，不经 fetch_us**） |

**检测口径**（`fetch_market.detect_us_splits`，启发式；Yahoo `events=split` 在本机 502 走不通）：
① 前收/开盘 ≈ 整数 R（|偏离| ≤ 10%）
② 当日 收/开 在 ±20% 内（真实波幅正常）
③ R ∈ {2,3,4,5,6,7,8,10,15,20}
④ 拆股后 20 日**最高**收盘 ≤ (前收/R)×1.6 —— 第④条专用于排除「−67% 砸盘后 V 型反弹」被误判成拆股

**已知局限**：真实单日暴跌 −50%/−67% 且此后长期不反弹，与拆股在价格序列上**不可区分**，会被误判。误判的影响（历史价整体缩小 R 倍）远小于「不复权」造成的断层，故接受；`notes` 会明示「启发式检测」，不许当权威拆股记录用。

**缓存注意**：旧的美股磁盘缓存是未复权口径，改动后**必须清 `data/cache/us_*.json`**，否则新旧混用。

回归钉：`tests/data/test_us_split_adjust.py`（7 组：两次真实拆股检测、前复权数值、断层消失、两个误判反例、无拆股原样返回、`fetch_us` 端到端；自带 `main`，无需 pytest）。

取数优先级（2026-10-15 老罗定 · TDX 降级为备选）：**免费公开源优先** —— A 股 `bars_source`(新浪)/`fetch_market`(东财)/`market_regime`(腾讯) 这些零密钥公开接口为主；**通达信连接器（`tdx_lookup`/`tdx_quotes`/`tdx_kline`/`tdx_security_deep_info`）仅作备选**，只在免费源失败、或需要盘中实时快照、或需要 F10 财务深度（股东户数/财务摘要）时才调用 —— TDX 需授权且有额度积分限制，额度耗尽时若作为首选会每次开局先失败一次再降级。wb-finance-skill 同为备选。免费源拿到数据后不再调 TDX 做同字段重复取数；仅缺字段或返回失败时按缺口降级。

---

## 收盘扫描数据时效（2026-10-21 固化 · 老罗「彻底修复代码问题」）

**铁律：收盘扫描只能用「当日已收盘」的数据判信号；当日 bar 补不齐 ⇒ 一律不出信号。**

### 事故（爱博医疗 688050 被误判 W底突破）
2026-10-21 收盘扫描把 688050 标成 `w_bottom_break`+recommend，**实际当日收绿**。
真因是**数据时效**，不是形态：库内末根停在 10-20（红 C41.92），真实 10-21 是绿 C40.90<昨收 41.92。
当天全库 **1989/5004 只（≈40%）缺当日 bar** ⇒ 那版收盘扫描整体不可信。

### 本机网络现实（决定了架构）
`baostock` 登录失败是常态；腾讯 `web.ifzq.gtimg.cn`（日线 `fqkline` 与分钟线 `minute`）**本机一律 501**
⇒ **日线源结构性地给不出当日 bar**，当日 bar 只能靠「单拉」拿：**新浪 / 东财可出网**。
⇒ 所以补齐必须是**扫描流程的必经步骤**，不是刷新流程的附属。

### 六处根因与修法（commit `f455ca1`）
| # | 位置 | 根因 | 修法 |
|---|---|---|---|
| ① | `ash_market` / `bao_store` | 市场判定忽略**已带市场前缀**的代码 ⇒ 宽基 `sh000001` 被判 sz ⇒ 腾讯拼 `sz000001`(平安银行)、新浪拼 `szsh000001`(无效符号) ⇒ 指数当日 bar 永远补不上 | 新增 `ash_market.split_code()` 作唯一真源（带前缀按前缀；裸 `000001` 仍是平安银行）；`market_of/board_of/bscode` 全部委托 |
| ② | `scan_warfare.ensure_broad` | 只看「根数<60」，不管新鲜度 ⇒ 宽基停在 T-3 | 每次扫描都补宽基当日 bar；baostock 不可用时降级不阻断 |
| ③ | `scan_warfare.judge` | 陈旧闸 **fail-open**：基准日陈旧时 T-1 数据照样出「今日信号」 | 新增 `stale`：已收盘但基准日 < 今日 ⇒ **一律不出信号** |
| ④ | `bao_store.refresh_bars` | baostock / mp 路径**从不**补当日 bar | 新增 `_finalize_today_bars()`，所有源路径收尾统一补 |
| ⑤ | `bao_store.synth_today_bar_tencent` | 腾讯分钟线 cum 单位**因票而异**（688050 已是股 / 600000 是手）⇒ 固定 ×100 放大 100 倍 → 毁掉 RVOL 闸门 | 新增 `_resolve_intraday_volume()`：量纲自适应 + 历史极值保护；新浪作主源、腾讯仅兜底 |
| ⑥ | `scr_sweep.latest_jsonl` | 按**文件名字典序**取最后一个 ⇒ `'close' < 'midday'` 选错盘中数据 | 按「日期 → session 优先级」取，close 优先 |

### 量纲（踩过两次，必须记住）
- **新浪日K `volume` 已是「股」**（实拍量比=1.0 vs baostock）⇒ **直接采用、勿 ×100**。
- **腾讯分钟线 cum 单位因票而异** ⇒ 固定 ×100 会把部分票放大 100 倍（事故：DB v=280599500 vs 真实 ~280 万）。

### 新增 API（用法）
- `bao_store.ensure_today_bars(conn, target, workers=6, retry=1)`：只补「末根 < target」的票，并发取数，
  **补不成的必须报出**（返回 `failed_codes` + 写 meta `today_bar_*`），绝不静默。
- `scan_warfare._session_target(conn, cache)` → `(target, stale)`：target = **宽基末根与全库最新末根的较新者**
  （天然覆盖周末/节假日）。
- 调用顺序：`ensure_broad` → `_session_target` → `ensure_today_bars` → 扫描（judge 按 target fail-closed 校验）。
- ⚑ **别再手写一次性补数脚本**（`scratch/fill_*.py`）：能力已内置，用完即删。
- ⚑ `scr_sweep.py` 跑筹码体检时**用 `--src` 显式指向** `screener_<date>_close.jsonl`。

### 实证
- 修复后重跑：**5026 扫描 / 834 过强度闸 / 370 战法信号**；爱博医疗 688050 → `mode=wait`（误判消失）。
- 端到端：人为删掉 600000 的当日 bar → 跑扫描 → 日志「当日bar补齐（目标 2026-10-21）：待补1 已补1」→ 末根自动恢复。
- 回归：`tests/test_data_freshness.py`（13 项，每条修复带反例）；全量 **897 passed, 3 skipped**。
- 报告头会写明「基准日（判的是哪一天）」与当日 bar 补齐统计 —— **看报告先看基准日**。

---

## 运行加速（2026-09-21）

1. **TDX 连接器（备选，非首选）**：通达信连接器需授权且有额度积分限制（老罗 2026-10-15 确认额度已耗尽），**默认不主动调用**；仅当免费公开源（新浪/东财/腾讯）取数失败、或明确需要盘中实时快照 / F10 财务深度时才走 `tdx_lookup` / `tdx_quotes` / `tdx_kline`。拿到返回后**必须**用 `snapshot_from_tdx.py` 落成统一快照（禁止手工拼 `bars`——字段名 `Data/Open/Close`、日期 `20260921`、量纲「手」任一处错都会静默算错或直接取不到 K 线），再喂 `rule123.py --data` 与 `probe_intraday.py --data` 共用。`tdx_lookup`、全部标的 `tdx_quotes`、已知代码的 `tdx_kline` 相互独立时必须在同一条消息并行发出；只有确实依赖 lookup 返回的 code / setcode 时才串行。
2. **主标的只取一次**：通达信结果或 `fetch_market.py --out data/<code>.json` 落成统一快照，随后 `rule123.py --data data/<code>.json` 与 `probe_intraday.py --data data/<code>.json` 共用该快照。禁止 probe 再联网取日线。同一交易日且行情日期一致时复用快照；仅盘后刷新或用户明确要求实时刷新时重取。
3. **同行先轻筛**：优先用一批报价或同一批日线快照计算 5/20/60 日涨幅、相对强度、MA20 方向和量价主动性，从候选中只保留 1–3 只龙头。默认到此为止，不跑同行 `rule123`、分钟线、完整基本面与逐项扫雷；用户显式要求同行完整分析时才升级。
   - ★ **涨幅一律用日线自算，不读行情接口的「区间涨幅」字段**（2026-09-21 锐捷 301165）：`tdx_quotes` 给的 **20 日涨幅 +47.96%**，同日日线自算仅 **+0.48%** —— 3 日 / 5 日 / 10 日 / 60 日四个字段与自算**全部吻合**，唯独 20 日在「窗口内深跌再反弹」的走势上算错。同行对比表与相对强度一律用日线快照自算 5/10/20/60 日涨幅，并注明「日线自算」口径。
4. **分钟线按需且只取一次**：用户明确问盘中信号、分时量能、实时突破，或收盘报告需要「当日分钟走势复盘」时才取分钟线。`probe_intraday.py --data` 复用日线快照后，已拿到的分钟线必须直接用于当日高低点、分段路径、涨跌分钟量和尾盘量占比，禁止报告阶段再次联网取同一份分钟线。
5. **独立请求并行**：主标的与同行轻筛的独立取数并行执行，耗时以最慢一次请求为准，不得逐票串行累计；同行升级为完整分析时仍沿用同一份快照。
6. **停止无效重试**：同一数据源完整失败后进入下一降级源，不得由 Agent 重跑同一命令；代码内部已负责有限重试。解析任务使用 Python 与仓库路径，不因 shell 兼容问题重复执行。
7. **主标的研究与分钟线并行**：日线快照一旦落盘，财报/SEC/公告/内部人/催化/风险检索与 `probe_intraday.py --data` 必须同时启动，不得等 probe 结束再搜。检索一次并行发出，优先复用财报原文和监管文件；只有关键字段缺失时再补查。默认不对同行检索财报、SEC 或内部人。
8. **取数统一走 `bars_source.py` 三级链路（2026-09-21）**：`scanner.sina_kline` / `watch_cn.get_bars` / `pool_us.fetch_us` 现在都是 **本地快照 → 磁盘缓存 → 网络**，不再各自联网：
   - 快照目录：`data/tdx/`（`snapshot_from_tdx.py --batch` 默认输出）+ `data/`（`fetch_market.py --out data/x.json` 的习惯位置）；文件按 `<code>.json` 命名，带 `sh/sz/bj` 前缀也能被裸代码命中。
   - 缓存目录：`data/cache/cn_<code>.json` / `us_<code>.json`。`python bars_source.py --stat` 看每个文件命中与否，`--clear [--market ASH|US]` 清理。
   - **失效判据就两条，两个坑都在这里**：① 末根日期 ≥ **最近已完成交易日**（写成「== 今天」会让周末/节假日永久不命中 —— 周六拿到的完整日线末根是周五）；② 存盘时刻在该日**定稿之后**（A 股 15:05 / 美股北京次日 05:00），否则盘中半日 bar 会被当完成日线缓存、污染当日复盘。盘中另加 120s 短 TTL。
   - 收盘复盘时还会**拒用盘中截的 tdx 快照**（`as_of` 早于当日收盘 → 末根疑为半日 bar）；盘中调阅则不拦。
   - 实测 `watch_cn.py`（9 票 + 2 温度计 + 3 指数，14 只）：冷启动 2.5s → 热启动 0.95s。CLI 可 `--no-cache` / `--no-snap` 强制走网络（怀疑数据旧了时用）。
9. **批量复盘离线化**：`snapshot_from_tdx.py --batch <文本|目录>` 一次把多个 `tdx_kline` 返回落成 `data/tdx/<code>.json`（同一段文本里的多个 JSON 都会处理，非 K 线对象自动跳过），随后 `watch_cn.py --snap-dir data/tdx` / `pool_us.py --snap-dir data/tdx`（不传也在默认查找目录内）**全程不联网**。报告首部会打「取数：快照 N · 缓存 M · 网络 K」与「快照时点：<代码> 取数时刻 …」，据此判断数据新旧。
   - 边界：`data/` 里旧课残留的快照（如 09-17 盘中取的）会在收盘复盘时被自动拒用，不会静默当成当日数据；`data/cache` 与 `data/tdx` 都是可再生文件，怀疑数据不对时直接 `bars_source.py --clear` + 删 `data/tdx`。
   - **刻意不做**：`probe_intraday.kline()` 保持自己联网（它取分钟线，盘中每根都在变，「收盘定稿」判据不成立；复用口就是它已有的 `--data` 日线快照）。
10. **出报告不再手写 HTML（2026-09-21 加）**：`battle_analyze.py` 一条命令完成「取数 → rule123 → probe → 结构核验 → 全档赔率枚举 → 同行 → 分时」并落 `analysis.json`，再由 `report_render.py` 套 `templates/battle_report.html` 渲染（模型只写 `notes.json` 的判断文字）。版式与表格由脚本生成，**别再手写 40KB HTML**。
    - ★ **单票日线不再走 `tdx_kline`**：它单次返回 14 万字符、会超 token 上限被强制落盘再读，链路又长又慢；`battle_analyze.py` 改走 `bars_source` 三级链路（新浪实测 0.2~0.7s）。`tdx_kline` 仍保留给「需要当日盘中快照」或新浪取不到的票，但拿到后**仍必须**经 `snapshot_from_tdx.py` 落盘再喂引擎（第 1、8 条的规矩不变）。
    - 口径与耗时对照见 [report-generation.md](report-generation.md)。
11. **基本面/财务取数（`tdx_security_deep_info`）**：它一次规划 3 个子查询（财务摘要 / 估值分析 / 成长能力），
    返回体很大（80–110KB），会**超 token 上限被强制落盘**再读。落盘文件的格式是
    `查询: …\n实体类型: …\n状态: executed\n命中工具: …\n参数: {}\n说明: …\n详细结果:\n{...json...}`，
    **`json.loads()` 会 `Extra data`**（`详细结果:` 的 JSON 后面还跟着额外内容）⇒ 用
    `json.JSONDecoder().raw_decode(txt[txt.find("详细结果:")+len("详细结果:"):].lstrip())` 解析。
    取数要点：`executions[]` 每项含 `tool_id` + `data.result_sets[]`（`columns[].name` 是**中文列名**，`rows[]` 是值）。
    - ⚠ ★ **两个「财务摘要」接口的期间口径不同，不能一概当累计读**（2026-09-22 跑 688192/688046 发现）：
      · `f9_ashare_cwsj_cwzydjd`（迪哲 688192 用的）返回的是**单季度**值 —— Q1 2.53 亿 + Q2 2.70 亿 = H1 5.23 亿；
      · `f9_ashare_sl_001_sl_cwzy`（药康 688046 用的）返回的是**累计**值 —— 2026-06-30 = 4.60 亿就是半年报口径。
      **判据（必做）**：拿 `f9_ashare_key_statistics` 的「营业总收入 / 归母净利润 / EPS」去反查 ——
      它能和哪一套对得上，那一套就是累计口径。写进 `fin_rows` 前必须过这一步，否则「同比」会算成两倍或一半。
    - `f9_ashare_key_statistics` 是**全市场通用**的估值快照口：总市值 / 总股本 / PE_TTM / PE年度+预测PE /
      EPS / 预测EPS均值 / BPS / PB_MRQ / PS_TTM / Beta_100周 / 一致目标价 —— 一张表够填 `valuation_rows`。
      亏损股 `PE_TTM` 为负、`一致目标价` 常为 null，属正常，别当取数失败。
    - `f9_ashare_cwfx_cznl`（成长能力）给的是各期**同比增速**（营收 / 营业利润 / 归母净利 / 扣非 / EPS / 经营现金流），
      同样要先按上面的判据确认它是单季同比还是累计同比。
    - ⚠ ★ **`rows[]` 的排序方向不固定，绝不能假定 `rows[0]` / `rows[-1]` 是哪一端**（2026-09-22 跑 688136/300016 发现）：
      科兴 688136 的利润表**末尾**是最新期（旧→新），北陆 300016 的**开头**是最新期（新→旧）。
      同一份脚本对两票取 `rows[-6:]`，一票拿到最新 6 期、另一票拿到 2017 年的老数据。
      ⇒ **一律先按「报告期」字符串排序**（`YYYY-MM-DD` 可直接字典序），再取尾部。
    - ⚠ ★ **同一报告期会出现重复行**：接口把同一期用两种「报表类型」（`071001` / `071002`，
      = 合并/母公司 或 调整前后）各返回一遍。不去重时末 N 期会被重复行挤占、把真正的历史期顶掉。
      ⇒ 排序后**按报告期去重**（保留首次出现）。
    - ★ **固化工具 `tdx_deep_fin.py`（2026-09-22 加）**：把上面全部坑一次处理完，不必再现场写 `python -c`。
      ```
      python fetch/tdx_deep_fin.py <落盘文件>              # 概览：有哪些 result_set / 列名 / 样例行
      python fetch/tdx_deep_fin.py <落盘文件> --fin        # 财务摘要：key_statistics + 利润表(按报告期排序去重) + 成长能力
      python fetch/tdx_deep_fin.py <落盘文件> --dump o.json
      ```
      它会**自动做口径反查**：拿利润表最新一期营收 ÷ key_statistics 的「营业总收入」，
      比值 ≈1.000 即判定「同一期、累计口径」，并打印该结论 —— 这一步以前靠人工比，现在自动出。

---

## 账户 / 仓位额度（env 驱动，2026-09-21）

**单一真源 = `account_config.py`**，读取优先级 **进程 env > 仓库根 `.env` > 内置 `DEFAULTS`**。
脚本里不许再出现 `account=50000`、`/ 50000`、`CAPITAL = 100000` 这类字面量。

| env 键 | 含义 | 默认 |
|---|---|---|
| `ASH_PRIMARY` | A 股**主力**额度（常规信号可用） | 50000 |
| `ASH_RESERVE` | A 股**后备**额度（只有「突破预案单」级信号够格动用） | 50000 |
| `ASH_TOTAL` | A 股**总仓位上限**；可写可不写，写了**必须 = 主 + 后**，否则启动即报错 | 100000（推导） |
| `ASH_SINGLE_ABS` | 单笔绝对额硬顶（与「总额度」是两回事：单笔封顶 5 万，组合可到 10 万） | 50000 |
| `ASH_ACCOUNT` | 单票探测账户基数 = **1.5% 风险预算 / 股数计算的分母** | 50000 |
| `ASH_RISK_PCT` | A 股单笔风险预算 | 0.015 |
| `ASH_CASH` | 可用现金（可选）；填了就按「付掉持仓占用后的现金」再封顶一次股数 | 空 = 不限 |
| `US_ACCOUNT` | 美股账户美元 | 4694.80 |
| `US_RISK_PCT` | 美股单笔风险预算 | 0.015 |

★ **两个口径别混**：`ASH_ACCOUNT` 是「风险预算 / 股数的分母」，**不是可动用资金**；
能动的钱看 `ASH_PRIMARY + ASH_RESERVE`。报告里两个占比都要写（占总上限 / 占主力层）。

**为什么不再写死在代码里**：旧写法 `ASH_PRIMARY = _CFG[...]` 是 import 时快照 ——
配置改了以后，报告里印的数字变了、**闸门却还按旧值走**，两边悄悄分叉。
现在 `probe_intraday` 用模块级 `__getattr__`：`P.ASH_PRIMARY` 每次读都取当前生效值。

**改配置不用改代码、也不用重启**：`cfg()` 每次调用前先算一次「环境指纹」
（相关 env 值 + `.env` 的 mtime/size，纯内存 + 一次 stat，微秒级），指纹变了就自动重建。
所以改完 env 或存盘 `.env` 后**立即生效**。要强制重读用 `account_config.reload_cfg()`；
`python account_config.py` 直接打印当前生效值与来源（`[env] / [dotenv] / [default]`）。

- ⚠️ **函数体内不能裸用这些名字**（如 `print(f"{ASH_RISK_PCT}")`）：`__getattr__` 只对
  **属性访问**生效，函数体里的是 `LOAD_GLOBAL`，不触发它 → `NameError`。函数内部用
  `ash_risk_pct()` / `us_risk_pct()`（probe_intraday 提供）或 `_AC.cfg()["…"]`。
  已用 AST 测试钉死（`test_no_bare_account_globals_in_probe`）。
- 见到 `NameError: name 'ASH_XXX' is not defined` 就是这个原因，不是配置没读到。
- 股池 json（`watch_cn.json` / `watch_us.json` / `pool_us.json`）**不再存 account / risk_pct**：
  改口径请改 `.env`；json 里若临时写了 `account`，`pool_us` 会当作显式覆盖并打印不一致提醒。
- CLI `--account` / `--us-account` / `--cash` 仍可单次覆盖（不落配置、不影响下一次）。

---
