# 開啟 Recipe 時不讀 Excel、XML 試算表的內容

- 狀態：**已實作**（2026-11-29）。和計畫不一樣的地方寫在「實作時改的地方」。
- 相關：docs/excel-staging-plan.md（v1.4.1 改成在工作程序裡讀 Excel）；`engine/check.py`、`ingest/sources.py` 的 `peek_columns`、`session.py` 的 `load_recipe` 與 `_sheet_names`。

## 背景

開啟 Recipe 時畫面遲遲出不來。原因是開啟時會讀資料檔，而且讀完畫面才出來：

```text
api.open_recipe()
 └─ session.load_recipe()
     └─ check_recipe()                       檢查 Recipe
         └─ _peek_stages() → peek_columns() → _peek_one()   每個檔看有哪些欄（給驗證器檢查欄位引用）
             ├─ xlsx、xls、ods：prepare_excel()   整張讀完、寫成暫存 Parquet（v1.4.1）
             └─ XML 試算表：excel.peek_columns()  整份掃描找工作表＋讀開頭 4 MB
 （畫面出來時）state() → _sheet_names()       「工作表」選單：XML 試算表也要整份掃描
```

實測（macOS arm64）：

| 開啟的 Recipe 讀什麼 | v1.4.0 | v1.4.1 |
|---|---|---|
| 4 個 25 MB 的 xlsx（50 萬列 × 8 欄） | 約 6.4 秒（每個檔 1.6 秒：主程序只轉第一列，但 calamine 要解析整張） | **19.6 秒**（每個檔 4.9 秒：整張轉成資料、寫暫存檔，一個一個讀，每個檔重開一個工作程序） |
| 2.5 GB 的 XML 試算表（假資料） | 4.6 秒 | 4.6 秒 |
| 1.21 GB 的 XML 試算表（真實的檔，只量時間） | 約 2 秒 | 約 2 秒 |

- Excel：v1.4.1 把讀檔的成本整個搬到開啟這一步（快取讓之後的「載入資料及預覽」變快），Windows 上每個檔開一次工作程序還更慢。開啟時讀 Excel 換到的檢查很少：Excel 的欄名是 A、B、C…，通常第一步就是「把第一列作為欄位標題」，之後的欄名來自資料，開啟時本來就查不到；實際只能抓到「引用了超出範圍的欄字母」。
- XML 試算表：工作表可能在檔案的任何位置，要整份讀過才知道有哪些工作表。掃描結果有快取，之後載入時不用再掃，所以不是多出來的時間，只是提前了；但會讓畫面出不來。

## 重新評估後改的地方（2026-11-29）

1. **按鈕的英文**：畫面上是 “Load & preview”（`App.tsx`），說明文字照這個寫。
2. **錯誤訊息**：活頁簿沒有工作表時的訊息是 `excel.no_sheets` 的「「X」沒有任何工作表」，不另外寫一則。
3. **DESIGN.md 要改的章節**：開啟 Recipe 的流程在 §16.4「開檔流程」，驗證器在 §17.4，Excel 讀法在 §5.1（§16.7 是前端的檢查，不相關）。
4. **README**：兩份 README 都沒有寫開啟時會檢查欄位，不用改（已確認）。

## 已決定

- **A**：開啟 Recipe 時，`check_recipe` 用快速模式：Excel、XML 試算表不讀內容，不知道欄位時不檢查那個階段的欄位引用（和「檔案超過 20 個就不看」一樣）。
- **XML 選單延後**：XML 試算表的「工作表」選單在還沒掃描過之前不列出工作表，只顯示 Recipe 裡寫的那張，加一句說明；按「載入資料及預覽」時本來就會掃描，掃完選單就是完整的清單。
- 「檢查並複製錯誤報告」與 `tablade validate`（AI skill 用）照舊完整檢查（會讀 Excel、XML 試算表）。
- 不影響 Recipe 的結構，不用升 `RECIPE_VERSION`。

## 做法

### 1. `check_recipe` 的快速模式（`engine/check.py`）

- `check_recipe(data, base_dir, *, dry_run=False, quick=False)`；`_peek_stages` 把 `quick` 傳給 `peek_columns`。
- `quick` 與 `dry_run` 不一起用（試跑本來就要讀檔）；一起傳時以 `dry_run` 為準（`quick` 不生效），寫在 docstring。
- `check_recipe_file`（CLI）不加參數：一律完整檢查。

### 2. `peek_columns` 的快速模式（`ingest/sources.py`）

`peek_columns(..., quick=False)` → `_peek_one(..., quick)`。只改讀取方式是 Excel 的分支：

| 檔案內容（`excel.file_kind`，只讀開頭 64 KB） | `quick=True` 時 | 現在（`quick=False`，不變） |
|---|---|---|
| xlsx、xls、ods（`FASTEXCEL_KINDS`） | 打開活頁簿看工作表名稱（`excel.sheet_names`）：工作表不在時照舊報「沒有工作表「X」（有：…）」，活頁簿沒有工作表時報「「X」沒有任何工作表」（`excel.no_sheets`）；回傳 `None`（不知道欄位） | `prepare_excel` 整張讀完 |
| XML 試算表 | 不讀；回傳 `None` | 整份掃描＋讀開頭 4 MB |
| 其他（其實是文字檔、空的、讀不了） | 照舊報錯（同樣的訊息） | 照舊 |

- `peek_columns` 收到任何一個檔回 `None`，整個階段回 `None`（驗證器不檢查這個階段的欄位引用，其他檢查照做）。
- 找不到檔（`resolve`）、zip 的目錄、文字檔、CSV 的標題列、Parquet 的欄位資訊都照舊。
- 打開 xlsx 時 calamine 會先讀「共用字串」：一般的檔不到 0.01 秒；100 萬列、200 萬個共用字串的 35 MB 檔約 0.7 秒（docs/excel-staging-plan.md 第 7 項量過）。`PEEK_MAX_EXCEL`（超過 20 個檔就不看）不變。

### 3. 開啟時用快速模式（`session.py`）

- `load_recipe`：`check_recipe(data, path.parent, quick=True)`。
- 開啟時的問題清單（對話框）少了「Excel、XML 試算表的欄位引用」與「XML 試算表沒有這張工作表」：這兩種在按「載入資料及預覽」時出現（讀檔時沒有這張工作表會報錯；引用的欄不存在時那一步顯示錯誤），直接按「處理並匯出資料」時匯出前的試跑也會擋下。

### 4. XML 試算表的工作表選單延後（`session.py`、`ingest/xml_sheet.py`、前端）

- **Python**：
  - `xml_sheet.known_sheet_names(path) -> list[str] | None`：掃描過（`_names` 或 `_structures` 的快取裡有，而且檔案的大小、修改時間沒變）時回傳工作表名稱，沒有時回傳 `None`，不掃描。
  - `session._sheet_names()`：第一個 Excel 檔是 XML 試算表時改用 `known_sheet_names`；回傳（工作表名稱, 是不是還沒掃描）。xlsx、xls、ods 照舊（打開活頁簿，很快）。
  - `state.input` 多一個 `sheets_pending: bool`：讀取方式是 Excel、第一個檔是 XML 試算表、還沒掃描過時是 `true`。
  - 「載入資料及預覽」讀過之後（`prepare_xml_sheet` 會用 `cached_structure`），下一次 `state()` 就拿得到名稱。
- **前端**（`frontend/src/bridge.ts`、`components/SourcePanel.tsx`、`mock.ts`）：
  - `TabladeApi` 的型別加 `sheets_pending`。
  - 選單裡 Recipe 寫的工作表：`sheets_pending` 時不標「（找不到）」。
  - 選單下面加一句：`tr('XML 試算表要讀過整個檔才知道有哪些工作表：按「載入資料及預覽」後列出', 'An XML Spreadsheet has to be read in full to list its sheets: they appear after “Load & preview”')`（用語照 docs/i18n-plan.md）。
  - 「第一個工作表」「全部工作表」照樣可以選。
- 加入檔案（`add_files`）時也一樣：XML 試算表不會因為畫面要列出工作表而整份掃描。

### 5. 不變的地方

- 「載入資料及預覽」「處理並匯出資料」「完整跑一次」：照舊讀檔、檢查。
- 「檢查並複製錯誤報告」（`session.report`）與 `tablade validate`：完整檢查（`quick=False`）。
- xlsx、xls、ods 的工作表選單：照舊。

## 測試

- **開啟不讀內容**（`tests/test_session.py` 或新的 `tests/test_open_recipe.py`）：
  - Recipe 讀 xlsx、xls、ods：monkeypatch 讓 `prepare_excel`、`excel.read_sheet` 一被呼叫就失敗，`load_recipe` 與 `state()` 照樣成功，也不開工作程序。
  - Recipe 讀 XML 試算表：monkeypatch 讓 `xml_sheet.structure` 一被呼叫就失敗，`load_recipe` 與 `state()` 照樣成功；`state.input.sheets` 是空的、`sheets_pending` 是 `true`。
  - 「載入資料及預覽」之後：`sheets` 列出工作表、`sheets_pending` 是 `false`。
- **開啟時照樣查得到**：找不到檔、xlsx 沒有這張工作表（訊息和現在一樣）、副檔名是 .xlsx 但其實是文字檔、CSV 的欄位引用錯誤。
- **延後到載入**：引用超出範圍的欄（例如只有 A～H、引用 K）：開啟時沒有這則問題；載入後那一步顯示「欄位不存在」。
- **完整檢查不變**：`tablade validate`（`check_recipe_file`）與 `session.report()` 照樣抓到引用超出範圍的欄、XML 試算表沒有這張工作表。
- **`quick` 和 `dry_run` 一起傳**：以 `dry_run` 為準。
- **前端**：`npm --prefix frontend run lint`、`build`、`test`；開發畫面（`gen_frontend_dev_data.py` 的假資料）看一次 `sheets_pending` 的說明中英文。

## 文件

- DESIGN.md：§16.4 的「開檔流程」寫明開啟 Recipe 時是快速模式、哪些檢查延後；§17.4（驗證器）寫明欄位是 `None` 時不檢查欄位引用的情況多了「開啟時的 Excel、XML 試算表」；§5.1 的 Excel 那段寫明 XML 試算表的工作表選單載入後才列出。
- docs/excel-staging-plan.md「實作時改的地方」補一條：開啟 Recipe 時不再讀 Excel（指到這份計畫）。
- improve.md：補開啟時間的前後實測。

## 驗證

1. 全部測試與檢查：`pytest`、`check_no_data.py --all`、`check_code_policy.py`、ruff；前端 lint、build、test。
2. 開啟時間：同樣 4 個 25 MB 的 xlsx（目前 19.6 秒）、2.5 GB 的 XML 試算表（目前 4.6 秒），量 `load_recipe` 加第一次 `state()`。**目標**：都在 1 秒內。
3. 1.21 GB 的真實 XML 試算表：本機量開啟時間（只印時間）。
4. `uv run tablade gui --smoke`；開發畫面用假資料開一次讀 XML 試算表的 Recipe，看選單的說明。
5. 完成後回報，等你說了才 commit。

## 重新評估

- **開啟時少了 Excel 的欄位檢查，影響大嗎**：開啟時讀 Excel 只抓得到「引用超出範圍的欄字母」，而且載入時那一步會顯示錯誤、匯出前的試跑也會擋下，不會白跑大檔。AI skill 寫 Recipe 時用的是 `tablade validate`（完整檢查），不受影響。
- **XML 試算表選錯工作表時晚一點才知道**：開啟時不知道 Recipe 寫的工作表在不在，要按「載入資料及預覽」才報「沒有工作表「X」」。xlsx、xls、ods 開啟時照樣會報。
- **想在載入前就選 XML 試算表的工作表**：要先按一次「載入資料及預覽」（會讀第一個工作表或 Recipe 寫的那張），選單才有清單。之後如果覺得不方便，可以在選單旁邊加一個「列出工作表」按鈕（只掃描、不載入），這次先不做。
- **xlsx 的大型共用字串**：快速模式還是要打開活頁簿看工作表名稱，200 萬個共用字串時約 0.7 秒；20 個這種檔就是十幾秒。這種檔很少見，而且 v1.4.0 以前也一樣要打開，先不處理。
- **快取的一致性**：`known_sheet_names` 只用 `xml_sheet` 自己的快取（依路徑、大小、修改時間），檔案換了就當成還沒掃描，不會列出舊的工作表。
- **第一個檔不是 XML、後面的檔是 XML**：選單本來就只看第一個 Excel 檔，不變。

## 實作時改的地方

1. **XML 試算表讀過之後的工作表名稱**：`known_sheet_names` 只看得到「直接看位元組」掃描過的檔；有註解等寫法、整份解析的檔沒有那個快取。另外加 `sources.known_xml_sheet_names`：也看讀過的暫存（`_xml_cache`），這種檔載入後一樣列得出工作表。
2. **xlsx 等的工作表名稱有快取**（`excel.sheet_names`，依路徑、大小、修改時間）：開啟時的檢查和「工作表」選單各打開一次活頁簿，共用字串很多的大檔要兩次將近 1 秒；共用之後只開一次。
3. **`peek_columns` 還是看完每個檔**：有一個檔回「不知道欄位」時不馬上停，後面的檔的「找不到工作表」「不是 Excel」照樣報。

## 實測（macOS arm64，`load_recipe` 加第一次 `state()`）

| 開啟的 Recipe 讀什麼 | 改之前（v1.4.1） | 改之後 |
|---|---|---|
| 4 個 25 MB 的 xlsx | 19.6 秒 | 0.1 秒 |
| 20 個 25 MB 的 xlsx | 推估約 100 秒（每個 4.9 秒 × 20，沒有實際量） | 0.1 秒 |
| 2.5 GB 的 XML 試算表 | 4.6 秒 | 0.1 秒 |
| 1.21 GB 的真實 XML 試算表（只量時間） | 約 2 秒 | 0.03 秒 |
| 100 萬列、200 萬個共用字串的 xlsx（35 MB） | — | 0.8 秒（打開活頁簿看工作表名稱） |
