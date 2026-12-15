# AI-TAgent 一期联调交付 RC1

本候选版本交付 Octop、AKB 和 enterprise-mcp，覆盖员工登录、私人专家、按人访问知识和企业业务系统。可在隔离环境安装并按场景验收。企业上线以实际目录、模型、业务系统和恢复演练的结果为准。

企业目录维护员工和部门。Octop 保存本地身份关联、专家、会话和记忆。AKB 管理知识库内容和访问权限。enterprise-mcp 管理工具发布、连接授权和审批。工单与采购的最终业务状态由对应 OA 或 ERP 保存，网关以受理记录和回执供查询及对账。

## 能力与边界

| 能力 | 已交付的使用路径 | 企业验收重点 |
| --- | --- | --- |
| 员工身份与组织 | 管理员在 Octop 配置企业微信应用与通讯录，同步成员和部门，支持手动与定时刷新。配置成员资格校验后，停用同步可使员工失权。已有 OIDC 和 LDAP 登录可按企业配置使用。 | 用企业测试应用核对通讯录可见范围、停用同步和现有会话。按实际身份提供方单独验证登录。 |
| 专家身份 | 私人专家登记公钥后使用短期工作负载令牌访问指定服务。enterprise-mcp 校验签发方和员工主体，并按配置复核实时登记状态。 | 用两个员工和各自专家核对换证、服务受众、停用及撤销后的调用。 |
| 知识库 | Octop 按员工身份取得 AKB 可访问库，按库名和说明选择检索。支持指定库，也保留原有固定单库连接。AKB 在每次检索复核库和内容权限。 | 配置 Octop 与 AKB 的员工账号映射。用两个仅有部分权限交集的员工验收发现、检索、撤权及旧绑定。用企业文档验证召回和引用。 |
| 技能、记忆与会话 | 员工在私人专家中配置技能，个人记忆按专家隔离并可跨会话复用。会话历史按会话所有者访问。 | 验证两名员工之间的读取隔离。统一的跨项目记忆治理和历史派生数据撤权仍待交付验收。 |
| Jira Data Center | 管理员在 Octop 配置 MCP 地址、绑定私人专家并验证连接。员工在专家聊天查看获准项目并查询近期工单或单条详情。网关按项目授权，适配器使用专用受限 Jira 账号。 | 验证本企业项目范围、账号权限和实际 Jira 返回。 |
| 采购 ERP | 员工使用 Octop 采购页提交和查看审批与回执。enterprise-mcp 支持独立审批、受管执行账号、按员工委托，以及支持相应协议时的自助授权、续期和撤权。 | 用测试账套验证个人账号落账、审批、重复执行和未知结果对账。 |
| 自定义 OA | 通过已登记的客户端和网关发布 `get_oa_work_order`、`process_oa_work_order`，按单号查询，经审批完成或退回。OA 适配器核对办理人、版本和幂等回执。交付部署归档和可安装的参考适配器。 | 用供应方 OA 测试环境验收个人凭据、状态映射和办理回执。OA 专属 Octop 办理页面、待办目录与事件订阅属于后续交付范围。 |
| Git 与其他系统 | 员工可按授权通过连接器或自定义 MCP 使用已配置工具。enterprise-mcp 可把有明确资源范围和字段映射的 HTTPS 操作发布为受管能力。 | 针对每个实际系统验收账号、资源范围和返回字段。若启用写入，验证独立审批、幂等与对账。 |

[部署及逐项验收](phase1-acceptance.md) · [完整平台设计](../design/ai-tagent-platform-design.md) · [实现差距](implementation-gap.md)

部署 QwenPaw Hub 作为 AD 员工入口时，可按同一套产品发布基线核对 Octop 的企业微信和采购路径、QwenPaw 的私人智能体及 OA/GitLab 路径，以及 AKB 和 enterprise-mcp 的共用接口。文档包含采购调用时序、组织模型策略、控制面恢复和企业上线验收。[企业智能体平台发布基线 RC1](https://github.com/jhzhfree/QwenPaw/blob/6f39ba48f5bc3c1f563b7751a3f588726495cae5/HUB_ENTERPRISE_RELEASE_zh.md)

使用同一企业 OpenID Provider 时，按身份映射表分配客户端、现有员工绑定和下游授权，并逐项验收员工状态变更。[双入口企业登录配置与验收](shared-employee-identity.md)

## 安装与升级

交付目录的 `README.md` 记录三个仓库的完整提交和构建制品。先执行 `sha256sum -c SHA256SUMS`。按各自文档部署 AKB 和 enterprise-mcp，确认数据库迁移及健康检查。然后在 Python 3.12 环境同时安装交付目录中两个 Wheel。Octop 的 Dashboard 随 Wheel 安装，AKB 员工身份 SDK 作为独立依赖安装。

```bash
python3 -m pip install octop/akb_identity_sdk-0.1.0-py3-none-any.whl \
  octop/octop-1.0.2rc1-py3-none-any.whl
```

安装其他依赖时使用部署环境配置的软件源。启动 Octop 后配置现有身份来源、AKB 员工连接和获准的业务系统。

- AKB 员工委托使用专用 `EMPLOYEE_READ` 凭证。Compose 部署可加载附加配置，将 Octop 公钥和员工映射只读挂载到 AKB 后端。保留现有固定库凭证，单独验收其访问范围。[AKB 员工委托](https://github.com/jhzhfree/akb/blob/97c4b8c01c9aae9726d518aa7aabbd03d07a4a54/docs/EXTERNAL-API.md#octop-员工委托检索)
- enterprise-mcp 对连接执行预检，审核并激活只读能力。逐个配置采购和 OA 写入权限和审核人。部署归档包含 OA 参考适配器及模拟数据，Python Wheel 也提供 `emp-mcp-oa-work-order-adapter`。[企业网关部署](https://github.com/jhzhfree/enterprise-mcp/blob/7fa70b260c2322dce92eb9f75da6745a6d3430d9/docs/production.md) · [OA 接入](https://github.com/jhzhfree/enterprise-mcp/blob/7fa70b260c2322dce92eb9f75da6745a6d3430d9/docs/oa-work-orders.md)
- 对现有环境，按各服务的部署文档备份数据库、工作区、密钥和接入配置。在副本上演练迁移、健康检查和恢复。恢复前先暂停业务写入，核对处理中或结果未知的业务回执，再决定启用顺序。[Octop 升级与回退](../release-readiness.md#数据库升级与回滚)

## 本地复验

| 工程 | 在对应仓库运行 |
| --- | --- |
| Octop | `make all PYTEST_JOBS=3` 检查规范、类型和后端回归。`make build` 构建 Dashboard、Wheel 和源码包。`uv build --wheel --out-dir dist packages/akb-identity-sdk` 构建 AKB 身份 SDK。 |
| AKB | `mvn -f backend/pom.xml -Pintegration-test verify` 验证 Java 与 MySQL 集成。使用 Docker 29 时可向旧版 Testcontainers 传入 `-Dapi.version=1.44`。在 `frontend` 运行 `npm run typecheck` 和 `npm run build`。 |
| enterprise-mcp | `scripts/verify` 验证网关及 SDK。`scripts/verify-release` 验证 HTTPS、数据库故障与恢复。`scripts/package-release` 打包已构建版本，并检查离线安装和归档内容。 |

跨系统验收按场景执行。用两名员工复验知识、工单和业务办理，再对一名员工执行撤权，同时检查另一名员工仍可使用。对写入核对目标系统原始记录、网关受理记录和发给员工的回执。 [一期阶段验收](phase1-acceptance.md)

### RC1 联调记录

- Octop 的 26 项一期定向后端回归和 11 项 Dashboard 测试通过。使用 PostgreSQL 16 验证企业微信相关迁移、原成员保留、离职和重新加入。安装 Wheel 后通过 Jira 浏览器联调和 OA 工单联调。模拟 ERP 联调验证员工自助授权、使用时续期、过期、异步撤权及重新授权后旧审批仍失效。
- AKB 的 52 项 Java 测试和 4 项真实 MySQL 集成测试通过。从 Octop 和身份 SDK 的发布 Wheel 调用 AKB JAR，验证员工发现与检索、固定库兼容、越权拒绝和停用撤权。检索内容由测试服务提供。
- enterprise-mcp 的 56 项 Java 测试和 26 项 Python 适配器测试通过。生产配置演练通过 TLS 启动、数据库故障拒绝、逻辑备份还原和连接器目录变更后的重新审核及激活。OA 使用模拟适配器验证办理人、审批、版本和幂等回执。

## 发布决定

候选版本通过本地验证后可用于企业联调。开通实际写入前，在目标环境核对目录与个人凭据、使用实际模型与知识索引、演练升级与恢复，并完成 ERP 和 OA 的受理、幂等及对账验收。各仓库保留自己的软件版本号。配置、制品与测试记录以此次候选版的完整 Git 提交和文件校验值对应。
