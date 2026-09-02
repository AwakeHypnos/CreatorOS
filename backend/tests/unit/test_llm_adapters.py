"""模型适配器的结构化输出与用量契约测试。"""

import pytest

from creatoros.domain.agent_runtime import AgentUsage
from creatoros.infrastructure.llm import FixtureLLMAdapter


@pytest.mark.asyncio
async def test_fixture_generation_reports_non_billable_usage() -> None:
    """Fixture 不调用外部模型，应返回结构化内容和零实际用量。"""

    generation = await FixtureLLMAdapter().generate_content(
        {
            "evidence": [
                {
                    "title": "可恢复工作流",
                    "content": "每步保存 checkpoint。",
                }
            ]
        }
    )

    assert generation.content["topic"] == "可恢复工作流"
    assert set(generation.content["variants"]) == {
        "douyin",
        "xiaohongshu",
        "kuaishou",
        "wechat_official",
    }
    assert generation.usage == AgentUsage()
