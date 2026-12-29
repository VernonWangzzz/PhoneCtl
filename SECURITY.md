# Security Policy

## 报告安全问题

请不要在公开 issue 中披露安全漏洞。请通过 GitHub Security Advisories（仓库 Security → Report a vulnerability）私下报告，或直接联系维护者（GitHub: [@VernonWangzzz](https://github.com/VernonWangzzz)）。

请在报告中说明：受影响版本/组件、复现步骤、影响范围（如需概念验证请尽量最小化）。我们会在确认后尽快修复并在致谢中注明（如你愿意）。

## 使用安全提示

- 默认控制面/管理台只监听本机地址；如暴露到网络，请务必使用强随机 `PHONECTL_TOKEN`、配置 TLS 并限制管理端访问来源（见 `deploy/` 下示例）。
- 厂商授权私钥（`license-private.pem`）与签发数据库只应保存在管理员本机，切勿提交到仓库或打包进客户端。
- 本仓库不包含任何真实凭据、设备标识或私钥。
