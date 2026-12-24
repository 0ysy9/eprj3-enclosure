# eprj3-enclosure

面向嘉立創 EDA 專業版（`.eprj3` / `.epro2`）的 **參數化 3D 外殼自動生成器、數字裝配核驗引擎與 Keepout 禁布區回寫工具**（附輕量 stdio MCP Server）。

> **活動話題**：`#嘉立创EDA AI生态热身赛`（工具生態賽道）

---

## 一、解決什麼問題？與嘉立創原生 3D 外殼的區別

嘉立創 EDA 專業版**原生已提供 3D 外殼功能**（磁盤格式包含 `TPcbShell`、`TPcbBoss`、`TPcbShellEntity`，擴展 API 提供 `PCB_ManufactureData.get3DShellFile` 導出 STL/STEP/OBJ 及下單接口）。但實測核對 `JLCEDA Pro 4.1.140` 官方擴展 API（`lceda-pro doc api --search Shell`）可見：

| 維度 | 嘉立創 EDA 原生 3D 外殼（`TPcbShell`） | `eprj3-enclosure`（本工具） |
| --- | --- | --- |
| **外殼輪廓與高度設定** | 需人工在編輯器內手繪外殼輪廓、手動輸入外殼高度與開槽 | **自動推導**：純離線解析 `.eprj3`/`.epro2` 板框、板厚、安裝孔、接口器件與高度 |
| **編程 / AI 自動化接口** | 擴展 API **僅開放導出與下單**（`get3DShellFile` 等），**無編程創建/修改 `TPcbShell` 的 API** | 提供確定性 CLI 與輕量 MCP Server（`eprj3-enclosure`），支持腳本與 Agent 端到端調用 |
| **雙層解耦與可複現** | 綁定編輯器會話 | **解析層**（純 Python 離線）與 **生成層**（CadQuery）僅透過 `board_geometry.json` 解耦通信，無環境路徑硬編碼 |
| **器件高度透明度** | 依賴已綁定 3D 模型或手動輸入 | 嚴格標註高度來源；無明確高度時強制標記 `estimated_needs_confirmation: true`，支持逐器件覆寫 |
| **數字裝配核驗** | 3D 預覽目測 | 自動輸出 STL 水密/流形、外形尺寸誤差與 **B-Rep 3D 精確布爾干涉檢查**報告 |
| **PCB 機械約束回寫** | 需手動繪製禁布區 | 透過官方 `PCB_PrimitiveRegion.create` API 將螺柱底座與內壁避讓區作為 **Keepout 禁布區**安全回寫至 `.eprj3` 副本並重開核對 |

---

## 二、架構設計（雙層解耦 + 可選 CLI 回寫 + MCP）

```text
  .eprj3 / .epro2 / .epcb2
            │
            ▼  [1. 離線解析層: eprj3-enclosure parse] (純 Python，無需啟動 EDA)
   board_geometry.json   ◄── 標準解耦契約（僅含幾何、安裝孔、接口、高度來源）
            │
            ├──► [2. 參數化生成與數字驗證層: eprj3-enclosure generate] (CadQuery + trimesh)
            │        ├── bottom_shell.stl / bottom_shell.step
            │        ├── top_shell.stl    / top_shell.step
            │        ├── assembly_report.json / assembly_report.md
            │        └── preview.png
            │
            └──► [3. 可選回寫層: eprj3-enclosure writeback] (JLCEDA Pro headless CLI)
                     └── 安全複製 .eprj3 副本 → 寫入螺柱/內壁 Keepout 禁布區 → 保存並重開核對
```

---

## 三、目標驗收表

| 驗收項 | 驗收標準 | 驗證方式 | 狀態 |
| --- | --- | --- | :---: |
| 離線解析 `.eprj3` / `.epro2` | 準確提取矩形/圓角矩形板框、疊層板厚、安裝孔（過濾 IC 下方鍍銅散熱孔）、USB-C/按鍵/LED/排針位置與朝向 | `pytest tests/test_parser.py` + 真實開源板實測 | 通過 |
| 圓角矩形板框支持 | 支持 `['R', ..., cornerRadius]` 與 `L`+`ARC` 圓角矩形，內外殼圓角同心適配 | `fixtures/rounded_rect_m3` + 弧線單元測試 | 通過 |
| 非矩形板框明確報錯 | L 型/異形多邊形拒絕硬做，返回退出碼 `2` 及結構化 `UnsupportedBoardError` | 案例 3（`fixtures/non_rect_lshape`） | 通過 |
| 高度估算透明標記 | 區分 `device_attr` / `parsed_name` / `category_default`，估算值強制標記 `estimated_needs_confirmation: true` 且可配置覆寫 | `assembly_report.json` / `assembly_report.md` | 通過 |
| 直插排針頂部開槽建議 | 檢測到頂面直插排針時，報告提示可節省高度，支持 `enable_header_top_slots: true` 開槽降高 | 案例 1（`CH32H417` 閉合 vs 開槽對比） | 通過 |
| 數字裝配驗證（純數字） | 雙殼 STL `is_watertight=True`、`is_winding_consistent=True`、外形最大誤差 `≤ 0.05 mm`、B-Rep 3D 干涉 `0.0 mm³` | `pytest tests/test_generator.py`（純數字驗證，不宣稱實打） | 通過 |
| CLI Keepout 副本回寫 | Headless 打開 `.eprj3` 副本，寫入螺柱/內壁 Keepout 並保存重開核對 100% 匹配，清單冪等管理 | `eprj3-enclosure writeback` 實測 | 通過 |
| 輕量 MCP Server | `eprj3-enclosure mcp`（stdio）暴露 4 個確定性工具，兼容 `mcp 1.x / 2.x` | `pytest tests/test_cli_and_mcp.py` | 通過 |

---

## 四、範圍界定與說明

- **第一版支持範圍**：矩形與圓角矩形板框、四角或邊緣安裝孔、常見板邊接口（USB-C / USB / 連接器）與頂/底面交互器件（輕觸開關、LED、直插排針）、可選頂面散熱孔與排針開槽。
- **明確不做**：不畫原理圖/PCB、不做 DFM/SPICE 仿真、不做異形多邊形外殼、不做全流程硬件平台。
- **關於器件高度估算**：離線 `.epcb2` 不內嵌 3D 模型網格，且 `3D Model Transform` 不攜帶 Z 高度。本工具優先讀取器件屬性（如 `Switch Height`）與標準化 `3D Model Title` 命名（如 `R0805_L2.0-W1.3-H0.6`）；當兩者皆缺省（常見於連接器與排針）時，才使用封裝類別默認值並在報告中明確標註 **`estimated_needs_confirmation: true`**，用戶可通過配置 JSON 的 `height_overrides_mm` 逐器件覆寫，絕不靜默猜測。
- **關於驗證口徑**：本倉庫全部裝配與幾何核驗均為**純數字驗證**（`trimesh` 水密性/法向一致性檢查、STL 實測外形與理論值偏差核對、CadQuery B-Rep 3D 實體布爾求交干涉檢測），**不宣稱已進行 3D 打印實打驗證**。

---

## 五、安裝

需要 Python 3.10+：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[all]"
```

若僅使用純離線解析層（不需要 CadQuery / MCP），可僅執行：

```bash
pip install -e .
```

可選環境變量（無任何硬編碼主機路徑）：
- `LCEDA_CLI_BIN`：指定嘉立創 EDA 專業版 CLI 可執行文件路徑（默認 `lceda-pro`）
- `DISPLAY`：Linux 無頭/虛擬顯示環境按系統配置傳入（如 `DISPLAY=:10`）

---

## 六、可運行測試案例（3 個核心案例 + 1 個圓角基準板）

### 前置：拉取外部開源測試工程（附 SHA-256 校驗）

為尊重原工程授權，本倉庫**不直接打包再分發**第三方原始工程文件，而是提供鎖定 commit 與 SHA-256 校驗的拉取腳本：

```bash
python3 scripts/fetch_fixtures.py
```

同時在 `fixtures/derived/` 提供純幾何摘要快照（`board_geometry.json`），即使無網絡也可直接運行生成層與全部 `pytest` 測試。

---

### 案例 1：真實開源板 `CH32H417` 200MHz 邏輯分析儀（含排針開槽對比）

- **來源與授權**：[Calvariaa/CH32H417_Logic_Analyzer_Mini](https://github.com/Calvariaa/CH32H417_Logic_Analyzer_Mini)（GPL-3.0；原立創開源硬件平台工程：[oshwhub.com/q2h2/project_bszkxrnf](https://oshwhub.com/q2h2/project_bszkxrnf)）
- **運行命令（完整解析 + 生成）**：

```bash
# 1) 默認全封閉上殼模式（展示直插排針頂部開槽提示）
eprj3-enclosure run \
  -i fixtures/downloaded/ch32h417/ch32h417_logic_analyzer.epro2 \
  -o out/case1_ch32h417_closed

# 2) 啟用配置覆寫（開啟頂面直插排針開槽 + 散熱孔 + 明確器件高度覆寫）
eprj3-enclosure generate \
  -i out/case1_ch32h417_closed/board_geometry.json \
  -c configs/ch32h417_header_slots.json \
  -o out/case1_ch32h417_slotted
```

> 若未執行下載腳本，可直接用 `fixtures/derived/ch32h417_board_geometry.json` 運行 `eprj3-enclosure generate`。

- **預期結果**：
  - 準確解析板框 `33.3756 × 33.3756 mm`（板厚 `1.5862 mm`）、90 個器件，自動過濾 QFN-68 下方 1 個鍍銅 GND 散熱孔（不誤建螺柱）。
  - 自動識別 `USB1`（USB-C，朝向 `bottom`）、`CN1`（40P 連接器，朝向 `top`）、`LED1`（底面）及頂面直插排針 `H1`/`H2`；80/90 器件獲得明確高度，10 個估算器件全部在報告中標記。
  - 默認閉合模式整殼高 `19.0862 mm`，報告自動提示開啟 `enable_header_top_slots=true` 可降低約 `3.50 mm` 高度；開啟後整殼高降至 `15.5862 mm`。
  - 兩種模式均輸出 `digital_verification_pass: true`（雙殼水密、尺寸誤差 `0.0 mm`、全 90 器件 B-Rep 干涉 `0.0 mm³`）。

---

### 案例 2：嘉立創官方 `.eprj3` 範例工程（含可選 CLI Keepout 回寫閉環）

- **來源與授權**：[easyeda/easyeda-eprj3-format](https://github.com/easyeda/easyeda-eprj3-format)（官方 `.eprj3` 格式文檔範例，原倉庫未附獨立開源協議，故僅通過校驗腳本按需下載）
- **運行命令**：

```bash
# 1) 解析 + 生成外殼與數字驗證報告
eprj3-enclosure run \
  -i fixtures/downloaded/eprj3-example \
  -o out/case2_eprj3_example

# 2) （可選，需已安裝 JLCEDA Pro >= 4.1.70）將內壁 Keepout 禁布區回寫到工程副本並重開核對
eprj3-enclosure writeback \
  -g out/case2_eprj3_example/board_geometry.json \
  -p fixtures/downloaded/eprj3-example \
  -d out/case2_eprj3_example_keepout_copy
```

- **預期結果**：
  - 解析板框 `37.465 × 23.876 mm`（板厚 `1.60 mm`）、12 個器件（9 明確高度 / 3 估算）。
  - 下殼實測 `[42.465, 28.876, 6.6] mm`，上殼實測 `[42.465, 28.876, 6.0] mm`，雙殼水密、尺寸誤差 `0.0 mm`、B-Rep 干涉 `0.0 mm³`、`digital_verification_pass: true`。
  - 執行 `writeback` 後，副本寫入 4 條頂層內壁禁布區並重開核對返回 `roundtrip_pass: true`、`mismatches: []`。

---

### 案例 3：非矩形板框報錯處理（L 型板）

- **來源與授權**：倉庫自建最小 MIT 測試夾具 `fixtures/non_rect_lshape/`（6 頂點 L 型板框，面積比 `0.75`）
- **運行命令**：

```bash
eprj3-enclosure run -i fixtures/non_rect_lshape -o out/case3_non_rect
echo "Exit code: $?"
```

- **預期結果**：
  - 不會生成錯誤外殼文件，進程返回退出碼 **`2`**；
  - `stderr` 輸出結構化錯誤 JSON：
    ```json
    {"ok": false, "error_type": "UnsupportedBoardError", "message": "Non-rectangular board outline detected (6 vertices, area ratio 0.75); v1 supports rectangular and rounded-rectangular boards only."}
    ```

---

### 補充測試：圓角矩形基準板 + 全部自動化測試

倉庫另附自建 MIT 夾具 `fixtures/rounded_rect_m3/`（`60×40 mm`、`R=3.0 mm` 圓角矩形、4× M3 安裝孔、USB-C、按鍵、LED、直插排針），支持圓角同心適配、頂部排針開槽與可選散熱孔：

![圓角矩形基準板外殼預覽](docs/assets/preview_rounded_rect_m3.png)

一鍵運行全部單元與集成測試：

```bash
pytest -v
```

---

## 七、輕量 MCP Server 接入（工具生態集成）

本工具內置同名 stdio MCP Server，可直接在任意支持 MCP 的客戶端配置：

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

暴露的 4 個確定性工具：
1. `parse_eprj3`：離線解析 `.eprj3`/`.epro2`/`.epcb2` 並輸出 `board_geometry.json`。
2. `generate_enclosure`：基於 `board_geometry.json` 與可選覆寫配置生成 STL/STEP、預覽圖及數字裝配核驗報告。
3. `writeback_keepouts`：呼叫嘉立創 EDA 專業版 CLI，將螺柱與內壁避讓區作為 Keepout 寫入 `.eprj3` 副本並重開核對。
4. `get_default_config`：查詢默認參數與可覆寫字段（如 `height_overrides_mm`、`enable_header_top_slots`、`enable_vents`）。

---

## 八、授權聲明

- 本倉庫原創代碼與自建夾具（`fixtures/non_rect_lshape/`、`fixtures/rounded_rect_m3/`）採用 [MIT License](LICENSE)。
- 外部測試工程歸原作者所有，未隨倉庫分發：
  - `CH32H417_Logic_Analyzer_Mini`：作者 `Calvariaa`（源自立創開源平台 `q2h2` 工程），GPL-3.0。
  - `easyeda-eprj3-format` 範例工程：EasyEDA 官方文檔倉庫。
