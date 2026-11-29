---
version: 1
slug: "app-templates-base-html"
primary_target: "app/templates/base.html"
related_targets: ["app/templates/dashboard.html","app/static/app.css"]
---

# Surface: 包裝庫存系統（全站工作畫面）

Mode: operate. 全站共用 base.html 的殼層；首頁是包裝單進度。

Audience/job: 銓宏生管、辦公室與現場人員（含年長同仁、戴手套）。看包裝單進度、推進狀態、拍照上傳、查庫存。
Constraints: 電腦與 iPhone 並重；icon 按鈕＋hover／長按提示；主要動作 icon＋文字；觸控目標 ≥44px；民國日期；無品牌。

## Direction contract
THESIS: 一套大家一看就會用的標準後台，唯一的特色是「狀態就是聯單的哪一聯」；拒絕花俏的儀表板和彩色漸層卡片。
OWN-WORLD: 深墨藍側欄（#1B2333）＋白色工作區＋淺灰底；主色是原子筆藍 #1F3A93；狀態用聯單底色：進單＝白聯（白底灰框）、待轉＝藍聯、製作＝黃聯 #FFF4C2、待出貨＝粉聯 #FBD9E1、已出貨＝綠聯；頁首下方一條聯單紅格線 #B3261E；icon 統一 1.75 線寬描邊。
STORY: 打開就看到四個狀態有幾張單、今天要處理哪幾張、哪些包材快不夠；點訂單號碼進到單據，按一個按鈕推進狀態。
FIRST VIEWPORT: 左側 icon 側欄（桌機展開顯示文字，窄螢幕收成底部 tab 列）；頁首標題＋民國日期＋右上「拍照上傳」主按鈕；四個聯色狀態格；下方左大右小：進行中包裝單表格｜包材警示。
FORM: canon（標準後台），融合 IMPECCABLE'S PICK「複寫聯單」作為唯一特色；seed:1b97d4398a22c257
SIGNATURE: 狀態聯色＋操作紀錄的生管章（圓章內是操作者和民國日期）。
FINISH: unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance
