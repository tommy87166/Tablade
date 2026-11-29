# 讀 XML 試算表（放在「Excel 工作表」裡）

- 狀態：**已實作**（2026-11-28）。實作時和計畫不一樣的地方寫在「實作時改的地方」；現在的做法以 DESIGN.md §5.1、§5.4 與 `ingest/xml_sheet.py` 為準。
- 相關：DESIGN.md §5（讀取方式）、§5.4（暫存）、§8（串流）；平行轉碼的工作程序（`ingest/transcode.py`）；docs/parquet-staging-plan.md。

## 背景

有些系統「匯出 Excel」時產生的 `.xls` 不是真正的 Excel 檔，而是 **XML 試算表**（SpreadsheetML 2003，Excel 2003 的「XML 試算表」格式）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<?mso-application progid="Excel.Sheet"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"
          xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet">
  <Worksheet ss:Name="明細">
    <Table>
      <Row>
        <Cell><Data ss:Type="String">門市</Data></Cell>
        <Cell><Data ss:Type="DateTime">2026-05-01T00:00:00.000</Data></Cell>
        <Cell><Data ss:Type="Number">1234.5</Data></Cell>
      </Row>
    </Table>
  </Worksheet>
</Workbook>
```

- Excel 開得了，但 fastexcel（calamine）看到 `.xls` 就當成舊式的二進位 Excel 開，讀失敗（`Invalid OLE`）。
- 這種匯出檔常常很大（好幾百 MB 到 1 GB 以上），是純文字，可以一邊讀一邊處理。現在的 Excel 讀法會把整張工作表讀進記憶體，不適合。

## 重新評估後改的地方（2026-11-28）

第一版計畫寫完後重新檢查一次，改了這些：

1. **判斷流程寫清楚**（第 1 段）：只看內容、不看副檔名，副檔名和內容的每種組合怎麼處理都列出來。
2. **「其實是文字的 .xls」原本兩邊都讀不了**：文字讀法看副檔名擋下、Excel 工作表又說它是文字檔。改成文字讀法也看內容，內容是文字就照樣讀。
3. **`.xml` 原本會被文字讀法擋下**：加進 Excel 的副檔名之後，一般的 `.xml` 用逐行讀取會被擋。改成只有內容是 XML 試算表才擋。
4. **數字改成照原文**：原本打算改成 15 位有效數字。檢查實際遇到的檔，數字是系統產生的短寫法，不是 Excel 存的 17 位；而且很長的編號存成數字時，15 位會弄掉後面的位數。改成照原文，只去掉多餘的 0、正號、科學記號。
5. **有密碼的 xlsx**：其實是 OLE 包著加密的內容，會被判斷成舊式 xls，讀失敗時訊息加上「可能有設密碼」。
6. **判斷 XML 試算表不要求 `<?xml` 與 `<?mso-application …?>`**：實際遇到的檔就沒有後者，只看命名空間。
7. **平行解析的列號改由主程序先算**：原本讓工作程序記「相對列號」再補，比較複雜。主程序本來就要在位元組裡找 `</Row>` 切段，順便掃 `<Row …>` 標籤的 `ss:Index` 就知道每段從第幾列開始。
8. **平行解析可能被騙**：註解裡的 `<Row ss:Index="99">` 會讓主程序算錯列號。改成工作程序回報最後一列核對；有註解、CDATA、處理指令、UTF-16，或任何一段失敗，就整個檔用單核心重來。
9. **元素的前綴**：`<ss:Row>` 這種寫法也要認得，屬性也接受沒有前綴的寫法。位元組的比對也要涵蓋。
10. **速度預估往下修**：31 MB/s 只是解析，加上寫 Parquet 估計單核心 20～25 MB/s。段的大小改成實測 8 MB 與 32 MB 再決定，因為工作程序要把格子放成 Python 字串，比逐行讀取佔記憶體。
11. **沒確認過的寫法標出來**：`MergeDown` 下面那幾列的格是不是一定寫 `ss:Index`、舊式 xls 讀 bytes 能不能讀，都還沒驗證，計畫裡寫明。

## 已決定

1. **放在「Excel 工作表」裡，不另外做讀取方式**。
   - 使用者照平常選「Excel 工作表」，程式看檔案內容自己分辨。
   - Recipe 格式不變（`reader: "excel"`、`sheet` 照舊），**不升 `RECIPE_VERSION`**。AI skill 照樣寫 `excel`。
   - 真正的 Excel 檔和 XML 試算表可以混在同一份檔案清單。
2. **內部是另一套獨立的串流讀法**：一邊解析一邊寫成暫存的 Parquet，記憶體固定，有進度和快取。不經過 fastexcel。
3. **讀出來的欄位和現在的 Excel 一樣**：
   - `__source_file`、（全部工作表時的 `__sheet`）、`__line_no`（Excel 列號）、`A`、`B`、`C`…，全部是文字。
   - 後面的步驟、同一份 Recipe 不用改。
4. **看得出走了哪條路**：來源檔清單寫「XML 試算表」（滑鼠移上去說明是串流讀取），處理紀錄的 `encoding` 是 `excel-xml`。

## 做法

### 1. 看內容決定格式（`ingest/excel.py`）

**只看檔案內容，不看副檔名。** 副檔名只用在檔案對話框的篩選，以及「文字讀法遇到 Excel 檔」的提示（見下面「文字讀法遇到 Excel 副檔名的檔」）。

新增 `excel.file_kind(path)`，讀檔案開頭的 64 KB 判斷，回傳 `ole`、`zip`、`xml_sheet`、`xml`、`html`、`text`、`unknown` 其中一個。fastexcel 的讀檔（`sheet_names`、`read_sheet`、`peek_columns`）全部改走同一個 `_open(path)`，不再各自呼叫 `fastexcel.read_excel(path)`。

#### 判斷流程

```mermaid
flowchart TD
    A[讀開頭 64 KB] --> B{0 bytes？}
    B -- 是 --> X0[錯誤：空的檔]
    B -- 否 --> C{開頭是 D0 CF 11 E0？}
    C -- 是 --> OLE[ole：舊式 xls<br/>或有密碼的 xlsx]
    C -- 否 --> D{開頭是 PK 03 04？}
    D -- 是 --> ZIP[zip：xlsx／xlsm／xlsb／ods]
    D -- 否 --> E[依 BOM 解碼<br/>UTF-8／UTF-16，沒有 BOM 當 UTF-8]
    E --> F{去掉空白後<br/>第一個字是 #lt;？}
    F -- 否 --> T{解得出文字<br/>且沒有 NUL？}
    T -- 是 --> TXT[text：其實是文字檔]
    T -- 否 --> UNK[unknown]
    F -- 是 --> G{有 urn:schemas-microsoft-com:<br/>office:spreadsheet？}
    G -- 是 --> XS[xml_sheet：XML 試算表]
    G -- 否 --> H{有 #lt;html 或 #lt;table？}
    H -- 是 --> HTML[html：網頁表格]
    H -- 否 --> XML[xml：其他的 XML]

    OLE --> FE{副檔名和內容<br/>對得上？}
    ZIP --> FE
    FE -- 是 --> P1[fastexcel 讀路徑]
    FE -- 否 --> P2[fastexcel 讀 bytes<br/>依內容判斷格式]
    P1 --> R{讀得了？}
    P2 --> R
    R -- 是 --> OK1[整張工作表讀進記憶體]
    R -- 否 --> ERR1[錯誤：不是讀得了的 Excel 檔<br/>ole 時加上「有設密碼的話先取消」]
    XS --> OK2[串流讀法 → 暫存 Parquet]
    TXT --> ERR2[錯誤：其實是文字檔<br/>請改選 CSV 或逐行讀取]
    HTML --> ERR3[錯誤：其實是網頁表格<br/>請用 Excel 開啟後另存成 xlsx]
    XML --> ERR4[錯誤：是 XML，但不是 XML 試算表]
    UNK --> ERR5[錯誤：不是讀得了的 Excel 檔]
```

- 「對得上」：`ole` 配 `.xls`；`zip` 配 `.xlsx`、`.xlsm`、`.xlsb`、`.ods`。其他組合（例如內容是 `zip`、副檔名是 `.xls`）都算對不上。
- 判斷 XML 試算表**不要求** `<?xml` 宣告或 `<?mso-application progid="Excel.Sheet"?>`：有些系統匯出的檔沒有，只看命名空間。根元素 `<Workbook xmlns=…>` 一定在檔案最前面，64 KB 很夠。
- UTF-16 的 XML（開頭 `FF FE` 或 `FE FF`）先依 BOM 解碼再找命名空間。

#### 各種副檔名與內容的組合

| 副檔名 | 實際內容 | 現在 | 改了以後 |
|---|---|---|---|
| .xlsx／.xlsm／.xlsb／.ods | 和副檔名一樣 | ✅ | ✅ 照舊（讀路徑） |
| .xls | 舊式 xls | ✅ | ✅ 照舊（讀路徑） |
| .xls | xlsx | ❌ Invalid OLE | ✅ fastexcel 讀 bytes |
| .xlsx | 舊式 xls | ❌ | ✅ fastexcel 讀 bytes（這台電腦做不出真正的 xls，實作時要另外驗證） |
| .xls／.xlsx／.xml | XML 試算表 | ❌ | ✅ 串流讀法 |
| .xlsx | 有設密碼的 xlsx（其實是 OLE 包著加密的內容） | ❌ 訊息看不懂 | ❌ 訊息改成「可能有設密碼，先在 Excel 取消密碼」 |
| .xls | 網頁（HTML）表格 | ❌ | ❌ 訊息說明是網頁表格，請用 Excel 另存成 xlsx |
| .xls | 文字檔（CSV、Tab 分隔） | ❌ 而且文字讀法也不讓讀 | ✅ 文字讀法可以讀（見下）；選「Excel 工作表」時提示改選 |
| .xml | 其他的 XML | ❌ | ❌ 訊息說明不是 XML 試算表 |

- **副檔名和內容對不上時記憶體多佔一份檔案大小**：xlsx、xls 本來就整張工作表讀進記憶體，所以只多檔案本身。XML 試算表不受影響。
- **讀不了時的訊息改短**：不再印 calamine 原始的英文與完整路徑（完整的原始錯誤只記在記錄檔）。

#### 文字讀法遇到 Excel 副檔名的檔

現在逐行讀取、CSV 看到 Excel 的副檔名就擋下，提示改選「Excel 工作表」。改成也看內容：

| 內容 | 逐行讀取／CSV 的處理 |
|---|---|
| `ole`、`zip`、`xml_sheet` | 照舊擋下：「「檔名」是 Excel 檔：讀取方式請選「Excel 工作表」」 |
| `text`（副檔名是 .xls，內容是 CSV／文字） | **照樣讀**，不擋 |
| `html`、`xml`、`unknown` | 照樣讀（使用者自己選了文字讀法） |

這樣「其實是文字的 .xls」不會兩邊都讀不了：選 Excel 工作表時提示改選文字讀法，選了文字讀法就能讀。

`.xml` 加進 `EXCEL_SUFFIXES`（檔案對話框的篩選、工作表選單）。上表的規則讓一般的 `.xml` 照樣可以用逐行讀取讀，不會被擋。

### 2. XML 試算表的串流讀法（新模組 `ingest/xml_sheet.py`）

**解析器**：Python 內建的 `xml.parsers.expat`（不加依賴），每次餵 1 MB。

- 實測（假資料，636 MB、60 萬列×16 欄，含換行與 StyleID）：**只解析、單核心約 31 MB/s，記憶體約 93 MB 固定**。再加上組成 DataFrame、寫 Parquet，估計單核心 20～25 MB/s，1 GB 的檔要 40 秒以上，所以要做平行（見第 4 段）。
- 不用 `ElementTree.iterparse`：它每一格都建一個物件，比 expat 的 callback 慢。

**安全**：

- 碰到 `<!DOCTYPE`（`StartDoctypeDeclHandler`）或實體宣告（`EntityDeclHandler`）就停下：「「檔名」含有 DOCTYPE，不讀」。Excel 匯出的 XML 試算表不會有這些。
- 不解析外部實體（expat 預設就不讀，另外明確設定 `SetParamEntityParsing(XML_PARAM_ENTITY_PARSING_NEVER)`）。
- XML 格式有誤（例如沒有關起來的標籤、XML 1.0 不允許的控制字元）：「「檔名」的 XML 格式有誤（第 N 行第 M 個字）：…」，已寫的暫存整個刪掉。

**編碼**：照 XML 宣告；expat 支援 UTF-8、UTF-16、ISO-8859-1、US-ASCII。宣告成其他編碼（例如 Big5）時明確報錯，不猜。

**結構與位置**：

- 只看 `Workbook`／`Worksheet`／`Table`／`Row`／`Cell`／`Data`（命名空間 `urn:schemas-microsoft-com:office:spreadsheet`）。`Styles`、`Column`、`WorksheetOptions`、`Comment`、`NamedCell` 都略過。
- 元素用命名空間比對，不看前綴：`<Row>`（預設命名空間）和 `<ss:Row>` 都認得。屬性 `ss:Index`、`ss:MergeAcross` 等也接受沒有前綴的寫法（有些系統這樣寫）。
- **列號**：`Row` 沒有 `ss:Index` 時接在上一列後面；有 `ss:Index` 時跳到那一列，中間跳過的列補成空白列，`__line_no` 才會和 Excel 一致。
- **欄位置**：`Cell` 沒有 `ss:Index` 時接在上一格後面；有時跳到那一欄，中間是空白。
- **合併格**：`ss:MergeAcross`（往右）、`ss:MergeDown`（往下）的值放在左上那一格，被合併的格是空白，和 fastexcel 讀 xlsx 合併格的結果一樣。
  - 被合併的格本身不會出現在 XML 裡。`MergeAcross="2"` 之後的下一格位置往右多跳 2 欄。
  - `MergeDown` 蓋住下面幾列的格：被蓋住的格之後的格應該寫 `ss:Index`（這點還沒用 Excel 存的檔確認）。沒寫時就當成接在前一格後面，不另外推算。
- **欄數**：先用 `Table` 的 `ss:ExpandedColumnCount`；實際的格超過時以實際的為準。各批的欄數不同時，掃描時用 `scan_parquet(..., schema=…, missing_columns="insert")` 補成同一組欄。
- 隱藏的列、欄照樣讀（和 xlsx 一樣）。

**每一格的值（和現在讀 xlsx 的結果比對過）**：

| `ss:Type` | XML 裡 | 讀成 | 讀 xlsx 的結果 |
|---|---|---|---|
| `String` | `門市&#10;第二行` | `門市\n第二行`（換行、前後空白都保留） | 一樣 |
| `String`，裡面有 `<Font>`／`<B>` 等格式 | `<Data><B>粗</B>體</Data>` | `粗體`（只取文字） | 一樣 |
| `Number` | `1234.5`、`1`、`-3` | `1234.5`、`1`、`-3` | 一樣 |
| `Number` | `0.33333333333333298` | `0.33333333333333298`（照原文） | `0.333333333`（見「另外發現的問題」） |
| `Number` | `1234.50`、`+5`、`1E-7` | `1234.5`、`5`、`0.0000001`（去掉多餘的 0、正號與科學記號） | 一樣 |
| `Number`，很長的整數 | `1234567890123456789` | `1234567890123456789`（照原文，不經過浮點數） | 不適用（xlsx 存不了這麼多位） |
| `DateTime` | `2026-05-01T00:00:00.000` | `2026-05-01` | 一樣 |
| `DateTime` | `2026-05-01T13:45:00.000` | `2026-05-01 13:45:00` | 一樣 |
| `DateTime`，只有時間 | `1899-12-31T13:45:00.000` | `1899-12-31 13:45:00` | 一樣 |
| `Boolean` | `1`、`0` | `true`、`false` | 一樣 |
| `Error` | `#DIV/0!` | 空值 | 一樣 |
| 沒有 `Data` 的格 | `<Cell ss:StyleID="s1"/>` | 空值 | 一樣 |

- `ss:Formula` 不管，只用 `Data` 裡存的值（xlsx 也是讀存好的值）。
- **數字照原文，只整理寫法**（用 `decimal.Decimal` 解讀，不經過浮點數）：去掉多餘的 0、正號、科學記號，`-0` 寫成 `0`。不是數字的 `Number`（例如空白）當成文字照原樣。
  - 不改成 15 位有效數字：XML 試算表多半是別的系統產生的，不是 Excel 存的，原文就是系統的值。很長的編號存成 `Number` 時，改成 15 位會把後面的位數弄掉。
- 小數秒不是 0 的日期時間（`13:45:00.500`）：實作時用 `fixtures.py` 的 xlsx 與 XML 試算表兩邊比對，寫成測試。

### 3. 工作表

- **工作表清單**（工作表選單、`*` 全部工作表）：不完整解析，**直接掃位元組找 `<Worksheet` 的開頭標籤**，取 `ss:Name`（處理 `&amp;` 等跳脫）。
  - 這樣做是安全的：文字裡的 `<` 一定寫成 `&lt;`，所以 `<Worksheet` 只會是標籤。
  - 例外是註解（`<!-- -->`）、CDATA（`<![CDATA[`）、處理指令（`<?…?>`）裡的字。檔案裡（開頭的 `<?xml`、`<?mso-application` 之後）有這些時，改用完整解析取工作表清單。Excel 與一般的匯出程式不會寫這些。
  - 速度是讀檔的速度，1 GB 約 1 秒內。
- **指定工作表、第一個工作表、`*`**：和現在一樣。沒有那個工作表時的訊息也一樣（「「檔名」沒有工作表「X」（有：…）」）。
- **一次解析就暫存全部的工作表**：先選「明細」、之後改成 `*` 不用再解析一次。
- `peek_columns`（檢查欄位引用時只讀標題列）：用位元組掃到那個工作表的 `<Table` 標籤取 `ss:ExpandedColumnCount`；沒有時解析前幾列。

### 4. 平行解析

**為什麼可以切段**：文字裡的 `<` 一定寫成 `&lt;`，所以 `<Row`、`</Row>`、`<Worksheet` 只會出現在標籤裡，可以直接在位元組裡找，在 `</Row>` 後面切段，每一段都是完整的列。

- **主程序**先從頭到尾看一次位元組（`xml_sheet.structure()`，同時算 SHA-256）：只找 `Worksheet` 這個字，
  再在它後面、前面 1 MB 內找 `<Table>`、`</Table>`，記下每個工作表的名稱與表格的位置。
  表格以外的地方（開頭的樣式、工作表的設定）有註解、CDATA、DOCTYPE、`<?xml` 以外的處理指令，或不是 UTF-8 時，整份解析。
- 每個表格切成約 16 MB 的段，每段在 `</Row>`（含 `</ss:Row>`）後面結束（`xml_sheet.cuts()`）。
- **工作程序**拿到（檔案、開始、結束、包在前後的標籤），包成一份完整的 XML 後用 expat 解析，一列一行寫成 NDJSON，
  回傳列數、欄數與列號（`xml_sheet.parse_segment()`）。工作程序只用標準函式庫，不載入 Polars。
- **列號**：工作程序不知道前一段結束在第幾列，第一個 `ss:Index` 之前的列先記「這段裡的第幾列」，之後的列是絕對的
  （碰到第一個 `ss:Index` 時換一個暫存檔）。主程序依序收結果，把 NDJSON 轉成 Parquet 時對相對的列加上前一段的結尾；
  第一個 `ss:Index` 跳過的列補一個只有列號的 Parquet（空白列）。
- **改成整份解析的情況**：
  - 表格以外有上面那些寫法、不是 UTF-8（例如 UTF-16）；
  - 某一段裡有註解、CDATA、處理指令（工作程序用 expat 的 callback 發現，位元組的掃描可能被它們騙）；
  - 任何一段解析失敗（切錯位置也會這樣）：整份重讀才有正確的行號可以寫進錯誤訊息；
  - 開不了工作程序（和逐行讀取一樣）。
- 用現在的工作程序池（`_get_pool()`、`_pick_pool()`，64 MB 以上才平行，最多 8 個）。

### 5. 暫存與快取（`ingest/sources.py`）

- `_scan_excel()` 依 `file_kind()` 分兩條路：fastexcel 照舊；XML 試算表走新的 `_scan_xml_sheet()`。
- **暫存**：放在現在的暫存資料夾（`staging_dir()`），每個檔一個子資料夾，每個工作表一串 Parquet。關掉視窗、程式結束時一樣清掉。
- **快取**：key 是（路徑、大小、修改時間），快取裡記每個工作表的 Parquet、列數、欄數。暫存檔被清掉時重新解析（照 `_alive()` 的做法）。
- **進度**：「讀取 XML 試算表」，已讀的 bytes／檔案大小。
- **中途停止或失敗**：這個檔的暫存資料夾整個刪掉，不留半套（和逐行讀取的 `_stage_lines()` 一樣）。
- **掃描**：每個工作表 `scan_parquet(那些檔)`，再加上 `__source_file`、`__sheet`。每段都是照順序寫的，不用排序。

### 6. 畫面與處理紀錄

- `SourceFile.encoding` 寫 `excel-xml`（現在 Excel 是 `excel`），處理紀錄 `inputs[].encoding` 跟著變。
- 來源檔清單（`frontend/src/components/SourcePanel.tsx`）：
  - `excel-xml` 顯示成「XML 試算表」／「XML Spreadsheet」（面板窄，寫短一點），滑鼠移上去說明是串流讀取。
  - 列數照樣寫「列」，不是「行」。
- 讀取方式的說明（schema 的說明文字、AI skill 的讀取方式說明）補一句「也讀得了系統匯出的 XML 試算表（.xls 或 .xml）」。只改說明文字，不升版本。
- 錯誤訊息（第 1 段的流程圖）中英文都用 `t()`。

## 假資料（`src/tablade/fixtures.py`）

- 新增 `write_xml_spreadsheet(path, sheets, *, indexes=False, merges=False)`：和 `write_xlsx()` 用同樣的資料格式（每個工作表一串列，`None` 是整列空白），輸出 XML 試算表。
  - `indexes=True`：空白的格、列改用 `ss:Index` 跳過（Excel 存檔時的寫法）。
  - `merges=True`：加 `MergeAcross`／`MergeDown`。
  - 數字可以選寫法：一般的短寫法，或 Excel 自己存的 17 位有效數字；日期寫成 `…T00:00:00.000`。
  - `prefix=True`：元素寫成 `<ss:Row>`、`<ss:Cell>` 這種有前綴的寫法。
- `write_excel_export()` 多一個參數，可以產生同樣內容的 XML 試算表版本（副檔名 .xls），`gen_fixtures.py` 在 `examples/data` 多產生一份（範例 recipe 不用改，混在清單裡讀）。
- 大檔：`write_large_xml_spreadsheet(path, rows)` 給 `test_large.py` 與實測用。

## 測試（`tests/test_xml_sheet.py`，另在 `test_excel.py`、`test_large.py` 補）

- **同樣的資料兩種格式讀出來一樣**：同一份假資料寫成 xlsx 與 XML 試算表，`read_sheet` 的結果完全相同。範圍包括：
  - 文字、數字、日期、日期時間、只有時間、布林值、錯誤值、空白格、整列空白；
  - 格子裡的換行與前後空白、有格式的文字；
  - `ss:Index` 跳欄跳列、合併格、多個工作表、`*`。
- **判斷流程**：第 1 段表格的每一種組合各一個測試（舊式 xls 用只有 OLE 檔頭的假檔，測得到判斷與訊息；真的讀 xls 要另外驗證）。
- **文字讀法**：副檔名是 .xls、內容是 CSV 的檔，用 CSV 讀得出來；真的 xlsx 照樣擋下並提示改選。一般的 `.xml` 用逐行讀取照樣讀。
- **混檔**：xlsx、XML 試算表、副檔名寫成 .xls 的 xlsx 放在同一份清單，欄位對齊、各自的列號正確。
- **平行＝單核心**：同一個檔用很小的段（例如 4 KB）切成很多段、走平行，結果和單核心一樣。
  - 刻意讓段的邊界落在 `ss:Index` 前後、工作表的交界、合併格的列。
  - 有註解（含 `<!-- <Row ss:Index="99"> -->` 這種會騙過標籤掃描的）、有前綴的元素、UTF-16 的檔：結果都和單核心一樣（走重來的路）。
- **串流＝整份**：`test_large.py` 加一個 XML 試算表的 stream ＝ eager 測試。
- **擋下來的**：
  - 有 DOCTYPE、有實體宣告的檔；
  - XML 格式有誤（沒有關的標籤、不合法的控制字元）：訊息有行號，暫存資料夾裡沒有留下半套檔；
  - 宣告成 Big5 的 XML；
  - 不是 XML 試算表的 `.xml`、其實是 HTML 或文字的 `.xls`：各自的訊息。
- **快取**：第二次讀不重新解析；改了檔（大小或時間不同）會重新解析；暫存被清掉會重新解析。
- **工作表清單**：位元組掃描的結果和完整解析的一樣，包括名稱有 `&amp;`、`&lt;` 的工作表，以及註解裡的 `<Worksheet`。
- **Session**：XML 試算表的工作表選單、來源檔清單、處理紀錄的 `encoding` 是 `excel-xml`。

## 文件

- **DESIGN.md**：
  - §5 讀取方式表格的 `excel` 那一列：多 XML 試算表；
  - §5.1 Excel 的說明，以及「Excel 檔用文字的讀取方式會直接報錯」改成看內容；
  - §5.4 暫存表格多一列：「Excel（XML 試算表）｜不轉碼｜一段一段 zstd 壓縮的 Parquet｜每個工作表 `scan_parquet`」；
  - §9 處理紀錄的 `encoding` 值。
- **README 兩份**：支援的檔案格式寫上 XML 試算表。
- **improve.md**：實測數字（單核心、平行、記憶體、暫存大小）。

## 驗證

1. 每次修改的檢查都跑：`pytest`、`check_no_data.py --all`、`check_code_policy.py`、ruff；前端 lint、build、test。
2. 開發畫面（`gen_frontend_dev_data.py`）看來源檔清單的「XML 試算表」。
3. 1 GB 的假資料：量時間、最高記憶體、暫存大小，單核心與平行各一次。
4. **只在本機**用實際遇到的檔試跑一次：看讀得出來、工作表與列數對、每個 `ss:Type` 都有出現時的結果合理。不把檔名、內容、數字寫進 repo。
5. 完成後回報，說了才 commit。

## 實作時改的地方

1. **平行解析的列號改回由工作程序記相對列號、主程序再補**（重新評估第 7 項原本改成主程序先算）：
   主程序用正規表示式掃每個 `<Row>` 標籤要整份再看一次，實測比工作程序解析還慢。
   原本擔心的「註解裡的 `<Row ss:Index>` 騙過主程序」也就不會發生：主程序只在 `</Row>` 後面切段，
   工作程序看到註解就整份重讀。
2. **主程序的位元組掃描只找 `Worksheet` 一個字**：原本找好幾種字（`<!--`、`<?`、`Table`…），每一種都要把整份看一次，
   233 MB 要 1.8 秒；改成只找 `Worksheet`、表格裡的註解交給工作程序之後是 0.4 秒。
3. **解析的 callback 改成直接比對完整的元素名稱**：每個元素少拆一次字串、少一次函式呼叫，單核心從 12 MB/s 變 19 MB/s。
4. **工作程序寫 NDJSON、主程序轉 Parquet**：工作程序不載入 Polars（啟動快、佔的記憶體少），Polars 轉檔很快（233 MB 的檔合計 0.4 秒）。
5. **欄名照 Excel 的欄名**：用 xlsx 比對時發現 fastexcel 在 A 欄全空時會整個往左移（見下），XML 試算表不跟著這樣做。
6. **最後的空白列不算**：和讀 xlsx 一樣（fastexcel 讀到最後一個有值的列）；上面的空白列照樣保留。
7. **來源檔清單的文字縮短成「XML 試算表」**：「XML 試算表（串流讀取）」在面板裡會把檔名擠到看不見。
8. **解析完拆掉 `_Parser` ↔ expat 的循環參照**（發布 1.4.0 之後發現）：工作程序每解析一段就留下一個沒放掉的 expat 解析器（約 2 MB），記憶體跟著段數往上。實測見 improve.md 第 12 項。

## 另外發現的問題（不在這次做）

### 讀 xlsx 的數字（已修，2026-11-29）

讀 xlsx、xls、ods 時，fastexcel 用 `dtypes="string"` 把數字轉成文字，固定四捨五入到小數 9 位、去掉後面的 0（fastexcel 的 `excel_float_to_string`，沒有選項可以改）。用 `fixtures.write_xlsx()` 實測：

| 存的值 | 原本讀成 |
|---|---|
| `1/3` | `0.333333333` |
| `1e-20` | `0` |
| `12345678901234.56` | `12345678901234.560546875` |
| `98765432.1` | `98765432.099999994` |

一開始以為一般的金額不受影響，實測才發現**百萬以上帶小數的金額常常多出二進位的尾巴**：隨機兩位小數的金額各 1 萬個，百萬級約 10%、千萬級以上 85～97% 讀出來不對。篩選「等於」、移除重複、結合的鍵都會受影響。

**改法**（`excel._precise_numbers`）：

- 先照舊用文字讀。長得像 fastexcel 數字寫法的格子（沒有前導 0、沒有指數、小數最多 9 位、後面沒有 0）所在的欄，再用 `dtypes="float"` 讀一次（`use_columns` 只讀這些欄）。
  用數字讀時文字格也會被轉成數字（文字的 `00123` 變成 123），所以只用數字讀分不出文字格，要兩邊對照。
- 數字讀得到、而且不是整數的格子：改成 **15 位有效數字**（Excel 本身的精度、畫面上看到的位數），不用科學記號。公式算出來的 `0.30000000000000004` 讀成 `0.3`，和 Excel 顯示的一樣。
- 整數照 fastexcel 的寫法（就是精確的值）：16 位的編號存成數字也不會少位數。`-0` 寫成 `0`。
- 文字格不受影響：文字本身就是 15 位以內的數字時，改寫後一樣。只有「超過 15 位有效數字、帶小數點、小數最多 9 位」的文字分不出來，會被當成數字。
- 不用 Polars 的 `round_sig_figs(15)`：實測約 5% 的值第 15 位和正確的四捨五入差 1，或是轉回文字多出位數。改用 Python 的 `format(x, ".15g")`（每 100 萬格約 0.5 秒，相同的值只算一次）。
- 代價：有數字的欄要多讀一次。沒有數字的表不會多讀。實測 30 萬列 × 6 欄（12 MB，金額、數量、比率各一欄）的 xlsx：只用文字讀 1.1 秒，現在 2.3 秒。
- XML 試算表不變：照原文。實際遇到的檔，數字都在 15 位有效數字以內（Excel 匯出時寫的位數），所以兩邊讀出來一樣；有測試核對百萬以上的金額。

這會改變現有 Recipe 從 xlsx 讀出來的值（變成正確的值），不影響 Recipe 的結構，不用升 `RECIPE_VERSION`。

### 讀 xlsx 時 A 欄全空（還沒改）

讀 xlsx 時 **A 欄全空**，fastexcel 會把整張表往左移：Excel 的 C 欄讀成 `A`（用 `fixtures.write_xlsx()` 實測：資料從 C3 開始的表，C3 讀成 `A` 欄）。
上面的空白列有保留，只有左邊的空白欄被拿掉。XML 試算表照 Excel 的欄名讀。要修的話會改變現有 Recipe 讀出來的欄名，另外決定。
