# eprj3-enclosure

面向嘉立創 EDA 專業版（`.eprj3` / `.epro2`）的 **參數化 3D 外殼自動生成器、互動式 3D 數字裝配預覽、FDM 可製造性（DFM）純數字體檢與 Keepout 禁布區回寫工具**（附輕量 stdio MCP Server）。

> **活動話題**：`#嘉立创EDA AI生态热身赛`（工具生態賽道）
>
> **驗證口徑聲明**：本項目全部幾何、裝配與可打印性檢查均為**純數字驗證**（STL 水密/流形、外形尺寸誤差、B-Rep 3D 布爾干涉、FDM 壁厚/橋接/體積數字估算），**未進行實物 3D 列印測試**。

---

## 一、與嘉立創原生 3D 外殼功能（`TPcbShell`）的區別

嘉立創 EDA 專業版**原生已內置 3D 外殼功能**（磁盤格式包含 `TPcbShell`、`TPcbBoss`、`TPcbShellEntity`，擴展 API 提供 `PCB_ManufactureData.get3DShellFile` 導出 STL/STEP/OBJ 及下單入口）。經對照 `JLCEDA Pro 4.1.140` 官方擴展 API（`lceda-pro doc api --search Shell`），兩者定位與能力邊界如下：

| 維度 | 嘉立創 EDA 原生 3D 外殼（`TPcbShell`） | `eprj3-enclosure`（本工具） |
| --- | --- | --- |
| **外殼輪廓與高度設定** | 需人工在編輯器內手動繪製輪廓、指定殼高與開槽 | **自動推導**：純離線解析 `.eprj3`/`.epro2` 矩形/圓角矩形板框、疊層板厚、安裝孔與接口朝向 |
| **編程 / AI 生態接口** | 擴展 API **僅開放導出與下單**（`get3DShellFile` 等），**無編程創建/修改殼體的 API** | 提供確定性 CLI 與同名 stdio MCP Server（`eprj3-enclosure`），支持 Agent 自動化調用 |
| **架構解耦與離線復現** | 綁定編輯器會話 | **解析層**（純 Python 離線）與 **生成層**（CadQuery）僅透過 `board_geometry.json` 解耦通信，無硬編碼主機路徑 |
| **器件高度與估算透明性** | 依賴已綁定 3D 模型或人工填寫 | 三級來源溯源；缺省高度強制標記 `estimated_needs_confirmation: true` 且支持 `height_overrides_mm` 逐器件覆寫 |
| **裝配核驗與互動預覽** | 編輯器內 3D 預覽目測 | 自動輸出 **B-Rep 3D 干涉檢查**、**FDM DFM 純數字體檢** 與零依賴單檔互動 3D 網頁 **`preview_3d.html`** |
| **PCB 機械約束回寫（ECO）** | 需人工手畫禁布區 | 透過官方 `PCB_PrimitiveRegion.create` API 將螺柱/內壁避讓區以 **Keepout 禁布區**回寫至 `.eprj3` 副本，並支持改版冪等替換與重開核對 |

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
            │        ├── assembly_report.json / assembly_report.md (含 printability_check)
            │        ├── preview_3d.html (單檔離線互動 3D 裝配預覽，支援爆炸視圖與圖層開關)
            │        └── preview.png
            │
            └──► [3. 可選回寫層: eprj3-enclosure writeback] (JLCEDA Pro headless CLI)
                     └── 安全複製 .eprj3 副本 → 寫入/冪等替換螺柱與內壁 Keepout → 保存並重開核對
```

---

## 三、目標驗收表（全部為純數字驗證）

| 功能 | 驗證命令 | 實測狀態（純數字驗證） |
| --- | --- | --- |
| 離線解析 `.eprj3`/`.epro2`（矩形與圓角矩形） | `pytest -v tests/test_parser.py` | **通過**（準確提取板框、圓角半徑、疊層厚度、安裝孔與接口朝向，過濾 IC 下鍍銅散熱孔） |
| 非矩形板框明確拒絕報錯 | `eprj3-enclosure run -i fixtures/non_rect_lshape -o out/case3` | **通過**（退出碼 `2`，輸出結構化 `UnsupportedBoardError`，拒絕硬做異形殼） |
| 參數化上下殼 + B-Rep 3D 干涉檢查 | `pytest -v tests/test_generator.py` | **通過**（雙殼水密 `True`、法向一致 `True`、外形誤差 `0.0000 mm`、B-Rep 干涉 `0.0 mm³`） |
| 器件高度估算標記 + 排針頂部開槽提示 | `eprj3-enclosure generate -i fixtures/derived/ch32h417_board_geometry.json -c configs/ch32h417_header_slots.json -o out/c1_slot` | **通過**（估算項全部標記 `estimated_needs_confirmation: true`；`CH32H417` 開槽後總高由 `19.0862 mm` 降至 `15.5862 mm`） |
| 單檔離線互動 3D 預覽頁 `preview_3d.html` | `pytest -v tests/test_preview_3d.py` | **通過**（純 Canvas 3D + 內嵌 JSON，零外網/CDN、零 `file://` CORS 報錯，支援 6 圖層開關與 Z 軸爆炸滑桿） |
| FDM 3D 列印 DFM 純數字體檢 `printability_check` | `pytest -v tests/test_printability.py` | **通過**（實算最小壁厚、開口跨度與橋接風險、水密網格體積與 PLA 實心重量上限；薄壁 `<1.2 mm` 正確報警） |
| 無外網純離線復現 | `pytest -v tests/test_writeback_eco.py` | **通過**（移除 `fixtures/downloaded/` 後全部 17 項測試與 3 個核心案例均可純離線跑通） |
| CLI Keepout 動態改版（ECO）冪等回寫 | `eprj3-enclosure writeback ...`（修改配置二次重跑） | **通過**（兩輪改版實測：舊 4 個 Keepout ID 全部刪除並替換為新 4 個，重開核對 `4/4` 匹配、`staleRemaining: []`、無重複疊加） |
| 輕量 stdio MCP Server | `pytest -v tests/test_cli_and_mcp.py` + `eprj3-enclosure mcp` 握手 | **通過**（暴露 4 個確定性工具，兼容 `mcp 1.x / 2.x`） |

---

## 四、範圍界定與透明說明

- **第一版支持範圍**：矩形與圓角矩形板框（`['R', ..., cornerRadius]` 與 `L`+`ARC`）、四角/邊緣安裝孔、板邊接口（USB-C / USB / 連接器）、頂/底面按鍵與 LED、頂面直插排針（可選頂部開槽）、可選頂面散熱孔。
- **明確不做**：不畫原理圖/PCB、不做電路 DFM/SPICE 仿真、不做異形多邊形外殼、不做全流程硬件平台。
- **器件高度估算規則**：離線 `.epcb2` 不內嵌 3D 網格且 `3D Model Transform` 不含 Z 高度；工具按「器件明確屬性 → 標準化 `3D Model Title`/封裝命名（如 `-H0.6`）→ 封裝類別默認值」提取，凡走默認值均在報告與 `preview_3d.html` 中醒目標記 **`estimated_needs_confirmation: true`**（紅色器件包絡），可透過 `height_overrides_mm` 逐器件覆寫。
- **FDM DFM 體檢口徑（`printability_check`）**：基於幾何模型與水密 STL 網格的純數字估算（預設 `0.4 mm` 噴嘴，壁厚 `< 1.2 mm` 給出警告；根據開窗跨度與分型面位置評估橋接/懸垂風險；耗材重量按雙殼水密總體積 × PLA 密度 `1.24 g/cm³` 計算 **100% 實心體積上限**）。

---

## 五、安裝

需要 Python 3.10+：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[all]"
```

僅使用純離線解析層時可執行 `pip install -e .`。可選環境變量（無硬編碼路徑）：
- `LCEDA_CLI_BIN`：嘉立創 EDA 專業版 CLI 可執行文件（默認 `lceda-pro`）
- `DISPLAY`：Linux 虛擬顯示環境變量（按宿主環境傳入）

---

## 六、可運行測試案例（明確區分「純離線快速復現」與「拉取原工程完整復現」）

### 模式 A：純離線快速復現（無需外網 / GitHub，評委可直接一鍵驗收）

即使完全無法訪問 GitHub（不運行 `fetch_fixtures.py`），僅憑倉庫內建 MIT 夾具與 `fixtures/derived/` 幾何快照即可跑通全部自動化測試與 3 個驗收案例：

```bash
# 0) 一鍵運行全部 17 項自動化測試（純離線）
pytest -v

# 案例 1（純離線）：CH32H417 200MHz 邏輯分析儀（默認閉合 vs 排針開槽對比）
eprj3-enclosure generate -i fixtures/derived/ch32h417_board_geometry.json -o out/case1_offline_closed
eprj3-enclosure generate -i fixtures/derived/ch32h417_board_geometry.json -c configs/ch32h417_header_slots.json -o out/case1_offline_slotted

# 案例 2（純離線）：官方 eprj3-example 幾何快照 + 自建 MIT 圓角矩形基準板完整 .eprj3 -> STL/STEP
eprj3-enclosure generate -i fixtures/derived/eprj3_example_board_geometry.json -o out/case2_offline_example
eprj3-enclosure run -i fixtures/rounded_rect_m3 -o out/case2_offline_rounded_m3

# 案例 3（純離線）：L 型非矩形板框報錯驗證（預期退出碼 2）
eprj3-enclosure run -i fixtures/non_rect_lshape -o out/case3_non_rect ; echo "Exit code: $?"
```

每個成功案例均會在輸出目錄生成 `bottom_shell.stl/.step`、`top_shell.stl/.step`、`assembly_report.json/.md`、`preview.png` 以及**可直接用瀏覽器雙擊離線打開的互動式 3D 預覽頁 `preview_3d.html`**。

---

### 模式 B：拉取第三方開源原工程完整復現（需可訪問 GitHub，附 SHA-256 校驗）

為尊重第三方原工程授權，本倉庫不直接打包再分發外部原文件，請先運行拉取校驗腳本：

```bash
python3 scripts/fetch_fixtures.py
```

#### 案例 1（完整）：真實開源板 `CH32H417` 200MHz 邏輯分析儀
- **來源與授權**：[Calvariaa/CH32H417_Logic_Analyzer_Mini](https://github.com/Calvariaa/CH32H417_Logic_Analyzer_Mini)（GPL-3.0；源自立創開源硬件平台 [oshwhub.com/q2h2/project_bszkxrnf](https://oshwhub.com/q2h2/project_bszkxrnf)）

```bash
eprj3-enclosure run -i fixtures/downloaded/ch32h417/ch32h417_logic_analyzer.epro2 -o out/case1_full_closed
eprj3-enclosure generate -i out/case1_full_closed/board_geometry.json -c configs/ch32h417_header_slots.json -o out/case1_full_slotted
```

- **預期結果**：解析 `33.3756 × 33.3756 mm`（板厚 `1.5862 mm`）、90 器件（80 明確 / 10 估算），過濾 1 個 QFN 下鍍銅散熱孔；閉合模式整殼高 `19.0862 mm`，啟用排針開槽降至 `15.5862 mm`（`total_volume_mm3 = 8511.63`，實心 PLA 上限 `10.55 g`）；`printability_check` 精確標註 `CN1`（`27.81 mm`）與 `USB1`（`11.58 mm`）跨分型面 U 形開口在倒扣打印時無需橋接支撐；全 90 器件 B-Rep 干涉 `0.0 mm³`。

#### 案例 2（完整）：嘉立創官方 `.eprj3` 範例 + 動態改版（ECO）冪等 Keepout 回寫
- **來源與授權**：[easyeda/easyeda-eprj3-format](https://github.com/easyeda/easyeda-eprj3-format)（官方文檔範例，原倉庫未附獨立協議，故僅按需校驗拉取）

```bash
# 1) 完整解析 + 生成
eprj3-enclosure run -i fixtures/downloaded/eprj3-example -o out/case2_full_example

# 2) （可選，需已安裝 JLCEDA Pro >= 4.1.70）第 1 輪寫入 Keepout（內縮 1.2 mm）
eprj3-enclosure writeback \
  -g out/case2_full_example/board_geometry.json \
  -p fixtures/downloaded/eprj3-example \
  -d out/case2_eco_copy

# 3) （ECO 改版驗證）修改配置（內縮改為 2.0 mm）在同一副本目錄重跑，驗證舊圖元被替換、不重複疊加
echo '{"wall_keepout_inset_mm": 2.0}' > out/eco_r2.json
eprj3-enclosure writeback \
  -g out/case2_full_example/board_geometry.json \
  -p fixtures/downloaded/eprj3-example \
  -d out/case2_eco_copy \
  -c out/eco_r2.json
```

- **預期結果**：生成下殼 `[42.465, 28.876, 6.6] mm`、上殼 `[42.465, 28.876, 6.0] mm`，`digital_verification_pass: true`；第 1 輪 `writeback` 寫入 4 個 Keepout 並重開核對 `4/4` 匹配；第 2 輪 ECO 重跑回報 `deletedStaleCount: 4`、`createdCount: 4`、`totalRegionsAfterReopen: 4`、`staleRemaining: []`、`roundtrip_pass: true`（舊 Keepout 乾淨替換，零重複疊加）。

#### 案例 3：非矩形板框報錯處理（L 型板）
- **來源與授權**：自建 MIT 夾具 `fixtures/non_rect_lshape/`（6 頂點 L 型板，面積比 `0.75`）
- **預期結果**：退出碼 `2`，`stderr` 輸出：
  ```json
  {"ok": false, "error_type": "UnsupportedBoardError", "message": "Non-rectangular board outline detected (6 vertices, area ratio 0.75); v1 supports rectangular and rounded-rectangular boards only."}
  ```

---

### 視覺預覽示例（自建 MIT 圓角矩形基準板 `fixtures/rounded_rect_m3/`）

靜態視圖預覽（同時自動生成可 360° 互動拖拽與 Z 軸爆炸的單檔 `preview_3d.html`）：

![圓角矩形基準板外殼預覽](docs/assets/preview_rounded_rect_m3.png)

---

## 七、輕量 MCP Server 接入（工具生態集成）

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

提供 4 個確定性工具：`parse_eprj3`、`generate_enclosure`、`writeback_keepouts`、`get_default_config`。

---

## 八、授權聲明

- 本倉庫原創代碼與自建夾具（`fixtures/non_rect_lshape/`、`fixtures/rounded_rect_m3/`）採用 [MIT License](LICENSE)。
- 外部開源樣本歸原作者所有，未隨倉庫打包分發：`CH32H417_Logic_Analyzer_Mini`（作者 `Calvariaa` / 立創原工程 `q2h2`，GPL-3.0）；`easyeda-eprj3-format` 官方範例（EasyEDA 官方文檔倉庫）。
