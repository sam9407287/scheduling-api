# 前端交辦＋後端計畫（2026-12-25）— 新增員工不再需要帳號密碼、Email 身分修正

起因：PM 2026-12-21 在「PM Test」機構新增員工，帳號填 `1`，被擋下並看到
`user: username: A user with this username already exists.`。
帳號 `1` 已被其他機構用掉（登入帳號是全系統唯一），不是她打錯，也不是和員工編號重複。

追下去發現這不只是訊息問題，而是「員工資料」和「登入帳號」綁在一起造成的一串問題。
這份文件是完整的修正計畫：第 1–5 節給前端工程師，第 6 節是手機端，第 7 節之後是後端。

## 0. 目前狀態（每完成一步會更新這張表）

| 步驟 | 內容 | 負責 | 狀態 |
|---|---|---|---|
| A | 後端第一階段：帳號／密碼／Email 改選填 | 後端 | **已部署到正式環境**（2026-12-26，Railway `746d3629`，分支 `feat/employee-account-optional` 的 `7963b53`，沒有 migration） |
| B | 網頁版：員工表單拿掉帳號、密碼，Email 改選填 | 前端 | **可以開始，做完就能上線**（A 已上線） |
| C | iOS／Android：同 B | 後端這邊一起做 | **已實作、尚未發版**（兩個 repo 的 `feat/employee-account-optional`，2026-12-25）；A 已上線，可以發版 |
| D | 後端第二階段：Email 唯一約束、只認驗證過的 Email | 後端 | **已實作、尚未部署**（分支 `feat/email-verified-identity`，2026-12-25，疊在 A 上面、有 migration，715 測試通過），不需要前端配合；部署步驟見 7.2 |

A 已於 2026-12-26 部署到正式環境（`https://web-production-8eb28.up.railway.app`），B、C 隨時可以上線。
正式環境現在同時接受新舊兩種寫法：有帶 `user.username`／`user.password` 照舊處理，沒帶就由後端產生。
本機測試請用後端的 `feat/employee-account-optional` 分支
（`git fetch origin && git checkout feat/employee-account-optional`，不需要跑 migration）。

## 1. 問題整理

| # | 問題 | 誰會遇到 | 這次怎麼處理 |
|---|---|---|---|
| 1 | 新增員工要填帳號，而帳號是全系統唯一，短帳號很容易撞到別的機構 | 所有管理者 | A＋B：不用再填帳號 |
| 2 | 員工目前不登入，卻要管理者替他設密碼（一個字元也收） | 所有管理者 | A＋B：不用再填密碼，帳號預設不可登入 |
| 3 | Email 必填又全系統唯一，沒有 Email 的員工只能填假的 | 所有管理者 | A＋B：Email 改選填 |
| 4 | `PATCH /api/auth/users/update_profile/` 可以把自己的 Email 改成任何值，不檢查重複、不驗證 | 安全性 | A：Email、帳號改唯讀 |
| 5 | 員工表單填的 Email 沒有驗證，但 Google 登入會用 Email 自動綁定既有帳號，可能綁到別人建的帳號上 | 安全性 | D：只綁驗證過的 Email |
| 6 | 「一個 Email 一個帳號」只靠各入口自己檢查，資料庫沒有約束 | 資料正確性 | D：加資料庫唯一約束 |

## 2. API 合約變更（步驟 A 上線後生效）

### 2.1 新增員工 `POST /api/employees/employees/`

`user` 底下三個欄位改成選填，其他欄位不變：

| 欄位 | 以前 | 步驟 A 之後 |
|---|---|---|
| `user.first_name`、`user.last_name` | 必填 | 不變 |
| `user.username` | 必填 | 選填。省略或空字串 ⇒ 後端自動產生內部識別 |
| `user.password` | 必填 | 選填。省略或空字串 ⇒ 這個帳號不能用密碼登入 |
| `user.email` | 必填 | 選填。省略或空字串 ⇒ 不存 Email；有填仍須全系統唯一 |

之後前端應該送的內容：

```json
{
  "user": { "first_name": "俊彥", "last_name": "黃", "email": "" },
  "employee_id": "1",
  "position": "洗車員",
  "contract_type": "full_time",
  "pay_type": "hourly",
  "agreed_hours_per_week": 40,
  "hire_date": "2008-01-01"
}
```

向下相容：舊版用戶端照舊送 `username`／`password` 也能用，行為和現在一樣（包含帳號重複會回 400）。

### 2.2 編輯員工 `PATCH`／`PUT /api/employees/employees/{id}/`

- `user` 可以只帶要改的欄位。**`user.username` 省略 ⇒ 不變**（現在省略會回 400，步驟 A 會修掉）。
- `user.password` 省略 ⇒ 不變（現在就是這樣）。
- `user.email` 送空字串 ⇒ 清掉 Email。

### 2.3 回應格式不變，但 `user.username` 不要再拿來顯示

回應裡的 `user` 仍然有 `username`。自動產生的值長得像 `emp-qkzvbnwtxhrj`
（`emp-` 加 12 個小寫英文子音，沒有數字），是內部識別：

- 不要顯示給使用者，不要拿來搜尋。
- 不要解析它的格式（前綴之後可能會改）。

後端 `GET /api/employees/employees/?search=` 已經會略過自動產生的識別。

### 2.4 會收到的錯誤（格式不變，仍是英文）

| 情況 | 狀態 | 內容 |
|---|---|---|
| Email 已被使用 | 400 | `{"user": {"email": "A user with this email already exists."}}` |
| 員工編號在此機構重複 | 400 | `{"employee_id": "這個員工編號在此機構已經存在。"}` |
| 到職日是民國年 | 400 | `{"hire_date": ["到職日年份請輸入西元年（例如 2021），不是民國年。"]}` |
| 操作者沒有機構又沒選機構 | 400 | `{"organization": "請選擇機構。"}` |

### 2.5 個人資料 `PATCH /api/auth/users/update_profile/`

`email`、`username` 改成唯讀：送了會被忽略，不會報錯。
網頁版目前沒有任何地方呼叫 `authApi.updateProfile`，所以不受影響；之後要做個人資料頁時，這兩欄請做成不可編輯。

## 3. 前端要改的（步驟 B）

### 3.1 必改：`src/pages/employees/EmployeeFormDialog.tsx`

1. 拿掉「帳號」和「密碼」兩個輸入框（約 197–210 行）。
2. 「Email」改成選填：拿掉 `required`，標籤建議改成「Email（選填）」。
3. `emptyForm`（約 20 行）和編輯時帶入表單的地方（約 80–82 行）移除 `username`、`password`。
4. `handleSubmit` 的 `userPayload`（約 128–134 行）改成只送三個欄位，新增和編輯都一樣：

```ts
const userPayload = {
  first_name: form.first_name,
  last_name: form.last_name,
  email: form.email.trim(),
}
```

不要送 `username`、`password`，空字串也不要送。

### 3.2 必改：`src/types/employee.ts`

```ts
export interface EmployeeCreateRequest {
  user: {
    first_name: string
    last_name: string
    email?: string
  }
  // 其餘不變
}

export interface EmployeeUpdateRequest {
  user?: {
    first_name?: string
    last_name?: string
    email?: string
  }
  // 其餘不變
}
```

`EmployeeUser.username` 保留（回應裡還有），但見 3.3、3.4。

### 3.3 必改：前端自己的搜尋不要比對 `user.username`

這兩處是在瀏覽器裡搜尋，會把內部識別一起比對。使用者打英文字母搜尋時，會誤中一堆不相干的員工：

- `src/pages/employees/EmployeesPage.tsx:186`：`searchKeys` 移除 `'user.username'`
- `src/pages/schedules/SchedulesPage.tsx:708`：`names` 陣列移除 `employee.user.username`

### 3.4 建議改：不要把 `user.username` 當姓名的備援

下面這些地方在姓名是空的時候會退回顯示 `user.username`。新增的員工姓名必填，所以平常不會發生，
但舊資料如果姓名是空的，之後可能會顯示出 `emp-…`。建議把最後一個備援改成 `employee_id`：

- `src/pages/employees/EmployeesPage.tsx:64`
- `src/pages/employees/EmployeeDetailPage.tsx:95`
- `src/pages/schedules/SchedulesPage.tsx:1931, 1934, 1942, 1943, 2625`
- `src/pages/schedules/EmployeeMonthScheduleDialog.tsx:81`
- `src/pages/schedules/ApprovalScheduleSummaryPage.tsx:72`
- `src/pages/settings/ShiftTemplatesPage.tsx:90, 285`
- `src/pages/settings/EmployeePrioritiesPage.tsx:88, 234`
- `src/pages/overtime/OvertimePage.tsx:28`
- `src/lib/scheduleExcelExport.ts:112`

`TopNav.tsx`、`useAuth.ts`、`DashboardPage.tsx`、`LeavesPage.tsx` 用的是登入者自己的 `username`，不用改。

### 3.5 可選：把欄位錯誤顯示在欄位下方

現在所有錯誤都只跳 toast，內容是 `user: email: A user with this email already exists.`，
使用者看不出是哪一欄。建議在 `EmployeeFormDialog` 攔下 400，把 `user.email`、`employee_id`、`hire_date`
的訊息顯示在對應輸入框下方。iOS／Android 已經是這樣做。這項不擋上線。

### 3.6 可選：`scripts/smoke-frontend.mjs` 加一條標記

```js
['員工表單不送帳號密碼', !employeeForm.includes("set('username'") && !employeeForm.includes("set('password'")],
```

## 4. 驗收方式

本機後端（含步驟 A 的分支）＋ `npm run dev`：

1. 新增員工，只填姓、名、員工編號、職位、到職日，Email 留空 ⇒ 建立成功。
2. 連續新增兩位 Email 都留空的員工 ⇒ 都成功。
3. Email 填一個已存在的 ⇒ 被擋，看得到是 Email 重複。
4. 用另一個機構的管理者，新增員工編號同樣是 `1` 的員工 ⇒ 成功。
5. 編輯剛建立的員工，改姓名和 Email ⇒ 成功；把 Email 清空再儲存 ⇒ 成功。
6. 編輯一位**以前建立**（有帳號密碼）的員工，只改職位 ⇒ 成功，且他原本的帳號沒有被改掉。
7. 員工列表、排班表、Excel 匯出都看不到 `emp-` 開頭的字串；在員工列表和排班表的搜尋框打 `emp` 找不到任何人。
8. `npm run smoke` 通過。

## 5. 前端不用改的

- 登入頁、註冊頁、Google 登入：這次都不動，錯誤格式也不變。
- 步驟 D 上線後，註冊時回 409「此 email 已經註冊過」的情況會變少：只有本人驗證過的帳號才算已註冊，
  管理者在員工表單填過的 Email 不算（見 7.2）。回應格式、錯誤碼都不變，前端不用配合。

## 6. 手機端（步驟 C）— 2026-12-25 已實作

兩個 repo 都開了 `feat/employee-account-optional` 分支（iOS `c4451cc`、Android `1950bd2`），尚未併回、尚未發版。
**新版 App 要等步驟 A 部署後才能發**；已安裝的舊版 App 在步驟 A 之後照常可用。

改的內容兩邊一樣，網頁版可以對照：

- 員工表單拿掉「帳號」「密碼」，Email 標成「Email（選填）」，有填才檢查格式。
- 送出的 `user` 只有 `email`、`first_name`、`last_name`。
- 員工列表的搜尋不再比對帳號。
- 姓名是空的時候，備援從帳號改成員工編號（員工列表、詳情、班表、加班、優先順序）。

驗證（本機後端 `feat/employee-account-optional`）：

- Android：模擬器上實際新增一位員工（`POST` 201，後端產生 `emp-…`）、再編輯 Email（`PATCH` 200，帳號沒變），測試資料已刪除。
- iOS：編譯通過；UI 測試 `test04_AllSections` 通過，新增員工表單截圖確認沒有帳號、密碼欄。
  **iOS 沒有在模擬器上實際按送出**，只用和 App 完全相同的 JSON 對後端打過新增與編輯（201／200）。

## 7. 後端計畫

從 `fix/employee-natural-order` 的 `d4873c2` 開新分支。**`d4873c2`（11/30 的機構隔離修正）目前還沒有併進 `main`**，
待辦清單記錄的生產版本是 `485bb24`，所以這個修正看起來也還沒部署；步驟 A 部署時會一起帶上去，部署前要先確認。

### 7.1 步驟 A（向下相容，不需要 migration）— 2026-12-25 已實作

分支 `feat/employee-account-optional`，2026-12-26 已部署（Railway `746d3629`），尚未併回 `main`。

1. `apps/employees/serializers.py`
   - 新增：`user.username` 沒帶 ⇒ `generate_internal_username()` 產生 `emp-` 加 12 個小寫子音
     （不含數字，用員工編號搜尋時才不會誤中）；`user.password` 沒帶 ⇒ `set_unusable_password()`；
     `user.email` 沒帶 ⇒ 空字串。空字串、純空白都視為沒帶。
   - 編輯：`user` 有帶但沒有 `username` 時不再回 400，視為不變；Email 有帶才改。
   - Email 重複檢查改成不分大小寫（`email__iexact`），和註冊流程一致。
   - 帳號、Email 只有在「真的改了」才檢查重複，舊資料已有的重複不會讓整筆存不了。
2. `apps/employees/views.py`：`?search=` 略過自動產生的識別。
3. `apps/accounts/serializers.py`
   - `UserProfileSerializer`：`email`、`username` 加進 `read_only_fields`。
   - `UserSerializer`（`/api/auth/users/`，管理者用）：補上 Email 不分大小寫的唯一檢查。
4. 測試：`tests/test_employee_account_optional.py`（21 個）。已確認這些測試在修改前有 16 個會失敗。
5. 文件：`docs/FRONTEND_API.md` 的 §2 與 `update_profile` 說明已更新。

沒有處理的：

- 出勤、班表的 `?search=`（`search_fields` 含 `employee__user__username`）仍會比對內部識別。
  網頁和 App 目前都沒有用到這兩個搜尋，先不動。
- 管理者仍可透過 `/api/auth/users/{id}/` 或員工表單，把自己機構帳號的 Email 設成「還沒有人註冊」的別人信箱，
  對方之後用 Google 登入會被綁進來。步驟 D 已修正（見 7.2），但只部署步驟 A 的期間這個問題還在。
- 有分店的管理者新增員工時沒選分店，建立會成功但之後在列表看不到（列表依分店過濾）。這是原本就有的行為。

### 7.2 步驟 D（有 migration，不需要前端配合）— 2026-12-25 已實作

分支 `feat/email-verified-identity`（疊在步驟 A 的分支上），尚未部署、尚未併回 `main`。715 測試通過。
規則集中在 `apps/accounts/identity.py`，只有一條：**驗證過的人優先**。

1. `User` 新增 `email_verified`（布林，預設 `False`）。
   - 設成 `True` 的時機：Email 驗證碼註冊成功、Google 登入開通或綁定。
   - 員工表單、管理者改帳號（`/api/auth/users/{id}/`）改了 Email 會把它設回 `False`；重送同一個 Email 不會。
   - API 不回傳、也不接受這個欄位；只能在 Django 後台（使用者 → Email 身分）手動勾。
2. Google 登入只會自動綁定 `email_verified=True`、還沒綁過 Google 的帳號（`apps/accounts/authentication.py`）。
3. 某個 Email 被**未驗證**的帳號佔著時，本人通過驗證（註冊驗證碼或 Google 登入）的那一刻，
   佔位帳號的 Email 會被清空，本人照常開出自己的帳號（管理者、沒有機構）。
   佔位帳號只少了 Email，帳號、密碼、角色、機構、員工資料都不變。
   所以管理者在員工表單填錯或亂填別人的 Email，不會害對方無法註冊，也不會把對方綁進該機構。
4. 註冊的兩個端點只有在 Email 被**驗證過**的帳號持有時才回 409 `email_already_registered`。
5. Email 加資料庫唯一索引 `uniq_user_email_ci`：不分大小寫、空字串除外。
6. 同一個 Email 已經綁在另一個 Google 身分上時（少見），新的 Google 帳號照樣開通，但不帶 Email。

Migration（`accounts.0004`、`accounts.0005`）的行為：

- `0004` 加欄位並回填：已綁 Google、或 superuser、或「帳號等於 Email 而且角色不是員工」（自助註冊）⇒ 已驗證；
  其餘未驗證。欄位在資料庫層也有預設值，所以還沒換版的舊程式新增帳號不會失敗。
- `0005` 建唯一索引。**既有資料有重複的 Email 時不會建索引，也不會失敗**，只在部署紀錄印出是哪些帳號。
  正式環境是開機時先 `migrate` 再啟動服務，migration 失敗會讓服務起不來，所以選擇不讓它失敗。
  索引缺少的期間，一個 Email 一個帳號只靠各端點的檢查（和修正前相同）。
- 兩個 migration 都可以還原（`migrate accounts 0003`）。
- 已在 SQLite 和 PostgreSQL 14 實際跑過：乾淨資料、故意放重複、回填結果、還原、舊程式不帶新欄位的寫入。

部署步驟（需要連得到正式資料庫的人來做）：

1. 部署前在正式環境執行 `python manage.py email_identity_report`（唯讀，migration 還沒跑也能執行）。它會列出：
   - 重複的 Email：先到後台把多的帳號的 Email 清掉。
   - 回填後會是未驗證、角色不是員工的帳號：多半是預先建好的管理者帳號。
     **本人如果還沒用 Google 登入過，部署後第一次用 Google 登入會開出一個新的空帳號，而不是綁回原帳號**
     （原帳號的 Email 會被清空）。確認是本人的信箱後，部署完到後台勾 `email_verified`。
   - 帳號長得像 Email、卻不是自己驗證過的 Email：見下方「沒有處理的」。
2. 部署。看部署紀錄有沒有 `WARNING accounts.0005`。
3. 有警告的話：清掉重複之後執行 `python manage.py ensure_email_unique` 補上索引。
4. 再跑一次 `email_identity_report`，沒有第 1 項、沒有 `!!` 那一行（結束狀態碼 0）就完成。

沒有處理的：

- 帳號（username）本身是別人的 Email：例如舊版表單把員工的帳號打成 `someone@gmail.com`。
  那個信箱的主人用 Email 註冊會收到 409（註冊的帳號就是 Email，撞到帳號唯一）；用 Google 登入不受影響。
  報告的第 3 項會列出來，處理方式是到後台把那個員工的帳號改掉。
- 同時送出的兩個請求搶同一個 Email 時，慢的那個會被資料庫擋下：註冊回 409、Google 登入回 401（重試即可）、
  員工表單回 500。機率很低，沒有另外處理。
- 手機 App 和網頁都不需要因為步驟 D 修改。

### 7.3 全部用戶端都改完之後的收尾

員工端點不再接受 `user.username`、`user.password`（送了回 400）。要先確認沒有舊版 App 還在使用。

## 8. 這次不做的

- **員工登入與 Email 邀請**：之後要開放員工登入時，做「管理者填 Email ⇒ 寄邀請 ⇒ 本人自己設密碼或用 Google 登入」。
- **忘記密碼／重設密碼**：已在 `待辦清單.md`。
- **Gmail 別名視為同一個信箱**（`a.b@gmail.com`、`ab+1@gmail.com`）：目前會被當成不同信箱，可以藉此註冊多個帳號。
  註冊已有頻率限制，先不處理。
- **新增員工的頻率限制或人數上限**：大機構本來就人多，不設上限；真的出現灌資料再加頻率限制。
- **錯誤訊息中文化**：維持現狀。
