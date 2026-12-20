# 一期智能体客户端身份

Octop 随安装提供独立的工作负载身份模块。它管理登记申请、公钥、撤销状态和断言重放记录。Octop 业务层校验智能体及其所有者状态。员工登录继续使用现有的 OIDC、企业微信或目录认证入口。

## 启用与备份

为每个部署准备一份独立数据库路径和一把至少 2048 位的 RSA 签发私钥。将私钥和身份数据库放在 Octop 服务用户独占的目录中。数据库使用本地 SQLite，多个进程需指向同一文件。本阶段支持单主机部署。

- `OCTOP_WORKLOAD_ISSUER=https://octop.example.com/identity`
- `OCTOP_WORKLOAD_DB=/var/lib/octop/identity/workloads.sqlite`
- `OCTOP_WORKLOAD_SIGNING_KEY_FILE=/run/secrets/octop-workload-issuer.pem`

代理开放 HTTPS 身份地址和管理 API，并启用请求大小与频率限制。应用启动时加载这三项配置。备份身份数据库时使用 SQLite 在线备份或停写后的副本，签发密钥通过现有秘密管理流程保存。恢复前核对备份点之后的撤销记录。

## 登记和使用

1. Octop 管理员在 **用户 → 智能体客户端** 选择智能体与 MCP 端点并签发登记凭证。自动化接入可调用 `POST /api/identity/v1/agent-enrollment-tickets`，提交启用的 `agent_id` 和完整的 HTTPS 目标 `audience`。对于 enterprise-mcp，受众使用实际租户、服务及协议的 MCP 端点。响应提供 `client_id`、一次性 `ticket` 和两个端点。登记凭证十分钟内有效。
2. 客户端本地生成 2048 至 4096 位 RSA 密钥。向 `POST /identity/v1/agent-enrollments` 发送 JSON `client_id`、`ticket`、PEM 格式 `public_key` 和 RS256 `assertion`。断言的 `iss` 与 `sub` 均为客户端 ID，`aud` 为登记端点，另附整数 `iat`、`exp`、唯一 `jti` 和 `ticket_hash`，即凭证 UTF-8 字节的 SHA-256 小写十六进制值。断言最长有效 60 秒。
3. 以 `application/x-www-form-urlencoded` 调用 `POST /identity/v1/token`。发送 `grant_type=client_credentials`、`client_id`、`client_assertion_type=urn:ietf:params:oauth:client-assertion-type:jwt-bearer` 及 `client_assertion`。本次断言的 `aud` 是换证端点，每次换证使用新的 `jti`。受众固定为批准登记时的资源。换证返回五分钟 `at+jwt` 访问令牌，范围为 `mcp:access`。
4. 在 enterprise-mcp 为该租户配置 Octop 签发方、`/identity/.well-known/jwks.json` 及允许的客户端 ID。把外部 `sub` 绑定到本地智能体主体，再授予所需服务范围。当前换证支持 Bearer，需要 DPoP 的发布继续使用对应的授权服务和客户端。

管理员通过 `GET /api/identity/v1/workloads/{client_id}` 查看登记状态，通过 `DELETE` 同一地址停止换证。立即撤销已签发令牌时，同时在 enterprise-mcp 停用对应主体。按新登记、切换绑定、撤销旧登记的顺序更换客户端密钥。登记响应丢失时先查状态，已生效的客户端可直接换证。

联调使用已发布的只读工具并核对 Octop 客户端、enterprise-mcp 主体和业务连接账号。人员委托、身份状态事件和独立服务迁移按平台设计推进。 [平台总体设计](../design/ai-tagent-platform-design.md)

## 通过 EAC 查询 Jira

在 **管理后台 → 用户 → Jira 配置** 保存 EAC 的完整 HTTPS 地址 `https://eac.example.com/mcp/jira`，再绑定员工的已启用私人专家。将本次生成的客户端 ID、专家 ID 和员工内部数字 ID 用于 EAC 登记，按 Jira 项目执行账号授予已发布工具的发现和调用权限。绑定后可在 Octop 测试连接、项目和工单。更换地址后重新绑定，使令牌受众对应新地址。

EAC 在线复核工作负载登记和目录状态。管理员解除绑定、吊销登记、停用目录员工，或在 EAC 撤销工具订阅后，后续请求按当前授权拒绝。两种网关可使用同一管理入口。
