# 遮孔续验办理字段

原接口及通用字段见 `README.md`。两台沿用原 HTTP 和各自 SQLite 库。在 `POST /sets/init` 的 `configuration` 中加 `covered_hole: true` 启用。每套只接一份遮孔交回，限原片因轮廓超差正式拆成两片时，由直接子片承接的一个原搭接孔。其他制片仍走普通交回。

## 制作交回

`POST /cuts/return` 保留 `intake_id`、`set_id`、`piece_id` 和 `production`。遮孔交回另带对象 `covered_hole`，其字段为 `evidence_id`、`decision_id`、`parent_handoff_id`、`hole`、`translation`、`events`。`hole` 为子片孔名，原孔由冻结搭接责任确定。`translation` 是从母片本地坐标到子片本地坐标的实际整数平移。`production` 仍是清单核对。遮孔办件中，清单列出该孔表示交回片应有该孔，是否重打由现场记录反映。

`events` 是原始记录数组，可以先交部分。`POST /cuts/covered-evidence` 接受 `request_id`、`set_id`、`piece_id`、`evidence_id`、`events`，用于补交该件的原始记录。成功新增返 201，同参复领返 200，返回该次已确认的交回和证据。`GET /handoffs/{set_id}/{piece_id}` 返回固定交回字段及该件截至查询时的 `covered_hole`，可读回所有已收原始记录。交回与补交的原成功响应可分别同参复领。相同原记录重复提交只算一条，串件、改写已收记录或成功号改参返 409。未知办理对象返 404，字段不合法返 400。重打的现场记录可以交回，试装时仍须拒绝借用旧测值。

### 现场记录

全工坊统一采用**封记**口径：开裁时在指定母孔的孔周材料上用一个跨孔的唯一易碎编号封记，孔周被切开或重打会破坏该原封，补贴只能用新号。本工坊不使用完整实切记录口径；另一口径的实现仍保留在 `covered_evidence.py` 中以备后续切换，但公布口径为封记。

每条记录都有 `evidence_id`、`intake_id`、正整数 `n` 和 `kind`。编号是同一现场办次的实际记录序，提交可以乱序。开裁记为 `start`，编号为 1。贴衬前最后一条记为 `cover`。这两条记录的 `datum` 分别是同一实物定位点在母片、子片本地坐标下的整数读值。采信的实际平移须与定位读值相符。

- **封记**。开裁时在指定母孔的孔周材料上用一个跨孔的唯一易碎编号封记。`start` 带 `seal`，为开裁时的号；`cover` 带 `seal`，为贴衬前仍完好的可见号，贴衬记录的 `n` 为 2。`seal: null` 表示无可核完好封记，此时证据不足，试装返 202 保留占架。有不同完好封号的贴衬观察使该原封失格（返 409）。封记号只属最初绑定的母孔与制作办次。
- **实切记录**。`start` 另带 `hole_cell`，为原孔中心在母片本地的实见整数单元。孔周是以该单元为中心的 3×3 材料区，中心须与原测核对。加工记录有 `remove` 和 `drill` 两类，均使用母片本地坐标。`remove` 带 `rect`，值为 `[xmin,ymin,xmax,ymax]`，包含端点的整格材料被移去。`drill` 带整数点 `at`，表示该格实打。`cover` 另带 `retained`，用同样的矩形格式记录实际子片在母片坐标下的保留范围。取证覆盖从 `start` 到 `cover` 的全部编号。孔周有去料、重打或超出实际保留范围，均不能沿用旧测值。

同一办次的记录一旦收到即固定，补交只能新增未收编号；改写已收编号、串用他件 `intake_id` 或 `evidence_id`、或同一套认领第二个遮孔件均返 409。

## 试装及签交

`POST /bench/use` 请求保持原样。遮孔子片走 `POST /trials` 时带 `covered_evidence_id`，`readings` 只省去该证据所指的一孔。来源须是同一正式拆片中的原孔实测，原孔单点应通过。孔的子片本地值按原校核后的原孔读值及实际平移确定（子片读值 = 原孔校正值 + 母片到子片的实际平移）。子片本次提交的各点仍按占架时的校核处理，全部结果沿用原单点公差。

证据不足返 202，原占架继续。无可核的补件且制作台断联时也可待补。同参可续办；足够依据已经在工坊取得时，制作台断联也能试装和签交。占架时工坊即从制作台取走完整交回，故断联后仍可凭本地副本判定。已明确失格或证据与原任次、交回、孔不符返 409，均不产生正式试装或归还记录。属于原业务的普通试装请求按原接口校验。已成立的试装同号复领，改参返 409。

遮孔试装的 `observation.covered_hole_source` 可读回 `parent_trial_id`、`parent_handoff_id`、`handoff_id`、`evidence_id`、`parent_hole`、`hole`、`translation`。`observation.corrected` 有用于判定的全部孔位及测点，仍可从 `raw` 读出本次实际填报的测值。沿 `POST /releases` 和 `GET /releases/{request_id}` 核验同一套的末片和实际搭接。欠正式试装无首执。签件中的该子片观察保留采用的遮孔出处。已签试装和签件可按原号复领，随后补交证据不会改变其内容。

## 请求样例

`masked_hole_check.py` 使用 `samples/rehearsal.json`。R 的 `p1` 超差 2 毫米，`hinge` 原读 `[6,6]`，按原校核 `[2,-1]` 得 `[4,7]`。B 的搭接孔实测共同坐标为 `[14,7]`。A 省报 `hinge`，其他点按 `[7,3]` 校核。原孔保留时可签出位移 `[10,0]`；同位重打时，试装拒办且签交仍待齐。平移 `[0,1]` 的样例中，两端的实际孔位为 `[4,8]` 和 `[14,8]`，位移仍是 `[10,0]`。

本工坊公布口径为**封记**（开裁封记与贴衬前核认）。`python3 -B masked_hole_check.py feature seal` 走该口径；`python3 -B masked_hole_check.py feature trace` 走另一完整实切记录口径，用于核对实现仍兼容两种记录形态。`python3 -B masked_hole_check.py baseline` 核对当前普通流程。原回归和普通流程演示入口见 `README.md`。启动清单沿用版本 1。`start`、`verify`、`demo` 都是命令参数数组，`setup` 是这类数组的列表。服务只绑定环回地址，启动后 `/healthz` 可查看制作台地址。
