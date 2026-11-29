# Tablade（暫定名稱）— 設計文件

> Table + Blade：資料整理的瑞士刀。
> 取代 Alteryx 的開源、本機執行、Power Query 式「一步一步」資料整理工具，最終輸出 Parquet 或 CSV。

---

## 1. 背景與目標

資料清洗時常會遇到大量、分成多個檔案、格式不乾淨的資料（CSV、TXT 報表、Excel）。常見做法是先手動合併成一個檔，再用 SQLite Browser 等工具篩選，流程繁瑣且不可重現。

**目標**

- 像 Power Query 一樣，以**線性步驟清單**（Applied Steps）整理資料，每一步可預覽、修改、停用、刪除。
- 可處理**多檔合併**、**爛格式檔案**（標題雜訊、空行、分段報表、Big5 編碼）。
- 最終輸出 **Parquet** 或 **CSV**（每個階段各自選），並附上記錄資料來源與處理過程的 **manifest**。
- 步驟存成 **recipe JSON**，同樣的 recipe 套用到新資料可重現結果。
- 在 **Mac 與 Windows** 上以**單一執行檔**執行，免安裝 Python。

**非目標（至少第一版不做）**

- 節點式畫布（Alteryx / KNIME 那種 DAG）
- 排程、伺服器模式、多人協作
- 連接資料庫或雲端資料來源
- 視覺化圖表

---

## 2. 限制條件

| 限制 | 對設計的影響 |
|---|---|
| 公司配發的電腦權限受管控、不可自行安裝套件 | 必須打包成單一執行檔（或解壓即用的資料夾） |
| 資料不可上雲 | 全部本機運算，不依賴執行時下載任何擴充；唯一的對外連線是啟動時向 GitHub 查最新版號（不送出資料、不下載） |
| 處理的資料可能含敏感資訊 | repo 內**永遠不得出現真實資料**（見 §11） |
| repo 從第一天就公開 | 程式碼、文件、commit 訊息、issue 都不得含真實資料或可識別的組織資訊（見 §11） |
| 目標電腦可執行 Electron 程式 | 未簽章程式至少不會全面被擋，但單一執行檔需實測（見 §10） |
| 筆電記憶體約 16GB | 大檔的預覽只用樣本（§8）、匯出用串流；大量 join / group-by 時要注意記憶體 |

---

## 3. 技術選型

| 層 | 選擇 | 理由 |
|---|---|---|
| 語言 | Python 3.12+（開發與打包用 3.13） | 開發快、AI coding 友善 |
| 資料引擎 | **Polars 2.x**（Python API，目前固定 2.1） | Python API 有正式的版本與棄用政策；Lazy API 適合把步驟串成查詢計畫 |
| 視窗 / UI 殼 | **pywebview 6.x** | 單一行程；JS 直接呼叫 Python（`js_api`），不開 port、不起 HTTP 服務；Windows 用 WebView2、Mac 用 WKWebView |
| 前端 | **React 19 + TypeScript + Vite**，UI 元件用 **shadcn/ui**（Radix + Tailwind CSS v4） | build 成單一 HTML 檔，以字串載入，不需要伺服器（見 §16） |
| 預覽表格 | TanStack Virtual（M2 引入） | 列與欄都能虛擬捲動、MIT、約 20 KB |
| Excel | `polars.read_excel`（calamine 引擎，需 `fastexcel`） | 快、純讀取 |
| 編碼 | Python 內建 codecs（`utf-8-sig`、`cp950`） | Polars `read_csv` 只支援 UTF-8 |
| Schema 驗證 | pydantic v2 | recipe JSON 驗證與型別 |
| 打包 | PyInstaller 6.x（`--onefile`，備案 `--onedir`） | 跨平台、成熟 |
| 套件管理 | uv（`uv.lock` 鎖定所有版本） | 開發、CI、打包用同一份鎖定檔 |
| CI | GitHub Actions（Windows / macOS matrix） | 自動產出可下載的執行檔 |
| 授權 | MIT | 依賴套件：Polars MIT、pywebview BSD、fastexcel MIT、PyInstaller GPL + bootloader exception（散布打包後的程式沒有問題）；Rust 模組用的 deflate64 MIT、PyO3 MIT（授權條文在 native/LICENSES/，也放進 App） |

**為什麼不選 Tauri / Electron**：Python 本身就要整包打包進去，Tauri 外殼小的優勢沒有意義，還要另外處理兩支程式之間的溝通；Electron 會多出 100MB 以上的 Chromium。

**保留彈性**：Polars 2.x 的 join / group-by 目前不能寫到硬碟。若遇到記憶體不足，可把那幾種步驟改交給 DuckDB 執行（兩者透過 Arrow 交換資料，幾乎沒有成本）。第一版不引入。

---

## 4. 整體架構

```
┌──────────────────────── pywebview 視窗 ────────────────────────┐
│  frontend/（React + shadcn/ui，build 成單一 HTML）                │
│   步驟清單 │ 資料預覽表格 │ 步驟參數表單 │ 警告 / 列數            │
│        │  window.pywebview.api.xxx()（Promise）                  │
└────────┼───────────────────────────────────────────────────────┘
         ▼
   api.py（JS bridge：只做參數轉換與錯誤包裝）
         ▼
   recipe/（schema 驗證）──► engine/run.py
                                 │  步驟（資料）→ Polars LazyFrame 操作
         ┌───────────────────────┼───────────────────────┐
         ▼                       ▼                       ▼
   ingest/                 steps/（每種步驟一個模組）    export/
   編碼轉換、逐行讀取、       純函式：                   輸出位置、Parquet / CSV、
   CSV / Excel、加行號        LazyFrame → LazyFrame      manifest

   cli.py：`tablade run recipe.json`（不開 UI，批次執行，也方便測試）
```

**核心原則**

1. **步驟是資料，不是程式碼**：recipe 只記「步驟類型＋參數」，由引擎（`engine/run.py`）對應成 Polars 操作。**不使用 `eval` / `exec` 執行使用者輸入。**「自訂」步驟的運算式也是：用標準函式庫的 `ast` 讀成語法樹、照白名單（語法表）一個節點一個節點轉成 Polars 的運算式，是**解讀、不是執行**（§7.2）。
2. **每個步驟都是純函式**：`apply(lf: pl.LazyFrame) -> pl.LazyFrame`（參數就是步驟 model 的欄位），不讀寫檔案、不碰 UI。
3. **UI 與引擎分離**：引擎可以只靠 CLI 完整運作；UI 只是呼叫引擎。
4. **可追溯**：每一筆輸出都能追回來源檔名與原始實體行號。

---

## 5. 讀檔層（Ingest）

### 5.1 讀取模式

| 模式 | 用途 | 產出欄位 |
|---|---|---|
| `text_lines` | 爛格式 CSV / TXT 報表：每一個實體行原封不動讀進來 | `__source_file`, `__line_no`, `line` |
| `zip_lines` | zip 裡的文字檔，和 `text_lines` 一樣逐行讀（不用先解壓縮）：`files` 是 zip 的清單，`members` 是 zip 裡要讀的檔（§5.4） | `__source_file`（「zip 的路徑/zip 裡的路徑」）, `__line_no`, `line` |
| `csv` | 乾淨的 CSV，交給 Polars 解析 | `__source_file`, `__line_no`, 各欄 |
| `excel` | xlsx / xlsm / xlsb / xls / ods，以及系統匯出的 XML 試算表（副檔名常是 .xls 或 .xml；看內容判斷），指定工作表（`sheet`，空白是第一個工作表；名稱或萬用字元，`*` 是全部工作表；或好幾項的清單） | `__source_file`, `__line_no`, `A`, `B`, `C`…（萬用字元或清單時多一個 `__sheet`） |
| `parquet` | Parquet 檔：欄位與型別照檔案（不是全部文字）；檔案自己帶的 `__` 開頭欄位改名成「原始…」的一般欄保留（`__line_no` → 原始行號） | `__source_file`（檔名）, `__line_no`（第幾列）, 各欄 |
| `stages` | 讀前面階段的結果（`"stages": ["階段A", …]`）；每個來源檔各自是一個來源，名稱是「@階段／檔名」（同一個名稱算同一個來源） | `__stage`, 上游的系統欄位（`__source_file`、`__line_no` 保留上游的，警告一路指回原始檔）, 各欄 |

- `text_lines` 是爛檔的預設模式。**不要讓解析器自動略過空行或猜測格式**，否則行號會跟原始檔對不起來。
- `__line_no` 從 1 起算，對應原始檔的實體行號（Excel 則對應工作表列號）。
- `excel`（`ingest/excel.py`，用 fastexcel）：**不把第一列當標題**，每一列都是資料，欄名是 Excel 的欄名 A、B、C…；上面的標題、說明列跟文字檔一樣用「移除前 N 列」「把第一列作為欄位標題」處理。每一格都讀成文字（數字是儲存格裡的值，不套用顯示格式：顯示成 `1,234.50` 的格子讀成 `1234.5`、`12%` 讀成 `0.12`；沒有時間的日期寫成 `2026-01-05`）。不是整數的數字取 15 位有效數字（Excel 本身的精度，`1/3` 讀成 `0.333333333333333`、公式算出的 `0.30000000000000004` 讀成 `0.3`），整數照原值；fastexcel 自己轉文字只留小數 9 位、百萬以上的金額會多出二進位的尾巴，所以有數字的欄再用數字讀一次對照（docs/xml-spreadsheet-plan.md「讀 xlsx 的數字」）。空白的列也保留（含最上面的，`skip_rows=0`），所以行號就是 Excel 的列號。fastexcel 不能串流讀，整張工作表會讀進記憶體（Excel 本身最多約 104 萬列），所以 2 MB 以上的檔改在工作程序裡讀（每個檔一個新的程序，`max_tasks_per_child=1`，讀完就結束、記憶體還給系統），每個工作表寫成暫存的 Parquet，主程序只拿到檔案路徑；好幾個檔時同時讀，估計的記憶體（檔案大小 × 25 ＋ 100 MB）加起來不超過可用記憶體的一半。依路徑＋大小＋修改時間＋工作表快取，預覽讀過的檔匯出時不再讀；只看欄位（驗證 Recipe）也走同一個快取。開不了工作程序時在主程序讀；工作程序讀到一半意外結束（多半是記憶體不夠）時直接報錯，不在主程序重讀（docs/excel-staging-plan.md）。不需要 pyarrow（`ExcelSheet.to_polars()`）。
- **看內容決定怎麼讀，不看副檔名**（`excel.file_kind()`，讀開頭 64 KB；完整的判斷流程見 docs/xml-spreadsheet-plan.md）：
  - 開頭是 `D0 CF 11 E0`（舊式 xls，或有設密碼的 xlsx）、`PK`（xlsx／xlsm／xlsb／ods）：fastexcel。副檔名和內容對不上時（例如其實是 xlsx、副檔名是 .xls）把內容交給 fastexcel 依內容判斷（多佔一份檔案大小的記憶體）。
  - 第一個字是 `<`、有 `urn:schemas-microsoft-com:office:spreadsheet`：**XML 試算表**（SpreadsheetML 2003，有些系統「匯出 Excel」產生的 .xls 其實是這種），走下面的串流讀法。
  - 其他（網頁表格、文字檔、一般的 XML、空的檔）：錯誤訊息說明它其實是什麼、該怎麼辦。
- **XML 試算表**（`ingest/xml_sheet.py`）：用 Python 內建的 expat 一邊解析一邊寫成暫存的 Parquet（§5.4），幾 GB 的檔也只用固定的記憶體。欄位和 xlsx 一樣；`ss:Index` 跳過的列補成空白列（列號和 Excel 一樣）、最後的空白列不算；合併格的值在左上那一格；註解（`<Comment>`）不讀。數字照原文（只去掉多餘的 0、正號與科學記號，不經過浮點數），日期、布林值、錯誤值的寫法和讀 xlsx 一樣。有 DOCTYPE、實體宣告的檔不讀。欄名照 Excel 的欄名（讀 xlsx 時 A 欄全空會整個往左移，是 fastexcel 的行為）。
- 文字的讀取方式遇到 Excel 的副檔名也看內容：內容是 Excel 讀得了的（上面的前兩種）就報錯，提示改選「Excel 工作表」；副檔名是 .xls、內容其實是文字的檔照樣讀，一般的 `.xml` 也可以逐行讀取。
- **選工作表**（`excel.select_sheets`，docs/sheet-select-gb18030-plan.md）：`sheet` 是空白（第一個工作表）、名稱、萬用字元（`* ? [ ]`，`fnmatch` 的規則），或好幾項的清單（`["明細*", "退貨"]`）。名稱與萬用字元都不分大小寫；名稱完全一樣的優先（ods 等的名稱裡可能真的有 `[`）；依檔案裡工作表的順序讀、同一張只讀一次。Excel 的工作表名稱不能有 `* ? [ ]`，萬用字元不會和名稱衝突。**某個檔沒有符合的工作表時略過那個檔**（名稱也一樣，以前是報錯）：`SourceFile` 照樣有一筆（列數 0、`skipped_sheets`、`available_sheets`），產生警告「「X」沒有符合「…」的工作表，略過（有：…）」，manifest 的輸入檔多 `sheets_skipped`；每個檔都沒有時讀進一個 0 列的來源，第一則警告寫「每個檔都沒有符合…」。開啟 Recipe 與驗證時也是提醒（不是錯誤）。
- **全部工作表**：工作表寫 `*`（萬用字元的一種）就讀每個檔的每一個工作表。每個工作表各自是一個來源（part 名稱是「檔名［工作表］」）：「移除前 N 列」「把第一列作為欄位標題」「向下填滿」這類分檔的步驟對每個工作表各自套用，「合併來源檔」的順序清單也列出每個工作表。多一個系統欄位 `__sheet`（排在 `__source_file` 後面）記工作表名稱；`__source_file` 仍是檔名。警告、點警告跳到那一列、manifest 的輸入檔與警告都帶工作表。「合併來源檔」之後不再分工作表（`__sheet` 改成空值）。
- **讀前面階段的結果**（`stages`）：上游還沒合併的話，這個階段照樣每個原始來源檔分別處理。`__stage` 記這一列是從哪個階段讀進來的
  （直接讀到的那個；再被下一個階段讀時改成新的），同一個檔在兩個階段各自處理後再附加也分得出來。
  來源用看得到的名稱分（「@階段／檔名」，含工作表）：名稱一樣的算同一個來源，依第一次出現的位置接起來
  （例如上游自己讀了兩個階段、裡面有同名的檔；`engine/run.py` 的 `stage_parts`）。資料在記憶體裡或串流都是同一種切法。
  欄位對齊成同一組（缺的欄是空值）；**同名欄的型別要一樣**，否則讀取時就報錯，指出哪一欄在哪個來源是什麼型別；
  整欄都是空值的不算衝突，小數位數不同時取位數多的（`sources.align()`，讀好幾個 parquet 檔時也一樣）。
- 以 `__` 開頭的欄位是系統欄位，UI 預設隱藏但可顯示，匯出時可選擇是否保留。每個階段有哪些系統欄位：
  - 一定有 `__source_file`、`__line_no`。
  - 讀好幾張 Excel 工作表（`sheet` 是 `*`、萬用字元或清單）多 `__sheet`；只寫一個名稱時沒有。
  - 讀前面階段的結果（`stages`）多 `__stage`，也帶著那些階段的系統欄位。
  - 「合併來源檔」之後多 `__orig_source_file`、`__orig_line_no`、`__orig_sheet`、`__orig_stage`（合併前有的才有，見 §8）。
  - Recipe 裡只有**條件**（篩選、將列進行分類、依條件複製欄位的 `conditions`）可以引用系統欄位，其他參數只能引用資料欄位；
    驗證器會檢查這一步之前有沒有那個系統欄位（`recipe/validator.py` 的 `_system_ref_issues`）。

### 5.2 編碼

- `encoding: "auto"`：依序嘗試 `utf-8-sig` → `cp950`；都失敗就報錯，並列出第一個無法解碼的位元組位置。
- 台灣 Windows 產出的「Big5」檔案實際上大多是 **cp950**（Big5 的超集），預設用 `cp950`，可手動指定 `big5hkscs`。
- 簡體中文（GBK、GB2312）用 `gb18030`（包含 GBK、GB2312；Python 內建的 codec，速度和 cp950 差不多）。**只能手動選**：簡體的檔用 cp950 多半也解得開、只是變成亂碼（「门店销售明细」解成「藷虛种忮隴牉」），用「解不解得開」分不出來，`auto` 不會選它（docs/sheet-select-gb18030-plan.md）。
- 轉碼在 Python 層完成，之後一律以 UTF-8 交給 Polars。要不要轉碼、轉完暫存成什麼，見 §5.4。
- **寬鬆解碼**（`decode_errors`，計畫在 docs/eudc-lenient-plan.md）：預設 `"error"`，用這個編碼解不開的字就報錯（例如 Big5 的造字區，Python 的 cp950 不認）。
  - 只有逐行讀取（`text_lines`、`zip_lines`）可以設 `"replace"`：解不開的字換成 `�`，照樣讀完。CSV 是交給 Polars 整份解析，換字後位置錯了很難察覺，所以不開放（pydantic 與驗證器都擋）。
  - 換字用自己的錯誤處理器（`transcode.py` 的 `tablade-lenient`）：cp950、Big5-HKSCS 的 lead byte（`81`～`FE`）後面接合法的 trail（`40`～`7E`、`A1`～`FE`）時，**兩個位元組一起換成兩個 `�`**，否則只換一個。Python 內建的 `replace` 只換前半個，後半個會漏出來（`8F 7C` 變成 `�|`，拆欄就錯位）；兩個 `�` 佔 2 格，「依固定位置拆欄」不會偏。GB18030 的 4 位元組字（`81`～`FE`、`30`～`39`、`81`～`FE`、`30`～`39`）也換成兩個 `�`；GB18030 的 2 位元組範圍每個都有定義（含使用者自訂區，解成 Unicode 的私人使用區），不會解不開。UTF-8 照內建的範圍換。換行 `0A` 不是 trail，所以不會被吃掉，切段規則照舊。
  - 字數（一個 2 位元組的字算 1 個）與前 10 個有換字的行（同一行只記一次）由每一段的轉碼一起算，照檔案順序加起來（平行轉碼的結果相同）。行號和 `__line_no` 一樣：`\n` 與單獨的 `\r` 都算換行（`transcode.LineCounter`；塊結尾的 `\r` 等下一塊才判斷），嚴格模式的錯誤訊息也是同一種算法。記在 `SourceFile.replaced`、`replaced_lines`，畫面的讀取資料面板、步驟清單的「讀取資料」、下方的警告分頁、命令列的報告、處理紀錄（§9 的 `inputs[].decode`）都看得到。換掉的字數超過總行數的一半時，警告多一句「可能選錯編碼」（編碼對、只是有造字的檔遠低於此；選錯時通常是行數的好幾倍）。
  - 合法的 UTF-8 檔照樣直接讀原檔。`auto`＋寬鬆：先照原本的流程嚴格地試 UTF-8 → cp950，有一個成功就沒有換字；兩種都失敗時，從第一個不合 UTF-8 的那一行起取最多 4 MB（zip 裡的檔用 UTF-8 失敗那一段，還在記憶體裡），兩種都寬鬆地解、數換掉的字數，選少的那個，警告寫「自動選了…」。一樣多時選 cp950（例如只有英數字和造字的檔，`8F 46` 當 UTF-8 解也只換 1 個，但 `F` 會漏出來），只有檔案開頭是 UTF-8 的 BOM 時選 UTF-8。
  - 嚴格模式的錯誤訊息，逐行讀取時後面提示「可以把『解不開的字』改成『換成 �』（Recipe：input 的 `"decode_errors": "replace"`）」。
  - 已知的限制：不同的造字都是 `��`，分不出來、也換不回來（之後要的話另加「cp950＋造字區」編碼，見計畫的「不做的事」）；UTF-8 的固定位置報表換字後可能偏。
- **換行**（`line_breaks`，計畫在 docs/line-breaks-plan.md）：預設 `"any"`，`\r\n`、`\n`、單獨的 `\r` 都算換行。每一筆都用 CRLF 結尾、某個文字欄位裡有人按了 Enter 時，那一筆會被拆成兩行。
  - 只有逐行讀取（`text_lines`、`zip_lines`）可以設 `"crlf"`：只在 `\r\n` 切行，欄位裡單獨的 `\n`、`\r` 照原樣留在那一行的 `line` 裡（要清掉用「清理文字」的「移除看不見的字元」，會換成空白）。CSV 本來就認引號；pydantic 與驗證器都擋其他讀取方式。預設值不寫進 Recipe，舊版的 Tablade 也能開沒用到的 Recipe。
  - 做法：`scan_lines` 只在 `\n` 切行、行尾的 `\r` 拿掉，單獨的 `\r` 本來就留在行裡。所以轉碼時（`transcode.decode_range`）單獨的 `\r` 不改，單獨的 `\n` 換成 `U+FDD0`（Unicode 的非字元），`_scan_one` 讀回來時換回 `\n`（一般的運算式，串流可以用）。原檔已經有 `U+FDD0` 時報錯。
  - UTF-8 的檔在 `_check_utf8` 一次讀完時順便數 `\r\n`、單獨的 `\n`、單獨的 `\r`（`transcode.EndingCounter`；跨兩塊的 `\r\n` 算一組）：選了 `crlf`、又有單獨的 `\n` 或 `\r` 時才轉成暫存檔，沒有時照樣直接讀原檔。
  - 切段（平行轉碼的 `segment_bounds`、zip 的 `_cut`）只在 `\r\n` 後面切；行號（`LineCounter(crlf=True)`、錯誤訊息、寬鬆解碼的行號）只算 `\r\n`。`__line_no` 就是第幾筆。
  - 留在行裡的換行有幾個、前 10 個在第幾行記在 `SourceFile.inner_breaks`、`inner_break_lines`，警告顯示在讀取資料、步驟清單、警告分頁、命令列的報告，處理紀錄記在 `inputs[].line_breaks`（§9）。
  - 擋錯：選了 `crlf`，留在行裡的換行超過 10 個、又比 `\r\n` 的一半多時報錯（整個檔只用 LF 換行，會讀成一行）。轉碼時一段一段收統計，在寫成 Parquet 之前就停下；zip 裡的檔一整段（4 MB）都沒有 `\r\n` 時也停下，不把整個檔放進記憶體。
  - 提示：`any` 時，檔案的換行 95% 以上是 `\r\n`、又有單獨的 `\n` 或 `\r`，讀取資料下面顯示提示（`line_break_hint`）：可以改成「只認 CRLF」。`tablade profile` 也寫同樣的提示。

### 5.3 多檔

- 每個階段的 `input.files` 是**檔案清單**：每一項是相對於 recipe 資料夾的路徑或絕對路徑，一律用 `/`。依清單順序讀取，同一項裡依路徑排序，同一個實際的檔只讀一次。
  - 路徑本身就是一個檔時直接用（檔名、資料夾名稱可以有 `[`、`?`，例如「明細[1].csv」）。
  - 不是檔、又有 `*`、`?`、`[…]` 時才當成 glob（`ingest/sources.py` 的 `expand`）。
- UI 的「瀏覽檔案」：recipe 資料夾裡（含子資料夾）的檔存相對路徑，其他位置存絕對路徑（用 `is_relative_to` 判斷，Windows 跨磁碟也不會出錯）。程式不會自己產生 `*`；需要時手動輸入路徑加入清單。另存到別的資料夾時，每一項依新位置重新決定相對或絕對。
- 每個來源檔各自掃描成一個 LazyFrame（`scan_parts()`），欄位對齊成同一組：欄位不一致時缺的欄補 null（效果同 `diagonal_relaxed`）。
- 每一列都帶 `__source_file`（recipe 資料夾裡的檔是相對路徑，其他是整理過的絕對路徑）。各檔分開跑步驟，到「合併來源檔」或寫出前才依清單順序接起來（§8）。

---

### 5.4 讀檔的流程：哪些檔要轉碼、暫存成什麼

每個來源檔在「準備檔案」（`ingest/sources.py` 的 `prepare()`）決定要不要轉碼、轉完暫存成什麼，再掃描成一個 LazyFrame（`_scan_one()`）。
之後的步驟、預覽、串流執行都只看這個 LazyFrame（`__source_file`、`__line_no`、資料欄），和檔案原本是什麼編碼、暫存成什麼無關。

| 讀取方式 | 檔案 | 要不要轉碼 | 暫存資料夾裡留下什麼 | 怎麼掃描 |
|---|---|---|---|---|
| 逐行讀取（`text_lines`） | UTF-8（有沒有 BOM 都一樣） | 不用 | 不寫 | `scan_lines(原檔)`，第 1 行的 BOM 去掉 |
| 逐行讀取 | cp950、Big5-HKSCS 等其他編碼 | 要 | **一段一段 zstd 壓縮的 Parquet**（約原檔的 1/10） | `scan_parquet(這些檔)`，照順序編行號 |
| 逐行讀取 | UTF-8，但有單獨的 `\r` 換行 | 要（統一換行） | 同上 | 同上 |
| CSV（`csv`） | UTF-8 | 不用 | 不寫 | `scan_csv(原檔)`，第 1 行是標題 |
| CSV | 其他編碼，或有單獨的 `\r` 換行 | 要 | **一整份 UTF-8 的 `.txt`**（約原檔的 1～1.5 倍） | `scan_csv(.txt)` |
| Excel（`excel`） | — | 不轉碼 | **每個工作表一個 zstd 壓縮的 Parquet**（`__line_no`、`A`、`B`…；2 MB 以上的檔在工作程序裡讀） | 每個工作表 `scan_parquet`，一個工作表一個來源 |
| Excel（`excel`），XML 試算表 | UTF-8、UTF-16 | 不轉碼 | **每個工作表一串 zstd 壓縮的 Parquet**（`__line_no`、`A`、`B`…） | 每個工作表 `scan_parquet(這些檔)`，一個工作表一個來源 |
| Parquet（`parquet`） | — | 不轉碼 | 不寫 | `scan_parquet(原檔)` |
| 讀前面階段（`stages`） | — | 不讀檔 | 看前面的階段：記憶體，或串流時的暫存 Parquet（§8） | 前面階段的結果 |
| zip 裡的文字檔（`zip_lines`） | cp950、Big5-HKSCS 等其他編碼 | 要 | 一段一段 zstd 壓縮的 Parquet | `scan_parquet(這些段)` |
| zip 裡的文字檔 | UTF-8 | 不換編碼，**但一樣寫暫存**（zip 裡的檔不能直接交給 Polars 讀） | 同上 | 同上 |

空的檔（0 bytes）不管哪種文字讀法都不轉碼、不寫暫存。

**1. 不用轉碼（UTF-8）**

1. 檢查編碼：一次 1 MB 從頭讀到尾，同時算 SHA-256、確認是合法的 UTF-8、看有沒有 BOM 與單獨的 `\r`（`_check_utf8`）。
2. 數行數：再掃一遍（`_count_lines`）。
3. 掃描：Polars 直接讀原檔。

**2. 逐行讀取、要轉碼**（`_stage_lines`）

1. 判斷編碼（`auto` 時）：先當 UTF-8 檢查；cp950 的檔通常很快就遇到不合 UTF-8 的位元組，接著依序試其他候選（§5.2）。試到一半失敗就丟掉這次寫的暫存，換下一個。
2. SHA-256：另開一條執行緒，從頭讀原檔算。
3. 切段：大約每 32 MB 在換行後面切一刀（`transcode.segment_bounds`）。cp950、Big5-HKSCS、GB18030、UTF-8 的多位元組字元裡都沒有 `0x0A`（GB18030 驗過每一個編得出來的字），所以不會切斷字。
4. 轉碼（`_segments`）：
   - 64 MB 以上、開得了工作程序時，最多 8 個工作程序同時把各自的段轉成 UTF-8 文字小檔（`transcode.transcode_segment`；工作程序不載入 Polars，每個幾十 MB）。
   - 比較小的檔，或開不了工作程序時，主程序自己依序轉。
   - 同時在路上（轉碼中，或轉好還沒被取走）的段最多「工作程序數 × 2」個：前面的段被取走了才送下一段。
5. 寫成 Parquet（`_write_lines`）：主程序照檔案順序取回每一段，用 `scan_lines(段).sink_parquet()` 寫成 `000000.parquet`、`000001.parquet`…（zstd，每個 row group 8,192 行），寫完馬上刪掉那段文字。
   單獨的 `\r` 已在轉碼時改成 `\n`、`utf-8-sig` 的 BOM 也在轉碼時拿掉，`\r\n` 由 `scan_lines` 處理：讀出來的每一行和「整份轉成 UTF-8 再 `scan_lines`」完全一樣。
6. 行數：加總每個 Parquet 記的列數，不用再讀一遍。
7. 掃描：`scan_parquet(全部的段, row_index_name="__line_no", row_index_offset=1)`。

暫存空間：轉碼途中是已經寫好的 Parquet 加上最多「工作程序數 × 2」段的文字（8 個工作程序時 512 MB 以內）；轉完只剩 Parquet。
實測：2 個約 1 GB 的 cp950 分段報表，轉完的暫存從 2.16 GB（一整份文字）降到 0.16 GB；準備檔案與串流匯出的時間不變（improve.md 第 10 項）。

**3. CSV、要轉碼**（`_transcode`，沒有改）

1. 判斷編碼、算 SHA-256、切段，和上面一樣。
2. 64 MB 以上時工作程序把**全部的段**轉成 `.partN`，主程序再依序接成一個 `.txt`，接完一段刪一段；比較小的檔由主程序一次轉完。
3. 數行數：再掃一遍接好的 `.txt`。
4. 掃描：`scan_csv(.txt)`。

CSV 不改成 Parquet：Polars 讀 CSV 一定要一整份檔，不管轉碼怎麼排程，最後都會有一整份 `.txt`；改成每段各自解析 CSV 再存 Parquet，欄數不符、空行的行為和整份讀不一樣（docs/parquet-staging-plan.md 的「CSV 為什麼不改」）。要省空間，可以改用「逐行讀取＋依分隔符號拆成多欄」（範例 `sales_detail` 就是這樣讀的）。

**4. zip 裡的文字檔**（`zip_lines`，`ingest/zip_lines.py` 與 `sources._stage_member`；計畫在 docs/zip-lines-plan.md）

1. 掃描（載入之前，畫面上馬上列出；12 個 zip 也是幾毫秒）：用 `files` 找出 zip，只讀每個 zip 尾端的目錄（不解壓），整理 zip 裡的路徑（`\` 換成 `/`、拿掉 `./`、資料夾項目不算；沒標 UTF-8 的檔名依序試 UTF-8 → cp950 → cp437），用 `members` 比對完整路徑（不分大小寫，`*` 不跨 `/`，`**` 是任何層數的資料夾）。每個符合的檔記大小、壓縮方式、有沒有密碼，並估計暫存空間（寫好的 Parquet 用「解開後大小 ÷ 5」估，加上轉碼途中的文字段：最多「工作程序數 × 2」段在路上，加上等著合寫成一個 Parquet 的 8 段），跟暫存資料夾所在磁碟剩下的空間比。
2. 先擋下（不能載入、匯出，原因寫在按鈕的提示與讀取資料的面板）：有密碼、不支援的壓縮方式、所有 zip 都沒有符合的檔、暫存空間不夠。**某個 zip 沒有符合的檔只是略過**，掃描清單標黃色，處理紀錄的 `archives_without_matches` 記下來。
3. 每個檔用哪種方式解壓，看 zip 目錄裡那個檔自己記的壓縮方式：不壓縮、Deflate、bzip2、LZMA 用 `zipfile`；Deflate64 從目錄記的位置讀出壓縮過的原始位元組，交給專案自己的 Rust 模組 `tablade_native`（`native/`，包 deflate64 crate；開發環境沒有編時掃描就標成不支援，發布的 App 一定有）。解壓在另一條執行緒先做（Rust 解壓時放開全域鎖），主程序同時切段、寫暫存。同一個 zip 裡可能混著用。不用 Python 的套件：inflate64 的記憶體會隨讀過的壓縮資料一路變大，stream-inflate 太慢（native/README.md）。
4. 解壓與轉碼（`_stream_segments`）：主程序依序解壓（同一個檔只能從頭依序解），約每 4 MB 在換行後面切段（`\n`，或後面不是 `\n` 的 `\r`），把那一段的位元組交給工作程序轉成 UTF-8 文字小檔（`transcode.transcode_bytes`），主程序照順序每 8 段合寫成一個 Parquet 並刪掉那些文字段（`_write_lines`，8 × 4 MB 約等於一般檔的一段）。同時在路上的段最多「工作程序數 × 2」個；比較小的檔或開不了工作程序時主程序自己依序轉。段比一般檔的 32 MB 小：段是用位元組在程序之間傳的，實測每段 16 MB、8 MB 時工作程序合計最高約 2.6 GB（大塊記憶體釋放後 macOS 的配置器留著不還），4 MB 時約 550 MB，速度一樣。
5. 編碼：`auto` 時先當 UTF-8 一邊解壓一邊寫暫存，**UTF-8 的檔只解壓一遍**；遇到不合 UTF-8 的位元組就丟掉已寫的暫存，用 cp950 從頭再解壓一遍。指定了編碼就只解壓一遍。每段記著它之前有幾個換行，轉不了時直接算出第幾行。
6. 同時算解開後內容的 SHA-256；讀到結尾時核對 CRC（不符是「zip 可能壞了」）。zip 本身的 SHA-256 另開一條執行緒跟著讀，同一個 zip 只算一次。
7. 來源的名稱是「zip 的路徑/zip 裡的路徑」（例如 `data/2026-01.zip/202601/HEADER_001.TXT`），依 zip 清單的順序、同一個 zip 裡依路徑排。處理紀錄的 `inputs[]` 多 `archive`（zip 本身的路徑、大小、SHA-256），`bytes`、`sha256` 是解開後的內容。
8. 快取的 key：zip 的路徑＋大小＋修改時間、zip 裡的路徑＋CRC＋壓縮後大小、編碼。
9. 實測：2 個 zip，各有一個約 1 GB 的 cp950 分段報表（共 3,696 萬行），準備檔案 3.8 秒、暫存最高 0.34 GB、轉完 0.16 GB，工作程序合計約 550 MB；串流匯出 24 秒，和讀解開後的檔一樣。Deflate64 的 1 GB 檔準備 3.1 秒（improve.md 第 11 項）。

**快取與清理**

- 準備好的結果依「路徑＋大小＋修改時間＋編碼＋讀取方式（逐行讀取或其他）」快取：同一個檔用逐行讀取與 CSV 讀，各有一份暫存。
- 暫存都在這次開著的暫存資料夾裡（逐行讀取的 Parquet 在以快取 key 命名的子資料夾），關閉視窗時刪除；當掉留下的下次啟動時清掉（§8）。
- 轉不了的字依檔案順序回報第一個（第幾行、哪個位元組），已經寫的暫存全部刪掉。

**掃描之後（所有情況共用）**

- 預覽：總共 20 萬行以內整份讀進記憶體；超過時每個檔取開頭與結尾當樣本（每檔最多前 10 萬行＋最後 1,000 行，所有檔加起來不超過額度，§8）。
- 匯出：小資料整份在記憶體裡算；大資料串流，每個檔各自跑步驟，到「合併來源檔」或寫出前才接起來，中間的結果暫存成壓縮的 Parquet、跑完就刪（§8）。

## 6. Recipe JSON 格式（v1）

```json
{
  "tablade_recipe": "1.0",
  "name": "明細整理範例",
  "stages": [
    {
      "name": "品項對照",
      "input": { "files": ["data/品項對照.csv"], "reader": "csv", "encoding": "auto" },
      "steps": [
        { "id": "a1", "type": "trim_clean", "columns": ["品號", "類別"] }
      ],
      "output_format": "csv",
      "output_file": "品項對照"
    },
    {
      "name": "預設階段",
      "output_format": "parquet",
      "input": { "files": ["data/明細_*.csv"], "reader": "text_lines", "encoding": "auto" },
      "steps": [
        { "id": "s1", "type": "remove_top_rows", "n": 4 },
        { "id": "s2", "type": "split_delimited", "delimiter": ",", "quote": "\"",
          "columns": ["日期", "門市", "品號", "備註", "金額"] },
        { "id": "s3", "type": "fill_down", "columns": ["門市"] },
        { "id": "s4", "type": "parse_number", "columns": ["金額"], "kind": "decimal", "scale": 2 },
        { "id": "s5", "type": "parse_date", "columns": ["日期"], "pattern": "slash", "calendar": "roc" },
        { "id": "s6", "type": "join", "right": "品項對照",
          "on": [{ "left": "品號", "right": "品號" }], "columns": ["類別"] }
      ]
    }
  ],
  "output": { "keep_system_columns": true }
}
```

（目前沒有測試檢查這個範例：改了以後用 `recipe/validator.py` 的 `validate()` 跑一次，確認沒有錯誤。）

**規則**

- `tablade_recipe` 是 recipe 格式的版本號（`MAJOR.MINOR`，規則見 §17.6），AI skill 共用同一個版本號。
- **階段**（`stages`）依序執行。每個階段是「一個輸入 → 步驟」：`name`（不能重複，也是引用名稱）、`input`、`steps`。
  只有一份資料時就一個階段，名稱用「預設階段」。舊的寫法（最外層直接放 `inputs` / `steps`）不收，開啟時報錯並說明新寫法。
- 後面的階段用名稱引用前面階段的結果（`"input": {"reader": "stages", "stages": [...]}` 讀它，或結合的 `right`）。
  只能引用**前面**的階段，所以不會有循環；第一個階段只能讀實際檔。中間階段沒有被用到、也不寫檔時，驗證器給提醒（`severity: warning`）。
- **輸出檔**：每個階段有必填的 `output_format`（`parquet` 或 `csv`），可以有 `output_file`（只填檔名，例如 `"明細"`；副檔名照格式補上）。
  最後一個階段一定寫檔，沒填時用 Recipe 的名稱（`明細.recipe.json` → `明細.parquet` 或 `明細.csv`）；中間的階段有填才寫，沒填就只是暫存的。
  寫出的檔一樣可以被後面的階段引用。
  - CSV 是 UTF-8 加 BOM（Excel 雙擊打開中文不會亂碼）；小數照原樣、日期 `2026-01-05`、日期時間 `2026-01-05 10:00:00`、空值是空白。
  - 後面的階段讀的是引擎傳下來的結果（記憶體或暫存資料夾的暫存 Parquet），不讀輸出檔，所以輸出格式不影響引用（`tests/test_large.py` 的 `test_later_stages_never_read_the_output_files`）。
  - CSV 輸出匯出後不提供完整模式（沒有存型別，也常被 Excel 改過再存），「輸出資料」照舊是抽樣模式；超過 Excel 的 1,048,576 列時，匯出摘要提醒。
  - 檔名的規則（`recipe/validator.py` 的 `output_issues`，驗證器與 Tablade 共用）：
    - 不能有路徑字元（`/ \ : * ? " < > |`）與控制字元，不能「.」開頭。
    - 不能是 Windows 的保留名稱：`CON`、`PRN`、`AUX`、`NUL`、`COM1`～`COM9`、`LPT1`～`LPT9`（不分大小寫，`CON.parquet` 也算）。
    - 主檔名最多 200 個位元組（UTF-8，中文約 66 個字；處理紀錄的暫存檔名會再長 28 個位元組，檔名上限一般是 255）。
    - 填了副檔名但跟格式不一樣時報錯。
    - 主檔名在同一個 Recipe 裡不能重複：不分大小寫，NFC 正規化後比（NFC／NFD 寫法不同的同一個字也算）；`明細.csv` 和 `明細.parquet` 也算，處理紀錄都是 `log/明細.manifest.json`。
  - 寫出的位置不能是任何一個階段的輸入檔，處理紀錄的位置（`log/主檔名.manifest.json`）也一樣比對；
    只差大小寫或 Unicode 組合方式的路徑也算同一個檔（`export/outputs.py` 的 `path_key`）。已經存在的檔直接覆蓋。
- 保留系統欄位、處理紀錄的設定在最外層的 `output`（`keep_system_columns`、`manifest`），套用到每個輸出檔；格式在每個階段的 `output_format`。
- 每個步驟都有 `id`（整份 Recipe 不能重複），並可加上 `"enabled": false` 暫時停用。
- recipe 只記檔名、**不記資料夾**：輸出檔一律寫到 Recipe 所在資料夾底下的 `output/`，處理紀錄寫到並排的 `log/`（`export/outputs.py`），
  視窗裡按「處理並匯出資料」不再開存檔對話框；命令列 `tablade run --out-dir 資料夾` 可以把 `output/`、`log/` 改建在別的資料夾底下。
  每個要寫的檔（輸出檔與處理紀錄）先寫成同一個資料夾裡的暫存檔，整個執行成功才一起改名成正式的檔（`engine/run.py` 的 `_Writes`）：
  - 跑到一半失敗時，之前的輸出檔維持原樣。
  - 改名到一半失敗時，已經換成新檔的全部還原（原本沒有的刪掉），處理紀錄也一樣：不會有的新、有的舊，輸出檔也不會配到別次的處理紀錄。
  - Windows 上改名前先確認每個已經存在的檔沒有被別的程式開著（例如開在 Excel 裡），有一個不行就都不動，請使用者關掉再試。
- **依資料決定結構的步驟**（把第一列作為欄位標題、拆成幾欄、樞紐），在**建立步驟的當下**先掃一次資料，把欄名和欄數寫死在 recipe 裡。之後套用到新資料時，若出現更多段數或新的欄位，產生**警告**，不默默增減欄位。
- recipe 本身可能含有敏感資訊（例如篩選條件裡的人名或公司名稱），所以**真實 recipe 也不得 commit**，repo 只放範例 recipe。

---

## 7. 步驟目錄

### 7.1 MVP（第一版）

已完成（下表全部）：`remove_top_rows`、`remove_bottom_rows`、`remove_blank_rows`、`promote_headers`、`split_delimited`、`split_column`、`conditional_copy`、`fill_down`、`remove_columns`、`select_columns`、`rename_columns`、`trim_clean`、`replace_values`、`parse_number`、`parse_date`、`filter`、`merge_files`、`classify_rows`、`extract_regex`、`split_fixed_width`。

| 類型 | 說明 | Polars 實作方向 |
|---|---|---|
| `remove_top_rows` | 移除前 N 列 | 每個來源檔各自 `slice(n)` |
| `remove_bottom_rows` | 移除最後 N 列 | 每個來源檔先數列數，再 `head(列數 − n)` |
| `remove_blank_rows` | 移除空白列：全部資料欄位都是空白的列（系統欄位不算） | 依全部資料欄位都是 null 或只有空白字元（含空字串）篩選 |
| `promote_headers` | 用目前的第一列當欄名，並移除那一列 | 建立步驟時讀取第一列內容，寫死在 recipe；執行時每個來源檔只讀開頭一列比對欄名（用建立步驟時同一套整理：空白補成「欄N」、重複的加 `_2`…，所以建立步驟的那個檔不會警告；真的不同時警告，仍用原本的欄名） |
| `split_delimited` | 把 `line` 依分隔符號拆成多欄（處理引號） | Polars 原生的正規表示式（`str.extract_all`）找出每一段：引號內的分隔符號不拆，兩個連續引號代表一個引號；不處理引號時 `str.split`。不呼叫 Python |
| `split_column` | 某一欄依分隔符號再拆；新欄名可以和來源欄同名（不保留來源欄時直接取代它） | `str.split_exact(sep, n)` 後用 `struct.field()` 一欄一欄取出（不用 `unnest`：和來源欄同名時會撞名）；`merge_into` 時用 `str.split` 的清單 |

兩個拆欄步驟的「段數比欄名多時」（`on_extra`）：`warn`（預設）捨棄多的段並警告；`merge` 併入最後一欄；`merge_into` 併回 `merge_column` 指定的欄（docs/split-merge-plan.md）：那一欄左邊的欄照順序取，右邊的欄從右邊往回數（第 i 段往後移「多了幾段」），中間那幾段用分隔符號接回去。給「某個文字欄裡有沒加引號的分隔符號、其他欄都很規矩」的檔用。用清單運算（`list.get` 的索引是運算式、`list.slice`、`list.join`），串流可以用。被併過的列產生警告（「多的段已併回『摘要』」，點警告可以跳到那一列）。`merge_column` 是這一步自己的欄名之一，表單用 `"ui": "own_name"`（選項是 `ui_from` 那個參數目前的值）。
| `conditional_copy` | 依條件複製欄位：符合條件（寫法和 `filter` 一樣）的列，把指定欄位的值複製到新欄位，其他列留空；不拿掉任何列。攤平分段報表時把段落標題的值複製出來，接著「向下填滿」帶到下面的明細 | `when(條件).then(欄).otherwise(None)`，一列一列處理 |
| `fill_down` | 向下填滿 | 每個來源檔各自 `forward_fill()`（各檔分開跑，不會填到別的檔） |
| `filter` | 條件篩選（等於、包含、開頭是、正規表示式、空值、數值比較）。文字與正規表示式條件把**空值當成空字串**：「不等於」「不包含」「不符合」會留下空值的列（和「排除＋肯定的條件」結果一樣；csv 的空白格與逐行讀取拆出來的空字串也一樣）；數值條件裡轉不成數字的值（空值、`inf`、`NaN`）都不符合。條件引用的欄不存在時是「欄位不存在」；正規表示式在驗證時就編譯一次（篩選、將列進行分類、依條件複製欄位的條件都一樣） | `filter(expr)`，條件用結構化參數組成，不接受任意字串運算式 |
| `merge_files` | 依指定順序把所有來源檔接成一份；`__source_file` 改成同一個名稱、`__line_no` 從 1 重編，之後「前 N 列」等步驟改對整份計算 | 合併型步驟（`combine()`）：照指定順序把各檔的流水線 `concat` 起來，每個檔只讀一次 |
| `remove_columns` | 刪除欄位：依名稱或依位置（第幾個資料欄），可以多選 | 欄位效果 `drop` 算出剩下的欄，`select`；欄不存在、位置超出範圍、刪光所有資料欄都是錯誤 |
| `select_columns` | 保留和排序欄位：只留下列出的欄，依清單順序排列 | 欄位效果 `select`，`select`；欄不存在、重複都是錯誤 |
| `rename_columns` | 改欄名：`{舊名: 新名}`，只列要改的欄 | 欄位效果 `rename`，`rename`；改完後不能重複（可以互換）、新名不能以 `__` 開頭 |
| `trim_clean` | 清理文字：去掉前後空白（含全形空白）、全形轉半形（預設只轉英數字與全形空白，中文標點不動；可選全部轉 NFKC）、移除看不見的字元（零寬空白、BOM、Tab 以外的控制字元；格子裡的換行換成一個空白，前後的字不會黏在一起）、合併中間的空白 | 全用原生運算：換行先換成空白，再 `str.replace_all(r"[\p{Cf}[\p{Cc}--\t]]")`、`str.replace_many`（英數字對照表）或 `str.normalize("NFKC")`、`str.strip_chars`。不用 `map_batches`（會違反串流規則） |
| `replace_values` | 取代文字：一個步驟可以列很多組「找 → 換成」，依序取代；部分相符、整格相符或正規表示式（換成可以用 `$1`；`$1x` 是第 1 個群組後面接 x，`$$` 是 $ 本身） | `str.replace_all(literal=…)`；整格相符用 `when(col == find)`；正規表示式在驗證時就編譯一次；「換成」裡的 `$1` 先改寫成 `${1}`（Polars 把 `$1x` 當成名叫 `1x` 的群組） |
| `parse_number` | 文字轉數字：千分位、括號負數 `(1,000)`、尾端負號 `1,000-`；精確小數（`Decimal`，指定位數、四捨五入）或整數 | 正規化字串後 `cast(Decimal(38, 18), strict=False)`，再 `round(mode="half_away_from_zero")`（直接 cast 是銀行家捨入）；原本有值、轉完是空值的列產生附行號的警告 |
| `parse_date` | 文字轉日期。**不自動判斷**：一定要先選樣式，再選民國年或西元年。樣式各是一個獨立的正規表示式（年/月/日、年-月-日、年.月.日、年月日、連寫），也可以自訂；正規表示式要剛好三個群組，依序是年、月、日 | `str.extract` 取出三個群組；民國年 1～3 位數、加 1911，西元年要 4 位數，位數不對算失敗（不會變成西元 115 年）；西元 0 年不存在，也算失敗；`str.to_date(strict=False)`（不能用 `pl.date()`：不存在的日期會讓整個執行失敗）；失敗的列產生附行號的警告 |
| `classify_rows` | 將列進行分類：依規則替每一列標上類別（段落、明細、小計…），結果放在**一般的資料欄**（預設名稱「類型」，可改；預覽看得到、篩選選得到，用完可以刪掉）。規則由上往下比對，第一條符合的就是那一列的類別；條件寫法和 `filter` 一樣 | `when/then` |
| `extract_regex` | 用正規表示式擷取：每個括號群組變成一個新欄（可保留原欄位），群組數量要和新欄名一樣多（驗證時用 Polars 編譯檢查） | `str.extract(pattern, i)` |
| `split_fixed_width` | 依固定位置拆欄：列印格式的報表用空白對齊，依每一欄的開始位置（第幾格，從 1 起）拆開；**中日韓文字、全形符號，以及 cp950 裡佔兩個位元組的符號（℃、×、±、※、①、Ⅰ、希臘字母、框線…）算 2 格**，也就是 Big5 報表的位元組數；最後一欄到行尾。建立步驟時從對齊的空白自動猜一次位置 | 原生運算：寬字後面補一個私用區的佔位字元，讓「一格＝一個字元」，`str.slice` 後再拿掉佔位字元。建立步驟時猜位置也用同一套算法（`one_cell_each`）；cp950 的符號清單（`CP950_SYMBOLS`）有測試用 Python 的 cp950 逐字檢查 |

**`classify_rows` 是處理分段報表的關鍵**：先分類（段落標題、明細…）→ 從段落標題擷取分組名稱（例如門市）→ `fill_down`（跨頁沒有重複段落標題也補得上）→ 用 `filter` 只留明細 → `split_fixed_width` 拆欄 → 轉型別。範例見 `examples/sales_report.recipe.json`（假資料由 `fixtures.sectioned_report()` 產生：多頁、多段、小計、總計、退貨）。依這個順序就不需要「只套用在某幾類的列」（`only_row_types`），先不做。

### 7.2 第二階段

已完成（M5 第一批）：`dedupe`、`unpivot`、`group_by`、`pivot`。和其他步驟一樣，**合併來源檔之前每個來源檔各自處理**（讀 Excel 全部工作表時每個工作表各自處理），合併之後才是整份一起處理；要整份一起彙總就先「合併來源檔」。`dedupe` 在「列」分類，其他三個在「彙總」分類。

| 類型 | 說明 | Polars 實作方向 |
|---|---|---|
| `dedupe` | 移除重複：依指定的欄判斷（不選代表整列都一樣才算），留第一筆或最後一筆；空字串和空值是不一樣的值 | 留第一筆：`unique(subset, keep="first", maintain_order=True)`。留最後一筆：`unique(keep="last")` 串流引擎不支援（整份放進記憶體），改成先讀一次找出每組最後一筆的位置（`collect_small`，記憶體只跟組數有關），再只留那些位置的列。留下的是原本的列，順序與行號不變 |
| `unpivot` | 取消樞紐（寬轉長）：把好幾欄攤開成「名稱、值」兩欄，沒攤開的欄保留；可以不展開空白的值。攤開的欄型別不一樣時全部轉成文字 | `concat_list(struct(名稱, 值)…)` → `explode` → `unnest`：一列展開成連續的幾列，每列都保留原本的行號。不用 Polars 的 `unpivot()`：串流執行時會打亂順序 |
| `group_by` | 群組彙總：依分組欄（只能是文字或日期欄）分組，算合計、平均、最大、最小、有值的筆數、不同值個數（這兩個都不算空值；空字串算一個值）、第一筆、最後一筆，另外可以加一欄「這一組有幾列」。**不選分組欄就是整個來源檔彙總成一列**；沒有資料的來源檔不產生彙總列 | `group_by(by).agg(…)`，整個來源檔時 `select(…)`；`__source_file`、`__sheet`、`__stage` 取 `first`（同一個來源裡是固定值），`__orig_*` 也取 `first`（每個來源已依行號排好，第一筆就是這一組最早的）；`__line_no` 是這一組第一筆的行號（`min`）。再依每組第一筆的**位置**（`with_row_index` 的最小值）排序＝每組第一次出現的順序；不用行號排：取消樞紐之後同一個行號有好幾列，分不出先後。排的是彙總後的少量資料，記憶體只跟組數有關 |
| `pivot` | 樞紐（長轉寬）：某一欄的值變成新的欄名，每一組一列。要變成欄的值在建立步驟時從資料讀出、寫死在 Recipe（表單上預設收起來只顯示一行，旁邊有「重新從資料讀取」「修改」；改了「樞紐表格欄依據欄位」而值沒手動改過時自動重新讀；不同的值超過 100 個時不默默截掉：新增步驟時不帶入、重新讀取時報錯，表單上說明原因並請使用者先篩選或換一欄）；資料裡多出來的值（**空值與空白也算**：那些列的值不在任何一欄）**不轉成欄**，產生附行號（這一組第一筆）的警告，寫第一個值與共幾種。沒有資料的格子是空值（不是 0；「筆數」也是） | 原生運算：`group_by(index).agg(對每個值：when(on == 值).then(values).彙總)`（第一筆、最後一筆用 `filter`；其他用 `filter` 的話，串流時資料會另外分給每一欄各算一次），這一組沒有這個值時給空值；另外記「沒轉成欄的值」的第一個與種數當暫存欄給警告用（不把全部的值接成一串：串流引擎不支援）。不用 Polars 的 `pivot()`：欄位要看資料才知道，不能串流 |

彙總類的步驟（`unpivot`、`group_by`、`pivot`，`reshapes = True`）輸出的列不再一對一對應輸入的列：之前步驟的暫存欄位不帶過去，串流執行時引擎在這一步之前先算好之前步驟的警告（見 §8）。

已完成（M5 第二批）：`join`（結合，「合併」分類；「合併來源檔」也移到「合併」）。附加查詢不另外做步驟：
讀好幾個前面階段的結果（`stages` 讀取方式），再用「合併來源檔」接成一份。

| 類型 | 說明 | Polars 實作方向 |
|---|---|---|
| `join` | 結合：`right` 是前面某個階段（右表就是它的結果），`on` 是好幾組「這一邊的欄＝右表的欄」（全部相同才算對到，型別要一樣，空值不算對到）；`how`：左連接（預設）、內連接、只留沒對到的（`anti`）、只留有對到的（`semi`）；`columns` 是要帶進來的右表欄（不能是鍵、不能和這一邊的欄同名）。**右表的鍵重複就報錯**（列出重複的鍵與右表的位置，每個行號寫在它自己的檔底下，不會默默多出列）；兩邊的鍵欄不存在都是「欄位不存在」（`warn_unmatched` 開著也一樣）；`warn_unmatched`（預設開）讓左連接、內連接沒對到的列產生附行號的警告 | `join(left_on, right_on, how, maintain_order="left", coalesce=True)`：串流時順序與行號不變（沒有 `maintain_order` 時順序會亂）。右表整份放進記憶體（hash table），左邊串流；鍵先轉成同一個型別的暫存欄再 join。沒對到的警告是對**輸入**檢查（`WarningCheck(on_input=True)`：內連接之後那些列就不在了），條件是鍵不在右表的鍵裡（`is_in`）。`per_file = False`：一列一列查表，結果和怎麼分檔無關。合併來源檔之前每個來源檔各自套用一次，右表的重複檢查與鍵只在 `bind()` 之後算一次（換了右表就重算） |

步驟需要其他階段的結果時，參數標 `ui: "stage"`、`stage_refs()` 回傳要用的階段；引擎在套用前用 `bind()` 交給步驟，
步驟用 `self.table(名稱)` 取得（`apply()` 仍是純函式，不讀檔）。驗證器與 session 也靠 `ui: "stage"` 找出引用。

已完成（M5 第三批）：`custom_expression`（自訂，「欄」分類的最後一個；docs/custom-expression-plan.md）。

| 類型 | 說明 | Polars 實作方向 |
|---|---|---|
| `custom_expression` | 自訂：一條 Polars 寫法的運算式算出新的一欄（`name`，不能蓋掉現有的欄），一列一列計算。只接受語法表（`recipe/validator.py` 的 `SYNTAX`，69 項，也是語法選擇器的目錄與 AI skill 的說明）裡的寫法；欄位只能用 `pl.col("…")`（可以讀系統欄位），`then`、`otherwise`、`pl.concat_str` 這些「運算式」的位置不能直接寫字串（Polars 會當成欄名），要寫 `pl.lit("…")`。合計、排名、上一列、`.over()` 這類要看其他列的寫法都擋下。`warn_null`（預設開）：用到的欄都有值、算出來卻是空值的列產生警告 | 驗證器的 `ExpressionScan` 用 `ast.parse(mode="eval")` 讀成語法樹（限制 2,000 字、500 個節點、50 層），檢查後轉成中間的樹；`steps/custom.py` 再轉成 Polars 的運算式，`with_columns` 接在最後。和 Polars 不一樣的地方：寫的小數是精確小數（從原始的文字讀），兩個小數相乘先轉成位數相加的小數、`/` 的被除數先轉成至少 6 位的小數（看型別用 `collect_schema()`，不跑資料）；`round` 預設四捨五入、小數 `round` 與 `cast` 讓位數變少時四捨五入並改位數；`/`、`//`、`%` 的除數是 0 時換成空值；小的整數轉成 `Int64`、`Float32` 轉成 `Float64`，一段時間（兩個日期相減）報錯並提示 `.dt.total_days()` |

未完成：`sort`、`conditional_column`、`add_index`。

### 7.2.1 型別

讀進來的資料一律是文字；型別只有在轉換步驟之後才會改變。型別分頁（下方「型別」分頁）顯示每一欄目前的型別。

| 型別 | 中文名稱 | 從哪裡來 |
|---|---|---|
| `String` | 文字 | 所有讀進來的資料欄（文字行、CSV、Excel 都讀成文字）、`__source_file`、`__sheet` |
| `Int64` | 整數 | `__line_no`；`parse_number` 選整數；`group_by` / `pivot` 的筆數、有值的筆數、不同值個數；`custom_expression` |
| `Decimal(38, N)` | 小數（N 位） | `parse_number` 選小數（精確小數，不是浮點數）；合計維持同樣的位數；`custom_expression`（相乘位數相加，最多 18 位） |
| `Date` | 日期 | `parse_date` |
| `Float64` | 浮點數 | `group_by` / `pivot` 的平均；`custom_expression`（有一邊是浮點數，或 `cast(pl.Float64)`） |
| `Null` | 空 | 整欄都是空值時；文字步驟把它當成文字 |

- 會改變型別的步驟：`parse_number`、`parse_date`、`group_by` / `pivot` 的彙總（合計、最大、最小、第一筆、最後一筆和原本的欄同型別），以及 `unpivot`（攤開的欄型別不一樣時轉成文字）。
- 會檢查型別的步驟：文字步驟（`trim_clean`、`replace_values` 等）只能用在文字欄；`group_by` 的分組欄與 `pivot` 的「每一列依哪些欄」只能是文字或日期欄；合計、平均只能用在數字欄（提示先用「文字轉數字」）。
- 型別分頁另外認得日期時間、是／否；是／否（`Boolean`）目前只有 `custom_expression` 的比較、`is_null()` 這類寫法會產生，日期時間沒有步驟會產生。

### 7.3 每種步驟都要提供

1. pydantic 參數 model
2. `apply()` 純函式
3. `describe()`：給 UI 顯示的一句話說明，例如「移除前 4 列」
4. `suggest(frame, context)`（如果需要）：新增步驟時依目前的資料給建議參數（例如欄名、欄數、帶入右鍵點選的欄位）
5. 單元測試（假資料）
6. 欄位效果宣告：這一步對欄位做了什麼（見 §17.5），驗證器不用資料就能檢查欄位引用
7. 範例：輸入假資料、參數、預期輸出；同時是單元測試，也會寫進 AI skill 的步驟目錄
8. 給 AI 的說明（`ai_notes`）：適用情境與常見誤用
9. 畫面的英文：`label_en`、`doc_en`、每個參數欄位的 `en()`（§16.8）

完整的做法與 `@register` 會檢查哪些項目，以 CLAUDE.md 的「新增步驟」為準。

---

## 8. 預覽與執行

- **讀檔**（`ingest/sources.py`）：不把整個檔案讀進記憶體。以 1 MB 分塊讀取，同時算 SHA-256、檢查是否為 UTF-8；UTF-8 檔直接交給 Polars 的 `scan_lines` / `scan_csv`（lazy、可串流），cp950 等其他編碼（或有單獨 `\r` 換行）的檔案先轉碼：逐行讀取暫存成一段一段壓縮的 Parquet，CSV 暫存成一整份 UTF-8 文字（各種情況的流程見 §5.4）。分塊不用更大：16 MB 的區塊解碼後釋放的記憶體，macOS 的配置器會留著不還，每個程序會長到幾百 MB 到 1.5 GB，1 MB 時固定在幾十 MB、速度一樣。暫存檔依「路徑＋大小＋修改時間＋編碼＋讀取方式」快取，**關閉視窗時刪除**（macOS 關視窗時不一定會跑 Python 的結束程序，所以不能只靠 atexit）。自我檢測畫面最下面列出暫存資料夾的位置與目前大小，可以按「開啟暫存資料夾」用檔案總管／Finder 打開（`desktop.py`，只開本機資料夾）。暫存資料夾裡有一個鎖檔，程式開著時一直鎖住；啟動時把沒有人鎖著的 `tablade-stage-*` 資料夾（上次當掉或被強制結束時留下的轉碼副本）清掉，另一個開著的 Tablade 正在用的不會動。**暫存空間：逐行讀取約原檔的 1/10（轉碼途中再多最多「工作程序數 × 2」段的文字），CSV 約原檔的 1.5 倍。**
- **平行轉碼**（`ingest/transcode.py`，只用標準函式庫）：64 MB 以上要轉碼的檔，在換行後面切成約 32 MB 的段，交給多個工作程序（`ProcessPoolExecutor`、spawn；CPU 核心數減 1，最多 8 個）同時轉：逐行讀取時段依序交出、同時在路上的段最多「工作程序數 × 2」個，每段由主程序寫成 Parquet；CSV 全部轉完再依序接起來（§5.4）。cp950、Big5-HKSCS、GB18030、UTF-8 的多位元組字元裡都不會出現 `0x0A`，`\n` 後面一定是一個字元的開頭，所以接起來的結果和單核心完全相同；`\r\n` 也不會被切開。SHA-256 一定要從頭讀到尾，由主程序另一條執行緒同時算。解碼錯誤依檔案順序回報第一個（和單核心相同的訊息）。只有開不了工作程序（受管控的電腦、`__main__` 不是檔案等）或工作程序意外結束時，才改用單核心（`PoolUnavailable`），這次開著的期間不再嘗試；讀寫檔的錯誤（暫存碟空間不足、檔案被鎖住…）照原樣回報，不改用單核心重來。工作程序第一次要轉碼時才開，「載入資料及預覽」「處理並匯出資料」「完整跑一次」與試跑（錯誤報告、`tablade validate --run`）跑完就關掉（`sources.release_workers`）：8 個工作程序合計約 260 MB，原本會一直留到關閉視窗；下次要轉碼再開（Mac 上不到半秒）。打包後的 App 靠 `__main__.py` 的 `multiprocessing.freeze_support()` 讓工作程序從同一個執行檔啟動；自我檢測有一項「多核心轉碼」確認這件事：不管核心數多少都實際開 2 個工作程序轉碼一次（CI 的 Windows 只有 2 個核心，平常會用單核心，不這樣做就測不到），訊息裡另外寫這台電腦的大檔平常用幾個工作程序。XML 試算表也用同一個工作程序池切段解析（§5.1、docs/xml-spreadsheet-plan.md），自我檢測的「讀 XML 試算表」同樣實際開 2 個工作程序解析一次，確認打包後的工作程序載入得了解析的程式。
- **預覽**：輸入不超過 `SAMPLE_THRESHOLD`（20 萬行）時整份讀進記憶體，每一步的列數是精確值；超過時只用**每個來源檔的開頭與結尾**當樣本（一次串流掃描取得），步驟的列數標示為樣本的。結尾的頁尾、合計也在樣本裡，「移除後 N 列」的預覽仍然正確（docs/memory-improve.md）：
  - 每檔最多前 `SAMPLE_HEAD`（10 萬）行＋最後 `SAMPLE_TAIL`（1,000）行；一兩個大檔時就是這麼多。
  - 所有檔加起來不超過**額度**（樣本在記憶體裡的大小，`sample_budget`）：min( 流暢上限 , max( 可用記憶體 × 5% , 實體記憶體 × 1% ) )，流暢上限 ＝ min( 256 MB , 32 MB × 執行緒數 )。按「載入資料及預覽」的當下算一次，平分給讀檔的階段；讀不到系統記憶體（`usage.system_memory`）時用流暢上限與 128 MB 取小的。環境變數 `TABLADE_SAMPLE_MB` 設成正整數時直接用這麼多 MB。檔很多時沒有上限的話，幾百個檔的樣本有幾千萬行，插入一個拆欄就把記憶體用完。
  - 每個檔分到多少（`sample_plan`）：先挑最多 8 個檔讀開頭 2,000 行，量一行在記憶體裡多大，換算成「原始檔每行大小」的比例；額度平均分給每個檔，比分到的小的檔整份取、剩下的再分給其他檔；每檔取到的行數裡結尾占 1/10。每檔至少前 200 行＋最後 20 行，檔多到下限加起來超過額度時等比例縮小，最少 20＋5 行。
  - 每個檔都整份取到時不算樣本（不標抽樣模式）。同一份 Recipe 在不同電腦（或記憶體狀況不同時）的樣本行數可能不一樣；畫面與錯誤報告寫出這次的樣本共幾行。
  - 試跑（「檢查並複製錯誤報告」、`tablade validate --run`）用同一份規則；匯出前的試跑每檔前 2,000 行、額度固定 32 MB（`TRIAL_BYTES`）。
- **快取**：以「輸入檔指紋＋前 k 步的 recipe 雜湊」當 key，快取每一步的預覽結果。修改第 k 步時，只需重算第 k 步之後的步驟。
  - 每一步一定存**數字**（列數、欄位與型別、來源、警告），步驟清單與預覽的列數、欄位都用數字；**表**只留幾張：每個階段的輸入與最後一步（後面的階段、結合的右表、「輸出資料」用），目前階段畫面上那一步與它的輸入（改參數時不用重算前面）。其他步驟算完下一步就放掉（`session.py` 的 `_kept_steps`）。
  - 要用到放掉的表時（資料格翻頁、欄位資訊、點警告跳到那一列、新增步驟的建議參數），從前面最近一張留著的表一步一步重算（`_step_frame`，用 `apply_step` 但不重算警告），中間的表算完下一步就放掉。點另一步時先放掉舊的表、等資料格要用時才重算：順序反過來峰值多 2～4 成。
  - 每一步都存表的話，會動到列的步驟（篩選、移除列…）每多一個就多一份整張表，記憶體隨步驟數變大；只存數字後不隨步驟數變。代價是點另一步要重算到那一步（額度 256 MB 的樣本約 1 秒以內）。量測見 docs/memory-improve.md 與 `docs/memory-improve-measure.py`。
  - 檔案有沒有變（`_source_key`：展開檔案清單、對每個檔 `stat`）一次 API 呼叫只檢查一次：一次 `state()` 會問十幾次，檔很多時（特別是 Windows）每個動作多好幾百毫秒。結果記在 `_key_memo`，最外層的 `with self._lock:` 放開時清掉（`_CallLock`），所以檔案有變最晚在下一次呼叫就會發現。
- **列順序**：讀檔時就依 `__source_file, __line_no` 排好，filter / with_columns 會保持順序，所以**步驟不排序**（排序在串流下會把整份資料放進記憶體）。Polars 2.x 的串流引擎在 join / group_by / unpivot 之後不保證順序，所以 `group_by`、`pivot` 依每組第一筆的位置排序彙總後的少量結果（不用行號：取消樞紐之後同一個行號有好幾列），`dedupe` 留第一筆時用 `maintain_order=True`、留最後一筆時先找出每組最後一筆的位置再篩（§7.2），`unpivot` 不用 Polars 的 `unpivot()`（見 §7.2）。
- **各檔分開處理**：資料在引擎裡是一串 part（每個來源檔一個 LazyFrame），每個檔各自一條流水線，到「合併來源檔」（`combines = True` 的步驟，`combine(parts)`）或寫出前才依序接起來。`per_file = True` 的步驟 `apply()` 一次只收到一個 part，不需要把每個檔的資訊套回每一列；需要整檔資訊（列數、第一列）時對這個 part 用 `collect_small()`。預覽（資料在記憶體裡）依 `__source_file` 把資料切成 parts，一列一列的步驟直接套在整張表上。要看整個來源檔的步驟（`group_by`、`dedupe`、`pivot`）也是 `per_file = True`：合併來源檔之前每個檔各自處理，合併之後就是整份。結合的右表是前面階段的結果（不是來源檔），所以不是合併型步驟。
- **串流規則**（新增步驟時必須遵守）：不用 window 函式（`.over()`）與 `replace_strict`，串流引擎不支援，會退回整份放進記憶體。`split_delimited` 用 Polars 原生正規表示式拆欄，不呼叫 Python。
- **完整執行**（`engine/run.py`）：小資料整份讀進記憶體、每步 `collect()`（`eager`）；大資料整條 lazy 查詢用串流引擎寫成暫存 Parquet，再寫出最後結果（`stream`）。試跑（`validate --run`、錯誤報告）在大資料時用樣本（`sample`）。
  - 警告：步驟用 `warning_checks()` 宣告「輸出上哪些列要警告」，可以引用自己留下的 `__w_<步驟id>_*` 暫存欄位。eager / sample 模式每一步收集一次；stream 模式暫存欄位一路保留到最後才收集，所以**只算最後還留著的列**。遇到彙總類的步驟（`reshapes = True`）或「合併來源檔」時，引擎在這一步之前先算好之前步驟的警告：彙總之後列的意義變了，合併之後來源檔與行號變了，在這裡先算才會指到原本的列。做法是把前面的結果串流寫成一段暫存 Parquet（跟階段之間的暫存檔一樣分檔寫、有進度，「執行（串流，第 1 / 2 段）」），警告從這份暫存檔算，後面的步驟也從它接著跑：原始檔只讀一次。前面沒有要算的警告就不切。對輸入檢查的警告（結合沒對到的列）也在套用那一步之前、從同一段暫存檔算。每項檢查一次查詢（列數和前幾筆一起算）；不只一項時進度顯示「檢查警告 2 / 3 項」。之前是每項檢查都從原始檔把整條流程重跑兩次：2 個 2 GB 的 cp950 檔、3 項檢查，光檢查警告就要 87 秒，整個匯出 119 秒、峰值 2.9 GB；改成分段後 40 秒、1.3 GB。
  - **合併來源檔留下原始位置**：合併後 `__source_file` 是合併的名稱、`__line_no` 從 1 重編，原本的來源檔、行號、工作表、階段存到 `__orig_source_file`、`__orig_line_no`、`__orig_sheet`、`__orig_stage`（再合併一次時保留最早的；群組彙總、樞紐取每組第一筆的）。警告與處理紀錄同時寫原始位置，例如「合併 第 37 行（原始：@文字明細／明細_02.csv 第 12 行）」。
  - **多個階段**：依序執行。eager / sample 模式每個階段的結果留在記憶體；stream 模式每個中間階段串流寫成暫存 Parquet（每一列多一個暫存的 part 編號，下一個階段讀回來時依它分開，每個來源各自處理），之前步驟的警告從這份暫存結果算（階段的結尾也是警告的邊界），執行完（不管成功或失敗）都刪掉。進度每個階段一段（「階段「X」：執行（串流）」；階段裡切了段時是「第 1 / 2 段」），讀前面階段的結果時位置用列號算。暫存 Parquet 的 row group 是 8,192 列（`STAGED_ROW_GROUP`）：預設一個檔只有一個 row group，串流讀回來時每條執行緒一次解開一整個，2 × 1 GB 的範例資料（範例 Recipe 最後加「合併來源檔」）峰值 3.2 GB；改小後 1.4 GB（2 × 150 MB 時 0.8 GB），速度一樣（improve.md 第 1 項、docs/improve-plan.md 第 1 批）。
  - stream 模式不提供每一步的列數（要多跑好幾遍資料）；每一步的列數看預覽或試跑。
  - **進度**（`engine/progress.py`）：Polars 的串流引擎執行中不會告訴 Python 做到哪裡。所以讀檔時每一列多一個暫存的位置欄（在所有輸入裡是第幾行），暫存結果用 `pl.PartitionBy(max_rows_per_file=…)` 分成大約 100 個檔寫（每 1% 一個），另一條執行緒每 0.2 秒看哪些檔寫完了、讀出位置欄，每個來源檔取看過的最大位置加起來，就是處理到第幾行（合併來源檔改了順序也算得對）。資料流裡完全沒有 Python：執行緒慢了只會讓進度更新得少一點。不用 `sink_batches` 把資料交回 Python：實測 Python 每批只要慢 1 毫秒，整個執行就慢一倍、記憶體從 1.4 GB 變成 5 GB 以上。實測（2 GB、3,678 萬列）：分檔寫與寫成一個檔一樣快（5.6 秒）、記憶體相同，約 85 次更新、間隔最多 0.3 秒，輸出逐列相同；位置欄約多 2% 的時間。進度視窗另外顯示這次動作已經過的時間；「寫出 Parquet」（或「寫出 CSV」）這一段（約占 15%）沒有百分比。
  - 實測（macOS arm64）：5 GB UTF-8 文字檔（8,560 萬行）開啟並產生預覽 20 秒、峰值記憶體 1.9 GB；串流匯出 62 秒、峰值 2.5 GB（各檔分開處理之前測的）。各檔分開處理後（範例 Recipe、串流執行）：2 個 1.5 GB 的檔 29 秒、峰值 2.4 GB（之前 51 秒、3.2 GB）；200 個 10 MB 的檔 23 秒（之前 57 秒）；1000 個 100 KB 的檔 15 秒（之前 106 秒）；19 個 10 MB 的檔合併並改順序 2 秒（之前 31 秒）。很多個檔時峰值記憶體略高（200 個檔 1.3 GB，之前 1.1 GB），約 100 個檔以上就持平。2 GB cp950 檔轉碼：單核心 9 秒（約 230 MB/秒），平行轉碼（10 核心、8 個工作程序）3 秒；記憶體主程序約 70 MB、每個工作程序約 70 MB，不隨檔案大小成長（改成 1 MB 分塊之前：單核心 1.5 GB、平行時每個工作程序 800 MB）。改寫前 1 GB 檔就要 10 GB 記憶體。
- **錯誤與警告**：轉型失敗、段數超出預期、新出現的欄位等等，集中顯示在 UI 的警告區，每一則都附上來源檔名和行號。

---

## 9. 輸出與可追溯紀錄

每個輸出檔 `output/xxx.parquet`（或 `xxx.csv`）各寫一份 `log/xxx.manifest.json`（處理紀錄，`export/manifest.py`；`output.format` 記格式）。「輸出資料」設定可以關掉（Recipe 的 `output.manifest`，預設開）；只試跑、不寫出檔案時不寫。
每一份只記跟這個輸出檔有關的：寫出它的階段，加上它往上讀到、結合到的階段（輸入檔、步驟、警告），單獨拿一個檔也查得到來源；`recipe.content` 仍是完整的 Recipe。
欄位名稱固定是英文；步驟說明（`steps[].description`，`describe()` 的結果）與警告訊息是匯出當時畫面的語言（下面的例子是中文畫面），同一份 Recipe 在中文、英文畫面匯出的處理紀錄，這兩項不一樣。

```json
{
  "tablade_manifest": "1.0",
  "tool": { "name": "tablade", "version": "1.4.2", "polars": "2.1.0" },
  "run_at": "2026-11-17T10:00:00+08:00",
  "mode": "eager",
  "recipe": { "name": "門市銷售明細整理", "sha256": "…", "content": { "…完整的 Recipe…": "" } },
  "inputs": [
    { "file": "data/明細_01.csv", "bytes": 123456, "sha256": "…", "encoding": "cp950", "rows": 120345 },
    { "file": "data/報表.txt", "bytes": 98765, "sha256": "…", "encoding": "cp950", "rows": 2048,
      "decode": { "replaced": 2, "replaced_lines": [1203, 1207] } }
  ],
  "steps": [
    { "id": "s1", "type": "remove_top_rows", "description": "移除每個檔案的前 2 列", "enabled": true, "rows": 120341, "warning_count": 0 }
  ],
  "warnings": { "count": 1, "items": [ { "step": "s5", "source_file": "data/明細_01.csv", "line_no": 88, "message": "「金額」的「N/A」不是數字，已改成空值" } ] },
  "output": { "file": "明細.parquet", "format": "parquet", "rows": 120300, "columns": ["日期", "…"], "bytes": 456789, "sha256": "…" }
}
```

- `recipe.sha256` 是 `recipe.content` 以排序過的緊湊 JSON 算出來的；完整的 Recipe 一起放進去，日後可以重跑。
- `inputs[].sha256` 讀檔時就算好了（和檢查編碼同一次讀取）；`output.sha256` 寫完後再讀一次輸出檔算。
- 串流執行沒有每一步的列數（`rows` 是 `null`）；警告沿用執行報告（每項檢查最多 100 則），`count` 是總數。
- `inputs[].rows` 是讀進來的資料列數：逐行讀取（`text_lines`、`zip_lines`）是行數；CSV 不含標題列（7 行的檔是 6）；Excel、Parquet 是列數。
- zip 裡的檔（`zip_lines`）：`inputs[].file` 是「zip 的路徑/zip 裡的路徑」，`bytes`、`sha256` 是解開後的內容，`archive` 是 zip 本身（`{file, bytes, sha256}`）。沒有符合的檔、略過的 zip 記在最上層的 `archives_without_matches`（`[{stage?, file}]`，有才寫）。
- 寬鬆解碼（`decode_errors: "replace"`，§5.2）換了字的檔多 `decode`：`replaced` 是換成 `�` 的字數，`replaced_lines` 是前 10 個有換字的行（同一行只記一次）；沒有換字的檔沒有這個欄位。
- 讀 Excel 時沒有符合的工作表、略過的檔多 `sheets_skipped`：`wanted` 是 `input.sheet` 寫的（一律寫成清單），`available` 是這個檔有哪些工作表；`rows` 是 0（§5.1）。
- 只認 CRLF（`line_breaks: "crlf"`，§5.2）時有換行留在行裡的檔多 `line_breaks`：`inner` 是留在行裡的換行數，`inner_lines` 是前 10 個在第幾行；沒有的檔沒有這個欄位。
- `output.columns` 只列資料欄：輸出檔保留了系統欄位（`__source_file`、`__line_no`…，「保留系統欄位」開著）時也不列在這裡。
- 處理紀錄也先寫暫存檔，和輸出檔一起改名（§6）：不會留下半個檔案，改名到一半失敗時一起還原。自我檢測的「完整執行範例 Recipe」也檢查 manifest 的 SHA-256。
- 有好幾個階段時：`stage` 記寫出這個檔的階段，`inputs[].stage`、`steps[].stage` 記是哪個階段的，`stages` 記它往上用到的階段的結果（列數、欄位；暫存檔會刪掉，不記雜湊）。
  警告從前面的階段讀進來時帶 `from_stage`，合併來源檔之後帶 `original`（合併前的來源檔、行號、工作表、階段）。
- 輸入檔的 SHA-256 加上 recipe 雜湊，可以證明「這份輸出是用這份 recipe，從這些原始檔產生的」。
- 每一步的列數變化可以直接拿來核對資料有沒有漏掉或重複。

---

## 10. 打包與發布

- **PyInstaller `--onefile`** 為主；**`--onedir`**（壓成 zip，解壓即用）為備案。
  - 單一執行檔每次啟動會先解壓縮到暫存資料夾（Windows 的 `%TEMP%\_MEI…`），可能比較慢、可能被防毒軟體誤判，也可能被 AppLocker 擋。
  - 實測參考：Linux 上 Python 3.13 + Polars 2.1 的最小 onefile 約 64MB，啟動約 0.9 秒。加上 pywebview、fastexcel 和前端後，預估 70 到 100MB。
- 前端 build 好的 `frontend/dist/index.html` 以 `datas` 打包；程式內用 `sys._MEIPASS` 取得路徑。
- **Rust 模組**（`native/`，解 zip 裡的 Deflate64）：uv 的 workspace 成員、dependency group `native`，用 maturin 編成 abi3 的擴充模組。開發時可以不裝 Rust（`uv sync` 預設不編）；發布的 App 一定要有：`scripts/build.py` 先確認 `import tablade_native` 成功，`tablade.spec` 明寫 `hiddenimports`，用到的 crate 的授權條文（`native/LICENSES/`）放進 App 的 `licenses/`。CI 的 test、build 都先用 rustup 裝固定版本的 Rust，再 `uv sync --frozen --group native`。
- `examples/*.recipe.json` 全部打包（`tablade.spec` 用 glob 找，`gui --smoke` 與 AI skill 的 `references/examples/` 用；`scripts/build.py` 檢查 skill 裡每個範例都在），`recipe/validator.py` 原始碼另外打包（§17.7）。
- Windows：pywebview 使用 Edge WebView2（Win10/11 通常已內建）。
- macOS：未簽章，第一次開啟要按右鍵 →「打開」，或執行 `xattr -dr com.apple.quarantine`。PyInstaller 不支援 macOS 的 onefile `.app`，所以 macOS 只發布 `Tablade.app`（onedir 包成 App）。
- **發布的產物**：Windows 只發 onefile（`tablade.exe`），macOS 只發 `Tablade.app`，另外附 AI skill 的 zip。Windows 的 onedir 不發布，onefile 被擋時用 `scripts/build.py onedir` 另外打包。
- **GitHub Actions**：在 `windows-latest` 和 `macos-latest` 上跑 `scripts/build.py --gui-smoke`（打包、自我檢測、視窗 smoke test、壓縮，本機與 CI 共用），上傳 artifacts。推 `v*` tag 時：
  1. `scripts/check_release.py` 檢查 tag 和 `src/tablade/__init__.py` 的 `__version__` 一致，不一致就停止發版（否則新版的 App 會以為自己是舊版，一直顯示「有新版本」）。
  2. 建立 Release，附上兩個平台的 zip 與 `tablade skill` 產生的 AI skill zip。
- **發版流程**：改 `__version__`（例如 `0.2.0`）→ commit、push → `git tag v0.2.0 && git push origin v0.2.0`。
- **M0 本機實測（macOS arm64）**：onefile 65MB、每次啟動約 4 秒（要先解壓縮）；onedir 191MB（其中 Polars runtime 佔 148MB）、壓縮後 62MB、啟動約 1.5 秒。

---

## 11. 真實資料防護（最高優先）

本 repo **從第一天就是公開的**，所以以下規則沒有例外。

1. **`.gitignore`** 預設排除所有資料檔（資料檔的部分；完整內容見 `.gitignore`）：
   ```gitignore
   *.csv
   *.tsv
   *.txt
   *.xlsx
   *.xls
   *.xlsm
   *.xlsb
   *.ods
   *.numbers
   *.parquet
   *.feather
   *.arrow
   *.ipc
   *.db
   *.sqlite
   *.sqlite3
   *.duckdb
   *.accdb
   *.mdb
   *.sav
   *.dta
   *.sas7bdat
   *.pdf
   *.doc
   *.docx
   *.zip
   *.7z
   *.rar
   *.manifest.json
   *.recipe.json
   recipes/
   data/
   output/
   log/
   tmp/
   .tablade-denylist
   # 例外：只允許範例 recipe 與文件
   !examples/**/*.recipe.json
   !docs/**/*.txt
   !requirements*.txt
   ```
2. **pre-commit hook**（`scripts/check_no_data.py`）：擋下以下情況：
   - 副檔名屬於資料檔的檔案（白名單路徑除外）
   - 超過 1MB 的檔案
   - 疑似身分證字號（`[A-Z][12]\d{8}` 且通過檢查碼驗證）、疑似統一編號（8 碼數字並出現在「統編」附近）的內容
   - 本機私有封鎖清單 `.tablade-denylist`（不進版控）裡列出的字詞，例如人名、公司名稱、專案代號
3. **測試資料一律由程式產生**：`scripts/gen_fixtures.py` 在測試時產生假資料，產生出來的檔案不 commit。
4. **程式不得有其他對外連線**（不做遙測、不下載擴充）。唯一例外是 `src/tablade/update.py`，對象只有 GitHub，不送出任何使用者資料；設定 `TABLADE_NO_UPDATE_CHECK=1` 就完全不連線：
   - 啟動時對 GitHub API 發一個 GET，只讀最新 release 的版號。
   - 有新版時起始頁顯示「更新並重新啟動」（不能自動更新時寫原因並給下載網址）。**按了才下載**這個平台的 Release 檔與 `.minisig` 簽章，網址寫死成 `github.com/<repo>/releases/download/v<版號>/<固定檔名>`，畫面只能指定版號，而且要比目前的版本新。
   - **自動更新（`selfupdate.py`）**：用寫死在程式裡的公鑰、以 Rust 模組的 `verify_minisign`（minisign-verify crate）驗章，簽章受保護的註解必須是 `tablade <版號> <檔名>`，對不上就不安裝。解壓到程式旁邊的暫存資料夾（擋掉跑出資料夾的路徑與連結、還原 macOS 的符號連結與執行權限），檢查內容（Windows 的 `MZ`、macOS 的 Info.plist 版號），再把**執行中**的程式改名讓開（`tablade.exe` → `tablade.exe.old`、`Tablade.app` → `.Tablade.app.old`）、放上新版，失敗就換回來。視窗關掉、暫存清掉之後由 `desktop.relaunch` 啟動新版（帶 `PYINSTALLER_RESET_ENVIRONMENT=1`），新版啟動時刪掉舊版。只有發布的 App 能更新（Windows onefile、macOS 不在 App Translocation 暫時位置的 `Tablade.app`、資料夾可以寫入）；從原始碼執行不會更新。
   - **簽章**：私鑰只存在 GitHub Actions 的 secret `TABLADE_UPDATE_SIGNING_KEY`；發版時 `scripts/sign_release.py` 用 minisign 簽章，簽完立刻用程式裡的公鑰驗一次才發布。
   - **HTTPS 的憑證**：打包一定用 uv 管理的 Python（CI 設 `UV_PYTHON_PREFERENCE=only-managed`，`scripts/build.py` 會檢查）。CI 機器上另外裝的 python.org Python，它的 OpenSSL 寫死在那台機器的資料夾找憑證，打包出來的 App 在別台 Mac 上驗不過 GitHub 的憑證。憑證驗不過時畫面另外寫「無法驗證 GitHub 的憑證」（`error_code` 是 `tls`），不和「連不上」混在一起。

   CI 加一道檢查（`scripts/check_code_policy.py`，用 AST 分析 `src/`）：
   - 除了這個檔案以外禁止 import `socket`、`http`、`urllib`、`requests`、`httpx` 等網路模組。
   - 禁止 `eval` / `exec` / `compile` / `__import__` / `importlib.import_module`（呼叫、取別名、從 `builtins` 取都算）。
   - 呼叫外部程式（`subprocess`、`os.system`、`os.startfile` 等）只有 `src/tablade/desktop.py` 可以（用系統的程式開啟本機資料夾、更新後啟動新版的 Tablade）。
   - Polars 的 `read_*` / `scan_*` 不能讀網址（字串裡有 `://`）或雲端（`storage_options`）。
   - Rust 模組（`native/`）：依賴只能是 `pyo3`、`deflate64`、`minisign-verify`，版本固定（`=x.y.z`），不能從 git 或本機路徑來；不能有 `build.rs`、`build-dependencies`、`dev-dependencies`；`.rs` 不能用 `std::net`、`std::process`、`unsafe`，`lib.rs` 要有 `#![forbid(unsafe_code)]`；`Cargo.lock` 要進版控。
   - 這是把關的工具、不是沙箱：刻意繞過（例如拼字串再 `getattr`）擋不住，也不檢查第三方套件。
5. README 明確寫出：「本 repo 不含、也不得含任何真實資料」。
6. issue、PR、commit 訊息同樣不得貼上真實資料或真實檔名；回報問題時用 `gen_fixtures.py` 產生的假資料重現。

---

## 12. Repo 結構

只列資料夾與主要的檔（細到每個檔的清單很容易過時；兩份 README 的「程式架構」是同一份的精簡版）。

```
tablade/
├── README.md / README.zh-TW.md   # 英文／繁體中文（內容同步）
├── DESIGN.md                     # 本文件
├── CLAUDE.md                     # 給 AI coding 的規則（見 §14）
├── improve.md                    # 討論過的改進（已完成的留作紀錄）
├── docs/                         # 各功能的實作計畫（完成後整理進本文件）、審查紀錄
├── LICENSE                       # MIT
├── pyproject.toml / uv.lock      # 固定版本：polars==2.1.*、pywebview、fastexcel、pydantic
├── .gitignore / .pre-commit-config.yaml
├── tablade.spec                  # PyInstaller 設定
├── src/tablade/
│   ├── __main__.py / app.py      # 進入點（打包後的工作程序靠 freeze_support）；pywebview 視窗
│   ├── api.py                    # JS bridge：參數轉換、檔案對話框、錯誤包裝
│   ├── session.py                # 編輯中的 Recipe：畫面狀態、每一步的快取、undo / redo
│   ├── cli.py                    # 命令列（§17.7）
│   ├── skill.py / profile.py     # AI skill 產生器；給 AI 助理看的資料檔摘要
│   ├── i18n.py / dtypes.py       # 畫面的語言（t()、en()）；型別的中英文名稱
│   ├── selftest.py / fixtures.py # 自我檢測；假資料產生器（測試、自我檢測、範例共用）
│   ├── usage.py / desktop.py     # 記憶體與暫存資料夾用量；開啟本機資料夾
│   ├── update.py / selfupdate.py # 查最新版號、下載新版（唯一的對外連線）；驗章、換檔（§11）
│   ├── recipe/                   # schema.py（pydantic、RECIPE_VERSION）、validator.py（只用標準函式庫）、spec.py、recipe-schema.lock.json
│   ├── ingest/                   # encoding、text_lines、csv_reader、excel、xml_sheet（XML 試算表）、sources（glob、轉碼、讀取、對齊欄位）、transcode（平行轉碼）
│   ├── engine/                   # run.py（依序套用步驟、警告、寫出 Parquet / CSV）、progress.py（串流的進度）、check.py（驗證＋試跑）
│   ├── steps/                    # base.py、registry.py，每類步驟一個模組；__init__.py 的匯入順序就是顯示順序
│   └── export/                   # outputs.py（輸出位置與檔名檢查）、manifest.py（處理紀錄）、parquet.py
├── frontend/                     # Vite + React + TypeScript + shadcn/ui（見 §16）
│   ├── vite.config.ts            # 單一檔案輸出、build 時注入 CSP
│   └── src/                      # App.tsx、bridge.ts（與 api.py 對應）、i18n.ts、mock.ts（只在 dev 載入）、
│                                 # components/（含 form/ 與 shadcn/ui 的 ui/）、lib/、styles/shadcn-tailwind.css
├── assets/                       # icon.svg（原始檔）；icon.ico / icon.icns / icon.png 由 make_icons.py 產生
├── examples/                     # 範例 recipe（搭配 gen_fixtures.py 的假資料）：sales_detail、sales_report、sales_excel、sales_combined
├── scripts/                      # gen_fixtures、gen_frontend_dev_data、check_no_data、check_code_policy、check_i18n、
│                                 # check_release、update_schema_lock、build（打包＋自我檢測＋壓縮）、make_icons
├── tests/                        # pytest：test_steps.py（步驟）、test_large.py（stream＝eager）、test_golden.py（範例的預期輸出）、
│                                 # test_session.py、test_i18n*.py…
└── .github/workflows/            # test.yml、build.yml
```

---

## 13. 里程碑

| 階段 | 內容 | 完成標準 |
|---|---|---|
| **M0 環境驗證** | 最小 pywebview + Polars 程式，用 onefile 和 onedir 各打包一次 | **在目標 Windows 筆電（權限受管控的公司電腦）上能開出視窗，並讀一個 CSV 寫出 Parquet**（✅ 完成：已在公司電腦上確認 onefile 版可以開啟） |
| M1 引擎 | recipe schema（版本 `MAJOR.MINOR`、schema lock）、registry（含 §7.3 的 8 件事）、ingest（text_lines / csv）、compiler、CLI（`run` / `validate` / `schema`）、MVP 中的 8 種步驟 | `tablade run examples/sales_detail.recipe.json` 產出正確結果，測試全過（✅ 完成） |
| M1.5 AI skill | probe skill 實測沙箱、`tablade profile`、skill 產生器、單一檔案驗證器（§17） | Copilot 載入 skill 後，能依描述寫出通過驗證的範例 recipe（程式已完成，等 Copilot 實測） |
| M2 UI | 步驟清單（新增、排序、停用、刪除）、預覽表格、參數表單、匯入 recipe（版本檢查、錯誤報告）、下載 AI skill | 不寫 JSON，也能在 UI 完成範例整理流程（✅ 完成） |
| M3 台灣格式與留痕 | parse_number、parse_date（民國）、trim_clean、replace_values、remove_columns、select_columns、rename_columns、型別分頁、manifest | 輸出附 manifest，警告附行號（✅ 完成） |
| M4 多檔與 Excel | glob、diagonal concat、excel reader、classify_rows、extract_regex、split_fixed_width | 分段報表的範例可以完整攤平（✅ 完成） |
| M5 進階步驟 | dedupe、unpivot、group_by、pivot；多階段 Recipe、parquet 讀取、join（結合）、附加查詢（讀好幾個階段＋合併來源檔）。不做匯出 Python 腳本 | 範例 `sales_combined.recipe.json`：文字與 Excel 明細各自整理後附加、到品項對照表查類別 ✅ |

**M0 要最先做**：它決定單一執行檔這條路走不走得通。已在權限受管控的公司電腦上確認 Windows onefile 版可以開啟，所以 Windows 只發布 onefile（§10）。

---

## 14. 給 AI coding 的規則

規則只放在 [CLAUDE.md](CLAUDE.md)（公開 repo 規則、新增步驟、串流規則、前端規則、每次修改要跑的檢查），這裡不另外留一份。

---

## 15. 待決事項

- [ ] 正式名稱：Tablade（首推）／Helvetab／Bladeframe；中文名可以叫「瑞刃」
- [x] 前端框架與預覽表格元件：React + Vite + TypeScript + shadcn/ui，表格用 TanStack Virtual（見 §16）
- [ ] 第一版的資料量目標（單檔最大幾 GB／幾千萬列），以決定是否需要提早引入 DuckDB
- [ ] recipe 預設存放位置（跟資料放在一起，或放在使用者指定的資料夾）
- [ ] 是否需要「每一步顯示等效的 Polars 程式碼」給檢查的人看
- [ ] Copilot 沙箱的 Python 版本、skill 的 script 能否讀取聊天中上傳的檔案（用 probe skill 實測，見 §17.3）

---

## 16. 前端架構

### 16.1 硬限制

| 限制 | 影響 |
|---|---|
| 不開 HTTP server，HTML 以字串交給 WebView2（`NavigateToString`） | **整份 HTML 必須小於 2 MB**；`scripts/build.py` 與測試都會檢查 |
| Chromium 在 `file://` 下會擋 ES module script | 不能直接用 `file://` 載入 Vite 的多檔產物，必須合併成單一 HTML（`vite-plugin-singlefile`） |
| pywebview 的 JS bridge 內部用到 `eval` | CSP 必須保留 `'unsafe-eval'` |
| 完全離線 | 不載入外部字型（用系統字型，含繁中）、圖示以 data URI 內嵌 |

### 16.2 技術選型

- **React 19 + TypeScript + Vite**：元件化、有型別、AI 輔助支援最好；`npm run build` 先跑 `tsc -b` 型別檢查。
- **shadcn/ui**（Radix 為底層、Nova 主題、Tailwind CSS v4、lucide 圖示）：元件原始碼直接放在 `src/components/ui/`，需要時用 `npx shadcn@latest add <元件>` 加入。
  - 不把 shadcn CLI 裝成依賴（它會帶進數百個套件和安全性警告）。它唯一需要的 `tailwind.css` 已複製到 `src/styles/shadcn-tailwind.css`（MIT）。
  - 主色：圖示用 `#fd5108`；按鈕底色用深一階的 `#d03f00`（白字對比 4.7:1），深色模式用 `#ff7a3d`。
- **lint**：oxlint，開啟 `react/no-danger`（禁止 `dangerouslySetInnerHTML`）。
- **真正會出貨的套件**只有 react、react-dom、radix-ui、lucide-react、class-variance-authority、cn；其餘都是 build 工具。

### 16.3 載入方式

- 正式版：`npm run build` → `frontend/dist/index.html`（JS、CSS、圖示全部內嵌，目前約 700 KB、gzip 後約 200 KB；上限 2 MB）→ PyInstaller 打包 → `app.py` 讀成字串交給 `create_window(html=...)`。
- CSP 只在 build 時注入（`vite.config.ts`），dev server 才能用 HMR。
- 開發：`npm --prefix frontend run dev` 啟動 Vite，再用 `TABLADE_DEV_URL=http://localhost:5173 uv run tablade` 讓視窗載入 dev server（只接受 localhost）。也可以直接用一般瀏覽器打開 dev server，`bridge.ts` 會在找不到 pywebview 時改用 `mock.ts` 的假 API。

### 16.4 狀態與溝通（M1 起）

- **狀態放在 Python**：recipe、目前選到的步驟、預覽快取、警告、undo / redo 都由 Python 的 session 管理。前端呼叫指令（`add_step`、`update_step`、`move_step`、`toggle_step`、`delete_step`、`select_step`），每次拿回一份新的畫面狀態：步驟清單（含 `describe()`、列數變化、警告數）與目前步驟的參數。
- **會改變狀態的呼叫依序送**：pywebview 每次 JS 呼叫都在新的 thread 執行，所以前端把改變狀態的呼叫排成一列、一個一個送（Python 收到的順序就是按的順序，例如 ⌘S 一定在名稱送出之後；`App.tsx` 的 `call`）。
  - 送其他指令（刪除、移動、切換、復原、存檔…）之前，先送步驟表單還沒送出的草稿，草稿才不會寫到刪除、移動後遞補上來的步驟（§16.5）。
  - `update_step(index, values)` 的 `values` 帶著步驟的 `id`，和第 index 步現在的 id 不同時 Python 拒絕。
  - 會改變 Recipe 或畫面狀態的方法都直接回傳新的 `state`（匯出 `export_parquet` 也是），前端一次呼叫就能更新畫面。
- **最新的結果才算數**：`state.preview.key` 是預覽內容的指紋，`rows()`、`column_info()` 回傳同一個 `key`，可以比對是不是同一份內容。
  前端換步驟或 key 變了時丟掉快取、世代編號加一，還在路上的舊回應回來時編號不同就丟掉（`PreviewGrid.tsx`）。
- **表格分頁取資料**：`rows(step, offset, limit)`（`step` 是第幾步，-1 是這個階段的輸入；一次最多 1,000 列）只回傳畫面看得到的那一段，
  回傳 `{offset, total, columns, rows, key}`，`rows` 是一列一個陣列。
  - 取資料失敗的那一頁不自動重試（避免一直失敗一直要），表格上面寫原因、可以按「重試」。
  - 列數太多時分段顯示：一段最多 50 萬列（瀏覽器對單一元素的高度有上限），上面切換是哪一段。
- **長時間工作**：完整匯出、掃描大檔在 Python 背景執行，進度寫進 pywebview 的 `window.state`（`progress`、`run`、`usage`），前端監聽 `pywebview.state` 的 `change` 事件。
- **檔案的路徑**：開檔、存檔的對話框由 Python 開；檔案清單也可以手動輸入路徑（`add_file_entry`，§5.3），`state` 裡也直接有完整路徑（`recipe.path`、`base_dir`、檔案清單），所以前端可以指定任意路徑。
  頁面不載入任何外部內容（CSP 是 `default-src 'none'`，§16.1），能呼叫這些方法的只有 Tablade 自己的前端。
- **錯誤報告**：「檢查並複製錯誤報告」的報告文字與問題清單由 `error_report()` 回傳（同一次檢查、畫面目前的語言），不放在 `state` 裡。
- **警告數**：`state.preview.warnings` 最多列 200 則，實際的數量是 `state.preview.warning_count`。
- **M2 實作**（`src/tablade/session.py`）：
  - 步驟以原始 dict 保存，參數還不合法的步驟也能留在清單裡；計算到第一個錯誤的步驟為止；選的那一步算不出來時不拿前面步驟的結果充數，改寫原因（§16.6 的「算不出來的步驟」）。
  - 每一步的結果依「input ＋ 到這一步為止的步驟」的雜湊快取；改第 k 步時，前面的步驟直接沿用。
  - 新增步驟時，各步驟的 `suggest(frame, context)` 依目前的資料給建議參數：判斷分隔符號（會處理引號）、從第一列抓欄名、帶入右鍵點選的欄位或值。
  - 存檔時去掉跟預設值相同的參數；另存到別的資料夾時，檔案清單依新位置重新決定相對或絕對路徑。
  - **開檔流程**：程式一開沒有 recipe，只能「新增 Recipe」（先跳存檔視窗命名，立刻寫出空的 recipe 檔）或「開啟 Recipe」。開啟時檢查 Recipe 不讀 Excel、XML 試算表的內容（§17.4），畫面馬上出來；XML 試算表的「工作表」選單要等「載入資料及預覽」讀過整個檔才列出（`state.input.sheets_pending`）。在「讀取資料」用「瀏覽檔案」或手動輸入路徑建立檔案清單。工具列有兩顆按鈕，都是處理**全部階段**：
    - **「載入資料及預覽」**：依序讀每個讀實際檔的階段（大檔讀樣本），算出每一步的預覽；要調步驟時才需要。清單上的檔都找得到才能按；每個階段都已經載入、檔案與設定也沒變時變灰，再按只會重讀有變更的階段。資料**不會自動讀**：改了檔案清單、讀取方式、編碼，或檔案在磁碟上被改過，那個階段的預覽就清空，要再按一次。
    - **「▶ 處理並匯出資料」**：**不用先載入**。每個讀實際檔的階段都有檔案、都找得到，沒有步驟錯誤、輸出檔名也沒錯時才能按（不能按時滑鼠移上去寫原因，原因在 Python 算：`state.actions`）。沒用載入的資料預覽過時，先用每個檔的前 2,000 行把全部階段試跑一次（`session.TRIAL_HEAD`），有錯就停下、指出是哪個階段的第幾步並可以「前往這一步」，不會白跑大檔；預覽過、每一步都算得出來時略過試跑。
    「讀取資料」裡只留檔案清單與狀態（已載入、還沒載入、設定已變更）。
  - 點警告時用 `find_row` 找到那一列在預覽中的位置並捲過去。
- **前端開發**：`scripts/gen_frontend_dev_data.py` 用假資料跑一次範例 recipe，產生 `frontend/src/dev/sample.json`（不進版控）；在一般瀏覽器開 dev server 時，`mock.ts` 用它模擬 API。

### 16.5 參數表單從 pydantic schema 自動產生

每種步驟的參數 model（§7.3）就是表單的唯一來源，前端沒有任何步驟專屬的表單程式碼。

1. Python 用 `Model.model_json_schema()` 產生 JSON Schema，連同目前的參數值與「上一步的輸出欄位」一起交給前端。
2. 前端依 schema 的型別挑元件：

| JSON Schema | 元件 |
|---|---|
| `type: string` | Input |
| `type: integer` / `number` | 數字 Input |
| `type: boolean` | Switch |
| `enum`（來自 `Literal[...]`） | Select；選項文字用 `ui_labels`，選到的選項有 `ui_option_hints` 時顯示在下面（例如日期樣式的正規表示式） |
| `type: array` + `items: string` | 可增減的標籤輸入 |
| `ui: "new_columns"` | 新欄名的標籤輸入（`NewColumns`，至少一個） |
| `ui: "int_list"` | 整數清單的文字框，用逗號或空白分隔（例如固定位置拆欄的開始位置）；還沒打完的值不會被蓋掉 |
| `ui: "column"` / `ui: "columns"` | 欄位選擇器（單選 / 多選），選項是上一步的輸出欄位 |
| `ui: "column_positions"` | 依位置勾選欄位（顯示「2 門市」，存的是第幾欄） |
| `ui: "column_order"` | 保留和排序：上面是保留的欄（上下移、移除），下面是沒保留的欄（勾選加到最後） |
| `ui: "rename_map"` | 改欄名：每個欄位一列，旁邊填新名稱（空白代表不改），存成 `{舊名: 新名}` |
| `type: array` + `items` 是物件的 `$ref` | 每一項一個框，依子 schema 畫欄位，可以新增、移除（例如取代文字的「找 → 換成」） |
| `ui: "regex"` | 正規表示式的文字框（有範例提示；沒有即時測試，錯誤在 Python 驗證後顯示） |
| `oneOf` + `discriminator` | 先選類型，再顯示對應的子表單（例如篩選條件「等於 / 包含 / 數值比較」） |
| `ui: "option_cards"` | 選項卡片：每個選項一張，上面是小圖、標題、說明（`ui_option_icons`、`ui_option_hints`；例如結合的方式） |
| `ui: "source_files"` | 來源檔的順序（合併來源檔）：列出目前的來源檔，上下移；不知道有哪些來源檔時改成標籤輸入 |
| `ui: "stage"` | 選前面的階段（結合的右表），旁邊有「前往」；右表是樣本時有「完整跑一次」 |
| `ui: "expression"` | 運算式的編輯框（自訂）：原生 `textarea` 疊在語法高亮的 `<pre>` 上；上面有「插入欄位」（資料欄與系統欄位，插 `pl.col("…")`）與「插入語法…」（對話框，依分類列出 `ui_syntax` 的每一項：寫法、說明、例子）。函式名稱、分類、說明都從 `ui_syntax` 來，前端不寫死；切詞是 `frontend/src/lib/expression.ts` 的純函式。高亮只是幫忙看，對錯以 Python 的驗證為準 |
| `ui: "right_column"` / `ui: "right_columns"` | 欄位選擇器，選項是選到的那個階段的結果欄位 |
| `ui: "data_values"` + `ui_from` | 從資料讀出的值（樞紐要變成欄的值）：預設收起來只顯示一行，旁邊「重新從資料讀取」「修改」；`ui_from` 指定的參數改了、值沒手動改過時，session 自動重新讀 |

3. 欄位標題用 `Field(title=...)`、說明用 `Field(description=...)`、預設值用 Python 的預設值；`ui`、`ui_labels` 等提示放在 `json_schema_extra`。`ui_show_if: {"by": "position"}` 表示其他參數是這個值（值是陣列時是其中之一）才顯示這個欄位（例如刪除欄的名稱／位置、只有小數才有的小數位數）；因為修改而隱藏的欄位回到預設值。
4. **驗證只在 Python 做**：前端送出原始值，pydantic 驗證；錯誤的 `loc`（例如 `["delimiter"]`）對應回表單欄位顯示。前端不重複寫驗證規則。
   路徑落在欄位底下的錯誤（例如新欄名清單的第 2 項、條件全部刪光）顯示在那個欄位下面，寫是第幾項；表單上沒有的參數（手寫的 Recipe 多了不認得的參數）列在表單最下面。條件換運算子時，沿用的值轉成新條件的型別（文字「100」換成數值條件是 100），轉不了就清掉。
   不支援的步驟類型（手寫或 AI 寫錯 `type`）沒有表單：右邊寫這一步不認得的類型、錯誤，以及「刪除這一步」。
5. 驗證通過後，Python 重算預覽並回傳 `describe()` 的一句話說明，步驟清單即時更新。
6. **草稿**（`StepForm.tsx`）：編輯先存在表單的草稿，停止輸入 350ms 後送出。
   - 送出的修改還沒收到回應時，不拿 Python 回傳的參數蓋掉輸入框（較慢的回應不會把剛打的字改回去）；收到回應後才換成 Python 的值。
   - 草稿排到要送出時，才用步驟的 `id` 找它現在的位置（中間刪除、移動了步驟也不會寫錯；換了階段或那一步已經刪除就不送），Python 也核對 `id`（§16.4）。

新增一種步驟只要寫 Python（參數 model、`apply()`、`describe()`、測試），表單自動出現。

### 16.6 畫面配置（M2）

- 最左邊：**階段面板**（和其他面板一樣可以拖曳調寬度、收合成窄邊）。點分頁切換階段；新增階段時一定要命名（預設插在目前階段的前面，對話框可以改成後面），
  第一個階段預設叫「預設階段」；每個階段旁邊的「⋯」按鈕（選取或滑鼠移過去時出現，也是右鍵選單）可以改名（引用它的地方一起改）、往前／往後移、刪除；點階段名稱只會切換階段，不會改名。會弄壞引用的刪除與移動擋下來並說明是哪裡在用。
  最後一個階段有輸出的圖示；中間階段的「輸出資料」顯示成「階段結果」（暫存，後面的階段用 @名稱 讀它）。
- 左側：目前階段的讀取資料與步驟清單（拖曳排序、停用、刪除）。標題列可以切換**精簡／詳細**（預設精簡）：精簡只顯示步驟名稱與錯誤、警告的標記（讀取資料有問題時才顯示說明）；詳細另外顯示步驟說明、列數變化與來源檔數。「載入資料及預覽」一次讀所有讀實際檔的階段。
- 結合的表單：右表選前面的階段，旁邊「前往 @階段」切過去看它的結果；右表是樣本（大檔）時標示出來，
  可以按「完整跑一次」用全部資料把那個階段串流跑一次（之後預覽用完整的右表；那個階段或它的上游改了就回到樣本）。結果留在暫存的 Parquet、不讀進記憶體：結合時串流讀（只讀用到的欄）；用「前面的階段」讀這個階段的後面階段照樣用樣本（和沒按之前一樣），要完整的結果時對那個階段按「完整跑一次」或直接匯出（docs/excel-staging-plan.md 第 8 項）。
  只跑那個階段和它往上讀到、結合到的階段，前面沒用到的階段不跑（進度視窗也只列這些階段）。一定是載入之後才能按：載入時已經把整個檔轉碼好、留在暫存資料夾，所以完整跑一次不會再轉碼；載入後檔案被換掉（大小或修改時間變了）時要先重新載入。
- 中間：預覽表格。滑鼠停在欄標題上顯示型別；儲存格只顯示一行、沒有滑鼠停留的提示，點一格（左鍵）加外框，完整的內容在下方的「檢視」分頁；新增步驟用步驟面板的「新增步驟」選單（欄標題沒有右鍵選單）。欄寬自動依內容決定，也可以拖曳欄標題的右邊界調整、雙擊回到自動寬度；調過的寬度依欄名記住（只在這次開著的期間，不寫進 Recipe）。
- **抽樣模式／完整模式**：資料 pane 標題列標明預覽是哪一種（`state.preview.mode`）。
  - **抽樣模式**（黃）：大檔只用每個檔的開頭與結尾（§8），標「抽樣模式」（滑鼠移上去寫細節：樣本共幾行、每檔最多前幾行與最後幾行，列數加總可能不正確；樣本來自前面的階段時只寫「用到的資料是樣本」）。
    這個階段的輸入不是樣本，但到選的那一步為止有結合、而另一張表是樣本（往上讀到的階段是大檔）時，也是抽樣模式：對不到的鍵在完整的另一張表裡可能有；這些結合列在 `state.preview.sampled_refs`（「完整跑一次」那個階段之後就不算）。選的那一步之前（含）有要看整個來源檔的步驟（移除重複、群組彙總、樞紐：`Step.whole_source`）時，多一個紅色的「警告：預覽結果可能不正確」，滑鼠移上去列出每一個這種步驟（「第 16 步「移除重複」」；往上讀到、結合到的階段結果也是樣本時，它的這種步驟也列出來：「階段「文字明細」第 3 步「群組彙總」」，已經「完整跑一次」的階段不算；`state.preview.sampled_steps`）。
  - **完整模式**（綠）：資料本來就全部讀進來（20 萬行以內）時標「完整模式」（滑鼠移上去：資料共 N 行，全部讀進來）。按「處理並匯出資料」之後，「輸出資料」改成讀剛匯出的檔（表格捲到哪讀到哪、型別分頁一次串流查詢、點警告找列都是 lazy，不整份讀進記憶體），一樣標「完整模式」（滑鼠移上去：已處理全部 N 行（11/18 14:32 匯出）），警告分頁顯示匯出時的警告（「匯出時共 N 則警告」）。中間的步驟維持抽樣模式。
  - 匯出時記下這個階段和它往上用到的階段的設定、輸出設定、讀到的檔（位置、大小、修改時間）的指紋；之後只要有一樣變了就回到抽樣模式。只記在這次 App 開著的期間（關掉重開後要再匯出一次）。
- **算不出來的步驟**：選的那一步算不出來（它自己或前面的步驟有錯、用到的前面階段還沒有結果）時**不顯示資料**（不拿前面步驟的結果充數）。資料表的位置改寫原因與按鈕：「第 9 步算不出來」「第 6 步「向下填滿」有錯：欄位不存在：…」［前往第 6 步］（`state.preview.blocked`）；標題旁的紅色標籤寫「第 9 步算不出來：第 6 步有錯」。還沒有資料時，標題旁是灰色的說明（跟階段面板的說明一樣：「還沒載入資料」「還沒有加入資料檔」…）；讀的（或結合的）前面階段有錯時改成紅色「讀的「文字明細」有錯，還算不出來」，資料表的位置寫「讀的「文字明細」第 6 步有錯，先修正那個階段。」［前往 @文字明細］。資料表標題就寫顯示的是什麼（「品項對照・讀取資料」，後面灰字「6 列 × 3 欄」），抽樣／完整模式的標籤只寫「抽樣模式」「完整模式」，細節在滑鼠移上去的說明。步驟清單上，出錯的那一步是紅色，後面被它擋住的步驟文字變淡，滑鼠移上去寫「前面第 6 步有錯，這一步算不出來」（`steps[].blocked_by`／`blocked_stage`）。
- **進度視窗**：「處理並匯出資料」「載入資料及預覽」「完整跑一次」的進度**只顯示在進度視窗**（原畫面上方沒有進度列、階段面板也不顯示執行狀態；背景不模糊，但不能點，因為 Python 正在忙）。
  - 引擎的 `StageTracker` 回報每個階段的狀態（等待中、處理中、完成與列數、失敗）與處理中的細節（讀檔時「已處理 1 / 3 個檔，正在讀 …」），匯出時階段清單上面多兩列 `phases`：「準備檔案」（讀每個檔、轉碼、數行數；已處理幾個檔／總檔案數，總數先從檔案清單算好）與「試跑」（第幾個階段；略過時寫「已用預覽檢查過，略過」）。試跑進行中各階段的開始與失敗算在「試跑」那一列，不改階段的狀態。
  - 和一般進度同一個 progress，多 `stages`、`phases` 兩個欄，api.py 另外推到 `window.state.run`；一般進度（轉碼幾 MB、處理到第幾行、檢查警告第幾項）顯示在視窗最上面那一列，有百分比時有進度條，標題下面寫已經過的時間。
  - 開始新的階段、phase 或檔案時，`StageTracker` 另外送一則空白的一般進度（`stage` 是空字串），最上面那一列改寫「處理中…」，不會還寫著上一個階段或上一個檔的進度；那一列一直在、高度不變（沒有進度條時也留著位置），視窗才不會跳。
  - 匯出跑完後視窗留著當結果摘要（每個輸出檔、列數），按「關閉」才收起來；載入資料及預覽、完整跑一次成功時自動關掉，有失敗時留著。
- **用量**：最下面狀態列的右邊（版本號前面）與進度視窗的左下角寫「[記憶體圖示] 主程序＋轉碼 [磁碟圖示] 暫存資料夾」（例如 412 MB、300 MB），滑鼠移上去分開寫：「記憶體用量」底下「主程序（Polars）：412 MB（最高 3.20 GB）」「轉碼：0 MB（最高 261 MB）」，再來是「暫存資料夾用量：300 MB」。api.py 在視窗開著的期間每 2 秒推一次 `window.state.usage`（`{memory, peak, workers, workers_peak, staging}`，處理中也會更新，不用等 Session 的鎖）。
  - 記憶體用標準函式庫的 ctypes 問作業系統（`usage.py`）：Windows 是 `GetProcessMemoryInfo` 的 WorkingSetSize／PeakWorkingSetSize（跟工作管理員差不多，含共用的部分），macOS 是 `proc_pid_rusage` 的 phys_footprint／lifetime_max_phys_footprint（活動監視器「記憶體」那一欄），Linux 是 `/proc/<pid>/status` 的 VmRSS／VmHWM；其他作業系統只寫暫存。不含網頁畫面（另外的程序）。Polars 用完的記憶體不一定馬上還給作業系統，處理完後數字可能停在高點。
  - 「轉碼」是平行轉碼的工作程序（`multiprocessing.active_children()`）加起來。工作程序跑完就關掉，事後讀不到它的最高值，所以每次讀的時候把還開著的工作程序各自的最高值加起來、記下看過最大的，關掉之前也先讀一次（`sources.release_workers`）。
  - 暫存是暫存資料夾（轉碼後的檔、處理中的暫存檔）目前多大（`sources.staging_size()`：還沒建立時是 0，不會為了算大小去建資料夾）。
- 右側：目前步驟的參數表單（§16.5）。
- 下方：三個分頁。
  - 「警告」：每則附來源檔名與行號，平常一行（太長就截斷）。點一下向下展開成完整的位置與訊息（一次展開一則，再點一下收回），同時表格捲到那一列、整列標成警告的顏色（`components/WarningItem.tsx`、`PreviewGrid` 的 `scrollToRow`）；收回那則警告（或展開別則）、換步驟、預覽重算時標記清掉。
  - 「型別」：目前預覽那一步每一欄的位置（和刪除欄的位置相同）、型別（中文＋Polars 型別）、空值、空白字串、最小～最大（數字與日期）、範例值。由 `session.column_info()` 算，只有打開這個分頁時才算；大檔時是預覽樣本的統計。
  - 「檢視」：點表格的一格自動切過來（收合著就展開），顯示那一格完整的值（等寬字、保留空白與換行、可以選取複製；空值與空字串另外寫）；值太長時自己捲動；下面貼齊分頁底部的是一張小表（列高和「型別」分頁相同）：第一列是欄列（欄名:第幾列，這一步的結果）與來自（來源檔［工作表］:行號，原本的檔），第二列是型別與字數（只有文字欄）。只在前端（`lib/cell.ts`、`components/CellView.tsx`），不呼叫 Python；換步驟、換階段、預覽重算時清掉（docs/cell-view-plan.md）。

### 16.7 檢查

- `tests/test_app.py`：前端產物是單一檔案且小於 2 MB、CSP 是 `default-src 'none'`、`bridge.ts` 的方法與 `api.py` 一致、前端原始碼沒有 `innerHTML` / `dangerouslySetInnerHTML` / `fetch` / `WebSocket` / `eval` 等。
- CI 在 Windows / macOS / Linux 都先 `npm ci`、`npm run lint`、`npm run build`、`npm test`（`frontend/tests/` 的純函式測試，`node --test`，不加依賴），再跑 pytest 與打包。

---


### 16.8 畫面的語言（繁體中文／英文）

計畫與用語對照見 [docs/i18n-plan.md](docs/i18n-plan.md)。

- 工具列右上「⋯」的左邊是語言切換鈕（🌐 中文 ▾）。
- 預設跟作業系統語言：`navigator.language` 是 `zh` 開頭就用中文，其他用英文。
- 不記住選擇：不寫設定檔，每次開啟都用預設。
- 語言放在 Python：前端啟動時用 `api.set_language` 送偵測到的語言，切換時再送一次；`state.lang` 是目前的語言。
- 前端每個字串寫成 `tr('中文', 'English')`（`frontend/src/i18n.ts`，不用 i18n 套件），兩種語言放在一起。
  - 不能在模組最上層用 `tr()` 算常數，要寫成函式或在元件裡算。
  - `tests/test_i18n.py`（`scripts/check_i18n.py`）檢查前端的中文只出現在 `tr()` 的第一個參數；拿 Python 產生的中文比對的那一行標 `i18n-ignore`。
- Python 產生、畫面上看得到的文字寫成 `t("中文", "English")`（`tablade/i18n.py`；模組層級的語言，`Session.set_language` 切換，切換後清掉算好的每一步、用新的語言重算）。
  - 步驟：`label_en`、`doc_en`、每個參數欄位的 `json_schema_extra=en("English", ui_labels=…)`；送給前端時 `localize_schema()` 依語言換上英文，`api.set_language` 一起回傳那個語言的步驟目錄。AI skill 與 schema lock 用的規格會先拿掉 `en`（`strip_en`），維持中文、lock 不變。
  - `recipe/validator.py` 不能 import tablade，自己有 `LANG` 與 `t()`；`i18n.set_lang()` 一起設，命令列（AI skill）維持中文。
  - 進度視窗的「準備檔案」「試跑」用代碼（`prepare`、`trial`）辨認，畫面上的字另外產生。
  - 不翻：會變成資料的字串（程式產生的欄名、來源檔名稱、參數預設值），那一行標 `# i18n-ignore`。
  - Recipe 檔、AI skill（下載時用 `i18n.using("zh")`）、CLI 維持中文。
  - 處理紀錄（manifest）的欄位名稱固定是英文（`tablade_manifest`、`inputs`、`steps`…）；步驟說明（`steps[].description`）與警告是匯出當時畫面的語言（§9）。
  - `tests/test_i18n.py`：前端與 Python 的中文都要在 `tr()`／`t()` 的第一個參數（步驟檔只看函式裡），每種步驟都有英文名稱、說明與表單文字。

## 17. AI skill：讓 AI 助理撰寫 recipe

### 17.1 目標與流程

使用者在 AI 助理裡描述要怎麼整理資料，AI 讀資料、寫出 recipe，並用 skill 內的驗證器自我檢查；使用者再把 recipe 匯入 Tablade，由 Tablade 做最終驗證與試跑。

- 目標環境：**Microsoft 365 Copilot 的 Agent Builder**。skill 採開放的 Agent Skills 格式（`SKILL.md`），GitHub Copilot、Claude 等也能使用同一個套件。
- 資料：AI 服務若已獲准處理這些資料，可以直接讀取原始檔。大檔或 Big5 檔建議先用 `tablade profile` 產生精簡摘要再上傳（`profile.py`，Markdown、UTF-8）：
  - 內容：大小與 SHA-256（前 16 碼）、偵測到的編碼、行數與空白行數、換行方式、推測的分隔符號與各行拆出的欄數、最長一行、前 N 行與最後幾行原文。
  - 檔案一塊一塊讀（和讀檔一樣一次 1 MB），只留開頭與結尾幾行，幾 GB 的檔也只用固定的記憶體；很長的一行只留前 10 萬字。
  - `--mask` 只保留版面：數字換成 `9`、英文字母換成 `a`，空白與標點以外的其他字（中文、全形符號、㈱、㎡ 這類）換成 `〇`；檔名也一樣遮（副檔名保留）。

```
使用者描述 ＋ 上傳資料（或 tablade profile 摘要）
        ▼
Copilot（載入 Tablade skill）── 寫 recipe ──► scripts/validate_recipe.py（在沙箱內自我檢查）
        ▼ 使用者下載 recipe
Tablade 匯入 → 完整驗證 ＋ 用真實資料試跑 → 有問題就用「Copilot → 檢查並複製錯誤報告」，貼回 Copilot 修正
```

### 17.2 skill 內容（build 時從 registry 自動產生）

```
tablade-recipe-skill-v1.0.zip       # 版本號＝recipe 版本（目前 1.0）
├── SKILL.md                     # frontmatter：name、description（含版本）；工作流程與規則
├── references/
│   ├── steps.md                 # 步驟目錄：用途、參數表、範例（自動產生）
│   ├── recipe.schema.json       # 完整 recipe JSON Schema（由 pydantic 產生）
│   └── examples/*.recipe.json   # 範例 recipe（搭配假資料）
└── scripts/
    └── validate_recipe.py       # 驗證器：單一檔案、只用 Python 標準函式庫
```

新增步驟放進 registry，下次 build 就會自動出現在 `steps.md`、schema 與驗證器裡，不用手改。

### 17.3 Agent Builder 的限制（Microsoft Learn，2026-11）

| 項目 | 上限 |
|---|---|
| 每個 agent 的 skill 數 | 8 |
| zip 大小 | 50 MB |
| 單一檔案 | 25 MB |
| 檔案數 | 350 |
| 目錄深度 | 3 |
| SKILL.md 指示 | 20,000 字元 |
| 允許的檔案 | 資源：`.md` `.json` `.csv` `.txt` `.yaml` 等；script：`.py` `.js` `.sh` 等 |
| 執行 script 的沙箱 | 沒有網路、不能安裝套件；預裝套件清單沒有公開 |

- 所以驗證器**只用 Python 標準函式庫**；build 與測試會檢查以上限制（字數、檔案數、深度、副檔名）。
- 文件沒有寫、需要實測：沙箱的 Python 版本、script 能不能讀取聊天中上傳的檔案。M1.5 先做一個 probe skill（只回報 Python 版本、可用套件、看得到哪些檔案），上傳到 Agent Builder 實測。
- 更新方式文件沒有寫：新版本要在 Agent Builder 移除舊 skill、再上傳新 zip。

### 17.4 驗證器

- **一份程式碼，兩個地方用**：`src/tablade/recipe/validator.py`（只用標準函式庫）同時給 Tablade（`tablade validate`、匯入 recipe、錯誤報告）與 skill 使用；build 時把它和從 registry 產生的步驟規格（JSON）合併成單一檔案。
- **檢查的層次**：
  1. 結構：版本號、JSON Schema（步驟類型、參數型別、必填、列舉…）。
  2. 階段之間：階段名稱不重複、只能引用前面的階段、步驟 id 整份 Recipe 不重複、輸出檔名（§6）；沒被用到、也不寫檔的中間階段給提醒。
  3. 語意：依各步驟的欄位效果一步步推算欄位，檢查欄位引用存在、新欄名不衝突、欄位數相符；系統欄位只能用在條件裡（§5.1）。
     - 讀實際檔的階段，Tablade 每個檔只讀標題列、欄位取聯集（引擎讀多個檔時也是對齊成同一組欄位）；檔案太多（超過 100 個檔，Excel 超過 20 個）時不檢查那個階段的欄位引用（`ingest/sources.py` 的 `peek_columns`）。**開啟 Recipe 時**（`check_recipe(..., quick=True)`）Excel、XML 試算表不讀內容（xlsx、xls、ods 只打開活頁簿看工作表在不在，XML 試算表不看），那些階段也不檢查欄位引用，等「載入資料及預覽」時那一步顯示錯誤；「檢查並複製錯誤報告」與 `tablade validate` 照舊完整檢查（docs/open-recipe-plan.md）。skill 裡的驗證器用 `--data` 給的 CSV 標題列（當成第一個階段的欄位）。
  4. 步驟自己的規則（`step_rules`）：pydantic 的 `field_validator` 也在驗證器裡寫一份（`tests/test_review_recipe.py` 檢查每個 field_validator 都有對應的檢查）。
     - 自訂的運算式（`ExpressionScan`）：驗證器與 Tablade 用同一份語法表與同一段程式檢查，訊息相同；運算式裡 `pl.col` 引用的欄也照第 3 層檢查（可以是系統欄位）。只用 3.8 就有的 `ast` 寫法（AI skill 的沙箱是哪一版 Python 還不知道）。
     - 正規表示式只檢查兩邊確定一樣的部分：環顧（look-around）、反向參照、括號不成對，以及群組數（例如用正規表示式擷取的新欄名數量）。Tablade 用的是 Rust 的正規表示式（Polars），語法和 Python 的 `re` 不同，不能用 `re.compile` 判斷；其他語法錯誤以 Tablade 的驗證與試跑為準。
  5. 試跑（只在 Tablade）：用真實資料跑一次，回報每一步的列數、欄名、警告與行號。
- 所以驗證器通過不保證 Tablade 一定接受：Tablade 匯入時另外用 pydantic 驗證（`engine/check.py`），可以再用真實資料試跑。
- `tablade validate` 知道 Recipe 的位置，所以也檢查輸出檔的規劃：檔名重複（含最後一個階段沒填、用 Recipe 名稱時）、寫出的位置是輸入檔（§6）。
- **給 AI 看的輸出**：JSON，每個問題含 `path`（例如 `stages[1].steps[0].columns[0]`）、`error`、`hint`（例如相近的欄位名稱）、`severity`（`error` 或 `warning`）。

### 17.5 欄位效果宣告

每種步驟用少數幾種標準形式宣告自己對欄位的影響，例如：

| 形式 | 例子 |
|---|---|
| 不變 | `remove_top_rows`、`filter`、`fill_down` |
| 新增（`add`） | `classify_rows` 新增「類型」欄、`conditional_copy` 新增 `name`（`names` 可以只寫一個名稱），接在最後 |
| 拆分（`split`） | `split_delimited`、`split_column`、`extract_regex`、`split_fixed_width`：移除 `column`（`keep_source` 時保留），在原本的位置換成新的欄名 |
| 換資料欄的名稱（`rename_data`） | `promote_headers`：資料欄依序換成參數裡寫死的欄名，數量要一樣（不一樣是錯誤） |
| 整組換掉（`replace_data`） | 換成參數裡寫死的欄名（之前的資料欄都不保留）；目前沒有步驟用 |
| 刪除 / 選取 / 改名 | `remove_columns`（`drop`）、`select_columns`（`select`）、`rename_columns`（`rename`） |
| 取消樞紐 | `unpivot`：沒攤開的欄保留，後面接名稱欄與值欄 |
| 分組 | `group_by`（`group`）：分組欄＋每個彙總的新欄名＋筆數欄；之前的其他欄都不保留，所以就算之前不知道有哪些欄，之後也知道 |
| 樞紐 | `pivot`：「每一列依的欄」＋要變成欄的值 |
| 結合 | `join`：左連接、內連接時新增 `columns`；只留沒對到／有對到的欄位不變。驗證器依序推算每個階段的輸出欄位，所以會檢查右表的鍵與要帶的欄存在 |

沒宣告的步驟就是「不變」（`keep`）。Tablade 的 `Step.output_order()`（彙總類的步驟是 `reshape_order()`）與驗證器的 `apply_effect()` 都從這份宣告推算，所以不需要資料就能檢查「第 5 步引用的欄位在那之前存在嗎」。

### 17.6 版本號

- recipe：`"tablade_recipe": "MAJOR.MINOR"`。
  - minor：相容的變更（新增步驟、新增選用參數）
  - major：不相容的變更。升級舊 recipe 的程式等之後真的有 major 變更時再做；目前不同 major 的 recipe 直接報「不相容的 Recipe 版本」
- **skill 版本 = recipe 版本**（zip 檔名、SKILL.md、驗證器常數都標示）。App 版本另外計算（例如 Tablade 0.3.0 可以支援 recipe 1.4；目前是 Tablade 1.4.2、recipe 1.4）。
- **由 CI 把關**：repo 存一份 `recipe-schema.lock.json`（schema 結構的快照，不含標題、說明、選項文字），測試重新產生後比對；步驟定義變了但版本沒升，CI 就失敗並提示該升 minor 還是 major。只改說明文字不用升。
- Tablade 開啟 recipe：版本比 App 新 → 提示更新 Tablade；同一個 major、比較舊的 minor → 照常開啟（minor 都相容）；不同 major → 報不相容。
- 驗證器遇到不同 major 或比自己新的 minor → 提示改用對應版本的 skill。

### 17.7 下載與命令列

- `tablade skill [--out x.zip]`：產生 skill；`tablade skill --probe`：產生 probe skill（只回報 Python 版本、可用套件、看得到的檔名與大小，不讀檔案內容）。
- `tablade profile 檔案… [--lines N] [--mask] [--out 檔案]`：給 AI 助理看的資料檔摘要（§17.1）。
- 打包後的 App 只有編譯過的模組，所以 `validator.py` 原始碼另外以資料檔打包（`tablade.spec`）；`scripts/build.py` 會用打包後的 App 實際產生一次 skill 確認。

- 工具列的「Copilot」選單與起始頁的「⋯」選單有「下載 Copilot skill（v1.0）」：Python 依目前的 registry 當場產生 zip，再開存檔對話框，所以下載到的 skill 一定與 App 版本一致。
- CI 也把 skill zip 附到 Release。
