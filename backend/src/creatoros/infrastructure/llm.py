"""真实 OpenAI 兼容接口与确定性 Fixture 模型适配器。"""

import json
from typing import Any

from openai import AsyncOpenAI

from creatoros.application.ports import LLMGeneration
from creatoros.domain.agent_runtime import AgentUsage


class FixtureLLMAdapter:
    """为 CI 和无密钥演示生成稳定、可复现的内容结构。"""

    name = "fixture"

    async def generate_content(self, context: dict[str, Any]) -> LLMGeneration:
        """使用已验证上下文构造四个平台具有明显差异的内容。"""

        evidence = context["evidence"][0]
        topic = evidence["title"]
        canonical = (
            f"围绕“{topic}”，先说明问题背景，再给出可执行的方法，"
            "最后明确当前证据的边界和下一步验证动作。"
        )
        return LLMGeneration(
            content={
                "topic": topic,
                "canonical_text": canonical,
                "fact_list": [evidence["content"]],
                "variants": {
                    "douyin": {
                        "title": f"别急着跟风：{topic}真正该先验证什么",
                        "body": f"前三秒提出问题。随后用三个镜头解释：{canonical}",
                        "tags": ["方法论", "内容创作"],
                    },
                    "xiaohongshu": {
                        "title": f"我会这样拆解 {topic}｜可复用清单",
                        "body": (
                            "先收藏这份检查清单：\n"
                            f"1. 明确受众\n2. 核对来源\n3. 小步验证\n{canonical}"
                        ),
                        "tags": ["创作笔记", "实用清单"],
                    },
                    "kuaishou": {
                        "title": f"聊聊我怎么判断 {topic}",
                        "body": f"不讲玄学，展示真实判断过程。{canonical} 你会先验证哪一步？",
                        "tags": ["真实经验", "一起讨论"],
                    },
                    "wechat_official": {
                        "title": f"{topic}：从证据到行动的完整拆解",
                        "body": f"<h2>为什么值得讨论</h2><p>{evidence['content']}</p>"
                        f"<h2>可执行方法</h2><p>{canonical}</p>"
                        "<h2>证据边界</h2><p>当前结论仅基于已导入样本，需要用后续结果继续验证。</p>",
                        "tags": ["深度分析", "创作方法"],
                    },
                },
            },
        )


class OpenAICompatibleLLMAdapter:
    """通过官方 OpenAI SDK 调用兼容接口，业务层不感知供应商差异。"""

    name = "openai-compatible"

    def __init__(self, api_key: str, base_url: str, model: str) -> None:
        """初始化只持有模型凭证的基础设施适配器。"""

        self.client = AsyncOpenAI(api_key=api_key, base_url=base_url)
        self.model = model

    async def generate_content(self, context: dict[str, Any]) -> LLMGeneration:
        """要求模型只返回符合纵向 MVP 内容契约的 JSON。"""

        response = await self.client.chat.completions.create(
            model=self.model,
            temperature=0.3,
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "system",
                    "content": (
                        "你是 CreatorOS 内容适配节点。只使用输入证据，不补造事实或数值。"
                        "返回 JSON，字段为 topic、canonical_text、fact_list、variants；"
                        "variants 必须包含 douyin、xiaohongshu、kuaishou、wechat_official，"
                        "每个平台包含 title、body、tags。"
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(context, ensure_ascii=False, default=str),
                },
            ],
        )
        content = response.choices[0].message.content
        if not content:
            raise ValueError("模型未返回结构化内容")
        usage = response.usage
        return LLMGeneration(
            content=json.loads(content),
            usage=AgentUsage(
                input_tokens=usage.prompt_tokens if usage else 0,
                output_tokens=usage.completion_tokens if usage else 0,
            ),
        )
