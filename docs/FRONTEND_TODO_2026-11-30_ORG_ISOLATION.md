# 前端須知（2026-11-30）— 機構資料隔離補強

後端資安修正。**網頁與 App 現有流程不用改**；下面列出行為變了的地方，萬一畫面上出現新的錯誤訊息可以對照。

## 修了什麼

Email 自助註冊的帳號一開始沒有機構。修正前：

1. 這種帳號在好幾個清單（員工、帳號、契約、班別、排班規則、團隊條件、人力需求、合規檢查紀錄）
   看得到**所有機構**的資料。
2. `PATCH /api/auth/users/update_profile/` 可以帶 `organization`，等於任何登入的帳號都能把自己
   加進任意機構。
3. 多數「新增」端點不檢查 `organization`／`employee`／`schedule_version` 是不是自己機構的，
   可以把資料寫進別的機構。

## 現在的規則

| 情況 | 結果 |
|---|---|
| 還沒有機構的帳號查任何清單 | `200`、空清單（設定類端點維持原本的 `400 user has no organization`） |
| 讀／改／刪別的機構的單筆資料 | `404` |
| 新增或修改時，欄位指到別的機構的東西（`organization`、`branch`、`employee`、`shift_template`、`schedule_version`、`schedule`…） | `400`，錯誤掛在那個欄位：`{"organization": ["只能使用自己機構的資料。"]}` |
| `POST /api/ai/schedule/generate/` 的 `organization_id` 不是自己的機構 | `400`，錯誤掛在 `organization_id` |
| `PATCH /api/auth/users/update_profile/` | `organization`、`branch`、`is_active` 變成**唯讀**（送了會被忽略、不會報錯）；姓名、電話、Email 照舊可改 |
| `POST/PATCH/DELETE /api/organizations/branches/` | 要 `manager` 以上（原本登入就能改）；讀取不變 |
| `POST/PATCH /api/auth/users/`（管理者建立／修改帳號） | 只能在自己的機構；沒帶 `organization` 會自動用操作者的機構；`is_staff` 只有系統管理員能設；`admin` 角色只有 admin 能指派；還沒有機構的帳號不能建帳號 |
| `PUT /api/shifts/templates/{id}/employee_priorities/` | 清單裡的員工必須跟班別同機構，否則 `400` |
| 新增員工用 `user_id` 掛現有帳號 | 那個帳號必須是自己機構的，否則 `400`（錯誤掛在 `user_id`） |

superuser 不受以上限制。

## 可能要留意的地方

- 如果有畫面把 `organization` 當作可選下拉、而登入者不是 superuser，選到別的機構現在會被擋（`400`）。
  目前網頁的機構下拉對一般管理者只會列出自己的機構，所以正常操作不會碰到。
- 新註冊、還沒建立機構的帳號，進任何功能頁看到的都是空的——這是預期行為，引導他先「建立機構」。

## 還沒處理（要產品決定）

- **證照**（`/api/employees/certifications/`）和**勞基法規則**（`/api/compliance/rules/`）是全系統共用的清單，
  任何機構的管理者都能新增、改名、刪除，會影響到其他機構。要改成「每個機構自己的」需要改資料表。
