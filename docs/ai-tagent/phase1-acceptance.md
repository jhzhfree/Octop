# AI-TAgent 一期阶段验收

三个工程在 `feature/ai-tagent-platform-phase1` 分支交付。该阶段覆盖智能体身份、受管 MCP 工具和固定知识库的接入路径。

## 安装与配置

1. 安装 Octop Wheel，按目录部署方式启用工作负载签发方、身份数据库和独立签发密钥。身份管理入口在 **用户 → 智能体客户端**。现有企业登录配置从 **用户** 下的对应身份源入口管理。 [工作负载身份操作指南](workload-identity.md) · [目录认证](../ldap.md)
2. 按 AKB 部署说明启动知识服务及其依赖。创建绑定测试知识库的只读服务凭证，从 Octop 外部知识库配置选择 `akb-rest`、`service`，测试连接、拉取目录并选中原绑定库。 [AKB 外部接口](https://github.com/jhzhfree/akb/blob/feature/ai-tagent-platform-phase1/docs/EXTERNAL-API.md) · [Octop 外部知识库](../external-knowledge-authentication.md)
3. 按 enterprise-mcp 生产配置启动测试实例。登记 Octop 的工作负载签发方及公钥地址，把获批的客户端绑定到 MCP 主体并授予测试服务权限。从客户端登记公钥，签名换证并调用已启用的只读工具。 [enterprise-mcp 接入指南](https://github.com/jhzhfree/enterprise-mcp/blob/feature/ai-tagent-platform-phase1/docs/integration.md)
4. 分别验证撤销身份登记后无法换证、停用 MCP 主体后已有令牌失效、移除知识库权限后失去检索访问。

## 本地验收记录

| 项目 | 结果 |
| --- | --- |
| Octop | 工作负载登记、签名验收、短期换证、重放拒绝及撤销。OIDC、LDAP、企业登录和工作负载认证相关后端测试 38 项通过。工作负载与 OIDC 管理界面测试 4 项通过，仪表盘生产构建通过。 |
| AKB | 52 项单元与契约测试及 3 项 MySQL 集成测试通过。验证空库 47 个迁移、固定库凭证与稳定知识库 ID、不同库和未经验证的委托请求拒绝。检索响应使用测试片段。Docker 29 环境运行老版 Testcontainers 时使用 `-Dapi.version=1.44`。 |
| enterprise-mcp | 仓库 `scripts/verify` 通过，共 41 项 Java 测试、9 项 Node 客户端测试和 Python SDK 测试。使用本地 MySQL 独立测试库和已发布只读工具。 |
| Octop → enterprise-mcp | 本地 HTTPS 中用真实 Octop 完成公钥登记，由 Python SDK 换证并调用运行中的 enterprise-mcp JAR。验证工具发现、只读工具调用以及停用已绑定主体后拒绝旧令牌。 |

## 一期生产验收项

企业微信通讯录同步、目录停用跨系统传播、按员工身份动态发现知识库和采购 ERP 审批写入仍需实施及验收。真实企业验收需要可授权的通讯录测试应用、第三方身份源及 ERP 测试账套。生产升级和回退按目标部署执行。 [完整平台设计](../design/ai-tagent-platform-design.md) · [发布检查](../release-readiness.md)
