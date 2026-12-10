# AI-TAgent 一期阶段验收

三个工程在 `feature/ai-tagent-platform-phase1` 分支交付。企业微信维护成员资格，Octop 管理会话和采购申请，AKB 执行知识库授权，enterprise-mcp 负责业务系统接入和独立审批。[一期联调交付 RC1](phase1-release.md)

## 安装与配置

1. 安装 Octop Wheel，按目录部署方式启用工作负载签发方、身份数据库和独立签发密钥。身份管理入口在 **用户 → 智能体客户端**。现有企业登录配置从 **用户** 下的对应身份源入口管理。 [工作负载身份操作指南](workload-identity.md) · [目录认证](../ldap.md)
2. 按 AKB 部署说明启动知识服务及其依赖。创建绑定测试知识库的只读服务凭证，从 Octop 外部知识库配置选择 `akb-rest`、`service`，测试连接、拉取目录并选中原绑定库。 [AKB 外部接口](https://github.com/jhzhfree/akb/blob/feature/ai-tagent-platform-phase1/docs/EXTERNAL-API.md) · [Octop 外部知识库](../external-knowledge-authentication.md)
3. 按 enterprise-mcp 生产配置启动测试实例。登记 Octop 的工作负载签发方及公钥地址，把获批的客户端绑定到 MCP 主体并授予测试服务权限。从客户端登记公钥，签名换证并调用已启用的只读工具。 [enterprise-mcp 接入指南](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/integration.md)
4. 分别验证撤销身份登记后无法换证、停用 MCP 主体后已有令牌失效、移除知识库权限后失去检索访问。

## 上阶段本地验收记录

| 项目 | 结果 |
| --- | --- |
| Octop | 工作负载登记、签名验收、短期换证、重放拒绝及撤销。OIDC、LDAP、企业登录和工作负载认证相关后端测试 38 项通过。工作负载与 OIDC 管理界面测试 4 项通过，仪表盘生产构建通过。 |
| AKB | 52 项单元与契约测试及 3 项 MySQL 集成测试通过。验证空库 47 个迁移、固定库凭证与稳定知识库 ID、不同库和未经验证的委托请求拒绝。检索响应使用测试片段。Docker 29 环境运行老版 Testcontainers 时使用 `-Dapi.version=1.44`。 |
| enterprise-mcp | 仓库 `scripts/verify` 通过，共 41 项 Java 测试、9 项 Node 客户端测试和 Python SDK 测试。使用本地 MySQL 独立测试库和已发布只读工具。 |
| Octop → enterprise-mcp | 本地 HTTPS 中用真实 Octop 完成公钥登记，由 Python SDK 换证并调用运行中的 enterprise-mcp JAR。验证工具发现、只读工具调用以及停用已绑定主体后拒绝旧令牌。 |

本轮通过 PostgreSQL 16 从空库迁移到 Octop schema 52，验证通讯录快照发布、撤权以及采购状态写入。AKB 通过 52 项单元与契约测试、4 项 MySQL 集成测试。enterprise-mcp 通过 `scripts/verify` 的 42 项 Java 测试及客户端测试。

## 企业微信通讯录

管理员在 **用户 → 企业微信** 配置 Corp ID、登录应用及通讯录凭据。部署也可继续通过 `OCTOP_WECOM_DIRECTORY_SECRET_FILE` 提供通讯录凭据。手动同步后，在页面查看部门层级、成员归属和快照时间。开启定期同步后，Octop 每 15 分钟完整刷新。成员资格校验可用于要求员工登录时处于启用状态。部门、分页或成员状态读取失败时保留上一份完整快照。快照超过 1 小时后，受该目录约束的身份会被拒绝。

在测试企业中验证在职员工登录、停用或移除后已有会话失权、恢复后重新登录。同步范围以企业微信应用可见范围为准。员工生命周期由企业微信管理。

## 员工知识库

在 AKB 完成迁移并发放独立 `EMPLOYEE_READ` 凭证，部署方配置 Octop 用户 ID 到 AKB 账号 ID 的映射。Octop 开启 `OCTOP_AKB_IDENTITY_ENABLED`，配置 `OCTOP_AKB_IDENTITY_ISSUER`、`OCTOP_AKB_IDENTITY_AUDIENCE`、`OCTOP_AKB_INSTANCE_ID` 和 `OCTOP_AKB_IDENTITY_PRIVATE_KEY`，并在 `OCTOP_AKB_EMPLOYEE_ENDPOINT` 配置获准的 HTTPS 地址。AKB 使用同一签发方、受众、实例 ID 以及所配私钥对应的 RSA 公钥。 [AKB 员工委托接口](https://github.com/jhzhfree/akb/blob/feature/ai-tagent-platform-phase1/docs/EXTERNAL-API.md#octop-员工委托检索)

在 Octop 外部知识库中创建 `akb-employee` 来源，绑定到智能体。留空知识库标识时，Octop 按当前员工发现可访问的库，根据名称与说明匹配当前问题，最多检索四个库。填写库标识时按员工权限检索该库。原有 `akb-rest` 固定库绑定继续按原配置运行。

验收需要两个权限范围不同的员工账号。同一智能体的目录和检索结果应随员工身份变化。撤销 AKB 库权限后，下一次目录查询和检索按新权限执行。验证原有固定绑定也能检索。

## 采购审批写入

升级时先部署 enterprise-mcp，使状态接口就绪，再部署 Octop 后端和 Dashboard。Octop 启动时执行数据库迁移 54，保留历史申请。

1. 在 enterprise-mcp 发布采购工具，登记独立的 Octop 工作负载，并授予提交采购写入及获准成本中心的权限。采购连接器使用测试 ERP 账套和具备最小权限的 ERP 服务账号。ERP 校验签名与请求原文摘要，按 `Idempotency-Key` 去重。 [采购连接器和审批配置](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/production.md)
2. 配置 `OCTOP_PROCUREMENT_MCP_ENDPOINT` 为采购服务的 Modern HTTPS 地址。设置 `OCTOP_PROCUREMENT_CLIENT_ID`、`OCTOP_PROCUREMENT_CLIENT_KEY_FILE`、`OCTOP_PROCUREMENT_ACCESS_FILE`。员工授权文件使用 `{"42":["CC-OPS"]}` 格式。私有 CA 可通过 `OCTOP_PROCUREMENT_CA_FILE` 配置。
3. 员工在 **企业助手 → 采购申请** 保存草稿并确认提交。审批人员在 enterprise-mcp 检查明细与载荷哈希，独立决定。员工确认继续办理后查看 ERP 单号。检查提交与执行使用相同的申请标识、金额和成本中心。
4. 验收覆盖越权成本中心、提交人自审、拒绝和超时、重复确认以及 ERP 单号。出现结果未知的申请时，由审批人员在 enterprise-mcp 对账。
5. 员工点击 **刷新状态** 查询审批进度或对账结果。对账完成后显示已确认写入或未写入。验证刷新可从待审批变为已批准待写入，并且 ERP 写入次数保持一致。正常受理显示返回的 ERP 单号，已丢失的回执通过 ERP 账套查询。

### ERP 测试与生产隔离

在 enterprise-mcp 给 ERP 分别登记测试和生产连接，使用各自的 HTTPS 入口、账套和固定服务账号。每个环境发布单独的采购 MCP 服务，保留工具名 `create_purchase_requisition`，并绑定该环境的后台操作。注册面向各自端点的 Octop 工作负载。每套 Octop 部署通过 `OCTOP_PROCUREMENT_MCP_ENDPOINT` 连接指定服务，员工成本中心授权随部署配置。[ERP 连接目录示例](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/examples/erp-environments.connectors.json)

让测试申请进入已批准状态，在网关停用测试连接后刷新该申请，确认原批准已失效。生产连接仍可用独立账号审批、写入和接收回执。恢复测试连接后，用新申请验证目标账套和回执，并在网关分别筛选两条连接的审计事件。

### 用当前员工的 ERP 账号提交

为每位参与员工使用其本人拥有的智能体登记独立的 Octop 工作负载，将受众设为采购服务的同一 Modern MCP 地址。通过 `OCTOP_PROCUREMENT_EMPLOYEE_FILE` 配置由当前员工内部 ID 到工作负载的映射。私钥路径为 Octop 后端可读的绝对路径，文件由部署方维护。原有的成本中心授权文件继续生效。员工委托模式下，员工必须具有与本人匹配的工作负载才能办理采购。

```json
{
  "42": {"client_id": "octop-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", "key_file": "/run/secrets/erp-octop-42.pem"},
  "43": {"client_id": "octop-bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", "key_file": "/run/secrets/erp-octop-43.pem"}
}
```

在 enterprise-mcp 发布绑定员工委托连接的采购工具，分别授予两位员工的工作负载和 ERP 账号。两人使用同一采购工具和成本中心时，应看到各自申请的回执，审核详情与 ERP 记录应显示对应的业务账号。撤销甲的委托后，校验其已批准申请刷新为「审批已失效」。恢复委托后再次确认旧申请仍失效，乙继续正常办理。启用员工委托时，原共用工作负载的历史申请继续绑定原目的地，使用原配置对账后再切换相关流程。[网关员工委托配置](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/production.md#预配员工账号委托)

### 企业微信停用与采购撤权

启用企业微信的通讯录权限核验和定期同步，在 Octop 配置 `OCTOP_WORKLOAD_STATUS_SECRET_FILE`，在 enterprise-mcp 的 Octop 签发方配置对应的状态秘密引用。升级 Octop 后需完成数据库迁移 55。已有员工委托在开启实时复核后按当前目录版本重新登记。审核人员保留独立的管理身份。[网关实时复核配置](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/production.md#实时复核员工工作负载)

给两名在职员工创建采购申请，并为甲保留一笔待审批和一笔已批准待执行的申请。将甲在企业微信中停用，完成一次通讯录同步。验证甲的 Octop 操作、工作负载换证和持旧令牌的网关调用均被拒绝，审核人员无法批准甲的待审批申请，同时乙仍可正常写入。恢复甲后，验证旧令牌仍被拒绝、旧审批继续显示失效。重新登记甲的员工委托并提交新申请，核对 ERP 写入记录。暂停状态服务并重复测试调用，确认网关在不能核验状态时拒绝请求。

### 员工自助授权、自动续期、到期与撤权

在模拟 ERP 注册独立的 OAuth 客户端，将 HTTPS 回跳地址设为实际 Octop Origin 加上 `/tasks/enterprise-assistant`。升级 enterprise-mcp 至 V11，并完成实时工作负载复核。审核人员分别为两名员工分配 ERP 账号与成本中心。每名员工使用本人登录进入采购申请，按以下验收场景检查效果。[网关配置与模拟协议](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/production.md#员工自助授权与自动续期)

1. 员工点击 **前往 ERP 授权**。以错误账号授权、用另一位员工提交同一个回跳参数及重复使用回跳参数均应被拒绝。正确账号授权后，面板显示已授权及业务账号。
2. 提交甲的采购申请并完成独立审批。让 ERP 的短期访问令牌到期，保留刷新授权，然后办理原申请。验证网关自动换取令牌，ERP 按甲的账号写入一次。再次办理原申请返回相同回执。
3. 让乙的刷新授权和访问令牌均到期。检查面板显示「授权已到期」，旧审批失效，ERP 台账没有新增写入。重新办理需要新的个人授权和审批。
4. 甲撤销个人授权，验证旧审批立即失效。撤权状态显示待确认时，等待 ERP 回报并检查面板更新为已确认。再次授权后，验证新的授权版本仍无法执行撤销前的审批。

## 自定义 OA 工单

通过专用员工工作负载客户端对接 `oa-work-orders` Modern MCP 服务。Octop 负责登记和签发工作负载令牌，enterprise-mcp 按员工主体和工单授权执行查询与独立审批，OA 校验办理人、工单版本并保存业务回执。工单查询使用 `get_oa_work_order`，完成和退回使用 `process_oa_work_order`。标准连接目录、HTTPS 合同、能力描述和模拟适配器由 enterprise-mcp 提供。[自定义 OA 工单接入](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/oa-work-orders.md)

使用两名员工和各自的工作负载验证按工单查询、跨员工拒绝、审批前无写入、审批后完成或退回、重复请求返回同一回执。用另一处修改推进工单版本，确认已批准的旧版本请求返回 `STALE`。撤销委托后，检查原审批无法执行。

## 专家查询 Jira 工单

先在 enterprise-mcp 发布 `get_jira_issue`，并启用 Octop 工作负载身份。Jira 服务账号的 PAT 由适配器的部署人员保管。[Jira 连接和工具配置](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/integration.md#jira-data-center-工单查询)

1. 用管理员账号打开 **用户管理 → Jira 配置**，保存 Jira 服务的完整 Modern HTTPS 地址，例如 `https://mcp.example.com/mcp/acme/jira/modern`。私有 CA 通过 Octop 服务器的 `OCTOP_JIRA_MCP_CA_FILE` 加载。
2. 选择员工的私人专家并绑定。Octop 生成该专家专用的工作负载密钥并加密保存，页面显示客户端 ID。
3. 在 enterprise-mcp 打开 **主体与凭证**，找到员工对应的网关 Agent，点击 **管理身份**。选择 Octop 签发方，勾选 **登记 Octop 工作负载**，粘贴客户端 ID 并点击 **绑定身份**。此选项由网关部署者为 Octop 签发方一次性启用。沿用静态白名单的部署仍可通过 `clientIds` 和普通外部身份绑定接入。在网关的 **访问授权** 中授予 Jira 服务连接、`get_jira_issue` 的发现和调用权限，以及获准的 Jira 项目键。返回 Octop 点击 **测试连接**，分别查看单工单查询和项目列表的权限。[网关启用托管登记](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/production.md#实时复核员工工作负载)
4. 在该专家的绑定行点击 **验证工单查询**，输入测试项目键和该项目中的工单，例如 `PLAT` 与 `PLAT-42`。测试使用同一专家身份执行一次只读查询，并显示能否读取该工单。Octop 审计记录管理员、专家和验收结果。换一个未授予的项目重复验证时，界面显示工单不可用，具体范围由网关核验。

**测试连接** 显示工具是否已获调用授权、仅有发现权限或未发现。旧版网关缺少调用授权信息时，页面会标明此状态。连接测试读取网关公布的工具权限。项目级访问和 Jira 上游状态仍需通过 **验证工单查询** 或 **验证项目列表** 确认。

在专家绑定表查看 **Octop 身份**。该列检查本地工作负载登记的状态、专家与目标服务是否匹配，以及员工能否通过通讯录校验。可点击 **刷新绑定状态** 获取最新结果。在 **智能体客户端** 吊销测试登记后，返回 Jira 配置刷新，确认显示「登记已吊销」。使用开启通讯录校验的员工再次验收，确认员工停用并同步后显示「员工目录校验未通过」。网关登记和工具权限通过 **测试连接** 确认。

排障时，测试结果会区分 Octop 换证失败、MCP 网关拒绝或不可用、Jira 上游异常。工具发现失败时核对服务发布及发现授权。若结果包含 **网关请求编号**，可复制到 enterprise-mcp 的 **审计** 页面，关联已进入服务运行层的请求。Octop 审计保存测试结果和可用的网关请求编号。

在同一绑定行点击 **验收记录**，可按时间查看该专家的连接测试、单工单验收和项目列表验收。记录显示操作人、结果、诊断、可用的网关请求编号和测试时确认的客户端 ID。连接测试还会保留当时的两项工具权限。重新绑定后，旧客户端的测试标为「历史客户端」。对新客户端运行一次测试，确认新记录标为「当前配置客户端」。标签按读取记录时的绑定计算，权限以测试时的结果为准。解除绑定后可从原绑定行查看历史。无法确认测试客户端时显示「未记录测试客户端」，未保留测试结果的旧记录也会标明。

服务器原有的 `OCTOP_JIRA_MCP_ENDPOINT` 和 `OCTOP_JIRA_ENROLLMENTS_FILE` 登记继续可用。后台会标明配置来源。某个专家被后台绑定后，使用后台登记。解除后台绑定会停用该专家的 Jira 调用，即便服务器文件中还有对应条目。服务地址变更后，使用新地址的专家需重新绑定并在网关更新客户端授权。服务器登记文件按专家的内部智能体 ID 索引，私钥由 Octop 后端按绝对路径读取。

```json
{
  "project-expert-alice": {
    "client_id": "octop-aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    "key_file": "/run/secrets/jira-expert-alice.pem"
  }
}
```

启动或重新加载专家后，员工用本人账号进入该专家的执行模式聊天，询问某个 Jira 工单的状态。工具从当前会话取得员工身份，并向身份服务证明专家与目标服务的登记关系。单工单查询使用项目键和工单编号。使用分别只有 `PLAT` 和 `FIN` 权限的两名员工验收，检查获准查询、跨员工和跨项目拒绝、目录停用后再次调用，以及 Jira 恢复后的查询。网关审计可按工作负载主体与 `MCP_CONNECTION` 查询。

启用项目列表时，在同一 Jira 服务发布 `list_jira_issues`，并在网关对员工对应的 Agent 单独授予该工具的发现、调用与项目权限。返回 **用户管理 → Jira 配置**，在专家的绑定行点击 **验证项目列表**，填入项目键并运行测试。验收页面和 Octop 审计记录测试状态与可用的网关请求编号。查询成功且结果为空时，页面明确显示空列表。使用两名员工各自获准的项目验收，并检查空项目、越权项目和目录停用后的列表请求。

员工可在私人专家聊天中输入“列出 PLAT 最近更新的工单”。工具使用当前员工的身份，返回最多十项，包含编号、标题、状态、类型和是否还有更多工单。员工可继续按编号查询详情。[Jira 列表能力](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/integration.md#jira-data-center-工单查询)

Octop 网页聊天会将实际查询结果显示为 Jira 卡片。分别验收单工单详情、项目列表、成功返回空列表，以及项目不可用或服务异常时的提示。刷新会话后，可查看存档中的同一份查询结果。

升级 enterprise-mcp 和 Octop 后，员工可在私人专家聊天中询问“我能查询哪些 Jira 项目？”。卡片按项目键分别显示单工单查询和项目列表授权。验收时给两位员工不同的项目权限，并撤销其中一项授权后重新询问。查询实时读取网关授权，项目键来自获准调用的 Jira 工具。旧版网关继续支持已配置的工单查询和项目列表。

员工也可在输入框上方打开 **Jira 项目**，直接查看当前登录身份的项目授权。选择项目后，页面提供对应的列表或单工单查询草稿。单工单操作使用所选项目的前缀，员工只需填写数字编号。草稿追加到输入框，员工可编辑后在执行模式发送。打开面板或点击 **刷新项目权限** 会重新读取网关授权。

每轮聊天按当前员工和专家身份重新发现工具。升级 enterprise-mcp 后，Octop 同时检查网关返回的调用授权，只向模型提供已发现、已获调用授权的只读 Jira 工具。旧版网关沿用可发现的只读工具，实际调用始终由网关检查权限。可以给两名员工分别授予单工单查询和项目列表的权限，查看下一轮聊天的工具范围，并检查撤权后旧对话中已出现的工具调用是否被拒绝。

## 上线验收边界

采购已使用真实服务通过本地 HTTPS 联调，ERP 使用隔离测试实现。Octop 与实际运行的 AKB 后端通过 HTTPS 验证了员工目录、检索、无权库拒绝和旧固定库绑定，检索片段由测试服务提供。企业微信使用分页和成员状态测试响应。上线前需要用企业微信测试企业验证通讯录权限和成员状态，并按实际 ERP 的接口、认证、字段和幂等约定在测试账套验收。 [完整平台设计](../design/ai-tagent-platform-design.md) · [发布检查](../release-readiness.md)

从统一身份配置到员工私人专家的完整使用路径、数据作用域和验收办法见 [一期产品操作与验收](product-delivery.md)。
