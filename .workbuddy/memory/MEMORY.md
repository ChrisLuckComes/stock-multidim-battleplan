# MEMORY.md · stock-multidim-battleplan 索引（细则一律在 topics/）

> 引擎 `rule123.py`｜威科夫 `gates/wyckoff_stage.py`（排雷：派发/下跌不参与）｜
> 均线闸 `gates/ma_lifecycle.py`（日线50/150/200+周线10/30/40 双确认）｜
> 开仓闸 `gates/entry_gate.py`：**全局口径（12-04）＝威科夫+双均线两条硬闸，RS 降为排序参考不否决**
> （扫描层/单票报告层/`battle_analyze` 推荐档三层同口径；短多 `ma_bull_align` 豁免均线）｜筹码闸已于 2026-11-25 删除
> 本地池 `watch/watch_cn.json`｜资料库真源 database-id `eLKj7AvdWJyFmHYP6bCmku`
> 解释器 `C:/Users/luoyu/.workbuddy/binaries/python/versions/3.13.12/python3.exe`（无 python.exe）
> ★★ **DEV 一定已装齐依赖，禁止说「没安装」**（老罗 2027-01-01 纠正）：Bash 默认 `python` 是 WorkBuddy 内置 3.13，与 DEV 真环境不同；系统 `py -3.11` = `C:/Users/luoyunlai/AppData/Local/Programs/Python/Python311/python.exe` 装有 akshare 1.18.39 等。报告依赖/跑数据前先 `py -0p` 逐解释器核实，不得据单个 `python` 的 import 失败断言「未安装」。
> 环境已补：pytest 9.2.0 + tzdata（2026-12-01，直接 `python3.exe -m pytest tests/ -q`）

## 主题索引（何时读 → 读哪个）

| 文件 | 何时读 |
|---|---|
| `buy-modes` | 判买点 / 排 mode 链 / **下跌转上升首入（第9种选股模式）** |
| `cycle-stage` | 问什么阶段/到顶了吗/是底吗 |
| `trend-reversal-2b` | 反转还是反弹 / 突破是不是假的 / 为什么能连板 |
| `ma-lifecycle` | 判趋势 / 能不能做多 / 新规则冲突 |
| `exit-rules` | 每次持仓去留（§A0 斩断 / §A0-B 锁利） |
| `sold-watch` | 卖出后要不要接回 |
| `execution-discipline` | 下单前后（§B0 禁自己加戏） |
| `early-session-gate` | 早盘开仓 / 讨论涨停 |
| `entry-timing` | 定时点：收盘买 / 低开早买 |
| `market-timing` | 判弱市 / 开盘三看 |
| `logic-vs-market` | 有逻辑能否扛大盘 / 溢价多少算贵 |
| `sector-launch` | 选方向 / 板块 D0 |
| `research-to-launch` | 预研票还没启动 / 启动首日该不该跟 |
| `high-gate` | 判涨太多 / 防追高 |
| `selection` | 选股排序 / 股性 |
| `thesis-instrument-fit` | **买点归因与标的对位**（信念→自身领涨的直接受益环节；禁弱跟随票表达强信念） |
| `session-relative-strength` | 同日多只候选选哪只 / 开盘抗跌性排序 |
| `blacklist-hard-exclusion` | 立项 / 选股前必查 / 拉黑时（含体验型拉黑，非仅监管黑历史） |
| `wyckoff-stage` | 判阶段 / 排雷 |
| `chip-large-cap` | 大盘股筹码口径 |
| `broker-ignition` | 券商 / 点火 / 有没有抬轿人 |
| `bank-crowding` | 银行 / 护盘 / 出清 / 拐点 |
| `semiconductor-structure` | 芯片行业 / 卡脖子 / 产能 |
| `litho-stock-map` | 光刻机零件标的卡位 |
| `xinkailai-chain` | 新凯来概念分级 S/A/B/C/D（权威入库版 `references/xinkailai-chain.md`；核查口径 AGENTS §1d-4 + `gates/evidence_policy.py`） |
| `foundry-bottleneck-2026` | AI设计平权 / 为什么卡制造 |
| `chase-vs-pullback` | 普涨日 / D0次日追不追 / **Martin Luk 回踩全局风格** |
| `december-seasonality` | 12月传统 / 年底防守 |
| `snowball-rumor` | 雪球 / 敲入 / 中证1000要爆吗 |
| `data-sources` | 取数失败 / 量纲 / 竞价 / 历史新高（DS-1~15） |
| `screening-caliber` | 筛选与口径争议（SCR-1~11） |
| `engineering` | 推代码 / 环境故障（ENG-1~10） |
| `engineering-broad-index` | 见怪值 / 强度档集体降级 |
| `pool-and-reports` | 加池 / 跑报告 / 调定时任务 |
| `cases` | 电池线 / 油运线 / 长白山案例 |

细则另见 `references/`：`strategy-modes` `trade-lessons` `stock-selection` `market-timing` `sector-gate` `risk-exit` `report-generation`。
每日流水见同目录 `YYYY-MM-DD.md`（append-only）。

## 一屏铁律（只路由，细节进 topics）

1. **T+1**：当日买当天卖不掉 ⇒ 禁谈今日止损/减仓，只写「明日开盘如何处置」。
2. **下单默认市价/对手价**；挂单价必须同时写明何时撤、撤单条件。
3. **止损宽度冲突 = 换锚理由，不是否决理由**：三选一（放弃/破例放宽/缩仓接受）交老罗拍板。
4. **追高 = VWAP偏离>6% 或 MA20乖离≥12%（L1）**，不是「涨」；「收全天最高」是K线形态、禁等同追高。
5. **「资金选出它20cm」≠「现在能买」**；止损可行性只缩仓不否决买点（§H-3-b）。
6. **禁自拟第九种及以后**买法；仅第 8 种流星砸坑授权新增；`ma_bull_align` 末端补位。
7. **市场判定只认 `ash_market.py`**，禁 `startswith`；`9`开头≠沪市（900沪B/920北交所）。
8. **收盘扫描只用当日数据**：`ensure_today_bars` 必经，基准陈旧一律 fail-closed 不出信号。
9. **情绪分只缩放仓位、不下开仓结论**；映射常数禁手改。
10. **持仓/股池改动双写同步**：资料库（真源）+ `watch/watch_cn.json`。
11. **git push 代理走 `HTTP_PROXY` 环境变量，端口每次会话变、禁写死**；git 三件套全 local（openssl / 删 URL 级 proxy / HTTP1.1）。
12. **持仓/股池一律以资料库（`library_pos.py list --market cn`）为准**；`qty=0`⇒无持仓，成本/止损残留是脏数据。
13. **「跑一下」= 完整流水线必交 HTML**（analyze→notes→report_render）；只跑 analyze 拿 JSON 不算完。
14. **宽基 down ≠ 全月禁开仓**：禁「个股强+板块弱」，不禁「板块强+个股强」；弱市只认板块 D0（首日可入）。
15. **进场不等于能一直买**：L1（乖离12%/距低35%）禁追、L2（20%/50%）禁开、L3 减；**板块级中位数，禁套个股**。
16. **弱市先读 `references/market-timing.md`**；**FTD≠D0**，FTD 只缩放仓位不当开仓闸；脉搏与情绪分取 min 不相乘；`plan_entry` 必须传 sym。
17. **早盘不开仓 = T+1 不对称的必然**；三客观闸不满≥2条等 14:30；早盘涨停不可执行（能买到的三档全负）。
18. **自动计划 target = 日线结构阻力非涨停价**；今日未收盘 bar 必须排除。
19. **亏损即斩断（最高优先，覆盖一切冲突）**：跌破成本=做错；浮亏+走坏⇒当下市价斩；禁摊薄/躺平/当日买回/开脱句式。
20. **大盘股筹码只看行为方向，不套 SCR 集中度**（中芯天然「发散」是盘子属性非分歧）。
21. **普涨日/连涨2日不追**，等缩量回踩；该结论只在弱势震荡月成立，代价 38% 踏空。
22. **黑历史一律拉黑**：ST(含摘帽)/立案/处罚/造假/重整/留置，一律不豁免；当前 ST 不重复入册。
23. **复盘【六】银行=观察层不下单**：sz399986、绝对量能分位（禁量比）；不得否决买点。
24. **复盘【七】证券点火=观察层不下单**：sz399975、一根大阳≠点火、禁「银行跌+券商涨」硬条件。
25. **卖出票进倒T回补池**（与 reclaim_watch 反向），三定时跑，只提醒不下单。
26. **均线生命周期=方向主闸**：日线50/150/200+周线10/30/40 **双确认阶段2**才放行；1/3 观望、4 空仓；**不设持仓豁免**；已并成 `entry_gate` 第三条必要条件；取数只在 CLI 层（`fetch=False` 默认不联网）。
27. **预研池必须一直盯，启动首日当天跟**（老罗 2026-12-03 固化）：不等确认、不等回踩、不拖到进 L1；
   位置判据用「启动前一日收盘」不用启动日冲高价；止损＝启动日大阳实体中点；
   **P4 破例但仓位减半**（不缺席，用仓位控风险）。细则 `research-to-launch`。
28. **强势龙头票 R 计算三件套（2026-12-03 代码化，`--strong` 默认关）**：老罗「CRWD/PANW/NET
   追着买有肉吃，不是买垃圾股」。病根=R 算法把强势票系统性算成不能买（静态止损撑大分母 /
   海阔天空 target=None 被自相矛盾否决 / 5股试错套标准仓 1.5 门槛）。改法：① dynamic_structure
   止损上移收紧 ②海阔天空免目标闸+R闸走移动止损 ③小仓 R 门槛 1.5→0.8（TRIAL_RR）。
   **硬前提**：强势结构+硬止损在位，弱票仍 1.5 闸。默认关⇒震荡市 R 框架否决权不变。
29. **第9种=选股模式「下跌趋势转上升趋势」（2026-12-04）**：**非战法、不动 rule123**；
   触发＝昨日 P3/P4 → 今日首次进 P1/P2（`just_entered`，连续在档只报第一天）。
   **两条硬闸＝威科夫+双均线，短多 `ma_bull_align` 豁免均线**（不豁免威科夫）。
   用法 `python screener/scr_sweep.py --lifecycle-entry`。细则 `buy-modes`。
30. **RS 全局降为排序参考、不作硬闸（2026-12-04 老罗定）**：覆盖旧「RS 是必要条件」。
   三层同口径——① 扫描层 `scr_sweep` `rs_hard=False` ② 单票报告 `report_render.build_entry_gate`
   传 `rs_hard=False` ③ `battle_analyze` RS deny **不再清 odds_recommend**（只标 note+`rs_back_row`）。
   RS 后排交给排序器 `gen_pass_list.rs_tier_of()` 排先后（龙头>前列>中位>后排），不一票否决。
   ⚑ 虎口夺食 `sector_risk=avoid` 是另一条独立 veto、仍有效；威科夫派发+均线 P3/P4 仍是硬闸。
   `judge()` 默认 `rs_hard=True` 只为旧单测/回测兼容，生产链一律显式 False。
31. **买点归因与标的对位（2026-12-25 老罗定）**：真信什么就买该环节**自身领涨**的直接受益票，禁拿「多概念叠加、本身弱、纯量化跟随波动」的泛受益票表达强信念。
   三问：信哪个催化/环节 → 直接受益还是情绪外溢 → 近 3~5 日涨幅/量比/关键均线是否自身领涨（量比<2、缩量跟涨、不破 MA50 = 弱跟随，只观察不建仓）。
   案例：信机器人电池→蔚蓝锂芯 002245(+5.25%/16.29亿/P2)，信固态→纯固态设备/电解质(尚水智能301513 12-15 +20%涨停/量比1.92×、宏工+14.77%/3.52×、先惠+8.36%/2.71×)；盟固利 301487(+1.86%/缩量/量比1.47×/P3)属弱跟随。选票挑「之前就猛」的一马当先票，不捡没动的跟随票（这条仅选票层强度优先，不授权追高/放宽开仓闸）。基本面「正宗通用材料」与交易「对位强票」分开判。细则 `thesis-instrument-fit`。
32. **低吸位置 = 开盘下探带 + 上升趋势回测（2026-12-25 老罗定，工具 `gates/dip_buy.py`，单测 `tests/test_dip_buy.py`）**：**低吸折价锚 = 从开盘价开始的下探幅度 `(O−L)/O`，与 MA5 无关**（撤回「破MA5幅度」「MA5临界价−2%」）；**分位数 P ≠ 成交概率**：挂 O×(1−d%) 的成交率 = 开盘下探≥d% 的交易日占比（P50→50%/P75→25%/P90→10%）。**回测口径**：前一日收盘双均线 P1/P2（或仅 P1）判上升趋势 ⇒ 无前视；L≤buy 成交；买入到收盘 ret<−1% 失败、ret≥−1% 成功。实测 600801 最佳开盘−2.0%(成功率84.1%/P1口径87.0%，成交率33~35%)、603127 最佳−2.5%(80.2%/P1口径77.1%，成交率43~45%)。止损放开盘下探 P90/max 之外、只认收盘则注明盘中不认。细则 `execution-discipline`。

33. **主引擎买入档位接入回测（2026-12-25 老罗定，代码 `battle_analyze.py` + `report_render.py` + `gates/dip_buy.py`）**：推荐买入档位不许「无回测数据、可执行性差」。`dip_backtest_of()` 桥接上升趋势回测（fail-closed）；`attach_dip_bt()` 给 `odds` 全矩阵每档附 `dip_bt`（成交率/成功率/均值/最差/样本区间）；`_pick_recommend_cn` 打分 `r1×ar` → `r1×ar×win_rate/100`（无回测回退旧口径）；顶层输出 `dip_backtest` + `dip_plan`（默认次日开盘价 −1.5% 买一半、−2.0% 稳住再买一半，基准=当日开盘价、非昨收/非MA5）；HTML 首屏 KPI 与模式行均显示回测证据（wait 态同样可见）。单测 `tests/test_dip_bt_engine.py`。细则 `execution-discipline`。

34. **收盘全链路不筛筹码面（2026-12-30 老罗定）**：② `scr_sweep.py` 焊死 `--no-chip`，只跑开仓闸门（威科夫+双均线），不再输出/解读 `scr.state/allow_new/scr90/main_cost`；回复禁写「筹码状态」「离主成本%」、禁单列筹码否票。代价＝`main_cost` 缺失 ⇒ `filters.py` 高位闸返回「待核」不出局，高位由 R≥1.5 + 买区闸 + 板块 L1/L2 承担。细则 `pool-and-reports` §G。

35. **完全走 Martin Luk 交易风格（2026-12-30 老罗定，全局）**：回踩日线 EMA9 → 15m K 收盘站回 EMA9 → **entry = 突破该根 15m 收回 K 的高点，stop = 该根 15m 收回 K 的最低点**，不回退日线收当 entry、不放到更早回踩低点；配套 `EMA21<EMA50` 不作否决（仅降级提示），`EMA9≥EMA21` 且收>EMA50 仍硬闸。主引擎 `battle_analyze.py` pullback 分支已按美股交易日切片接入 15m（降级链 Yahoo→雪球→东财，全败 fail-closed）。细则 `chase-vs-pullback` §五。

## 记忆维护

- 新事实先写进对应 `topics/*.md`，本文件**只加索引行**。
- 单文件 ≤6KB（超了继续拆到 topics）。原文完整版备份在 `MEMORY.full.bak.md`。
