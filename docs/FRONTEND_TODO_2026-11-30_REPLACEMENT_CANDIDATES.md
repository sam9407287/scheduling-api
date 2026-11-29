# 前端交辦（2026-11-30）— 換班推薦人選

PM 2026-11-29 需求第 3 項「換班推薦人選」：班表上某一班有問題（違規、請假、人力不足）時，
系統直接告訴管理者**這個班可以換給誰、為什麼**，不用自己一個一個比對證照、工時、休息間隔。

**後端已上線**：2026-11-30 部署到生產（`https://web-production-8eb28.up.railway.app/api`，
commit `485bb24`，已在 `main`），前端可以直接接。Android／iOS 已照這份文件做完，
文案與行為請以這份文件為準，三個平台要一致。網頁版要動哪些檔案見文末「網頁版要改的地方」。

## 端點

```
GET /api/schedules/versions/{id}/replacement-candidates/
```

權限 `supervisor` 以上。**純讀取、不扣 AI 用量**，可以隨點隨查；已簽核的版本也能查（只是不能改）。

兩種問法，擇一：

| 情境 | query |
|---|---|
| 換掉某一格的人（最常用） | `?schedule=<班次 id>` |
| 這個班再加一個人（人力不足） | `?date=2026-11-04&shift_template=<班別 id>` |
| 同上但指定要換掉誰 | `?date=…&shift_template=…&employee=<員工主鍵>` |

可選：`include_other_branches=true` — 班表綁了分店時，預設只列該分店的人；加這個參數會把
同機構其他分店的人也列進來（排在自己分店的人後面）。

`schedule` 指到一格**已標記請假／取消**的班次時，原本的人已經不算在班上，回應會是 `mode: "add"`（補一個人）。

錯誤一律 `400`，錯誤訊息掛在對應的參數名上（`schedule`／`date`／`shift_template`／`employee`）；
別的機構的班表是 `404`。

## 回應

```jsonc
{
  "schedule_version_id": 24,
  "version_status": "draft",            // 不是 draft 時只能看、不能套用
  "date": "2026-10-01",
  "weekday": 3,                          // 0 = 週一
  "mode": "replace",                     // replace = 換人；add = 加人
  "scope": "branch",                     // branch = 只列班表分店的人；organization = 全機構
  "version_branch": 2,                   // 班表綁的分店 id；null = 班表本來就是全機構
  "include_other_branches": false,       // 這次回應有沒有把其他分店的人也列進來
  "shift": {
    "id": 3, "name": "夜班", "start_time": "00:00", "end_time": "08:00", "hours": 7.0,
    "required_certifications": [{ "id": 1, "name": "護理師執照" }]
  },
  "replacing": {                         // mode = add 時是 null
    "employee": { "id": 5, "employee_id": "EMP005", "name": "小玲 吳", "position": "社工師",
                  "branch": 1, "branch_name": "總部", "contract_type": "full_time", "pay_type": "monthly" },
    "schedule_id": 316,                  // 套用時要 PATCH 的那一筆
    "resolves": [                        // 把這個人換掉之後，他身上會消失的違規（含 message）
      { "rule": "min_rest_hours", "rule_label": "兩班間隔不足", "severity": "hard",
        "schedule_date": "2026-10-01", "shift_template_id": 3, "related_dates": ["2026-09-30"],
        "detail": { "rest_hours": 8.0, "required_hours": 11 },
        "message": "與前一班只間隔 8 小時，少於規定的 11 小時" }
    ],
    "remaining_count": 0                 // 換掉後他身上還剩幾項違規
  },
  "coverage": {
    "planned": true,                     // 每日班別計畫有沒有開這個班；null = 這張班表沒有計畫
    "required_min": 1, "required_max": null,
    "assigned": 2,                       // 目前這一班排了幾人
    "assigned_after": 2                  // 套用後幾人（換人不變、加人 +1）
  },
  "cell_notes": [                        // 跟「誰來上」無關、這一格本身的提醒，顯示一次就好
    { "code": "holiday_scheduling", "severity": "soft", "message": "當天是國慶日，出勤工資應加倍（或補休）" }
  ],
  "summary": { "recommended": 2, "warning": 1, "blocked": 3, "total": 6 },
  "candidates": [ /* 已排好順序，見下 */ ]
}
```

每位人選：

```jsonc
{
  "employee": { "id": 12, "employee_id": "7", "name": "小美 王", "position": "護理師",
                "branch": 2, "branch_name": "二樓", "contract_type": "full_time", "pay_type": "monthly" },
  "status": "recommended",               // recommended｜warning｜blocked
  "assignable": true,                    // false = 根本存不進去（已經排在這個班），不要給套用按鈕
  "score": 122,                          // 只用來排序，不要顯示給使用者
  "same_branch": true,
  "blockers": [],                        // 有任何一項 ⇒ status = blocked
  "warnings": [],                        // 沒有 blocker、有 warning ⇒ status = warning
  "reasons": [                           // 推薦理由（blocked 時是空的）
    "具備這個班要求的證照",
    "那週目前 21 小時，排進去後 28／40 小時",
    "當天沒有其他班"
  ],
  "new_violations": [],                  // 合規引擎原始輸出（跟 check-compliance 的 violations 同格式）
  "week_hours_before": 21.0, "week_hours_after": 28.0, "agreed_hours_per_week": 40.0,
  "same_day_shifts": [                   // 這個人當天已經有的班
    { "shift_template_id": 1, "name": "早班", "start_time": "08:00", "end_time": "16:00" }
  ]
}
```

`blockers`／`warnings` 每筆是 `{ "code": "...", "message": "..." }`，**`message` 已經是可以直接顯示的中文句子**，
前端不用自己組字串；`code` 只在想加圖示或做篩選時用。

### 順序

後端已排好：`recommended` → `warning` → `blocked`；同一級裡工時還有空間的、同分店的、
班別優先順位高的、偏好這個時段的排前面；再相同就照員工編號的數字順序。**前端不要重排。**

### `code` 一覽

| 類別 | code | 意思 |
|---|---|---|
| blocker | `already_on_shift` | 當天已經排在這個班 |
| blocker | `time_overlap` | 跟他自己的另一班時間重疊 |
| blocker | `missing_certification` | 缺少班別要求的證照 |
| blocker | `on_leave` | 已核准的請假（整天，或時段跟這個班重疊），或班表上已標記請假 |
| blocker | `blocked_time_slot` | 員工設定的不可排班時段 |
| blocker | `holiday_work_refused` | 國定假日，員工設定不可排 |
| blocker／warning | `min_rest_hours`、`max_weekly_hours`、`max_consecutive_days`、`max_daily_hours`、`max_daily_total_hours`、`max_monthly_overtime_hours` | 排進去後會**新增或加重**的勞基法違規。機構在「合規設定」把該規則標成軟性時是 warning，否則是 blocker |
| blocker／warning | `weekly_rest_days` | 一週連上 7 天（沒有例假）是 blocker；上到第 6 天（休息日）是 warning，句子會寫員工是否已同意休息日出勤 |
| warning | `over_agreed_hours` | 那週工時會超過員工約定的每週工時（兼職常見） |
| warning | `holiday_avoid` | 國定假日，員工設定「不優先」 |
| warning | `other_version_shift` | 在另一張已簽核／已發布的班表上同時段已有班 |
| cell note | `holiday_scheduling`、`org_closed_day`、`min_break_minutes` | 當天是國定假日／機構公休日／這個班的休息時間設太短 |

勞基法那幾項是把「假如這個人排進這一班」丟進**跟「合規檢查」同一套引擎**算出來的，
所以推薦為 `recommended` 的人，套用後再按合規檢查不會多出硬性違規。

## 套用（沿用現有 API，沒有新的寫入端點）

| mode | 做法 |
|---|---|
| `replace` | `PATCH /api/schedules/schedules/{replacing.schedule_id}/`，body `{ "employee": <人選的 employee.id> }`（跟把班次拖到另一位員工是同一支） |
| `add` | `POST /api/schedules/schedules/`，欄位同「新增排班」：`schedule_version`、`employee`、`schedule_date`、`shift_template`、`expected_hours`（用 `shift.hours`）、`status: "assigned"` |

套用成功後請重新抓班表並重跑一次合規檢查，班表上的徽章才會更新。
`version_status` 不是 `draft` 時不要顯示套用按鈕（寫入會回 `409 schedule_version_locked`）。

## 畫面建議

**入口**（三處，都只是帶不同參數呼叫同一支）：

1. 「班次合規診斷」面板（點有 `!N` 徽章的班次）→ 按鈕 **「找人換班」** → `?schedule=<id>`。
   這就是 PM 示意圖上的「查看調整方案」。
2. 班次詳情（點任何一個班次）→ **「找人換班」**。
3. 人力不足的班（表頭 `早 1/2` 徽章或合規結果的「人力不足」清單）→ **「找人補班」** → `?date=&shift_template=`。

**面板內容**（由上到下）：

- 標題：`換班人選` 或 `補班人選`；副標 `11/04（三）早班 08:00–16:00`。
- 換人時一行：`目前：王小美（7）`；`replacing.resolves` 有東西時加
  `換掉後可解決：兩班間隔不足`（列 `rule_label`）；`remaining_count > 0` 時加 `他身上還有 N 項違規不受影響`。
- `cell_notes` 用淡色提示條各顯示一次。
- `coverage.planned === false` 時提示「每日班別計畫沒有開這個班」；
  加人且 `required_max != null && assigned_after > required_max` 時提示「加了會超過人數上限 N」。
- 人選清單分三段，段落標題帶人數：
  - **推薦（N）** — 綠色；每人顯示姓名、編號、職位、`reasons`（最多兩行）、`本週 21 → 28／40 小時`。
  - **可以排，但要留意（N）** — 琥珀色；顯示 `warnings` 的 `message`。
  - **不建議（N）** — 灰色，**預設收合**；展開後顯示 `blockers` 的 `message`。
- 每人右側一顆 **「換成他」**／**「排他」** 按鈕。`blocked` 的人也可以選（手動排班的原則是提醒不擋），
  但要先跳確認：列出 `blockers`，按「仍要排入」才送出。`warning` 的人直接送出、成功提示裡帶出提醒內容即可。
  **`assignable === false` 的人不顯示按鈕**（已經排在這個班，同一人同一天同班別存不進第二筆）。
- 班表綁了分店（`version_branch !== null`）時，清單最下面放一個「也看其他分店的人」開關，
  開關狀態跟著回應的 `include_other_branches`；打開 → 加 `include_other_branches=true` 重查，關掉 → 不帶參數重查。
  其他分店的人（`same_branch === false`）在姓名旁標分店名稱。
- 三段都是 0 人時：`scope === "branch"` 顯示「這個分店沒有其他在職員工可以排」，否則顯示「沒有其他在職員工可以排」。

### 三個平台統一的細節

Android 先做完了，下面這些文件原本沒寫到的地方以它為準，網頁和 iOS 請一致：

- 三段標題永遠顯示，沒有人也顯示 `推薦（0）`。
- `reasons` 用「・」串成一行，最多顯示兩行。
- `本週 X → Y／Z 小時` 三段都顯示（不建議的人也顯示）。
- 套用成功的提示：換人 `已換成 王小美`、加人 `已排入 王小美`；第二行 `11/04 早班：林小華 → 王小美`（加人只寫 `11/04 早班`，日期補零）。
  人選有 `warnings` 時多一行（第三行）`提醒：<第一則 message>`，只放第一則。
- 選「不建議」的人時，確認對話框標題 `不建議排 王小美`，內容列出全部 `blockers`，按鈕「仍要排入」／「取消」。
- 版本不是草稿時，面板最上面一行：`這張班表不是草稿，只能查看人選；要調整請先取消簽核。`，不顯示任何套用按鈕。
- 已標記請假的班次一樣顯示「找人換班」；面板標題跟著回應的 `mode`（這時會是「補班人選」）。
- 從這個面板套用時，**不要**再跑前端原本在拖曳／指派時做的「假日不可排」攔截和請假確認——
  同樣的原因已經列在 `blockers` 的確認對話框裡了，不要讓使用者確認兩次。
- 「找人換班」按鈕放在「班次合規診斷」內容的**下方**（跟 PM 示意圖「查看調整方案」的位置一致）。
- 班表綁了分店、選到的人是其他分店（`same_branch === false`）時，成功提示最後多一行：
  `王小美 是其他分店（總部）的員工，不會出現在這張班表的員工列`。
  （班表的員工列只列該分店的人，不講的話使用者會以為班次不見了。）

## 網頁版要改的地方（`scheduling-frontend`）

沒有新的寫入 API，所以只有「一支查詢＋一個面板＋三個入口」。

1. **型別**（`src/types/schedule.ts`）

   ```ts
   export interface ReplacementIssue { code: string; message: string }

   export interface ReplacementEmployee {
     id: number; employee_id: string; name: string; position: string
     branch: number | null; branch_name: string | null
     contract_type: string; pay_type: 'monthly' | 'hourly'
   }

   export interface ReplacementCandidate {
     employee: ReplacementEmployee
     status: 'recommended' | 'warning' | 'blocked'
     assignable: boolean
     score: number
     same_branch: boolean
     blockers: ReplacementIssue[]
     warnings: ReplacementIssue[]
     reasons: string[]
     new_violations: ComplianceViolation[]      // 跟 check-compliance 的 violations 同型別
     week_hours_before: number; week_hours_after: number; agreed_hours_per_week: number
     same_day_shifts: { shift_template_id: number; name: string; start_time: string; end_time: string }[]
   }

   export interface ReplacementCandidatesResponse {
     schedule_version_id: number
     version_status: 'draft' | 'published' | 'approved' | 'archived'
     date: string; weekday: number
     mode: 'replace' | 'add'
     scope: 'branch' | 'organization'
     version_branch: number | null
     include_other_branches: boolean
     shift: { id: number; name: string; start_time: string; end_time: string; hours: number
              required_certifications: { id: number; name: string }[] }
     replacing: null | {
       employee: ReplacementEmployee; schedule_id: number
       resolves: (ComplianceViolation & { message: string })[]
       remaining_count: number
     }
     coverage: { planned: boolean | null; required_min: number | null; required_max: number | null
                 assigned: number; assigned_after: number }
     cell_notes: { code: string; severity: 'hard' | 'soft'; message: string }[]
     summary: { recommended: number; warning: number; blocked: number; total: number }
     candidates: ReplacementCandidate[]
   }
   ```

   （`ComplianceViolation` 就是 `src/types/schedule.ts` 裡現有的那個型別。）

2. **API**（`src/api/endpoints/schedules.ts`，放在 `checkCompliance` 旁邊）

   ```ts
   replacementCandidates: (versionId: number, params:
     | { schedule: number; include_other_branches?: boolean }
     | { date: string; shift_template: number; employee?: number; include_other_branches?: boolean }) =>
     apiClient
       .get<ReplacementCandidatesResponse>(`/schedules/versions/${versionId}/replacement-candidates/`, { params })
       .then((response) => response.data),
   ```

3. **Hook**（`src/hooks/useSchedules.ts`）：`useReplacementCandidates(versionId, params, enabled)`，
   用 `useQuery`；`queryKey` 要含 `versionId` 與整包 `params`。面板開著才 `enabled`，
   `staleTime: 0`（班表一改結果就不一樣，不要快取舊的）。套用成功後 invalidate 班表查詢。

4. **面板**：新檔 `src/pages/schedules/ReplacementCandidatesDialog.tsx`，內容照上面「畫面建議」。

5. **入口**（`src/pages/schedules/SchedulesPage.tsx`、`ComplianceResultsPanel.tsx`）
   - 「班次合規診斷」區塊（`SchedulesPage.tsx` 內標題是「班次合規診斷」那一段）加「找人換班」按鈕。
   - 班次詳情／編輯對話框加「找人換班」。
   - `ComplianceResultsPanel` 的「人力不足」清單每一筆加「找人補班」；
     表頭 coverage 徽章是 `under` 時點了也可以開。

6. **套用**：換人走 `useUpdateSchedule`（跟 `performDrop` 的移動模式同一支，只改 `employee`）；
   加人走 `useCreateSchedule`（欄位跟 `performDrop` 的複製模式一樣）。
   成功後跟拖曳一樣重跑 `useCheckCompliance`，讓班次上的 `!N` 徽章更新。

7. **錯誤處理**：`400` 的 body 是 `{ "<參數名>": ["訊息"] }`，用現有的 `parseApiErrorMessage` 顯示即可；
   套用時 `409 schedule_version_locked` 顯示「已簽核的班表不能修改，請先取消簽核」。

### 驗收時我會看的

- 推薦的人套用後，重跑合規檢查沒有多出硬性違規。
- 「不建議」的人選了會先跳確認、列出原因；按取消不會送出任何請求。
- 已簽核版本看得到清單、看不到套用按鈕。
- 綁分店的班表預設只列該分店；按「也看其他分店的人」後多出來的人有標分店名稱且排在後面。
- 人選順序跟 API 回傳的一致（沒有被前端重排）。

## 目前不包含

- **團隊條件**（例如「每班至少一位男性」）不會納入判斷，換完之後要靠 AI 排班／人工確認。
- 員工的「特殊規則」文字欄不會解讀。
- 只推薦「誰來接這一班」，不會提出「兩個人互換班次」的方案。
- **證照只在這裡擋，合規檢查不會再提醒**：硬把沒有證照的人排進去之後，按「合規檢查」不會在那一格顯示問題
  （合規檢查目前只看勞基法，不看證照）。之後換掉這個人時，`replacing.resolves` 也不會列出「缺證照」。
