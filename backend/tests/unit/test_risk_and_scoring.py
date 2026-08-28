"""风险规则与确定性赛道评分单元测试。"""

from creatoros.application.services import RiskService, VerticalMVPService


def test_risk_blocks_unsupported_number() -> None:
    """正文包含无证据数值时必须阻止发布。"""

    result = RiskService().review("采用后互动率提升 100%", ["样本只记录了定性反馈"])

    assert result["status"] == "blocked"
    assert result["items"][0]["code"] == "UNSUPPORTED_NUMBER"


def test_risk_allows_supported_number() -> None:
    """证据中存在同一数值时允许进入后续人工审核。"""

    result = RiskService().review("样本包含 10 条内容", ["本次观察样本包含 10 条内容"])

    assert result == {"status": "passed", "items": []}


def test_niche_scoring_is_capacity_bounded() -> None:
    """确定性评分必须可解释且不能超过百分制。"""

    result = VerticalMVPService._score_niches(["后端工程"], ["项目日志"], 80)

    assert len(result) == 3
    assert all(0 <= item["score"] <= 100 for item in result)
    assert result[0]["name"] == "后端工程实战方法"
