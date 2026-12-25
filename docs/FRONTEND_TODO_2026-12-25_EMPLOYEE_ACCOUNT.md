# 網頁版開發文件 — 員工表單不再需要帳號、密碼（2026-12-26）

給網頁前端工程師。**後端已經在正式環境上線，改完就可以直接發，不用等後端。**

| | 狀態 |
|---|---|
| 後端 | **已上線**（2026-12-26，Railway `d066e805`，程式是 `main` 的 `bc2c28d`；之後的 commit 只有文件與測試）。新舊兩種送法都接受 |
| iOS／Android | 已改完並併入各自的 `main`（v0.3.1）。網頁版可以對照同樣的行為 |
| 網頁版 | **待辦**，就是這份文件 |

## 0. 一分鐘版

PM 12/21 新增員工時帳號填 `1` 被擋：登入帳號是全系統唯一，別的機構用過就不能用。
但員工根本不登入系統，所以改成**員工表單不再有「帳號」「密碼」，Email 選填**，帳號由後端自動產生。

要做的事：

1. `EmployeeFormDialog.tsx`：拿掉帳號、密碼兩欄；Email 改選填；送出的 `user` 只有 `email`、`first_name`、`last_name`。
2. `types/employee.ts`：請求型別拿掉 `username`、`password`。
3. 員工列表和排班表的搜尋不要再比對 `user.username`（**必改**，原因見 3.3）。
4. 姓名空白時的顯示備援從 `user.username` 改成 `employee_id`。

已經準備好一份可以直接套用的參考修改，見第 3 節。改動是 11 個檔案、+33／−51 行。

## 1. 背景

「員工資料」和「登入帳號」原本綁在一起，新增員工一定要替他建一組帳號密碼：

| 問題 | 現在的處理 |
|---|---|
| 帳號全系統唯一，短帳號（`1`、`amy`）很容易撞到別的機構 | 不用再填，後端自動產生 |
| 員工不登入，卻要管理者替他設密碼 | 不用再填，帳號預設不能用密碼登入 |
| Email 必填又全系統唯一，沒有 Email 的員工只能填假的 | Email 選填 |

員工編號（`employee_id`）沒有變：必填、同一個機構內不能重複、不同機構可以重複。

## 2. API 合約（正式環境現行行為）

### 2.1 新增員工 `POST /api/employees/employees/`

| 欄位 | 規則 |
|---|---|
| `user.first_name`、`user.last_name` | 必填 |
| `user.email` | 選填。省略或空字串 ⇒ 不存 Email；有填必須全系統唯一（不分大小寫） |
| `user.username` | **不要送**。省略 ⇒ 後端自動產生內部識別 |
| `user.password` | **不要送**。省略 ⇒ 這個帳號不能用密碼登入 |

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

`organization`、`branch` 和以前一樣（有選才送）。

### 2.2 編輯員工 `PATCH /api/employees/employees/{id}/`

- `user` 只帶要改的欄位。沒帶 `username` ⇒ 帳號不變；沒帶 `password` ⇒ 密碼不變。
- `user.email` 送空字串 ⇒ 清掉 Email。
- 以前建立、有帳號密碼的員工，照同樣方式編輯，原本的帳號密碼不會被動到。

### 2.3 回應裡的 `user.username` 是內部識別

回應格式沒有變，`user` 底下仍然有 `username`。沒填帳號的員工，值長得像 `emp-qkzvbnwtxhrj`
（`emp-` 加 12 個小寫子音，沒有數字）：

- 不要顯示給使用者，不要拿來搜尋。
- 不要解析它的格式（前綴之後可能會改）。

後端的 `GET /api/employees/employees/?search=` 已經會略過這種自動產生的值。

### 2.4 會收到的錯誤

格式和以前一樣，`parseApiErrorMessage` 照常能處理。

| 情況 | 狀態 | 內容 |
|---|---|---|
| Email 已被別的帳號使用 | 400 | `{"user": {"email": "A user with this email already exists."}}` |
| 員工編號在此機構重複 | 400 | `{"employee_id": "這個員工編號在此機構已經存在。"}` |
| 到職日是民國年 | 400 | `{"hire_date": ["到職日年份請輸入西元年（例如 2021），不是民國年。"]}` |
| 操作者沒有機構又沒選機構 | 400 | `{"organization": "請選擇機構。"}` |
| （只有還在送 `username` 的舊版會遇到）帳號已存在 | 400 | `{"user": {"username": "A user with this username already exists."}}` |
| （同上）帳號填成 Email 的樣子 | 400 | `{"user": {"username": "A username cannot be an email address."}}` |

最後一條是 2026-12-26 新加的：替別人取的帳號不能含 `@`。網頁版拿掉帳號欄之後就不會遇到。

### 2.5 其他跟著上線、但網頁版不用配合的變更

- `PATCH /api/auth/users/update_profile/`：`email`、`username` 變成唯讀（送了會被忽略，不報錯）。
  網頁版目前沒有呼叫 `authApi.updateProfile`；之後做個人資料頁時，這兩欄請做成不可編輯。
- 註冊（`/api/auth/register/send-code/`、`/register/`）：回應格式、錯誤碼都沒變。
  `409 email_already_registered` 現在只在這個 Email 是**本人驗證過**的帳號持有時才會回；
  管理者在員工表單填過的 Email 不算已註冊。
- Google 登入：流程和回應都沒變。差別只在後端：只會綁到 Email 驗證過的既有帳號。

## 3. 要改的地方

### 參考修改（可以直接套用）

[`docs/patches/frontend-2026-12-26-employee-form.patch`](./patches/frontend-2026-12-26-employee-form.patch)
是針對 `scheduling-frontend` `main`（`15a97e3`）做好的完整修改，涵蓋 3.1–3.4。

```bash
# 在 scheduling-frontend 目錄
git apply --check /path/to/scheduling-api/docs/patches/frontend-2026-12-26-employee-form.patch
git apply /path/to/scheduling-api/docs/patches/frontend-2026-12-26-employee-form.patch
```

這份修改在套用後驗證過：

- `tsc --noEmit` 通過、`vitest` 41 個測試通過、`vite build` 成功、`scripts/smoke-frontend.mjs` 34 項通過。
- 用無頭瀏覽器對本機後端實際操作：新增員工（`POST` 201，送出的 `user` 只有三個欄位）、
  列表搜尋得到員工編號、畫面上看不到 `emp-…`、搜尋 `emp-` 找不到人、
  從詳情頁編輯 Email（`PATCH` 200，帳號不變）。

它只是參考，你可以照自己的寫法改；`main` 如果已經往前走、套不上去，照下面 3.1–3.4 手動改即可。
3.5、3.6 不在 patch 裡。

### 3.1 必改：`src/pages/employees/EmployeeFormDialog.tsx`

1. `emptyForm` 和編輯時帶入表單的 `setForm({...})`：移除 `username`、`password`。
2. JSX：刪掉「帳號」「密碼」兩個區塊；Email 拿掉 `required`，標籤改成「Email（選填）」。
3. `handleSubmit`：`user` 只送三個欄位，新增和編輯都一樣。

```ts
const payload: any = {
  user: {
    email: form.email.trim(),
    first_name: form.first_name,
    last_name: form.last_name,
  },
  employee_id: form.employee_id,
  // 其餘不變
}
```

`username`、`password` 連空字串都不要送。

4. 對話框說明文字建議一起改：「更新員工基本資料」／「填寫員工基本資料以建立新的員工」（原本提到「帳號」）。

### 3.2 必改：`src/types/employee.ts`

```ts
export interface EmployeeCreateRequest {
  user: {
    email?: string
    first_name: string
    last_name: string
  }
  // 其餘不變
}

export interface EmployeeUpdateRequest {
  user?: {
    email?: string
    first_name?: string
    last_name?: string
  }
  // 其餘不變
}
```

`EmployeeUser.username` 保留（回應裡還有），只是不要再用它。

### 3.3 必改：前端自己的搜尋不要比對 `user.username`

這兩處是在瀏覽器裡過濾。不改的話，使用者打英文字母搜尋時會比對到 `emp-qkzvbnwtxhrj` 這種內部識別，
誤中一堆不相干的員工：

- `src/pages/employees/EmployeesPage.tsx`：`searchKeys` 移除 `'user.username'`
- `src/pages/schedules/SchedulesPage.tsx`：`visibleEmployees` 的 `names` 陣列移除 `employee.user.username`

### 3.4 建議改：姓名空白時的備援改用 `employee_id`

這些地方在姓名是空的時候會退回顯示 `user.username`。新員工姓名必填，平常不會發生；
但舊資料如果姓名是空的，之後會顯示出 `emp-…`。把最後一個備援換成 `employee_id`：

| 檔案 | 位置 |
|---|---|
| `src/pages/employees/EmployeesPage.tsx` | 列表的 `name` |
| `src/pages/employees/EmployeeDetailPage.tsx` | `displayName` |
| `src/pages/schedules/SchedulesPage.tsx` | 員工欄的頭像字、姓名、月班表按鈕的 `title`／`aria-label`、指派對話框的選項（共 5 處） |
| `src/pages/schedules/EmployeeMonthScheduleDialog.tsx` | `employeeName()` |
| `src/pages/schedules/ApprovalScheduleSummaryPage.tsx` | `employeeName()` |
| `src/pages/settings/ShiftTemplatesPage.tsx` | `employee_name` 與下拉選項（2 處） |
| `src/pages/settings/EmployeePrioritiesPage.tsx` | `employee_name` 與下拉選項（2 處） |
| `src/pages/overtime/OvertimePage.tsx` | `employeeName()`（參數型別要補 `employee_id`） |
| `src/lib/scheduleExcelExport.ts` | `employeeName()`（拿掉 `username` 那一段即可，後面已經有 `employee_id`） |

`TopNav.tsx`、`useAuth.ts`、`DashboardPage.tsx`、`LeavesPage.tsx` 用的是**登入者自己**的 `username`，不用改。

### 3.5 可選：把欄位錯誤顯示在欄位下方

現在錯誤只跳 toast，內容像 `user: email: A user with this email already exists.`，使用者看不出是哪一欄。
可以在 `EmployeeFormDialog` 攔下 400，把 `user.email`、`employee_id`、`hire_date` 的訊息顯示在對應輸入框下方
（iOS／Android 是這樣做的）。不擋上線。

### 3.6 可選：`scripts/smoke-frontend.mjs` 加一條標記

```js
['員工表單不送帳號密碼', !employeeForm.includes("set('username'") && !employeeForm.includes("set('password'")],
```

## 4. 驗收清單

對正式環境或本機後端都可以：

1. 新增員工，只填姓、名、員工編號、職位、到職日，Email 留空 ⇒ 建立成功。
2. 連續新增兩位 Email 都留空的員工 ⇒ 都成功。
3. Email 填一個已經存在的 ⇒ 被擋，訊息看得出是 Email 重複。
4. 用另一個機構的管理者，新增員工編號同樣是 `1` 的員工 ⇒ 成功。
5. 編輯剛建立的員工，改姓名和 Email ⇒ 成功；把 Email 清空再儲存 ⇒ 成功。
6. 編輯一位**以前建立**（有帳號密碼）的員工，只改職位 ⇒ 成功。
7. 員工列表、排班表、Excel 匯出都看不到 `emp-` 開頭的字串；在員工列表和排班表的搜尋框打 `emp` 找不到任何人。
8. 開瀏覽器的 Network 面板看新增／編輯的請求：`user` 底下沒有 `username`、`password`。
9. `npm run smoke` 通過。

## 5. 不用改的

- 登入頁、註冊頁、Google 登入、建立機構流程。
- 員工詳情頁的證照、可用性、契約分頁。
- `src/api/endpoints/employees.ts`、`src/hooks/useEmployees.ts`（型別改了之後自動跟上）。

## 6. 本機測試

```bash
# 後端（scheduling-api，main）
git pull && venv/bin/python manage.py migrate && venv/bin/python manage.py runserver 8000

# 前端
npm run dev        # http://localhost:3000，/api 會轉到 :8000
```

這次後端有兩個 migration（`accounts.0004`、`0005`），本機要先跑 `migrate`。本機登入：`admin`／`admin123`。

---

以下是後端與 App 的紀錄，前端不需要讀。

## 7. 手機端（已完成）

`scheduling-ios`、`scheduling-android` 都已併入 `main`，版本 0.3.1。改的內容和第 3 節相同：
表單拿掉帳號、密碼，Email 選填；`user` 只送三個欄位；搜尋不比對帳號；姓名備援改用員工編號。

- iOS：`SmokeTests.test06_CreateEmployeeWithoutCredentials` 在模擬器上實際新增 → 搜尋 → 編輯 Email → 刪除，通過；
  `test04_AllSections` 通過；Release 設定可建置。沒有上架流程，尚未送 TestFlight／App Store。
- Android：單元測試通過；debug 版在模擬器跑 `scripts/smoke.sh`（本機後端）28／28；2026-12-25 在模擬器手動新增＋編輯員工。
  release APK 已放在 GitHub Release `v0.3.1`（debug key 簽署，內部測試用，不是上架版本）。
  release 版不接受測試用的自動登入參數，所以自動化冒煙只跑 debug 版；release APK 只確認能安裝並開到登入頁。

## 8. 後端（已上線）

### 8.1 員工帳號、密碼、Email 選填（2026-12-26 上線，沒有 migration）

- `apps/employees/serializers.py`：沒帶 `username` ⇒ `generate_internal_username()`（`emp-` 加 12 個小寫子音）；
  沒帶 `password` ⇒ `set_unusable_password()`；編輯時沒帶 `username` 視為不變；Email 不分大小寫唯一，只在有改動時檢查。
- `apps/employees/views.py`：`?search=` 略過自動產生的識別。
- `apps/accounts/serializers.py`：個人資料的 `email`、`username` 唯讀；帳號管理補上 Email 唯一檢查。
- 連同 2026-11-30 的機構隔離修正（`d4873c2`）一起上線。
- 測試：`tests/test_employee_account_optional.py`。

### 8.2 Email 身分：驗證過的人優先（2026-12-26 上線，migration `accounts.0004`、`0005`）

規則集中在 `apps/accounts/identity.py`。

1. `User.email_verified`：Email 驗證碼註冊成功、Google 登入開通或綁定時設為 `True`；
   員工表單、帳號管理改了 Email 會設回 `False`。API 不回傳也不接受，只能在 Django 後台（使用者 → Email 身分）手動勾。
2. Google 登入只會自動綁定 Email 驗證過、還沒綁過 Google 的帳號。
3. 某個 Email 被未驗證的帳號佔著時，本人通過驗證（註冊驗證碼或 Google 登入）的那一刻，
   佔位帳號的 Email 被清空，本人照常開出自己的帳號。佔位帳號的帳號、密碼、角色、機構、員工資料都不變。
4. 註冊只有在 Email 被驗證過的帳號持有時才回 409。
5. Email 資料庫唯一索引 `uniq_user_email_ci`（不分大小寫、空字串除外）。
6. 替別人取的帳號（員工表單、帳號管理）不能含 `@`：註冊的帳號就是 Email，被別人取走會讓信箱主人無法註冊。
7. 測試：`tests/test_email_identity.py`。

Migration：`0004` 加欄位並回填（已綁 Google、superuser、或「帳號等於 Email 且角色不是員工」⇒ 已驗證）；
`0005` 建唯一索引，既有資料有重複時不建索引也不失敗，只印警告（之後用 `manage.py ensure_email_unique` 補）。
兩個都可還原，欄位有資料庫層預設值，舊版程式也能寫入。

### 8.3 部署紀錄

| 時間（墨爾本） | Railway | 內容 |
|---|---|---|
| 2026-12-26 00:12 | `746d3629` | 8.1（分支 `feat/employee-account-optional` `7963b53`） |
| 2026-12-26 02:52 | `d066e805` | 8.1＋8.2（`main` `bc2c28d`） |

部署前在正式資料庫查過（唯讀）：42 個帳號、沒有重複的 Email。部署後確認：

- 兩個 migration 都 OK、沒有警告；唯一索引存在；回填結果是 8 個已驗證，和部署前的估算一致。
- 在正式環境的容器裡跑了一個**全程包在 transaction 裡、最後 rollback** 的檢查：不帶帳號密碼建立員工、
  `@` 帳號被擋、Email 唯一索引不分大小寫生效、未驗證帳號讓出 Email。結束後比對列數，沒有留下任何資料。
- 沒有用真實帳號從畫面上操作過正式環境。

### 8.4 還留著的事

- 正式環境有 3 個角色不是員工、Email 未驗證的帳號（`manager`、`supervisor`、`pm`），Email 是種子資料或 `example.com`，
  沒有人會用它們做 Google 登入，維持未驗證。之後如果預先替真人建管理者帳號、又要讓對方用 Google 登入綁回來，
  要到後台勾 `email_verified`。
- 正式環境有 1 個舊員工帳號（id 23）的帳號本身是一個 Gmail。那個信箱的主人用 Email 註冊會收到 409（用 Google 登入不受影響）。
  新的不會再產生（見 8.2 第 6 點）；這一筆要處理的話到後台改帳號。
- 出勤、班表的 `?search=` 仍會比對內部識別（網頁和 App 都沒用到這兩個搜尋）。
- 有分店的管理者新增員工時沒選分店，建立會成功但自己的列表看不到（列表依分店過濾）。原本就有的行為。
- 之後確認沒有舊版用戶端後，可以讓員工端點直接拒收 `user.username`、`user.password`。

## 9. 這次不做的

- **員工登入與 Email 邀請**：之後要開放員工登入時，做「管理者填 Email ⇒ 寄邀請 ⇒ 本人自己設密碼或用 Google 登入」。
- **忘記密碼／重設密碼**：已在 `待辦清單.md`。
- **Gmail 別名視為同一個信箱**（`a.b@gmail.com`、`ab+1@gmail.com`）：註冊已有頻率限制，先不處理。
- **新增員工的頻率限制或人數上限**：大機構本來就人多，不設上限。
- **錯誤訊息中文化**：維持現狀。
