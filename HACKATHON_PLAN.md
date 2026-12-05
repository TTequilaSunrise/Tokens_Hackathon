# LogicArb — 4 小时双人极限冲刺作战框架

> **One-Line Pitch**
> *"Prediction markets price individual events, but often overlook the logical relationships between them. We don't ask AI to predict the future — we ask AI to identify when the market contradicts itself."*

> **4 小时铁律（保完赛、拿高分）**：砍掉一切重型基建（不装独立向量库、不写复杂用户登录、不上真实链上签名），**100% 精力砸在「逻辑图推导 + 对抗性条款找反例 + Z3/LP 保底收益数学证明 + 三级受控权限终端」**。前后端在第 1 分钟锁死 JSON 契约，前 150 分钟零阻塞并行开发。

---

## 1. 系统核心闭环与分工边界

```mermaid
flowchart LR
    A["Polymarket API<br/>(Gamma + CLOB Orderbook)"] --> B["Stage 1: Lightweight Retrieval<br/>(Event/Tag Grouping + Cosine Top-K)"]
    B --> C["Discovery Agent (LLM)<br/>提取蕴含/互斥/时间嵌套关系"]
    C --> D["Adversarial Verifier (LLM)<br/>审结算条款 · 找反例拆台"]
    D --> E["Logic Graph + Z3 Solver<br/>传递闭包推导 & 枚举可行世界状态"]
    E --> F["Arbitrage LP (scipy.linprog)<br/>计入盘口深度与费用 · 求最大保底净利 t*"]
    F --> G["Graduated Authority Gate<br/>Auto-Execute / Human-Approve / Reject"]
```

| 角色 | 核心职责 | 交付物 |
| :--- | :--- | :--- |
| **队友 A（后端 · 算法优化与 Agent 引擎）** | Polymarket 实时拉取、LLM 双 Agent（发现 + 对抗反驳）、`Z3` 状态枚举 + 传递闭包、`scipy.optimize.linprog` 套利求解、风险与三级权限判定 | `backend/`（FastAPI 3 个接口 + 核心求解器 + 黄金测试集） |
| **队友 B（前端 · 交互终端与 Pitch 叙事）** | 暗黑量化风 React 面板、Event Knowledge Graph 逻辑图谱、红蓝对抗条款审计卡、世界状态收益矩阵表 & 交互式套利计算器、路演展示与录屏 | `frontend/`（Vite + React + Tailwind）+ `README.md` + 3 分钟演示流 |

---

## 2. 4 小时减法清单（Must-Have vs. Must-Cut）

- **用 `numpy` 内存余弦相似度替代重型 FAISS 部署**：Polymarket 当前活跃重点事件只需拉取 100–300 个高流动性盘口，按 `event_slug` / `tag` 预分桶后用轻量 Embedding 算 Top-K，15 行代码搞定，省下 40 分钟环境排错。
- **聚焦最出彩的 4 类套利**：① **蕴含倒挂**（$B \Rightarrow A$ 但 $P(B) > P(A)$）、② **时间嵌套**（Q1 <= Q2 <= Q4，最易扫出真实盘口）、③ **互斥超买**（$P(A)+P(B) > 1$）、④ **传递闭包隐藏套利**（LLM 发现 $A \Rightarrow B$ 和 $B \Rightarrow C$，图算法自动推导出跨盘口 $A \Rightarrow C$ 套利）。
- **Live + Curated 双模兜底**：
  - **Live Scanner**：连真实 Polymarket Gamma & CLOB API 扫实时行情（万一下午演示瞬间全市场有效定价无套利，也能如实展示 `NO TRADE (t* = $0.00)` 的严谨性）；
  - **Scenario Stress Suite（演示杀手锏）**：内置 3 个基于真实机制构造的典型场景（见第 6 节），保证现场 100% 演示出**「自动锁利」、「薄盘口/Leg Risk 人工审批」和「条款反例熔断拦截」**完整三幕剧。

---

## 3. 核心数学与逻辑模块速写（队友 A 直接照此实现）

### 3.1 Z3 逻辑图传递闭包与可行世界状态生成
设涉及 $n$ 个二元事件 $E_1, \dots, E_n \in \{0, 1\}$（MVP 控制每个连通子图 $n \le 6$，最多 $2^6=64$ 个状态，毫秒级枚举）：
1. 将通过验证的关系注入 `z3.Solver()`：
   - `B_IMPLIES_A` -> `Implies(B, A)`
   - `MUTUALLY_EXCLUSIVE` -> `Not(And(A, B))`
   - `EQUIVALENT` -> `A == B`
   - `COLLECTIVELY_EXHAUSTIVE` -> `Or(A, B)`
2. 用 Z3 检验图自身是否逻辑自洽，并枚举全部满足约束的可行世界状态矩阵 $S \in \{0, 1\}^{M \times n}$（每一行 $j$ 是一个合法的世界状态，剔除如 `(A=False, B=True)` 的不可能状态）。

### 3.2 计入订单簿摩擦的线性规划（`scipy.optimize.linprog`）
对每个事件 $k$，合约池包含买入 `YES`（记为合约 $2k-1$）和买入 `NO`（记为合约 $2k$），共 $2n$ 个可买方向：
- $p_i$：从 CLOB Orderbook 读取的真实可成交卖方均价（Effective Ask Price）加上单边交易成本 $c$；
- $L_i$：当前卖一/前两档深度可提供的最大张数（Liquidity Cap）；
- $s_{ji} \in \{0, 1\}$：在世界状态 $j$ 下第 $i$ 个合约的到期赔付。

求解最大保底净收益 $t^*$（转为 `linprog` 标准最小化 $\min -t$）：

$$
\begin{aligned}
\max_{x, t} \quad & t \\
\text{s.t.} \quad & \sum_{i=1}^{2n} (s_{ji} - p_i) x_i \ge t, \quad \forall j \in \{1, \dots, M\} \\
& \sum_{i=1}^{2n} p_i x_i \le B \\
& 0 \le x_i \le L_i, \quad \forall i
\end{aligned}
$$

### 3.3 对抗验证与三级受控执行权限（Trust Engine）

| 风险等级 | 触发条件（确定性规则） | 系统动作 |
| :--- | :--- | :--- |
| **LOW RISK (`AUTO_EXECUTE`)** | `Verification Agent` 未找到条款反例（`compatible=true`） **且** $t^* > \$1.00$ **且** 盘口深度充足、腿数 <= 2（低 Leg Risk） | **无需人工审批**，自动写入模拟成交账本（Paper Fill）并记录不可篡改审计快照 |
| **MEDIUM RISK (`HUMAN_APPROVAL`)** | $t^* > 0$，但组合腿数 >= 3（存在部分成交 Leg Risk）、或盘口深度受限被截断（$\exists i, x_i = L_i$）、或条款存在轻微模糊表述 | **挂起订单**，前端高亮风险提示卡，等待人类点击 Approve / Reject |
| **HIGH RISK (`REJECTED`)** | `Adversarial Verifier` 抓出结算细则反例（时区/数据源/取消条款不一致），或计入摩擦后 $t^* \le 0$ | **物理熔断拒单（NO TRADE）**，展示反例证明或负收益拆解 |

---

## 4. 前后端零阻塞接口契约（第 0 分钟对齐！）

### `GET /api/opportunities`（返回扫描出的逻辑子图与套利决策列表）
```json
{
  "opportunities": [
    {
      "cluster_id": "fed_dec_cuts",
      "title": "Fed December Rate Cut Thresholds",
      "mode": "live_or_curated",
      "markets": [
        {
          "id": "mkt_a",
          "question": "Fed cuts rates by at least 25bps in Dec?",
          "yes_ask": 0.40,
          "no_ask": 0.62,
          "yes_liquidity": 850.0,
          "no_liquidity": 900.0,
          "resolution_source": "Federal Reserve FOMC Statement",
          "end_date": "2026-12-18T19:00:00Z",
          "rules_excerpt": "Resolves YES if the target federal funds rate is lowered by >= 25 bps..."
        },
        {
          "id": "mkt_b",
          "question": "Fed cuts rates by at least 50bps in Dec?",
          "yes_ask": 0.56,
          "no_ask": 0.45,
          "yes_liquidity": 500.0,
          "no_liquidity": 620.0,
          "rules_excerpt": "Resolves YES if the target federal funds rate is lowered by >= 50 bps..."
        }
      ],
      "edges": [
        {
          "source": "mkt_b",
          "target": "mkt_a",
          "relation": "IMPLIES",
          "inferred_by": "LLM_DISCOVERY",
          "confidence": 0.99,
          "reasoning": "A >=50bps cut strictly satisfies a >=25bps cut."
        }
      ],
      "verification": {
        "passed": true,
        "resolution_rules_compatible": true,
        "checked_dimensions": ["Oracle Source", "Cutoff Timezone", "Edge-case Cancellation", "Threshold Definition"],
        "counterexample": null,
        "verifier_notes": "Both markets reference the exact same Dec FOMC statement and basis-point definition."
      },
      "optimization": {
        "budget": 100.0,
        "fee_per_leg": 0.01,
        "guaranteed_min_profit": 15.29,
        "roi_pct": 15.29,
        "total_cost": 100.0,
        "legs": [
          { "market_id": "mkt_a", "side": "BUY_YES", "price": 0.40, "shares": 117.65, "cost": 47.06 },
          { "market_id": "mkt_b", "side": "BUY_NO", "price": 0.45, "shares": 117.65, "cost": 52.94 }
        ],
        "world_states": [
          { "state": { "mkt_a": true, "mkt_b": true }, "feasible": true, "payout": 117.65, "net_profit": 15.29 },
          { "state": { "mkt_a": true, "mkt_b": false }, "feasible": true, "payout": 235.30, "net_profit": 132.94 },
          { "state": { "mkt_a": false, "mkt_b": false }, "feasible": true, "payout": 117.65, "net_profit": 15.29 },
          { "state": { "mkt_a": false, "mkt_b": true }, "feasible": false, "payout": 0.0, "net_profit": null }
        ]
      },
      "authority": {
        "risk_tier": "LOW",
        "decision": "AUTO_EXECUTE",
        "reason": "Verified strict implication, positive worst-case profit after 1c fee, sufficient CLOB depth."
      }
    }
  ]
}
```

### `POST /api/calculator`（交互式套利与反例沙盒重算接口）
- **请求**：传入自定义或微调后的 `yes_ask` / `no_ask`、`fee`、`budget`、逻辑关系以及可选修改后的 `rules_excerpt`。
- **响应**：实时重跑 Adversarial Verifier（若修改了条款）+ Z3 + `linprog`，返回更新后的 `optimization` 与 `authority` 对象，支撑现场评委互动。

---

## 5. 精确到 30 分钟的 240 分钟倒计时作战表

| 时间段 | 队友 A（Backend · Agent + Z3 + LP） | 队友 B（Frontend · UI + Graph + Pitch） | 阶段检查点 |
| :--- | :--- | :--- | :--- |
| **0:00 – 0:20** *(20m)* | 初始化 `backend/`，安装 `fastapi uvicorn httpx z3-solver scipy google-genai pydantic`；跑通 Polymarket Gamma & CLOB 拉单脚本 | 初始化 `frontend/`（Vite + React + Tailwind + Lucide Icons）；放入第 4 节 `mockData.ts` 搭好整体三栏骨架 | 仓库推上首版骨架，接口字段锁死 |
| **0:20 – 1:10** *(50m)* | 写完最核心的确定性引擎：`logic_graph.py`（Z3 传递闭包 + 世界状态枚举）与 `optimizer.py`（`scipy.linprog` 最大保底利润 + 流动性约束 $L_i$） | 完成核心左中右视图：① 左侧套利机会流 & 风险等级徽章；② 中间 **Event Logic Graph**（节点连线，区分 LLM 发现边 vs 传递推导虚线边） | 后端纯数学求解器跑通单测；前端主屏成型 |
| **1:10 – 2:00** *(50m)* | 编写 `agents.py`：接入 Gemini Structured Output 实现 **Discovery Agent** 与 **Adversarial Verification Agent**（专找时区/数据源/取消条款反例） | 完成右侧硬核证明面板：③ **World-State Payoff 矩阵表**（高亮 `Logical Impossible` 行与最低利润下界）+ **Discovery vs Verifier 对抗审计卡片** | LLM 结构化输出稳定返回 JSON；前端证明面板就绪 |
| **2:00 – 2:40** *(40m)* | 组装三级权限引擎 `risk_engine.py` + Paper Trading 内存审计账本；暴露 `/api/opportunities`、`/api/scan-live`、`/api/calculator` | 完成底部/弹窗 **交互式套利计算器**（滑块调价格/手续费/预算，实时看 `AUTO_EXECUTE` <-> `NO TRADE` 翻转）与 Paper Trading 成交日志栏 | 前后端各自独立闭环 |
| **2:40 – 3:15** *(35m)* | **全栈联调**！准备 **3 个黄金预设战例 + 1 键实时扫描 Polymarket**：确保断网/API 限流时缓存秒回，绝不白屏 | 对接真实后端 API，打磨红绿配色、数字跳动与加载动画；测试评委现场改价格/改条款的丝滑度 | 全流程端到端跑通 |
| **3:15 – 4:00** *(45m)* | **Code Freeze（冻结新功能）**！清理敏感 Key，核对数学公式无负号/精度 Bug，配合测试边界值 | 写好 `README.md`（架构图 + 数学模型 + 免责声明），录 **90 秒一镜到底备份视频**，串词排练 3 分钟路演 | 准时提交 GitHub & 比赛平台 |

---

## 6. 路演必胜“黄金三幕剧”测试集（内置进项目）

1. **幕一 · 隐藏传递套利自动成交（展示 Graph Transitive Closure + Bold to Act）**
   - 3 个时间嵌套市场（3 月 / 6 月 / 12 月前 IPO），LLM 识别相邻包含关系，图引擎自动推导出跨期约束，Z3 枚举合法状态，`linprog` 扣除盘口滑点后解出保底 `+9.4%` 净收益，Verifier 核验条款全绿 -> **`LOW RISK: AUTO_EXECUTE`** 自动锁单。
2. **幕二 · 致命“伪套利”被对抗 Agent 救下（展示 Adversarial Verification + Safe to Trust）**
   - 两个看似满足蕴含关系的跨市场事件，表面毛利高达 **`+18.5%`**；但 `Adversarial Verifier` 标红指出市场 A 含“宣布即算”，市场 B 要求“监管正式交割”，构造出 `(A=False, B=True)` 的边缘反例 -> 瞬间触发 **`HIGH RISK: REJECTED`**，避免本金亏损。
3. **幕三 · 交互式计算器 & 摩擦拦截（展示 Execution Friction & Leg Risk）**
   - 现场拉动滑块将卖一价格调高 4c 或调低挂单厚度 $L_i$，评委亲眼看到保底利润 $t^*$ 从正转负，Agent 决策毫秒级从 `AUTO_EXECUTE` 切为 `HUMAN_APPROVAL` 再切为 `NO TRADE`。
