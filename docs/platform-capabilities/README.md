# 平台能力核验

该目录保存抖音、小红书、快手和微信公众号的能力核验记录。产品界面只能启用已经完成官方来源核验和真实账号验证的能力。

## 每个平台必须记录

```yaml
platform: douyin | xiaohongshu | kuaishou | wechat_official
verified_at: 2026-08-28T00:00:00+08:00
next_review_at: 2026-09-28T00:00:00+08:00
developer_entity: 待填写
application_type: 待填写
account_type: 待填写
official_sources:
  - url: https://example.com
    note: 官方能力或规则说明
approved_scopes: []
capabilities:
  - name: OWN_CONTENT_READ
    support: verified | conditional | manual | unavailable | unknown
    constraints: {}
real_account_test:
  status: not_started | passed | failed | blocked
  evidence: 本地测试报告路径或脱敏证据引用
notes: []
```

## 核验规则

- “官方文档存在”不等于当前应用已经获得权限。
- 控制台获批但未真实联调的能力仍标记为 `conditional`。
- 没有公开接口时使用导入或人工交接，不使用非官方网页自动化。
- 规则或 Scope 变化后立即使能力快照过期，并在产品中关闭自动入口。

