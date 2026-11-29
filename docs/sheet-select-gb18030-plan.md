# 工作表用萬用字元與清單、文字檔支援簡體中文（GB18030）

- 狀態：**已實作**（2026-11-29）。和計畫不一樣的地方寫在最後的「實作時改的地方」。
- 範圍：第一部分是讀取方式「Excel 工作表」（xlsx、xlsm、xlsb、xls、ods、XML 試算表）的工作表選擇；第二部分是文字檔（逐行讀取、CSV、zip 裡的文字檔）的編碼。兩部分互不相關，可以分開做、分開 commit。
- 兩部分都改 Recipe 的結構（`sheet` 可以是清單、`encoding` 多一個值）：`RECIPE_VERSION` 1.3 → **1.4**（相容升 minor），`uv run python scripts/update_schema_lock.py`；AI skill 跟著變成 v1.4。
- 相關：DESIGN.md §5.1（Excel）、§5.2（編碼）；docs/xml-spreadsheet-plan.md、docs/excel-staging-plan.md、docs/open-recipe-plan.md、docs/eudc-lenient-plan.md（寬鬆解碼）。

---

## 第一部分：工作表用萬用字元與清單

### 背景

現在 `input.sheet` 只能是：空白（第一個工作表）、一個名稱、`*`（全部工作表）。每個月的匯出檔工作表名稱不一樣（例如「明細_1月」「明細_2月」），或只要其中幾張時，沒辦法用一個 Recipe 讀。

### 已決定（2026-11-29）

| 項目 | 決定 |
|---|---|
| 寫法 | 照舊可以寫一個字串（`""`、`"明細"`、`"明細*"`、`"*"`）；也可以寫成**清單**（`["明細*", "退貨*"]`）。不用分隔字元：工作表名稱可以有分號、逗號 |
| 萬用字元 | `*`、`?`、`[…]`，和檔案清單一樣（`fnmatch` 的規則；`[!…]` 是「不是這些字」） |
| 大小寫 | 不分（Excel 本身不分大小寫）；一般名稱也不分 |
| 順序 | 依檔案裡工作表的順序；同一張符合清單裡好幾項只讀一次 |
| 某個檔沒有符合的工作表 | **略過那個檔，加一則警告**；一般名稱（沒有萬用字元）也一樣 |
| 每個檔都沒有符合的 | 照樣略過：讀進 0 列，每個檔各一則警告 |
| 讀到的每張工作表 | 各自是一個來源（名稱「檔名［工作表］」），多一個系統欄位 `__sheet`，和現在的 `*` 一樣 |

### 規則（`excel.select_sheets(names, sheet) -> list[str]`）

給一個檔的工作表名稱（依檔案裡的順序）與 `sheet`，回傳要讀的工作表（依檔案裡的順序，可能是空的）：

1. `""`：第一個工作表（沒有工作表時是空的）。
2. 字串：當成只有一項的清單。
3. 清單的每一項：
   - 有 `*`、`?`、`[` 的是萬用字元：`fnmatch` 比對，大小寫不分（兩邊都 `casefold()`）。`*` 就是全部。
   - 沒有的是名稱：大小寫不分、完全一樣才算。
   - Excel 的工作表名稱不能有 `* ? [ ]`，所以萬用字元不會和真的名稱衝突。ods、別的系統產生的 XML 試算表理論上可能有：**名稱完全一樣的優先**（有一張就叫「明細[1]」時，寫「明細[1]」讀的是它，不是當成萬用字元）。
4. 符合任一項的都要，依檔案裡的順序，不重複。

`__sheet` 什麼時候有（`excel.multi_sheet(sheet) -> bool`，驗證器另外寫一份一樣的規則）：`sheet` 是清單、或字串裡有 `* ? [`。只寫一個名稱（字串、沒有萬用字元）時照舊沒有 `__sheet`（現有的 Recipe 不變）。

### 讀檔（`ingest/excel.py`、`ingest/sources.py`）

- `stage_workbook`（工作程序裡讀 xlsx 等）：`targets = select_sheets(sheet_names(path), sheet)`，取代現在的「`*` 就全部、不然就一張」。
- `_scan_xml_sheet`：同樣用 `select_sheets` 從 `prepared.sheets` 挑。
- 沒有符合的檔：
  - `scan_parts` 不產生這個檔的 part（沒有資料），但 `files` 裡照樣有一筆 `SourceFile`（列數 0），新的欄位 `skipped_sheets: str | None` 記「寫的是什麼」、`available_sheets: tuple[str, ...]` 記這個檔有哪些工作表。
  - `file_warnings` 多一種：「「X.xlsx」沒有符合「明細*」的工作表，略過（有：彙總、說明）」（清單寫成「明細*、退貨*」）。畫面（`state.input.sources[].file_warnings`）與處理紀錄（manifest 的 `inputs`）都看得到。
  - **每個檔都略過時**：`scan_parts` 回傳一個 0 列、只有系統欄位（`__source_file`、`__sheet`、`__line_no`）的來源，後面的步驟照常跑（多半會在用到欄位的那一步出錯）。這時第一則警告是「每個檔都沒有符合「…」的工作表」，排在最前面。
- 快取的鍵（`_excel_key`）裡的工作表改成 `json.dumps(sheet)`（清單也能當鍵）。
- 平行讀 Excel（`_ExcelBatch`）、XML 試算表的平行解析：不變（一個檔照樣是一個工作程序；選工作表是讀完活頁簿的名稱之後的事）。
- 「全部工作表」讀過的快取，之後只選其中幾張時仍不共用（docs/excel-staging-plan.md「實作時改的地方」第 6 項），不變。

### Recipe 的結構與驗證（`recipe/schema.py`、`recipe/validator.py`、`skill.py`）

- `sheet: str | list[SheetPattern] = ""`；`SheetPattern` 是非空字串。清單不能是空的（空清單請寫 `""`）。說明文字寫齊萬用字元、清單、大小寫、順序、沒有符合時略過並警告（中英文）。
- 驗證器（只用標準函式庫）：
  - `sheet` 是字串或非空的字串清單；清單裡不能有空字串、不能重複（大小寫不分）。
  - `__sheet` 的引用：`multi_sheet` 為真時才有（現在只看 `"*"`）；錯誤訊息改成「只有讀好幾張工作表（`*`、萬用字元或清單）的階段才有」。
  - 讀取方式不是 Excel 卻寫了清單：和現在一樣不檢查（`sheet` 只有 Excel 用）。
- `field_validator`（pydantic）若有新增，`step_rules` 補同樣的檢查（`tests/test_review_recipe.py` 會查）。
- AI skill 的說明（`skill.py`）：工作表的寫法加上萬用字元、清單與例子。

### 開啟 Recipe 與檢查（`ingest/sources.py` 的 `_check_sheet_quickly`、`peek_columns`）

- 開啟時（快速模式）：xlsx、xls、ods 打開活頁簿，用 `select_sheets` 看每個檔有沒有符合的；沒有的變成**提醒**（不是錯誤，因為讀檔時是略過）。XML 試算表照舊不看。
- 完整檢查（錯誤報告、`tablade validate`）：同樣是提醒；欄位取符合的工作表的聯集（最寬的）。

### 畫面（`session.py`、前端）

- **Python**（`session.py`）：
  - `set_input` 收 `sheet` 是字串或字串清單（型別檢查放 Python）。
  - `state.input.sheet_matches: list[str] | None`：第一個 Excel 檔裡符合目前 `sheet` 的工作表（給畫面看「第一個檔會讀哪幾張」）；XML 試算表還沒掃描時是 `None`。
- **前端**（`SourcePanel.tsx`、`bridge.ts`）：
  - 工作表選單：第一個工作表／全部工作表／第一個檔的每張工作表／**自訂（萬用字元或好幾張）…**。
  - 選「自訂」時下面出現一個清單：一項一項輸入、加入、刪除（和檔案清單同樣的操作）；每項可以是名稱或萬用字元。
  - 清單下面顯示「第一個檔符合：明細、明細(2)」或「第一個檔沒有符合的工作表」；XML 試算表還沒掃描時沿用現在的說明（載入後列出）。
  - `sheet` 是清單、或是不在選單裡的字串（例如 `"明細*"`）時，選單顯示「自訂」並展開清單。
  - 文字照 docs/i18n-plan.md 的用語，`tr()` 寫齊中英文。

### 測試（`tests/test_excel.py`、`tests/test_xml_sheet.py`、`tests/test_excel_staging.py`、`tests/test_review_recipe.py`）

- `select_sheets`：空白、名稱（大小寫不分）、`*`、`?`、`[…]`、`[!…]`、清單、重複、順序、名稱完全一樣優先（名稱裡有 `[`）、沒有符合。
- xlsx、xls、ods、XML 試算表都用同一組例子：符合的工作表各自是來源、`__sheet` 正確、列數正確；主程序讀與工作程序讀一樣。
- 好幾個檔：有的檔沒有符合 → 略過、警告、處理紀錄有這個檔（列數 0）；每個檔都沒有 → 0 列、第一則警告；一般名稱沒有 → 現在的錯誤改成略過＋警告（舊測試跟著改）。
- 驗證器：清單的格式錯誤、`__sheet` 在清單或萬用字元時可以引用、只寫一個名稱時不行。
- 開啟 Recipe：沒有符合的工作表是提醒；XML 試算表不看。
- Recipe 跑一次（stream 與 eager）：`["明細*", "退貨"]` 讀兩個檔，結果一樣。
- 前端：lint、build、test；開發畫面看「自訂」清單與「第一個檔符合」的中英文。

---

## 第二部分：文字檔支援簡體中文（GB18030）

### 背景

有些系統匯出的文字檔是簡體中文的 GBK（GB2312）編碼。現在支援的是 UTF-8、cp950、Big5-HKSCS，簡體的檔讀進來是亂碼或解碼失敗。

### 已決定（2026-11-29）

- 編碼多一個 **`gb18030`**，選單上寫「簡體中文（GB18030，含 GBK、GB2312）」。GB18030 包含 GBK 與 GB2312（Python 內建的 codec），不分開列。
- **只能手動選**：「自動偵測」照舊是 UTF-8 → cp950。簡體的檔用 cp950 多半也解得開、只是變成亂碼（實測 6 句裡 5 句沒有報錯，例如「门店销售明细」解成「藷虛种忮隴牉」），用「解不解得開」分不出來。

### 做法

- `ingest/encoding.py`：`SUPPORTED` 加 `gb18030`（`AUTO_ORDER` 不變）。
- **切段平行轉碼**（`ingest/transcode.py`）：GB18030 的 2 位元組字第 2 個位元組是 0x40～0x7E、0x80～0xFE，4 位元組字是「0x81～0xFE、0x30～0x39、0x81～0xFE、0x30～0x39」，都不會出現 0x0A（`\n`）與 0x0D（`\r`），在換行後面切段不會切斷字：和 cp950 一樣可以平行轉碼。模組說明裡的這段話補上 GB18030；加一個測試用很多 4 位元組字的檔確認平行＝單核心。
- **寬鬆解碼**（解不開的字換成 `�`，`_lenient`）：現在依 cp950 的規則判斷「2 位元組字」（lead 0x81～0xFE＋trail 0x40～0x7E、0xA1～0xFE），一起換成兩個 `�`。GB18030 要另外寫：
  - 2 位元組：lead 0x81～0xFE＋trail 0x40～0x7E、0x80～0xFE → 兩個 `�`；
  - 4 位元組：0x81～0xFE、0x30～0x39、0x81～0xFE、0x30～0x39 → 兩個 `�`（顯示寬度和一個中文字一樣，固定位置的報表不會偏）；
  - 其他 → 一個 `�`。
  - 換了幾個字、哪幾行（`count_replaced`、警告）照現在的方式。
- **造字**：cp950 的造字處理（docs/eudc-lenient-plan.md）不套用到 GB18030。GB18030 的使用者自訂區 Python 會解成 Unicode 的私人使用區（U+E000～），照樣讀得出來（顯示成方塊），不用另外處理。
- **讀取方式**：逐行讀取、CSV、zip 裡的文字檔都能選；Excel、XML 試算表、Parquet 不用設編碼（本來就是 Unicode）。
- **處理紀錄**：`inputs[].encoding` 寫 `gb18030`。
- **畫面**：`SourcePanel.tsx` 的 `encodings()` 加這個選項（`tr()` 中英文）；「自動偵測（UTF-8 → cp950）」的說明不變。
- **假資料**（`fixtures.py`）：門市銷售的簡體版假資料（`write_simple_csv(..., encoding="gb18030")` 一類，內容用簡體字），包含 4 位元組的字（例如「𠀀」這種擴充區的字）。
- **AI skill**：編碼的說明加上 `gb18030`，並寫明「自動偵測不會選它，簡體的檔要寫 `"encoding": "gb18030"`」。

### 測試（`tests/test_ingest.py`、`tests/test_large.py`、`tests/test_lenient.py`、`tests/test_zip_lines.py`）

- 簡體的 CSV、逐行讀取、zip 裡的文字檔：選 `gb18030` 讀得對；選「自動」時是 cp950（記錄現在的行為，不是錯誤）。
- 平行轉碼＝單核心（切成很小的段，強迫走平行），含 4 位元組的字。
- 寬鬆解碼：壞掉的 2 位元組、4 位元組字換成兩個 `�`，換了幾個字、哪幾行正確。
- 驗證器接受 `gb18030`；`tests/test_i18n.py` 的檢查照常。

---

## 文件

- DESIGN.md：§5.1 的 Excel（工作表的寫法、萬用字元、清單、略過＋警告、`__sheet`）、§5.2 的編碼（GB18030、只能手動選、為什麼）、§5.4 的表（gb18030 和 cp950 一樣轉碼）。
- README 兩份：讀取方式的表（Excel 的工作表）、編碼的說明。
- docs/i18n-plan.md：新的用語（「自訂」「符合」）如果對照表裡沒有就補上。
- improve.md：視需要記下 GB18030 的轉碼速度。

## 驗證

1. 全部測試與檢查：`pytest`、`check_no_data.py --all`、`check_code_policy.py`、ruff；前端 lint、build、test。
2. `uv run python scripts/update_schema_lock.py`（升 `RECIPE_VERSION` 後）；`tablade validate` 跑一次用清單與萬用字元的 Recipe。
3. 開發畫面：工作表選「自訂」、加兩項、看「第一個檔符合」；切英文看一次。
4. GB18030：1 GB 的簡體假資料，量轉碼速度（和 cp950 比）。
5. `uv run tablade selftest`；打包後的自我檢測。
6. 完成後回報，等你說了才 commit。

## 重新評估（2026-11-29）

實際查過程式與量過之後確認、補上的地方：

1. **GB18030 切段安全（已驗證）**：把 Unicode 裡 GB18030 編得出來的 1,111,936 個非 ASCII 字（其中 1,087,996 個是 4 位元組）全部編碼一次，位元組裡有 0x0A 或 0x0D 的：0 個。在換行後面切段不會切斷字。
2. **GB18030 的速度（已量）**：Python 內建的 codec 解 104 MB 是 0.32 秒（322 MB/s），cp950 是 0.31 秒（338 MB/s），差不多。
3. **驗證器支援「字串或清單」**：Recipe 的規格從 pydantic 的 JSON schema 來，`sheet: str | list[…]` 會變成 `anyOf`；驗證器（`check`）已經處理 `anyOf`，不用另外寫型別檢查。清單不能空、不能重複這兩條要另外寫（驗證器與 pydantic 各一份）。
4. **舊的行為會變，要一起改的測試**：一般名稱沒有這張工作表，原本是錯誤（`InputError`「沒有工作表「X」（有：…）」），改成略過＋警告。用到這則訊息的測試有 5 處（`test_excel.py`、`test_xml_sheet.py`、`test_open_recipe.py`、`test_excel_staging.py`、`test_i18n_ingest.py`），跟著改成檢查警告；`excel.missing_sheet` 留著給警告用（訊息改成「…，略過」）。
5. **每個檔都略過時的那個 0 列來源**：名稱用第一個檔的名稱（`files` 裡本來就有它的 `SourceFile`，列數 0），parts 與 files 才對得上；`sample_plan`、`_line_sizes` 本來就跳過 0 列的檔（已確認）。
6. **處理紀錄與畫面的警告**：`file_warnings` 已經被畫面（`state.input.sources[].file_warnings`）與 `format_report`（CLI、錯誤報告）用到，加一種警告就兩邊都看得到；manifest 的 `inputs` 另外加 `skipped_sheets`、`available_sheets` 兩個欄位（manifest 的格式也要更新說明）。
7. **`RECIPE_VERSION` 只升一次**：兩部分如果分開 commit，第一個 commit 升到 1.4，第二個不再升（都在同一次發版之前）。
8. **寬鬆解碼不能吃掉後面的字**：GB18030 的規則照 cp950 現在的寫法，只有後面的位元組真的是合法的 trail 才一起換掉；不是的話只換一個 `�`，後面的 ASCII（例如換行、逗號）照樣留著。
9. **開啟 Recipe 的提醒**：用清單或萬用字元、第一個檔是 XML 試算表時，開啟時不知道會讀哪幾張（照 docs/open-recipe-plan.md 不掃描），「第一個檔符合」不顯示，沿用「載入後列出」的說明。
10. **舊版 App 開新的 Recipe**：寫了清單或 `gb18030` 的 Recipe 是 1.4，舊版（1.3）開啟時驗證器會報「Recipe 版本 1.4 比這裡支援的 1.3 新」（提示更新 Tablade），不會讀錯（已確認 `check_version` 的寫法）。

## 實作時改的地方

1. **GB18030 沒有「壞掉的 2 位元組字」**：2 位元組的範圍（lead 0x81～0xFE、trail 0x40～0x7E、0x80～0xFE）在 GB18030 裡每一個都有定義（使用者自訂區解成 Unicode 的私人使用區），Python 都解得開（逐一試過）。寬鬆解碼實際會碰到的是沒有定義的 4 位元組字（換成兩個 `�`）與斷掉的字（lead 後面直接換行之類，換一個 `�`、後面的字照樣留著）。規則照計畫寫（`transcode._gb18030_width`），測試改用真的解不開的 4 位元組。
2. **`excel.peek_columns` 拿掉**：只看欄位（完整檢查）改成在 `sources._peek_one` 裡依檔案的種類分開處理（xlsx 等走暫存、XML 試算表看開頭），沒有符合的工作表時回傳 `SKIPPED`、警告加進 `notes`；舊的 `excel.peek_columns` 沒有人用了。
3. **工作程序讀完就刪掉 `.started` 標記檔**：略過的檔沒有暫存的 Parquet，暫存資料夾裡只會剩那個標記檔；讀完（或讀不了）就刪，工作程序被結束時才會留著（用來分辨「讀到一半結束」）。
4. **schema lock**：兩部分都在還沒發布的 1.4 裡；第二部分改了編碼的說明時，lock 先還原成 1.3 的版本再重新產生（`update_schema_lock.py` 不讓同一個版本號的 lock 改結構）。
