# eprj3-enclosure

面向嘉立创 EDA 专业版（`.eprj3` / `.epro2`）的 **参数化 3D 外壳自动生成器、交互式 3D 数字装配预览、FDM 可制造性（DFM）纯数字体检与 Keepout 禁布区回写工具**（附轻量 stdio MCP Server）。

> **活动话题**：`#嘉立创EDA AI生态热身赛`（工具生态赛道）
>
> **验证口径声明**：本项目全部几何、装配与可打印性检查均为**纯数字验证**（STL 水密/流形、外形尺寸误差、B-Rep 3D 布尔干涉、FDM 壁厚/桥接/体积数字估算），**未进行实物 3D 打印测试**。

---

## 一、与嘉立创现有 3D 外壳方案的区别（原生 `TPcbShell` 与官方扩展）

嘉立创 EDA 专业版生态已有两类官方外壳能力：
1. **原生 3D 外壳功能（`TPcbShell`）**：磁盘格式包含 `TPcbShell`、`TPcbBoss`、`TPcbShellEntity`，扩展 API 提供 `PCB_ManufactureData.get3DShellFile` 导出 STL/STEP/OBJ 及下单入口；经核对 `JLCEDA Pro 4.1.140` 官方扩展 API（`lceda-pro doc api --search Shell`），该接口**仅开放导出与下单，无编程创建/修改壳体的 API**。
2. **官方独立扩展 [`easyeda/eext-pcb-enclosure-generator`](https://github.com/easyeda/eext-pcb-enclosure-generator)**：编辑器内 UI 插件，基于 `Replicad` + `Open CASCADE` 与 `Three.js`，读取当前 PCB/STEP 并借助外部视觉大模型 API 对话生成/调整 3D 外壳并导出 STEP/STL ZIP。

`eprj3-enclosure` 与官方扩展是**互补而非替代关系**：
- **官方扩展 `eext-pcb-enclosure-generator` 强在**：直接读取真实 3D STEP 装配体，实体几何干涉精度更高，且能借助视觉 AI 对话微调卡扣、异形外观等复杂结构。
- **`eprj3-enclosure` 强在**：走纯确定性工程自动化路线，完全脱离 GUI 与大模型 API Key 依赖，支持离线批处理、MCP「诊断 → 补丁 → 1 轮自动收敛」闭环、真网格 FDM DFM 体检与自动修复、无孔板压筋/台阶分层 Keepout 幂等回写，并支持**可选 `--pcb-step <file>` 真实 STEP 高度反哺与真曲面 B-Rep 干涉校验**；**明确取舍与边界**是当前版本聚焦矩形/圆角矩形板框（默认无 STEP 时器件高度与 3D 干涉为包络盒近似，传入 `--pcb-step` 即可升级为真曲面 B-Rep 校验）。

| 维度 | 嘉立创原生 3D 外壳（`TPcbShell`） | 官方扩展 `eext-pcb-enclosure-generator` | `eprj3-enclosure`（本工具） |
| --- | --- | --- | --- |
| **运行形态** | 编辑器内原生图形工具 | 编辑器内交互式 UI 插件 | **独立离线 CLI + 同名 stdio MCP Server** |
| **生成方式与外部依赖** | 人工手绘轮廓、手动设定壳高与开槽 | 读取 PCB / 真实 STEP 装配体，可借助视觉大模型 API 对话微调卡扣与外形，或面板手动调参 | **纯确定性几何解析 + CadQuery 参数化生成**，零大模型 API Key 依赖、可完全离线批处理 |
| **适用板形与几何精度** | 支持编辑器内手绘外形 | 吃真实 3D STEP 模型，异形结构与实体干涉更精细 | 矩形/圆角矩形板；默认零 STEP 离线包络校验，**可选 `--pcb-step` 自动反填器件高度并执行真曲面 B-Rep 干涉比对** |
| **编程 / Agent 自动化** | 扩展 API 仅开放导出/下单（`get3DShellFile`），无编程建壳 API | 面向编辑器 UI 交互，未提供独立 CLI / MCP 接口 | 双层解耦（`board_geometry.json`）+ `suggested_config_patch` + `plan_enclosure_fixes` MCP 工具，Agent 可在 1–2 轮内自动收敛 |
| **器件高度与估算透明性** | 依赖已绑定 3D 模型或人工填写 | 依赖导出的 STEP 装配体或视觉模型识别 | 离线三层高度溯源 + 可选 `--pcb-step` 实测反填；缺省强制标记 `estimated_needs_confirmation: true` 且附待填模板 |
| **数字核验与预检** | 编辑器内 3D 预览目测 | 插件内 Three.js 预览与干涉标红 | **B-Rep 3D 干涉报告** + **`trimesh` 真实网格 >45° 悬垂分析（正放 vs 倒扣 180°）** + **20% 填充耗材近似** + DFM 自动修复 + 离线 `preview_3d.html`（含倒扣摆放与修复高亮） |
| **无孔板固定与紧固件预设** | 人工手画卡扣或螺柱 | 支持对话微调卡扣 | 有孔板内置 `M2`/`M2.5`/`M3` 沉头与热熔螺母预设；无孔板自动启用 **板边限位台阶 + 上盖压筋 + 避让接口的外周卡扣（`snap_ledge`）** |
| **PCB 机械约束回写（ECO）** | 需人工手画禁布区 | 专注外壳导出（STEP/STL ZIP），不向 PCB 回写 Keepout | 通过官方 `PCB_PrimitiveRegion.create` API 将螺柱、**无孔板压筋（Top 层 1）/限位台阶（Bottom 层 2）**与内壁避让区幂等回写至 `.eprj3` 副本并重开核对 |

---

## 二、架构设计（双层解耦 + 可选 CLI 回写 + MCP）

```text
  .eprj3 / .epro2 / .epcb2
            │
            ▼  [1. 离线解析层: eprj3-enclosure parse] (纯 Python，无需启动 EDA)
   board_geometry.json   ◄── 标准解耦契约（仅含几何、安装孔、接口、高度来源）
            │
            ├──► [2. 参数化生成与数字验证层: eprj3-enclosure generate] (CadQuery + trimesh)
            │        ├── bottom_shell.stl / bottom_shell.step
            │        ├── top_shell.stl    / top_shell.step
            │        ├── assembly_report.json / assembly_report.md (含 printability_check)
            │        ├── preview_3d.html (单文件离线交互式 3D 装配预览，支持爆炸视图与图层开关)
            │        └── preview.png
            │
            └──► [3. 可选回写层: eprj3-enclosure writeback] (JLCEDA Pro headless CLI)
                     └── 安全复制 .eprj3 副本 → 写入/幂等替换螺柱与内壁 Keepout → 保存并重开核对
```

---

## 三、目标验收表（全部为纯数字验证）

| 功能 | 验证命令 | 实测状态（纯数字验证） |
| --- | --- | --- |
| 离线解析 `.eprj3`/`.epro2`（矩形与圆角矩形） | `pytest -v tests/test_parser.py` | **通过**（准确提取板框、圆角半径、叠层厚度双单位兼容、安装孔、电池座/电解电容/板边拨动开关与接口朝向，过滤非安装孔器件下方镀铜孔） |
| 非矩形板框明确拒绝报错 | `eprj3-enclosure run -i fixtures/non_rect_lshape -o out/case3` | **通过**（退出码 `2`，输出结构化 `UnsupportedBoardError`，拒绝硬做异形壳） |
| 参数化上下壳 + B-Rep 3D 包络干涉检查 | `pytest -v tests/test_generator.py` | **通过**（双壳水密 `True`、法向一致 `True`、外形误差 `0.0000 mm`、B-Rep 干涉 `0.0 mm³`，报告显式列出已检查与跳过器件数） |
| 无安装孔固定结构与紧固件预设 | `pytest -v tests/test_retention_and_presets.py` | **通过**（无孔板如 `CH32H417` 自动启用 `snap_ledge`：4 角限位台阶 + 智能避障压筋 + 避开接口墙的外周卡扣；有孔板验证 6 组 `M2`/`M2.5`/`M3` 沉头与热熔螺母预设，干涉全 `0.0 mm³`） |
| 器件高度估算标记 + 排针顶部开槽提示 | `eprj3-enclosure generate -i fixtures/derived/ch32h417_board_geometry.json -c configs/ch32h417_header_slots.json -o out/c1_slot` | **通过**（估算项全部标记 `estimated_needs_confirmation: true`；`CH32H417` 开槽后总高由 `19.0862 mm` 降至 `15.5862 mm`） |
| 单文件离线交互式 3D 预览页 `preview_3d.html` | `pytest -v tests/test_preview_3d.py` | **通过**（纯 Canvas 3D + 内嵌 JSON，零外网/CDN、零 `file://` CORS 报错，支持 7 图层开关、Z 轴爆炸滑杆、**一键倒扣打印摆放**及 **DFM 修复/压筋高亮**） |
| 真网格 FDM DFM 体检与自动修复 | `pytest -v tests/test_printability.py tests/test_dfm_autorepair.py` | **通过**（`trimesh` 实算 >45° 悬垂面积占比，`CH32H417` 上壳正放 `24.11%` → 倒扣 180° 降至 `0.60%` 降幅 `97.5%`；并列给出 100% 实心上限与 2 圈壁厚 + 20% 填充切片近似；支持桥接降级 U 形槽、插头避让沉槽、薄壁自动加厚） |
| 可选 `--pcb-step` 真实 STEP 高度反哺与真曲面干涉 | `pytest -v tests/test_step_verification.py` | **通过**（自动对齐 STEP 基板、测量子实体 Z 高度反填 `height_overrides_mm` 并消除估算警告，Open CASCADE 真曲面 B-Rep 干涉校验精准拦截碰撞实体） |
| 多形态开发板回归基准与离线 CI | `pytest -v tests/test_regression_boards.py` + `.github/workflows/ci.yml` | **通过**（覆盖双面贴片传感器板、立式电解电容/CR2032 电池座板、板边侧推拨动开关无孔板 3 套 MIT 回归基准，GitHub Actions 纯离线自动验证） |
| 无外网纯离线复现 | `pytest -v` | **通过**（移除 `fixtures/downloaded/` 后全部 36 项测试与核心案例均可纯离线跑通） |
| Keepout 幂等逻辑单元测试（含无孔板分层回写） | `pytest -v tests/test_writeback_eco.py` | **通过**（`monkeypatch` 模拟有孔板与无孔板两轮 ECO 改版，验证螺柱、**Bottom 层 2 限位台阶**与 **Top 层 1 压筋** `NO_COMPONENTS` Keepout 清单 `staleIds` 幂等替换） |
| CLI Keepout 动态改版（本地实机 `lceda-pro` 验证） | `eprj3-enclosure writeback ...`（见案例 2 两轮 ECO 命令） | **通过**（本地实机 `JLCEDA Pro 4.1.140` 两轮回写实测：旧 4 个 ID 全部替换为新 4 个、`staleRemaining: []`、残余会话 `0`；脱敏实测 JSON 见 [eco_writeback_roundtrip_sample.json](docs/examples/eco_writeback_roundtrip_sample.json)） |
| 轻量 stdio MCP Server（自动收敛闭环） | `pytest -v tests/test_cli_and_mcp.py` + `eprj3-enclosure mcp` 握手 | **通过**（暴露 5 个确定性工具含 `plan_enclosure_fixes`，报告内嵌 `suggested_config_patch`，薄壁+封闭桥接缺陷 1 轮自动收敛至零干涉/零 DFM 警告） |

---

## 四、范围界定与透明说明

- **第一版支持范围**：矩形与圆角矩形板框（`['R', ..., cornerRadius]` 与 `L`+`ARC`）、有孔板 6 组紧固件预设（`M2`/`M2.5`/`M3` 沉头与 `M2_heatset`/`M2.5_heatset`/`M3_heatset` 热熔螺母）、无孔板自动卡扣+限位台阶+压筋固定（`snap_ledge`）、板边接口（USB-C / USB / 连接器 / 侧推拨动开关）、顶/底面按键与 LED、电池座与立式电解电容、顶面直插排针（可选顶部开槽）、可选顶面散热孔。
- **明确不做**：不画原理图/PCB、不做电路 DFM/SPICE 仿真、不做异形多边形外壳、不做全流程硬件平台。
- **器件高度估算规则**：离线 `.epcb2` 不内嵌 3D 网格且 `3D Model Transform` 不含 Z 高度；工具按“器件明确属性 → 标准化 `3D Model Title`/封装命名（如 `-H0.6`、`-H11.5`）→ 封装类别默认值”提取，凡走默认值均在报告与 `preview_3d.html` 中醒目标记 **`estimated_needs_confirmation: true`**（红色器件包络），可通过 `height_overrides_mm` 逐器件覆写。
- **板厚单位双格式兼容（`LAYER_PHYS.thickness`）**：嘉立创官方 `TLayerPhys` Schema 定义 `thickness` 盘值为 `0.1 mm` 单位（`thickness / 10`），而实测部分历史/客户端导出的 `.epcb2`/`.epro2` 仍以 `mil` 写入（如 `FR4=59.449`、`1oz Cu=1.378`）。解析器自动识别两种口径并在 `board_geometry.json` 中记录 `thickness_unit_detected`（`0.1mm_schema` / `mil_legacy` / `default_fallback`），同时支持在配置中通过 `board_thickness_override_mm` 显式覆写。
- **FDM DFM 体检与自动修复（`printability_check` & `dfm_auto_repairs`）**：基于几何模型与水密 STL 网格的纯数字估算（默认 `0.4 mm` 喷嘴，壁厚 `< 1.2 mm` 报警，可配置 `dfm_auto_thicken_walls=true` 自动加厚；`trimesh` 按真实三角面法向实算 >45° 悬垂面积占比并对比正放 vs 上壳倒扣 180°；超过 `dfm_bridge_warn_mm` 的封闭侧窗自动降级为分型面 U 形开口槽；连接器外壁默认增加插头避让沉槽；耗材并列输出 **100% 实心上限** 与 **2 圈外壁 + 20% 填充切片近似**）。

---

## 五、安装

需要 Python 3.10+：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[all]"
```

仅使用纯离线解析层时可执行 `pip install -e .`。可选环境变量（无硬编码路径）：
- `LCEDA_CLI_BIN`：嘉立创 EDA 专业版 CLI 可执行文件（默认 `lceda-pro`）
- `DISPLAY`：Linux 虚拟显示环境变量（按宿主环境传入）

---

## 六、可运行测试案例（明确区分“纯离线快速复现”与“拉取原工程完整复现”）

### 模式 A：纯离线快速复现（无需外网 / GitHub，评委可直接一键验收）

即使完全无法访问 GitHub（不运行 `fetch_fixtures.py`），仅凭仓库内建 MIT 夹具与 `fixtures/derived/` 几何快照即可跑通全部自动化测试与 3 个验收案例：

```bash
# 0) 一键运行全部 36 项自动化测试（含多形态板回归、MCP 收敛闭环与可选 STEP 校验，纯离线）
pytest -v

# 案例 1（纯离线）：CH32H417 200MHz 逻辑分析仪（默认闭合 vs 排针开槽对比）
eprj3-enclosure generate -i fixtures/derived/ch32h417_board_geometry.json -o out/case1_offline_closed
eprj3-enclosure generate -i fixtures/derived/ch32h417_board_geometry.json -c configs/ch32h417_header_slots.json -o out/case1_offline_slotted

# 案例 2（纯离线）：官方 eprj3-example 几何快照 + 自建 MIT 圆角矩形基准板完整 .eprj3 -> STL/STEP
eprj3-enclosure generate -i fixtures/derived/eprj3_example_board_geometry.json -o out/case2_offline_example
eprj3-enclosure run -i fixtures/rounded_rect_m3 -o out/case2_offline_rounded_m3

# 案例 3（纯离线）：L 型非矩形板框报错验证（预期退出码 2）
eprj3-enclosure run -i fixtures/non_rect_lshape -o out/case3_non_rect ; echo "Exit code: $?"
```

每个成功案例均会在输出目录生成 `bottom_shell.stl/.step`、`top_shell.stl/.step`、`assembly_report.json/.md`、`preview.png` 以及**可直接用浏览器双击离线打开的交互式 3D 预览页 `preview_3d.html`**。

---

### 模式 B：拉取第三方开源原工程完整复现（需可访问 GitHub，附 SHA-256 校验）

为尊重第三方原工程授权，本仓库不直接打包再分发外部原文件，请先运行拉取校验脚本：

```bash
python3 scripts/fetch_fixtures.py
```

#### 案例 1（完整）：真实开源板 `CH32H417` 200MHz 逻辑分析仪
- **来源与授权**：[Calvariaa/CH32H417_Logic_Analyzer_Mini](https://github.com/Calvariaa/CH32H417_Logic_Analyzer_Mini)（GPL-3.0；源自立创开源硬件平台 [oshwhub.com/q2h2/project_bszkxrnf](https://oshwhub.com/q2h2/project_bszkxrnf)）

```bash
eprj3-enclosure run -i fixtures/downloaded/ch32h417/ch32h417_logic_analyzer.epro2 -o out/case1_full_closed
eprj3-enclosure generate -i out/case1_full_closed/board_geometry.json -c configs/ch32h417_header_slots.json -o out/case1_full_slotted
```

- **预期结果**：解析 `33.3756 × 33.3756 mm`（板厚 `1.5862 mm`）、90 器件（80 明确 / 10 估算），过滤 1 个非安装孔器件（`U1`）下方镀铜孔；因属无孔板，自动启用 `snap_ledge` 固定模式（4 角下壳限位台阶 + `left_edge`/`bottom_edge` 智能避障压筋 + 左右无接口墙外周卡扣），并为 `CN1`、`USB1` 添加外壁插头避让沉槽；闭合模式整壳高 `19.0862 mm`（`10040.31 mm³` / `12.45 g`），启用排针开槽降至 `15.5862 mm`（`8751.63 mm³` / `10.85 g`）；`printability_check` 精确标注 `CN1`（`27.81 mm`）与 `USB1`（`11.58 mm`）跨分型面 U 形开口在倒扣打印时无需桥接支撑；全 90 器件 B-Rep 干涉 `0.0 mm³`。

#### 案例 2（完整）：嘉立创官方 `.eprj3` 示例 + 动态改版（ECO）幂等 Keepout 回写
- **来源与授权**：[easyeda/easyeda-eprj3-format](https://github.com/easyeda/easyeda-eprj3-format)（官方文档示例，原仓库未附独立协议，故仅按需校验拉取）

```bash
# 1) 完整解析 + 生成
eprj3-enclosure run -i fixtures/downloaded/eprj3-example -o out/case2_full_example

# 2) （可选，需已安装 JLCEDA Pro >= 4.1.70）第 1 轮写入 Keepout（内缩 1.2 mm）
eprj3-enclosure writeback \
  -g out/case2_full_example/board_geometry.json \
  -p fixtures/downloaded/eprj3-example \
  -d out/case2_eco_copy

# 3) （ECO 改版验证）修改配置（内缩改为 2.0 mm）在同一副本目录重跑，验证旧图元被替换、不重复叠加
echo '{"wall_keepout_inset_mm": 2.0}' > out/eco_r2.json
eprj3-enclosure writeback \
  -g out/case2_full_example/board_geometry.json \
  -p fixtures/downloaded/eprj3-example \
  -d out/case2_eco_copy \
  -c out/eco_r2.json
```

- **预期结果**：无孔板自动启用 `snap_ledge`（4 角限位台阶 + 4 角压筋 + 左右卡扣），生成下壳 `[42.465, 28.876, 6.6] mm`、上壳 `[45.665, 28.876, 9.2] mm`（含外侧卡扣臂，装配总高 `12.6 mm`，总体积 `7522.91 mm³` / `9.33 g`），`digital_verification_pass: true`；第 1 轮 `writeback` 写入 4 个 Keepout 并重开核对 `4/4` 匹配；第 2 轮 ECO 重跑回报 `deletedStaleCount: 4`、`createdCount: 4`、`totalRegionsAfterReopen: 4`、`staleRemaining: []`、`roundtrip_pass: true`（旧 Keepout 干净替换，零重复叠加；完整脱敏实机输出见 [docs/examples/eco_writeback_roundtrip_sample.json](docs/examples/eco_writeback_roundtrip_sample.json)）。

#### 案例 3：非矩形板框报错处理（L 型板）
- **来源与授权**：自建 MIT 夹具 `fixtures/non_rect_lshape/`（6 顶点 L 型板，面积比 `0.75`）
- **预期结果**：退出码 `2`，`stderr` 输出：
  ```json
  {"ok": false, "error_type": "UnsupportedBoardError", "message": "Non-rectangular board outline detected (6 vertices, area ratio 0.75); v1 supports rectangular and rounded-rectangular boards only."}
  ```

---

### 视觉预览示例（自建 MIT 圆角矩形基准板 `fixtures/rounded_rect_m3/`）

静态视图预览（同时自动生成可 360° 交互拖拽与 Z 轴爆炸的单文件 `preview_3d.html`）：

![圆角矩形基准板外壳预览](docs/assets/preview_rounded_rect_m3.png)

---

## 七、轻量 MCP Server 接入（工具生态集成）

```json
{
  "mcpServers": {
    "eprj3-enclosure": {
      "command": "eprj3-enclosure",
      "args": ["mcp"],
      "env": {
        "LCEDA_CLI_BIN": "lceda-pro"
      }
    }
  }
}
```

提供 5 个确定性工具，支持「诊断 → 补丁 → 1 轮自动收敛」闭环：`parse_eprj3`、`generate_enclosure`（支持可选 `pcb_step_path`）、`plan_enclosure_fixes`、`writeback_keepouts`（含无孔板压筋/台阶分层 Keepout）、`get_default_config`。

---

## 八、授权声明

- 本仓库原创代码与自建夹具（`fixtures/non_rect_lshape/`、`fixtures/rounded_rect_m3/`、`fixtures/regression/`）采用 [MIT License](LICENSE)。
- 外部开源样本归原作者所有，未随仓库打包分发：`CH32H417_Logic_Analyzer_Mini`（作者 `Calvariaa` / 立创原工程 `q2h2`，GPL-3.0）；`easyeda-eprj3-format` 官方示例（EasyEDA 官方文档仓库）。
